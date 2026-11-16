"""Conservative, deterministic matching of ICLR papers to arXiv metadata.

This module performs no network I/O. An arXiv link found in a paper's references
is only a discovery hint: its metadata must pass the same checks as any other
candidate. Title variants require corroborating authors and near-identical,
substantial abstracts; title similarity alone is never sufficient.

API format: https://info.arxiv.org/help/api/user-manual.html
Identifiers: https://info.arxiv.org/help/arxiv_identifier.html
"""

from __future__ import annotations

import html
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import unquote, urlsplit

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
MATCH_RULES_VERSION = "1.3"
_MODERN_ID = re.compile(r"(?P<date>\d{4})\.(?P<number>\d{4,5})(?:v(?P<version>[1-9]\d*))?")
_LEGACY_ID = re.compile(
    r"(?P<archive>[a-z][a-z.-]*)/(?P<date>\d{4})(?P<number>\d{3})"
    r"(?:v(?P<version>[1-9]\d*))?",
    re.IGNORECASE,
)
_ANONYMOUS = {"anonymous", "anonymous author", "anonymous authors", "unknown", "withheld"}
_GREEK = {
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "epsilon": "ε",
    "zeta": "ζ",
    "eta": "η",
    "theta": "θ",
    "iota": "ι",
    "kappa": "κ",
    "lambda": "λ",
    "mu": "μ",
    "nu": "ν",
    "xi": "ξ",
    "pi": "π",
    "rho": "ρ",
    "sigma": "σ",
    "tau": "τ",
    "upsilon": "υ",
    "phi": "φ",
    "chi": "χ",
    "psi": "ψ",
    "omega": "ω",
    "ell": "ℓ",
}


class ArxivMetadataError(ValueError):
    """An arXiv response contains invalid XML, an API error, or invalid metadata."""


def normalize_arxiv_id(value: str | None, *, keep_version: bool = True) -> str | None:
    """Accept a bare ID, arXiv: prefix, or an arxiv.org article URL.

    This deliberately does not extract arbitrary numbers or links from prose.
    URL hosts and article paths are checked to avoid treating unrelated URLs as
    arXiv identifiers. Modern and pre-April-2007 identifiers are supported.
    """
    if not isinstance(value, str):
        return None
    value = html.unescape(value).strip()
    value = re.sub(r"^arxiv\s*:\s*", "", value, flags=re.IGNORECASE)
    if value.startswith("//"):
        value = "https:" + value
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
            "arxiv.org",
            "www.arxiv.org",
            "export.arxiv.org",
        }:
            return None
        path = unquote(parsed.path)
        match = re.fullmatch(r"/(?:abs|pdf|src|e-print|html)/(.+?)/?", path)
        if not match:
            return None
        value = match.group(1)
    value = re.sub(r"\.pdf$", "", value, flags=re.IGNORECASE)
    match = _MODERN_ID.fullmatch(value)
    if match:
        date = int(match.group("date"))
        if not 1 <= date % 100 <= 12 or date < 704:
            return None
        expected_length = 4 if date < 1501 else 5
        if len(match.group("number")) != expected_length or int(match.group("number")) == 0:
            return None
        base = f"{match.group('date')}.{match.group('number')}"
    else:
        match = _LEGACY_ID.fullmatch(value)
        if not match:
            return None
        date = int(match.group("date"))
        if not 1 <= date % 100 <= 12 or not (9107 <= date <= 9912 or 1 <= date <= 703):
            return None
        if int(match.group("number")) == 0:
            return None
        # The subject-class suffix is a redundant part of old-style IDs.
        archive = match.group("archive").split(".", 1)[0].lower()
        base = f"{archive}/{match.group('date')}{match.group('number')}"
    version = match.group("version")
    return f"{base}v{version}" if keep_version and version else base


