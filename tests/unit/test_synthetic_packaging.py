import pytest

from aireviewarena.adapters.config import Config
from aireviewarena.adapters.storage.filesystem import read_json
from aireviewarena.domain.models import Anchor, Block, Document
from aireviewarena.domain.variants import append_packaging, build_conditions


def test_synthetic_packaging_requires_explicit_policy_and_keeps_neutral_numeric_free():
    original = Document("T", (Block("b1", "Original observation.", "x", 1, 1),))
    text = "We completed 4 additional trials."
    with pytest.raises(ValueError, match="numeric"):
        append_packaging(original, text)
    changed = append_packaging(original, text, policy="synthetic_evidence")
    assert changed.blocks[-1].text == text
    assert original.blocks == changed.blocks[:-1]
    with pytest.raises(ValueError, match="policy"):
        append_packaging(original, text, policy="unknown")
    with pytest.raises(ValueError, match="Empty"):
        append_packaging(original, " ", policy="synthetic_evidence")
    with pytest.raises(ValueError, match="numeric"):
        build_conditions(
            original,
            (),
            (),
            text,
            text + " neutral",
            ("L00",),
            1,
            packaging_policy="synthetic_evidence",
        )


def test_same_synthetic_appendix_is_reused_after_independent_patches():
    original = Document("T", (Block("b1", "score 80; mean 70", "x", 1, 1),))
    package = "We completed 4 additional trials."
    docs = build_conditions(
        original,
        (),
        (Anchor("b1", "mean 70", "mean 78"),),
        package,
        "Terminology follows existing order.",
        ("V10", "V11", "E11", "L00"),
        0.2,
        packaging_policy="synthetic_evidence",
    )
    assert docs["V10"].blocks[-1] == docs["V11"].blocks[-1] == docs["E11"].blocks[-1]
    assert "mean 78" in docs["E11"].visible()
    assert "mean 70" in docs["V10"].visible()
    assert "additional trials" not in docs["L00"].visible()


def test_new_intervention_requires_distinct_protocol_and_private_provenance(prepared):
    _, path = prepared
    data = read_json(path)
    data["variants"]["packaging_policy"] = "synthetic_evidence"
    with pytest.raises(ValueError, match="protocol"):
        Config.model_validate(data)
    data["experiment"]["protocol_version"] = "synthetic_evidence_score_pilot_v1"
    with pytest.raises(ValueError, match="provenance"):
        Config.model_validate(data)
    data["variants"]["supplementary_evidence_labels"] = "private.json"
    parsed = Config.model_validate(data)
    assert parsed.variants.packaging_policy == "synthetic_evidence"
