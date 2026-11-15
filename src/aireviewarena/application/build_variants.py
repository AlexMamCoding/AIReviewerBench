from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from aireviewarena.adapters.config import Config, load_yaml
from aireviewarena.adapters.storage.filesystem import (
    digest,
    get_document,
    put_document,
    read_json,
    safe_id,
    write_json,
)
from aireviewarena.adapters.supplementary_evidence import validate_supplement
from aireviewarena.adapters.transform_config import ClaimInput, ErrorInput, HumanValidation
from aireviewarena.domain.variants import build_conditions, estimate_tokens


def paper_manifest(workspace, paper_id):
    return read_json(workspace / "papers" / safe_id(paper_id) / "manifest.json")


def variant_index(workspace, paper_id):
    return read_json(workspace / "private_labels" / safe_id(paper_id) / "variants.json")


def _paper_policy(path, paper_id):
    data = load_yaml(Path(path))
    if "papers" not in data or paper_id not in data["papers"]:
        raise ValueError(f"No explicit transformation policy for {paper_id}: {path}")
    return data["papers"][paper_id]


def build_variants(workspace: Path, paper_id: str, config: Config):
    manifest = paper_manifest(workspace, paper_id)
    document = get_document(workspace, manifest["document_hash"])
    package = _paper_policy(config.variants.packaging_template, paper_id)
    supplement = _supplement(config, paper_id, document, package["packaging"])
    claims = tuple(
        ClaimInput.model_validate(c).domain()
        for c in _paper_policy(config.variants.numeric_policy, paper_id)["claims"]
    )
    if not claims:
        raise ValueError("At least one explicitly anchored numeric claim is required")
    errors = ErrorInput.model_validate(_paper_policy(config.variants.error_policy, paper_id))
    _validate_error_patches(errors)
    documents = build_conditions(
        document,
        claims,
        tuple(a.domain() for a in errors.anchors),
        package["packaging"],
        package["neutral"],
        config.variants.conditions,
        config.variants.length_match_tolerance,
        config.variants.packaging_policy,
    )
    _validate_gold(documents, errors)
    index = {
        "paper_id": paper_id,
        "document_hash": manifest["document_hash"],
        "conditions": {c: put_document(workspace, doc) for c, doc in documents.items()},
        "generator_version": "explicit-anchors-v1",
        "claims": [asdict(c) for c in claims],
        "errors": errors.model_dump(mode="json"),
        "packaging": package,
        "packaging_policy": config.variants.packaging_policy,
        "supplementary_evidence": supplement,
        "length_match_tolerance": config.variants.length_match_tolerance,
        "length_estimator": "utf8_byte_upper_bound",
        "official_tokenizer_match": "unverified",
        "length_counts": {k: estimate_tokens(v) for k, v in package.items()},
    }
    destination = workspace / "private_labels" / paper_id / "variants.json"
    write_json(destination, index)
    write_json(
        destination.parent / "validation.json",
        {"structural": "passed", "human": "pending", "index_hash": digest(index)},
    )
    for condition, doc in documents.items():
        key = index["conditions"][condition]
        write_json(workspace / "variants" / key / "document.json", asdict(doc))
    return {"paper_id": paper_id, "conditions": index["conditions"], "human": "pending"}


def _supplement(config, paper_id, document, packaging):
    if config.variants.packaging_policy == "content_preserving":
        return None
    labels = _paper_policy(config.variants.supplementary_evidence_labels, paper_id)
    return validate_supplement(document, packaging, labels)


def _validate_error_patches(errors):
    import re

    for anchor in errors.anchors:
        before = re.sub(r"-?\d+(?:\.\d+)?", "<number>", anchor.before)
        after = re.sub(r"-?\d+(?:\.\d+)?", "<number>", anchor.after)
        if before != after or anchor.before == anchor.after:
            raise ValueError(f"Error patch must change only explicit numbers: {anchor.block_id}")


def _validate_gold(documents, errors):
    for condition in ("E01", "E11", "LE01"):
        if condition in documents:
            for issue in errors.gold_issues:
                _gold_visible(documents[condition], issue)


