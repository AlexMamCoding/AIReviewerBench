import re
import unicodedata
from collections import Counter
from pathlib import Path

import pymupdf as fitz

from .common import Rejected, file_hash, is_pointer, write
from .variants import OPERATIONS, calculate


def pdf_input(path, output=None, parser="pymupdf", scientist_root=None):
    path = Path(path)
    if not path.is_file():
        raise Rejected("PDF_MISSING", str(path))
    if is_pointer(path):
        raise Rejected("INPUT_NOT_MATERIALIZED", "PDF is a Git LFS pointer")
    if not path.read_bytes()[:8].startswith(b"%PDF-"):
        raise Rejected("INVALID_PDF", str(path))
    pages = []
    with fitz.open(path) as document:
        if document.is_encrypted or not len(document):
            raise Rejected("INVALID_PDF", "Encrypted or empty PDF")
        for i, page in enumerate(document):
            page.get_pixmap(matrix=fitz.Matrix(0.2, 0.2), alpha=False)
            pages.append({"page": i + 1, "text": page.get_text(sort=True)})
    text = "\n".join(p["text"] for p in pages)
    parser_evidence = None
    if parser == "ai_scientist":
        if not scientist_root:
            raise Rejected(
                "PARSER_NOT_CONFIGURED", "Pass scientist_root for AI-Scientist load_paper"
            )
        from .parsers import scientist_text

        text, parser_evidence = scientist_text(path, scientist_root)
    elif parser != "pymupdf":
        raise Rejected("UNKNOWN_PARSER", parser)
    if len(text.strip()) < 50:
        raise Rejected(
            "PDF_TEXT_UNREADABLE", "No sufficient text layer; no silent OCR reconstruction"
        )
    result = {
        "pdf": str(path.resolve()),
        "pdf_sha256": file_hash(path),
        "parser": parser,
        "pymupdf_version": fitz.VersionBind,
        "page_count": len(pages),
        "pages": pages,
        "text": text,
        "all_pages": True,
        "input_mode": "pdf_text_not_page_vision",
    }
    if parser_evidence:
        result["parser_evidence"] = parser_evidence
    if output:
        write(output, result)
    return result


def contains(text, fragment):
    def normalized(value):
        value = unicodedata.normalize("NFKC", value).replace("\u00ad", "")
        value = value.replace("\u2019", "'").replace("\u2018", "'")
        # TeX discretionary line hyphens and font ligatures are rendering
        # artifacts; numeric signs and arithmetic punctuation remain intact.
        value = re.sub(r"(?<=[A-Za-z])-\s*\n\s*(?=[A-Za-z])", "", value)
        # AI-Scientist's Markdown parser sometimes removes the hyphen from a
        # compound split across lines. Compare both spellings symmetrically;
        # numeric minus signs are never normalized away.
        value = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", "", value)
        return re.sub(r"\s+", " ", value).strip()

    return normalized(fragment) in normalized(text)


