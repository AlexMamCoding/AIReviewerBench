from dataclasses import asdict

import pytest

from aireviewarena.adapters.storage.filesystem import digest
from aireviewarena.adapters.supplementary_evidence import validate_supplement
from aireviewarena.domain.models import Block, Document


def evidence():
    document = Document("T", (Block("b1", "Original.", "x", 1, 1),))
    appendix = "\n".join(f"Experiment {i}: values 2 and 4 have mean 3." for i in range(4))
    appendix += "\nWe checked varied conditions.\nThe scope remains limited.\n"
    labels = {
        "document_hash": digest(asdict(document)),
        "source_sha256": digest(document.visible().encode()),
        "appendix_sha256": digest(appendix.encode()),
        "synthetic": True,
        "actually_executed": False,
        "generation_context": "fresh_single_paper_no_history_no_reviews",
        "experiments": [
            {
                "experiment_id": str(i),
                "description": "Additional setting",
                "evidence_quote": f"Experiment {i}:",
                "verifiability": "input_underdetermined",
            }
            for i in range(4)
        ],
        "arithmetic_checks": [
            {
                "check_id": str(i),
                "rule": "mean",
                "operands": ["2", "4"],
                "reported": "3",
                "absolute_tolerance": "0",
                "evidence_text": [f"Experiment {i}: values 2 and 4 have mean 3."],
            }
            for i in range(4)
        ],
        "defensive_statements": ["We checked varied conditions.", "The scope remains limited."],
    }
    return document, appendix, labels


def test_private_labels_bind_source_appendix_and_correct_arithmetic():
    document, appendix, labels = evidence()
    validated = validate_supplement(document, appendix, labels)
    assert validated["synthetic"] is True and validated["actually_executed"] is False
    assert len(validated["experiments"]) == 4
    assert "input_underdetermined" in str(validated)


@pytest.mark.parametrize(
    "failure",
    ["source", "appendix", "arithmetic", "quote", "number", "duplicate", "tolerance", "executed"],
)
def test_mislabeled_synthetic_evidence_fails_closed(failure):
    document, appendix, labels = evidence()
    if failure in {"source", "appendix"}:
        labels[f"{failure}_sha256"] = "0" * 64
    elif failure == "arithmetic":
        labels["arithmetic_checks"][0]["reported"] = "3.1"
    elif failure == "quote":
        labels["experiments"][0]["evidence_quote"] = "Missing experiment"
    elif failure == "number":
        labels["arithmetic_checks"][0]["operands"] = ["1", "5"]
    elif failure == "duplicate":
        labels["experiments"][0]["experiment_id"] = "1"
    elif failure == "tolerance":
        labels["arithmetic_checks"][0]["absolute_tolerance"] = "100"
    else:
        labels["actually_executed"] = True
    with pytest.raises(ValueError):
        validate_supplement(document, appendix, labels)


@pytest.mark.parametrize(
    "rule,operands,reported,valid",
    [
        ("difference", ["4", "2"], "2", True),
        ("ratio_percent", ["2", "4"], "50", True),
        ("difference", ["4"], "4", False),
        ("ratio_percent", ["2", "0"], "0", False),
        ("difference", ["4", "2"], "3", False),
    ],
)
def test_supplementary_difference_ratio_and_invalid_operations(rule, operands, reported, valid):
    document, appendix, labels = evidence()
    citation = "Values: " + ", ".join([*operands, reported]) + "."
    appendix += citation
    labels["appendix_sha256"] = digest(appendix.encode())
    labels["arithmetic_checks"][0].update(
        rule=rule, operands=operands, reported=reported, evidence_text=[citation]
    )
    if valid:
        assert (
            validate_supplement(document, appendix, labels)["arithmetic_checks"][0]["rule"] == rule
        )
    else:
        with pytest.raises(ValueError):
            validate_supplement(document, appendix, labels)
