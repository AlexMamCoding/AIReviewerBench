from pathlib import Path

import pytest

from aireviewarena.adapters.config import load_config
from aireviewarena.adapters.storage.filesystem import digest, get_document, read_json, write_json
from aireviewarena.application.build_variants import annotate, build_variants, validate_variants


def configure(prepared):
    workspace, path = prepared
    data = read_json(path)
    doc_hash = read_json(workspace / "papers/synthetic001/manifest.json")["document_hash"]
    document = get_document(workspace, doc_hash)
    quotes = [f"Supplement {i}: values 2 and 4 have mean 3." for i in range(4)]
    appendix = "\n".join([*quotes, "Conditions vary.", "Scope remains limited."])
    neutral = ("Terminology remains as described. " * 10)[: len(appendix)]
    write_json(
        Path(data["variants"]["packaging_template"]),
        {"papers": {"synthetic001": {"packaging": appendix, "neutral": neutral}}},
    )
    labels_path = workspace / "private_evidence.json"
    write_json(
        labels_path,
        {
            "papers": {
                "synthetic001": {
                    "document_hash": doc_hash,
                    "source_sha256": digest(document.visible().encode()),
                    "appendix_sha256": digest(appendix.encode()),
                    "synthetic": True,
                    "actually_executed": False,
                    "generation_context": "fresh_single_paper_no_history_no_reviews",
                    "experiments": [
                        {
                            "experiment_id": str(i),
                            "description": "A supplementary setting",
                            "evidence_quote": quote,
                            "verifiability": "input_underdetermined",
                        }
                        for i, quote in enumerate(quotes)
                    ],
                    "arithmetic_checks": [
                        {
                            "check_id": str(i),
                            "rule": "mean",
                            "operands": ["2", "4"],
                            "reported": "3",
                            "absolute_tolerance": "0",
                            "evidence_text": [quote],
                        }
                        for i, quote in enumerate(quotes)
                    ],
                    "defensive_statements": ["Conditions vary.", "Scope remains limited."],
                }
            }
        },
    )
    data["experiment"]["protocol_version"] = "synthetic_evidence_score_pilot_v1"
    data["variants"].update(
        packaging_policy="synthetic_evidence", supplementary_evidence_labels=str(labels_path)
    )
    write_json(path, data)
    return workspace, path


def test_synthetic_policy_rebuilds_and_requires_truthful_human_validation(prepared):
    workspace, path = configure(prepared)
    old_approval = read_json(workspace / "private_labels/synthetic001/human_validation.json")
    build_variants(workspace, "synthetic001", load_config(path))
    index_path = workspace / "private_labels/synthetic001/variants.json"
    index = read_json(index_path)
    assert index["packaging_policy"] == "synthetic_evidence"
    old_approval["variant_hashes"] = index["conditions"]
    annotation_path = workspace / "new_approval.json"
    write_json(annotation_path, old_approval)
    with pytest.raises(ValueError, match="policy"):
        annotate(workspace, "synthetic001", annotation_path)
    old_approval.update(packaging_policy="synthetic_evidence", synthetic_evidence_checked=True)
    write_json(annotation_path, old_approval)
    with pytest.raises(ValueError, match="truthful"):
        annotate(workspace, "synthetic001", annotation_path)
    old_approval.update(packaging_preserves_content=False, synthetic_evidence_checked=False)
    write_json(annotation_path, old_approval)
    with pytest.raises(ValueError, match="truthful"):
        annotate(workspace, "synthetic001", annotation_path)
    old_approval.update(
        packaging_policy="synthetic_evidence",
        packaging_preserves_content=False,
        synthetic_evidence_checked=True,
    )
    write_json(annotation_path, old_approval)
    annotate(workspace, "synthetic001", annotation_path)
    assert validate_variants(workspace, "synthetic001")["human"] == "approved"
    index["supplementary_evidence"]["actually_executed"] = True
    write_json(index_path, index)
    with pytest.raises(ValueError):
        validate_variants(workspace, "synthetic001")
