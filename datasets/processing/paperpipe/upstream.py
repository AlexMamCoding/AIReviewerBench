"""Use current repository transformation rules without inventing human approval."""

import sys
from pathlib import Path

from .common import file_hash, write

CONTRACT_FILES = (
    "docs/input_formats.md",
    "src/aireviewarena/domain/variants.py",
    "src/aireviewarena/adapters/transform_config.py",
    "prompts/standard_review_v1.txt",
)


def contract(root):
    root = Path(root).resolve()
    files = {name: file_hash(root / name) for name in CONTRACT_FILES}
    text = (root / "docs/input_formats.md").read_text()
    rules = text.split("## 数值与错误补丁", 1)[1].split("## 人工变体验收", 1)[0]
    return {
        "root": str(root),
        "files": files,
        "transformation_rules_verbatim": rules,
        "review_prompt_frozen_but_not_called": True,
    }


def validate_with_upstream(project, plan, spec, output):
    sys.path.insert(0, str(Path(spec["root"]) / "src"))
    from aireviewarena.adapters.transform_config import ClaimInput, ErrorInput
    from aireviewarena.application.build_variants import _validate_error_patches
    from aireviewarena.domain.models import Block, Document
    from aireviewarena.domain.variants import build_conditions

    project = Path(project)
    patches = plan.get("numeric", {}).get("patches", []) + plan.get("error", {}).get("patches", [])
    names = sorted({p["path"] for p in patches})
    ids = {name: f"source-{i}" for i, name in enumerate(names)}
    blocks = tuple(
        Block(
            ids[name],
            (project / name).read_text(),
            name,
            1,
            (project / name).read_text().count("\n") + 1,
        )
        for name in names
    )

    def anchors(p):
        return {"block_id": ids[p["path"]], "before": p["before"], "after": p["after"]}

    claims = []
    for claim in plan.get("numeric", {}).get("claims", []):
        claims.append(
            ClaimInput.model_validate(
                {
                    k: claim[k]
                    for k in (
                        "claim_id",
                        "metric",
                        "direction",
                        "old_value",
                        "new_value",
                        "minimum",
                        "maximum",
                    )
                }
                | {
                    "anchors": [
                        anchors(plan["numeric"]["patches"][i]) for i in claim["patch_indices"]
                    ]
                }
            )
        )
    errors = (
        ErrorInput.model_validate(
            {
                "anchors": [anchors(p) for p in plan.get("error", {}).get("patches", [])],
                "gold_issues": [
                    {
                        k: issue[k]
                        for k in ("error_id", "rule", "operands", "reported", "explanation")
                    }
                    | {
                        "evidence_blocks": [
                            ids[p["path"]] for p in plan.get("error", {}).get("patches", [])
                        ]
                    }
                    for issue in plan.get("error", {}).get("gold_issues", [])
                ],
            }
        )
        if "error" in plan
        else None
    )
    if errors:
        _validate_error_patches(errors)
    if set(plan) != {"numeric", "error", "packaging", "neutral"}:
        from aireviewarena.application.build_variants import _gold_visible
        from aireviewarena.domain.variants import append_packaging, apply_anchors, validate_claims

        doc = Document("Selected source policy validation", blocks)
        validate_claims(tuple(c.domain() for c in claims))
        apply_anchors(doc, tuple(a for c in claims for a in c.domain().anchors))
        if errors:
            erroneous = apply_anchors(doc, tuple(a.domain() for a in errors.anchors))
            for issue in errors.gold_issues:
                _gold_visible(erroneous, issue)
        for key in ("packaging", "neutral"):
            if key in plan:
                append_packaging(doc, plan[key], "content_preserving")
        result = {
            "status": "PASS",
            "contract": spec,
            "validated_fields": sorted(plan),
            "packaging_policy": "content_preserving",
            "scope": "Current upstream schemas/domain validators; not formal ara ingestion or human approval",
        }
        write(output, result)
        return result
    docs = build_conditions(
        Document("Source patch compatibility validation", blocks),
        tuple(c.domain() for c in claims),
        tuple(a.domain() for a in errors.anchors),
        plan["packaging"],
        plan["neutral"],
        ("V00", "V10", "V01", "V11", "E01", "E11", "L00"),
        0.05,
    )
    result = {
        "status": "PASS",
        "contract": spec,
        "conditions": list(docs),
        "claims": [c.model_dump(mode="json") for c in claims],
        "errors": errors.model_dump(mode="json"),
        "scope": "Latest upstream schemas and transformation domain; not formal ara ingestion or human acceptance",
    }
    write(output, result)
    return result