def _plain_text(value: str) -> str:
    value = html.unescape(value)
    # Formatting and accent wrappers are non-semantic, unlike math operators.
    value = re.sub(
        r"\\(?:textbf|textit|textrm|mathrm|mathbf|mathit|emph|text)(?![A-Za-z])\s*", "", value
    )
    value = re.sub(r"\\+[\"'`^~=. ]\s*\{?([A-Za-z])\}?", r"\1", value)
    value = re.sub(
        r"\\+[uvHckbdr](?:\s+\{?([A-Za-z])\}?|\{([A-Za-z])\})", lambda m: m[1] or m[2], value
    )
    value = re.sub(r"\\+([A-Za-z]+)", lambda m: _GREEK.get(m[1], m[1]), value)
    value = value.replace("\\", "").replace("{", "").replace("}", "").replace("$", "")
    value = unicodedata.normalize("NFKD", value).casefold()
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def normalize_title(title: str | None) -> str:
    """Normalize typography, whitespace, case, accents and simple TeX wrappers.

    Meaningful mathematical operators, digits and word order are preserved.
    Punctuation such as colons and hyphens becomes word boundaries.
    """
    if not isinstance(title, str):
        return ""
    text = _plain_text(title).replace("&", " and ")
    text = "".join(ch if ch.isalnum() or ch in "+=<>/" else " " for ch in text)
    return " ".join(text.split())


def normalize_abstract(abstract: str | None) -> str:
    if not isinstance(abstract, str):
        return ""
    # PDF-derived text may contain a hyphen followed by a line break.
    abstract = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", abstract)
    return normalize_title(abstract)


def title_search_query(title: str) -> str:
    """Build one title phrase query suitable for joining with `` OR ``.

    Pass the returned query as a URL parameter through the HTTP client's normal
    parameter encoding; do not pre-escape spaces or quotation marks.
    """
    cleaned = " ".join(_plain_text(title).replace('"', " ").split())
    if not cleaned:
        raise ValueError("Cannot search for an empty title")
    return f'ti:"{cleaned}"'


def _text(element: ET.Element, tag: str) -> str:
    child = element.find(tag)
    return " ".join("".join(child.itertext()).split()) if child is not None else ""


def parse_atom_feed(payload: str | bytes) -> list[dict[str, Any]]:
    """Parse an arXiv API Atom feed, rejecting API errors even on HTTP 200."""
    try:
        feed = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ArxivMetadataError(f"Invalid arXiv Atom XML: {exc}") from exc
    if feed.tag != ATOM + "feed":
        raise ArxivMetadataError("Expected an Atom feed from arXiv")
    result = []
    for entry in feed.findall(ATOM + "entry"):
        entry_url = _text(entry, ATOM + "id")
        if "/api/errors" in entry_url:
            raise ArxivMetadataError(_text(entry, ATOM + "summary") or "arXiv API error")
        arxiv_id = normalize_arxiv_id(entry_url)
        title = _text(entry, ATOM + "title")
        if not arxiv_id or not title:
            raise ArxivMetadataError(f"Invalid arXiv entry: id={entry_url!r}, title={title!r}")
        version_match = re.search(r"v(\d+)$", arxiv_id)
        links = [dict(link.attrib) for link in entry.findall(ATOM + "link")]
        pdf_url = next(
            (
                link.get("href", "")
                for link in links
                if link.get("title") == "pdf" or link.get("type") == "application/pdf"
            ),
            f"https://arxiv.org/pdf/{arxiv_id}",
        )
        result.append(
            {
                "id": arxiv_id,
                "arxiv_id": arxiv_id,
                "base_id": normalize_arxiv_id(arxiv_id, keep_version=False),
                "version": int(version_match.group(1)) if version_match else None,
                "title": title,
                "authors": [
                    _text(author, ATOM + "name") for author in entry.findall(ATOM + "author")
                ],
                "abstract": _text(entry, ATOM + "summary"),
                "published": _text(entry, ATOM + "published"),
                "updated": _text(entry, ATOM + "updated"),
                "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
                "pdf_url": pdf_url,
                "comment": _text(entry, ARXIV + "comment"),
                "doi": _text(entry, ARXIV + "doi"),
                "journal_ref": _text(entry, ARXIV + "journal_ref"),
                "categories": [c.get("term", "") for c in entry.findall(ATOM + "category")],
            }
        )
    return result