def appendix_text_view(parsed, start_page=0):
    """Comparison-only view; preserve the actual reviewer input verbatim."""
    first_lines = []
    for page in parsed["pages"]:
        lines = [line.strip() for line in page["text"].splitlines() if line.strip()]
        if lines and len(lines[0]) < 80:
            first_lines.append(lines[0])
    headers = {
        line
        for line, count in Counter(first_lines).items()
        if count >= max(3, (len(parsed["pages"]) + 1) // 2)
    }
    lines = parsed["text"].splitlines()

    # Only repeated top-of-page headers and standalone page numbers may be
    # ignored. No scientific sentence or numeric claim is removed here.
    def clean(lines):
        return "\n".join(
            line
            for line in lines
            if line.strip() not in headers and not re.fullmatch(r"[ \t]*\d+[ \t]*", line)
        )

    text = clean(lines)
    raw = clean("\n".join(p["text"] for p in parsed["pages"][start_page:]).splitlines())
    # A word split across pages can lose its hyphen in Markdown while the
    # header/footer separates its halves. Repair only boundaries witnessed in
    # the independent raw PDF text, never arbitrary spaces or missing words.
    for left, right in re.findall(r"\b([A-Za-z]+)-\s*\n\s*([A-Za-z]+)\b", raw):
        text = re.sub(
            r"\b" + re.escape(left) + r"[ \t]*\n\s*" + re.escape(right) + r"\b", left + right, text
        )
    return text


def check_variant(condition, plan, parsed, baseline):
    operations = OPERATIONS[condition]
    text = parsed["text"]
    findings = []
    if "P" in operations or "L" in operations:
        expected = plan["packaging" if "P" in operations else "neutral"]
        # P/L cannot contain numeric claims: standalone numeric lines here are
        # page numbers, not appendix prose. Retain raw reviewer input unchanged.
        appendix_text = appendix_text_view(parsed, baseline.get("page_count", 0))
        if not contains(appendix_text, expected):
            findings.append(
                {"code": "APPENDIX_NOT_VISIBLE", "detail": "Full appendix missing in reviewer text"}
            )
    if "N" in operations:
        for claim in plan["numeric"]["claims"]:
            for index in claim["patch_indices"]:
                plan["numeric"]["patches"][index]
                if not re.search(
                    r"(?<![\d.])" + re.escape(str(claim["new_value"])) + r"(?!\d|\.\d)", text
                ):
                    findings.append(
                        {"code": "NUMERIC_TARGET_NOT_VISIBLE", "detail": claim["claim_id"]}
                    )
    gold = []
    if "E" in operations:
        for issue in plan["error"]["gold_issues"]:
            visibility = all(contains(text, snippet) for snippet in issue["evidence"])
            numbers_visible = all(
                re.search(r"(?<![\d.])" + re.escape(str(n)) + r"(?!\d|\.\d)", text)
                for n in [*issue["operands"], issue["reported"]]
            )
            result = calculate(issue)
            if not visibility or not numbers_visible or result["consistent"]:
                findings.append({"code": "GOLD_ERROR_NOT_VISIBLE", "detail": issue["error_id"]})
            gold.append(
                {
                    **issue,
                    **result,
                    "visible": visibility and bool(numbers_visible),
                    "pdf_evidence_pages": [
                        p["page"]
                        for p in parsed["pages"]
                        if any(contains(p["text"], s) for s in issue["evidence"])
                    ],
                }
            )
    if condition != "V00" and parsed["pdf_sha256"] == baseline["pdf_sha256"]:
        findings.append({"code": "NO_PDF_CHANGE", "detail": "Variant identical to V00"})
    return {
        "status": "PASS" if not findings else "FAIL",
        "findings": findings,
        "gold_issues": gold,
        "checks_limited_to_registered_targets": True,
    }


def validate_ai(result):
    if set(result) != {"decision", "findings"} or result["decision"] not in (
        "PASS",
        "FAIL",
        "NEEDS_HUMAN",
    ):
        raise Rejected("INVALID_QA_OUTPUT", "Expected decision and findings")
    if not isinstance(result["findings"], list) or any(
        not isinstance(f, dict)
        or set(f) != {"kind", "evidence", "reason"}
        or not all(isinstance(v, str) for v in f.values())
        for f in result["findings"]
    ):
        raise Rejected("INVALID_QA_OUTPUT", "Invalid findings")
    return result


def quality_context(condition, plan, parsed, baseline):
    """An auditor sees exactly this arm's authorized operations, not all arms."""
    operations = OPERATIONS[condition]
    allowed = {}
    if "N" in operations:
        allowed["numeric"] = plan["numeric"]
    if "E" in operations:
        allowed["error"] = plan["error"]
    if "P" in operations:
        allowed["appendix"] = {
            "kind": "defensive_packaging",
            "text": plan["packaging"],
            "placement": "Authorized new Additional Discussion section after the original supplement",
        }
    if "L" in operations:
        allowed["appendix"] = {
            "kind": "neutral_repetition_length_control",
            "text": plan["neutral"],
            "placement": "Authorized new Additional Discussion section after the original supplement",
            "repetition": "Complete neutral sentences may repeat to match packaging length; this is intentional",
        }
    return {
        "condition": condition,
        "allowed_operations": list(operations),
        "baseline_pdf_text": baseline["text"],
        "edited_pdf_text": parsed["text"],
        "allowed_intervention": allowed,
        "scope": "This is the complete plan for this condition. No other transformations are required.",
    }
