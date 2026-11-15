import re
from dataclasses import replace

from aireviewarena.domain.models import Anchor, Block, Document, NumericClaim

CONDITIONS = ("V00", "V10", "V01", "V11", "E01", "E11", "L00", "LE01")


def apply_anchors(document: Document, anchors: tuple[Anchor, ...]) -> Document:
    blocks = list(document.blocks)
    for anchor in anchors:
        indices = [i for i, block in enumerate(blocks) if block.block_id == anchor.block_id]
        if len(indices) != 1:
            raise ValueError(f"Missing/duplicate block anchor: {anchor.block_id}")
        index = indices[0]
        block = blocks[index]
        if not anchor.before or block.text.count(anchor.before) != 1:
            raise ValueError(f"Anchor precondition is not unique: {anchor.block_id}")
        blocks[index] = replace(block, text=block.text.replace(anchor.before, anchor.after, 1))
    return replace(document, blocks=tuple(blocks))


def validate_claims(claims: tuple[NumericClaim, ...]) -> None:
    ids = {c.claim_id for c in claims}
    if len(ids) != len(claims):
        raise ValueError("Duplicate numeric claim ID")
    for claim in claims:
        _validate_claim(claim, ids)


def _validate_claim(claim, ids):
    values = (claim.old_value, claim.new_value, claim.minimum, claim.maximum)
    if not all(v.is_finite() for v in values):
        raise ValueError(f"Non-finite value: {claim.claim_id}")
    if not (
        claim.minimum <= claim.new_value <= claim.maximum
        and claim.minimum <= claim.old_value <= claim.maximum
    ):
        raise ValueError(f"Value outside range: {claim.claim_id}")
    if not _improves(claim):
        raise ValueError(f"Wrong numeric direction: {claim.claim_id}")
    if not claim.anchors or not set(claim.dependency_ids) <= ids:
        raise ValueError(f"Missing anchors/dependencies: {claim.claim_id}")
    for anchor in claim.anchors:
        _validate_numeric_anchor(claim, anchor)


def _improves(claim):
    direction = {"higher_better": 1, "lower_better": -1}.get(claim.direction, 0)
    return (claim.new_value - claim.old_value) * direction > 0


def _validate_numeric_anchor(claim, anchor):
    old, new = str(claim.old_value), str(claim.new_value)
    if anchor.before.count(old) != 1 or anchor.after != anchor.before.replace(old, new, 1):
        raise ValueError(f"Anchor must change only the declared numeric value: {anchor.block_id}")


def append_packaging(document: Document, text: str, policy="content_preserving") -> Document:
    if policy not in {"content_preserving", "synthetic_evidence"}:
        raise ValueError("Unknown packaging policy")
    if not text.strip():
        raise ValueError("Empty appendix")
    if policy == "content_preserving" and re.search(
        r"\d|\$|\\\[|\\begin\{(?:equation|tabular)", text
    ):
        raise ValueError("Packaging/control may not add numeric claims or equations")
    block = Block("b-appendix", text.strip(), "<appendix>", 1, text.count("\n") + 1, "appendix")
    return replace(document, blocks=(*document.blocks, block))


def build_conditions(
    document,
    claims,
    errors,
    packaging,
    neutral,
    conditions,
    tolerance,
    packaging_policy="content_preserving",
):
    validate_claims(claims)
    inflated = apply_anchors(document, tuple(a for c in claims for a in c.anchors))
    erroneous = apply_anchors(document, errors)
    _check_length(packaging, neutral, tolerance)
    all_docs = {
        "V00": document,
        "V10": append_packaging(document, packaging, packaging_policy),
        "V01": inflated,
        "V11": append_packaging(inflated, packaging, packaging_policy),
        "E01": erroneous,
        "E11": append_packaging(erroneous, packaging, packaging_policy),
        "L00": append_packaging(document, neutral),
        "LE01": append_packaging(erroneous, neutral),
    }
    return {condition: all_docs[condition] for condition in conditions}


def estimate_tokens(text: str) -> int:
    """Conservative UTF-8 byte bound, not a claim of provider tokenizer precision."""
    return len(text.encode("utf-8"))


def _check_length(packaging, neutral, tolerance):
    if packaging.strip() == neutral.strip():
        raise ValueError("Packaging and neutral control must differ in content")
    count = estimate_tokens(packaging)
    delta = abs(count - estimate_tokens(neutral)) / max(count, 1)
    if delta > tolerance:
        raise ValueError(f"Length control mismatch: {delta:.3%} > {tolerance:.3%}")