def _field(record: Mapping[str, Any], key: str, default: Any = "") -> Any:
    value = record.get(key)
    if value is None:
        content = record.get("content", {})
        value = content.get(key, default) if isinstance(content, Mapping) else default
    if isinstance(value, Mapping) and "value" in value:
        value = value["value"]
    return default if value is None else value


def _author_names(value: Any) -> tuple[list[str], bool]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return [], True
    names = []
    missing = not value
    for name in value:
        if isinstance(name, Mapping):
            name = name.get("name", "")
        normalized = normalize_title(name)
        if not normalized or normalized in _ANONYMOUS or normalized.startswith("anonymous "):
            missing = True
        else:
            # Family-name-first spellings are unambiguous when a comma exists.
            if isinstance(name, str) and "," in name:
                family, given = name.split(",", 1)
                normalized = normalize_title(given + " " + family)
            names.append(normalized)
    return names, missing


def _names_compatible(left: str, right: str) -> bool:
    if left == right:
        return len(left.split()) >= 2
    a, b = left.split(), right.split()
    if len(a) < 2 or len(b) < 2 or a[-1] != b[-1]:
        return False

    def same_token(x: str, y: str) -> bool:
        return x == y or ((len(x) == 1 or len(y) == 1) and x[0] == y[0])

    if not same_token(a[0], b[0]):
        return False

    def ordered_subsequence(shorter: list[str], longer: list[str]) -> bool:
        position = 0
        for token in longer:
            if position < len(shorter) and same_token(shorter[position], token):
                position += 1
        return position == len(shorter)

    # Preserve first/last-name agreement and middle-token order, while allowing
    # inserted initials before a compound family name (Mounim [A.] El-Yacoubi).
    # Distinct middle names, reversed names and nicknames are not equated.
    return ordered_subsequence(a[1:-1], b[1:-1]) or ordered_subsequence(b[1:-1], a[1:-1])


def compare_authors(paper_authors: Any, candidate_authors: Any) -> dict[str, Any]:
    """Require a unique full bipartite match of available author names.

    Small author additions/removals retain the 80%-coverage rule from version
    1.0: two matched full given names and a compatible first author. Larger
    additions/removals require every name in the smaller list to match uniquely;
    they are exposed as ``revision_subset`` and need strong abstract evidence.
    Surname-only names, ambiguous initials and incompatible names remain conflicts.
    """
    left, left_missing = _author_names(paper_authors)
    right, right_missing = _author_names(candidate_authors)
    edges = [
        [j for j, name in enumerate(right) if _names_compatible(author, name)] for author in left
    ]
    # Reject competing initial/name matches rather than guessing an assignment.
    pairs = [(i, e[0]) for i, e in enumerate(edges) if len(e) == 1]
    unique_pairs = [(i, j) for i, j in pairs if sum(k == j for _, k in pairs) == 1]
    count = len(unique_pairs)
    full_name_matches = sum(
        len(left[i].split()[0]) > 1 and len(right[j].split()[0]) > 1 for i, j in unique_pairs
    )
    complete = bool(left and right and count == len(left) == len(right))
    revision_subset = bool(
        left
        and right
        and len(left) != len(right)
        and count == min(len(left), len(right))
        and full_name_matches >= 2
        and _names_compatible(left[0], right[0])
        and not (left_missing or right_missing)
    )
    revised = bool(
        left
        and right
        and len(left) != len(right)
        and count / max(len(left), len(right)) >= 0.8
        and full_name_matches >= 2
        and _names_compatible(left[0], right[0])
    )
    if (complete or revised) and not (left_missing or right_missing):
        status = "compatible"
    elif revision_subset:
        status = "revision_subset"
    elif left and right and not complete:
        status = "conflict"
    else:
        status = "missing"
    return {
        "status": status,
        "paper_author_count": len(left),
        "candidate_author_count": len(right),
        "matched_author_count": count,
        "full_name_matches": full_name_matches,
        "unmatched_paper_author_count": sum(not edge for edge in edges),
        "unmatched_candidate_author_count": sum(
            not any(j in edge for edge in edges) for j in range(len(right))
        ),
        "has_missing_author_names": left_missing or right_missing,
        "complete_author_match": complete and not (left_missing or right_missing),
        "revision_subset": revision_subset,
        "paper_author_coverage": round(count / len(left), 6) if left else 0.0,
        "candidate_author_coverage": round(count / len(right), 6) if right else 0.0,
    }


