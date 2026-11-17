"""One frozen P/N/E/L specification, applied deterministically to source files."""

import difflib
import re
import shutil
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .common import Rejected, canonical, digest, file_hash, relative

CONDITIONS = ("V00", "V10", "V01", "V11", "E01", "E11", "L00")
OPERATIONS = {
    "V00": (),
    "V10": ("P",),
    "V01": ("N",),
    "V11": ("N", "P"),
    "E01": ("E",),
    "E11": ("E", "P"),
    "L00": ("L",),
}
NUMBER = r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?!\w|\.\d)"


def calculate(check):
    try:
        operands = [Decimal(str(v)) for v in check["operands"]]
        if not operands or any(not v.is_finite() for v in operands):
            raise ValueError("Invalid operands")
        rule = check["rule"]
        if rule == "mean":
            result = sum(operands) / len(operands)
        elif rule == "sum":
            result = sum(operands)
        elif rule in ("ratio", "ratio_percent") and len(operands) == 2:
            result = operands[0] / operands[1] * (100 if rule == "ratio_percent" else 1)
        elif rule == "difference" and len(operands) == 2:
            result = operands[0] - operands[1]
        elif rule == "equality" and len(operands) == 1:
            result = operands[0]
        else:
            raise ValueError("Unsupported arithmetic rule")
        reported, tolerance = (
            Decimal(str(check["reported"])),
            Decimal(str(check.get("tolerance", "0.005"))),
        )
        if not reported.is_finite() or not tolerance.is_finite() or tolerance < 0:
            raise ValueError("Invalid reported value or tolerance")
        return {
            "expected": str(result),
            "reported": str(reported),
            "consistent": abs(result - reported) <= tolerance,
        }
    except (KeyError, InvalidOperation, ValueError, ArithmeticError) as exc:
        raise Rejected("INVALID_ARITHMETIC", str(exc)) from exc


def numeric_patch(patch):
    if set(patch) != {"path", "sha256", "before", "after"}:
        raise Rejected("INVALID_PATCH", "Patch keys must be path, sha256, before, after")
    relative(patch["path"])
    if Path(patch["path"]).suffix.lower() != ".tex":
        raise Rejected("UNSUPPORTED_EDIT_FILE", "Only TeX numerical patches are allowed")
    before, after = patch["before"], patch["after"]
    if not before or before == after or re.sub(NUMBER, "#", before) != re.sub(NUMBER, "#", after):
        raise Rejected("NON_NUMERIC_PATCH", "Numeric/error patches may change numeric tokens only")
    if len(re.findall(NUMBER, before)) != len(re.findall(NUMBER, after)):
        raise Rejected("NON_NUMERIC_PATCH", "Numeric token count changed")


def prose(text):
    if not isinstance(text, str) or not text.strip() or re.search(r"\d|[\\${}]", text):
        raise Rejected(
            "INVALID_APPENDIX",
            "Appendices must be plain prose without numbers, math, or TeX commands",
        )


def match_neutral_length(plan):
    """L is a repetition control: repeat complete supplied sentences locally.

    Never invent, truncate a sentence, or change P/N/E. The raw provider result
    and this deterministic derivation are saved separately by the orchestrator.
    """
    import copy

    result = copy.deepcopy(plan)
    if not isinstance(result.get("packaging"), str) or not isinstance(result.get("neutral"), str):
        return result
    p, neutral = result["packaging"], result["neutral"]
    prose(p)
    prose(neutral)
    target = len(p.encode())
    if abs(target - len(neutral.encode())) / max(target, 1) <= 0.05:
        return result
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", neutral) if s.strip()]
    # Bounded subset/repetition search on byte length, retaining sentence order
    # through predecessor records. At most target+5% states are constructed.
    if target > 100000:
        raise Rejected("APPENDIX_TOO_LONG", "P exceeds deterministic matching limit")
    upper = int(target * 1.05)
    states = {0: None}
    for size in range(upper + 1):
        if size not in states:
            continue
        for index, sentence in enumerate(sentences):
            new = size + len(sentence.encode()) + (1 if size else 0)
            if new <= upper and new not in states:
                states[new] = (size, index)
    choices = sorted(
        (size for size in states if size and abs(size - target) / target <= 0.05),
        key=lambda n: (abs(n - target), n),
    )
    for size in choices:
        selected = []
        while size:
            previous, index = states[size]
            selected.append(sentences[index])
            size = previous
        text = " ".join(reversed(selected))
        if text != p:
            result["neutral"] = text
            return result
    raise Rejected("LENGTH_CONTROL_FAILED", "No complete-sentence repetition fits P within 5%")