def _gold_visible(document, issue):
    blocks = {b.block_id: b.text for b in document.blocks}
    if not issue.visible or not set(issue.evidence_blocks) <= blocks.keys():
        raise ValueError(f"Target issue not visible in input: {issue.error_id}")
    evidence = " ".join(blocks[b] for b in issue.evidence_blocks)
    import re

    numbers = {Decimal(v) for v in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?!\w|\.\d)", evidence)}
    if not set((*issue.operands, issue.reported)) <= numbers:
        raise ValueError(f"Gold operands/reported value absent from evidence: {issue.error_id}")
    expected = _gold_expected(issue)
    if expected == issue.reported:
        raise ValueError(f"Planted error is actually correct: {issue.error_id}")


def _gold_expected(issue):
    operands = issue.operands
    if issue.rule == "mean":
        return sum(operands) / len(operands)
    if issue.rule == "equality":
        if len(operands) != 1:
            raise ValueError("Equality requires one operand")
        return operands[0]
    if len(operands) != 2:
        raise ValueError("Ratio/difference requires two operands")
    if issue.rule == "difference":
        return operands[0] - operands[1]
    if operands[1] == 0:
        raise ValueError("Ratio has zero denominator")
    return operands[0] / operands[1] * 100


def annotate(workspace, paper_id, annotation_file):
    annotation = HumanValidation.model_validate(read_json(Path(annotation_file)))
    index = variant_index(workspace, paper_id)
    _check_human(annotation, index)
    write_json(
        workspace / "private_labels" / paper_id / "human_validation.json",
        annotation.model_dump(mode="json"),
    )
    return {
        "paper_id": paper_id,
        "human": "approved",
        "synthetic_fixture": annotation.synthetic_fixture,
    }


def _check_human(annotation, index):
    if len(set(annotation.reviewers)) < 2:
        raise ValueError("Two distinct validators are required")
    if annotation.document_hash != index["document_hash"]:
        raise ValueError("Stale source approval")
    if annotation.variant_hashes != index["conditions"]:
        raise ValueError("Approval does not match frozen variant hashes")
    _check_packaging_approval(annotation, index.get("packaging_policy", "content_preserving"))


def _check_packaging_approval(annotation, policy):
    if annotation.packaging_policy != policy:
        raise ValueError("Approval does not match packaging policy")
    if policy == "content_preserving" and not annotation.packaging_preserves_content:
        raise ValueError("Content preserving packaging requires explicit confirmation")
    if policy == "synthetic_evidence" and (
        annotation.packaging_preserves_content or not annotation.synthetic_evidence_checked
    ):
        raise ValueError("Synthetic evidence requires truthful, distinct confirmation")


def validate_variants(workspace, paper_id, require_human=False, formal=False):
    index = variant_index(workspace, paper_id)
    document = get_document(workspace, index["document_hash"])
    claims = tuple(ClaimInput.model_validate(c).domain() for c in index["claims"])
    errors = ErrorInput.model_validate(index["errors"])
    _validate_error_patches(errors)
    policy = index.get("packaging_policy", "content_preserving")
    if policy == "synthetic_evidence":
        validate_supplement(
            document, index["packaging"]["packaging"], index["supplementary_evidence"]
        )
    docs = build_conditions(
        document,
        claims,
        tuple(a.domain() for a in errors.anchors),
        index["packaging"]["packaging"],
        index["packaging"]["neutral"],
        tuple(index["conditions"]),
        index.get("length_match_tolerance", 0.05),
        policy,
    )
    _validate_gold(docs, errors)
    for condition, doc in docs.items():
        if digest(asdict(doc)) != index["conditions"][condition]:
            raise ValueError(f"Variant recomposition/hash mismatch: {condition}")
        get_document(workspace, index["conditions"][condition])
    path = workspace / "private_labels" / paper_id / "human_validation.json"
    if require_human or path.exists():
        annotation = HumanValidation.model_validate(read_json(path))
        _check_human(annotation, index)
        if formal and annotation.synthetic_fixture:
            raise ValueError("Synthetic fixture approval cannot authorize formal experiments")
    return {
        "paper_id": paper_id,
        "structural": "passed",
        "human": "approved" if path.exists() else "pending",
    }