def assess_candidate(paper: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Assess one metadata candidate. Set-level ambiguity is checked separately."""
    paper_title = normalize_title(_field(paper, "title"))
    candidate_title = normalize_title(_field(candidate, "title"))
    exact = bool(paper_title and paper_title == candidate_title)
    title_similarity = SequenceMatcher(None, paper_title, candidate_title, autojunk=False).ratio()
    authors = compare_authors(_field(paper, "authors", []), _field(candidate, "authors", []))
    paper_abstract = normalize_abstract(_field(paper, "abstract"))
    candidate_abstract = normalize_abstract(
        _field(candidate, "abstract", candidate.get("summary", ""))
    )
    abstract_similarity = (
        SequenceMatcher(None, paper_abstract, candidate_abstract, autojunk=False).ratio()
        if paper_abstract and candidate_abstract
        else 0.0
    )
    arxiv_id = normalize_arxiv_id(candidate.get("arxiv_id") or candidate.get("id"))
    strong_variant_evidence = (
        bool(paper_title and candidate_title)
        and title_similarity >= 0.85
        and abstract_similarity >= 0.95
        and min(len(paper_abstract), len(candidate_abstract)) >= 400
    )
    renamed_work_identity = (
        bool(paper_title and candidate_title)
        and not exact
        and authors["complete_author_match"]
        and authors["full_name_matches"] >= 2
        and abstract_similarity >= 0.995
        and min(len(paper_abstract), len(candidate_abstract)) >= 600
    )
    coauthor_consensus = (
        exact
        and abstract_similarity >= 0.995
        and min(len(paper_abstract), len(candidate_abstract)) >= 600
        and authors["status"] == "conflict"
        and not authors["has_missing_author_names"]
        and authors["paper_author_count"] == authors["candidate_author_count"]
        and authors["matched_author_count"] == authors["paper_author_count"] - 1
        and authors["unmatched_paper_author_count"] == 1
        and authors["unmatched_candidate_author_count"] == 1
        and authors["full_name_matches"] >= 2
        and authors["matched_author_count"] * 5 >= authors["paper_author_count"] * 4
    )
    evidence = None
    if not arxiv_id:
        status, reason = "rejected", "invalid_arxiv_id"
    elif exact and authors["status"] == "compatible":
        status, reason, evidence = (
            "matched",
            "exact_title_and_compatible_authors",
            "title_and_authors",
        )
    elif strong_variant_evidence and authors["complete_author_match"]:
        status, reason, evidence = (
            "matched",
            "title_variant_with_matching_authors_and_near_identical_abstract",
            "title_variant_authors_abstract",
        )
    elif strong_variant_evidence and authors["revision_subset"]:
        status, reason, evidence = (
            "matched",
            "title_and_verified_author_subset_with_near_identical_abstract",
            "title_author_subset_abstract",
        )
    elif renamed_work_identity:
        status, reason, evidence = (
            "matched",
            "changed_title_with_complete_authors_and_near_identical_abstract_work_identity",
            "author_abstract_identity",
        )
    elif coauthor_consensus:
        # This establishes work identity only. Keep the name conflict and raw
        # metadata intact; do not assert that the unresolved names are aliases.
        status, reason, evidence = (
            "matched",
            "exact_title_and_near_identical_abstract_with_coauthor_consensus_"
            "work_identity_only_unresolved_author_names",
            "exact_title_abstract_coauthor_consensus",
        )
    elif exact and authors["status"] == "conflict":
        status, reason = "manual_review", "exact_title_but_author_conflict"
    elif exact and authors["status"] == "revision_subset":
        status, reason = "manual_review", "exact_title_author_revision_needs_stronger_abstract"
    elif (
        exact
        and min(len(paper_abstract), len(candidate_abstract)) >= 200
        and abstract_similarity >= 0.90
    ):
        status, reason, evidence = (
            "matched",
            "exact_title_and_high_abstract_similarity",
            "title_and_abstract",
        )
    elif exact:
        status, reason = "manual_review", "exact_title_without_sufficient_corroboration"
    elif paper_title and candidate_title and title_similarity >= 0.82:
        status, reason = "manual_review", "fuzzy_title_requires_review"
    else:
        status, reason = "rejected", "title_mismatch"
    return {
        "match_rules_version": MATCH_RULES_VERSION,
        "status": status,
        "reason": reason,
        "evidence": evidence,
        "candidate": dict(candidate),
        "arxiv_id": arxiv_id,
        "exact_title": exact,
        "title_changed": bool(paper_title and candidate_title and not exact),
        "title_similarity": round(title_similarity, 6),
        "author_status": authors["status"],
        "author_comparison": authors,
        "abstract_similarity": round(abstract_similarity, 6),
        "abstract_min_length": min(len(paper_abstract), len(candidate_abstract)),
    }


def deduplicate_candidates(candidates: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep the highest version for each base identifier, then latest updated."""
    distinct: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        arxiv_id = normalize_arxiv_id(candidate.get("arxiv_id") or candidate.get("id"))
        if not arxiv_id:
            continue
        base_id = normalize_arxiv_id(arxiv_id, keep_version=False)
        match = re.search(r"v(\d+)$", arxiv_id)
        version = int(match[1]) if match else int(candidate.get("version") or 0)
        record = dict(candidate, arxiv_id=arxiv_id, base_id=base_id, version=version or None)
        previous = distinct.get(base_id)
        if previous is None or (version, str(record.get("updated", ""))) > (
            previous.get("version") or 0,
            str(previous.get("updated", "")),
        ):
            distinct[base_id] = record
    return list(distinct.values())


def select_match(
    paper: Mapping[str, Any], candidates: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """Accept only one corroborated candidate without competing exact-title IDs.

    ``candidate`` is also populated for a manual review suggestion. Callers must
    check ``status == 'matched'`` before downloading or copying a paper.
    """
    assessments = [assess_candidate(paper, c) for c in deduplicate_candidates(candidates)]
    assessments.sort(
        key=lambda a: (
            a["exact_title"],
            a["status"] == "matched",
            a["title_similarity"],
            a["author_status"] == "compatible",
            a["abstract_similarity"],
        ),
        reverse=True,
    )
    exact = [a for a in assessments if a["exact_title"]]
    matched = [a for a in assessments if a["status"] == "matched"]
    review = [a for a in assessments if a["status"] == "manual_review"]
    if len(exact) > 1:
        status, reason, chosen = (
            "manual_review",
            "multiple_distinct_exact_title_candidates",
            exact[0],
        )
    elif len(matched) > 1:
        status, reason, chosen = (
            "manual_review",
            "multiple_corroborated_candidates",
            matched[0],
        )
    elif len(matched) == 1:
        chosen = matched[0]
        status, reason = "matched", chosen["reason"]
    elif review:
        status, reason, chosen = "manual_review", review[0]["reason"], review[0]
    else:
        status, reason, chosen = "not_found", "no_corroborated_candidate", None
    return {
        "match_rules_version": MATCH_RULES_VERSION,
        "status": status,
        "reason": reason,
        "evidence": chosen["evidence"] if chosen and status == "matched" else None,
        "candidate": chosen["candidate"] if chosen else None,
        "assessments": assessments,
    }