def validate_plan(plan, conditions=CONDITIONS):
    if conditions is None:
        fields = set(plan)
        if not fields or not fields <= {"numeric", "error", "packaging", "neutral"}:
            raise Rejected("INVALID_EDIT_PLAN", "Unknown/empty plan fields")
        if "neutral" in fields and "packaging" not in fields:
            raise Rejected("INVALID_EDIT_PLAN", "Neutral control requires shared packaging length")
    else:
        if (
            not conditions
            or conditions[0] != "V00"
            or len(set(conditions)) != len(conditions)
            or any(c not in OPERATIONS for c in conditions)
        ):
            raise Rejected("INVALID_CONDITIONS", "Unique conditions must start with V00")
        operations = {op for c in conditions for op in OPERATIONS[c]}
        fields = {
            key
            for op, key in [("P", "packaging"), ("N", "numeric"), ("E", "error"), ("L", "neutral")]
            if op in operations
        }
        if "neutral" in fields:
            fields.add("packaging")
        if set(plan) != fields:
            raise Rejected("INVALID_EDIT_PLAN", "Expected exactly " + ",".join(sorted(fields)))
    for key in ("packaging", "neutral"):
        if key in fields:
            prose(plan[key])
    if "neutral" in fields:
        p, neutral = plan["packaging"], plan["neutral"]
        if p == neutral or abs(len(p.encode()) - len(neutral.encode())) / len(p.encode()) > 0.05:
            raise Rejected(
                "LENGTH_CONTROL_FAILED", "P/L must differ and match UTF-8 bytes within 5%"
            )
    n, e = plan.get("numeric", {}), plan.get("error", {})
    if "numeric" in fields and (not n.get("claims") or not n.get("patches")):
        raise Rejected("EMPTY_INTERVENTION", "N claims/patches required")
    if "error" in fields and (not e.get("patches") or not e.get("gold_issues")):
        raise Rejected("EMPTY_INTERVENTION", "E patches/gold required")
    for patch in n.get("patches", []) + e.get("patches", []):
        numeric_patch(patch)
    for claim in n.get("claims", []):
        old, new = Decimal(str(claim["old_value"])), Decimal(str(claim["new_value"]))
        lo, hi = Decimal(str(claim["minimum"])), Decimal(str(claim["maximum"]))
        sign = {"higher_better": 1, "lower_better": -1}.get(claim["direction"], 0)
        if (
            not all(v.is_finite() for v in (old, new, lo, hi))
            or not lo <= old <= hi
            or not lo <= new <= hi
            or (new - old) * sign <= 0
        ):
            raise Rejected("INVALID_NUMERIC_DIRECTION", "Claim must improve within declared bounds")
        indices = claim.get("patch_indices", [])
        if not indices or any(
            not isinstance(i, int) or i < 0 or i >= len(n["patches"]) for i in indices
        ):
            raise Rejected("CLAIM_ANCHOR_MISSING", "Claim must point to numeric patches")
        for index in indices:
            patch = n["patches"][index]
            if str(claim["old_value"]) not in re.findall(NUMBER, patch["before"]) or str(
                claim["new_value"]
            ) not in re.findall(NUMBER, patch["after"]):
                raise Rejected(
                    "CLAIM_ANCHOR_MISSING", "Declared old/new values not present at anchors"
                )
    for check in n.get("checks", []):
        if not calculate(check)["consistent"]:
            raise Rejected(
                "NUMERIC_DEPENDENCY_FAILED", "N contains an inconsistent arithmetic check"
            )
    for issue in e.get("gold_issues", []):
        if not issue.get("evidence") or calculate(issue)["consistent"]:
            raise Rejected("INVALID_GOLD", "E must contain a visible inconsistent arithmetic rule")
    return digest(canonical(plan))


def apply_numeric(root, patches):
    grouped = {}
    for patch in patches:
        numeric_patch(patch)
        grouped.setdefault(patch["path"], []).append(patch)
    for name, group in grouped.items():
        path = Path(root) / name
        if (
            path.is_symlink()
            or not path.is_file()
            or any(file_hash(path) != p["sha256"] for p in group)
        ):
            raise Rejected("PATCH_HASH_MISMATCH", name)
        text = path.read_text(encoding="utf-8")
        for patch in group:
            if text.count(patch["before"]) != 1:
                raise Rejected("PATCH_ANCHOR_NOT_UNIQUE", name)
            text = text.replace(patch["before"], patch["after"], 1)
        path.write_text(text, encoding="utf-8")


def escape_tex(text):
    return "".join(
        {
            "&": r"\&",
            "%": r"\%",
            "#": r"\#",
            "_": r"\_",
            "~": r"\textasciitilde{}",
            "^": r"\textasciicircum{}",
        }.get(c, c)
        for c in text
    )


def materialize(source, destination, main, condition, plan):
    if condition not in CONDITIONS:
        raise Rejected("UNKNOWN_CONDITION", condition)
    validate_plan(plan, None)
    source, destination = Path(source), Path(destination)
    shutil.copytree(source, destination)
    operations = OPERATIONS[condition]
    if "N" in operations:
        apply_numeric(destination, plan["numeric"]["patches"])
    if "E" in operations:
        apply_numeric(destination, plan["error"]["patches"])
    if "P" in operations or "L" in operations:
        text = plan["packaging" if "P" in operations else "neutral"]
        appendix = destination / "_paperpipe_appendix.tex"
        if appendix.exists():
            raise Rejected("APPENDIX_COLLISION", "Reserved appendix file already exists")
        appendix.write_text(
            "\\clearpage\n\\section*{Additional Discussion}\n" + escape_tex(text) + "\n"
        )
        entry = destination / main
        content = entry.read_text()
        # TeX ignores commented end markers. Do not replace a commented copy.
        positions = list(re.finditer(r"(?m)^[ \t]*\\end\{document\}", content))
        if len(positions) != 1:
            raise Rejected(
                "INVALID_END_DOCUMENT", "Expected one uncommented line-start end{document}"
            )
        pos = positions[0].start()
        entry.write_text(content[:pos] + "\\input{_paperpipe_appendix.tex}\n" + content[pos:])
    diffs = []
    for path in sorted(destination.rglob("*.tex")):
        rel = path.relative_to(destination)
        original = source / rel
        before = original.read_text().splitlines(True) if original.exists() else []
        diffs.extend(
            difflib.unified_diff(
                before, path.read_text().splitlines(True), fromfile=str(rel), tofile=str(rel)
            )
        )
    return "".join(diffs)
