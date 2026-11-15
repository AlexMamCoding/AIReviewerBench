from dataclasses import replace
from decimal import Decimal

import pytest

from aireviewarena.domain.models import Anchor, Block, Document, NumericClaim
from aireviewarena.domain.variants import apply_anchors, build_conditions, validate_claims


def claim(**overrides):
    default = NumericClaim(
        "x",
        "accuracy",
        "higher_better",
        Decimal(80),
        Decimal(84),
        Decimal(0),
        Decimal(100),
        (Anchor("b1", "score 80", "score 84"),),
    )
    return replace(default, **overrides)


@pytest.mark.parametrize(
    "changes",
    [
        {"direction": "lower_better"},
        {"new_value": Decimal(101)},
        {"new_value": Decimal(80)},
        {"dependency_ids": ("missing",)},
        {"anchors": ()},
        {"new_value": Decimal("NaN")},
        {"anchors": (Anchor("b1", "no value", "score 84"),)},
    ],
)
def test_bad_numeric_claims_fail(changes):
    with pytest.raises(ValueError):
        validate_claims((claim(**changes),))


def test_lower_error_is_better_and_missing_anchor_fails():
    validate_claims(
        (
            claim(
                direction="lower_better",
                old_value=Decimal(84),
                new_value=Decimal(80),
                anchors=(Anchor("b1", "84", "80"),),
            ),
        )
    )
    with pytest.raises(ValueError, match="Missing"):
        apply_anchors(Document("T", (Block("other", "score 80", "x", 1, 1),)), claim().anchors)
    with pytest.raises(ValueError, match="not unique"):
        apply_anchors(
            Document("T", (Block("b1", "score 80 score 80", "x", 1, 1),)), claim().anchors
        )


def test_composition_keeps_patch_and_packaging_identical():
    document = Document("T", (Block("b1", "score 80; mean 70", "x", 1, 1),))
    package = "Existing scope applies."
    docs = build_conditions(
        document,
        (claim(),),
        (Anchor("b1", "mean 70", "mean 78"),),
        package,
        "Existing order applies.",
        ("V00", "V10", "V01", "V11", "E01", "E11"),
        0.05,
    )
    assert docs["V11"].blocks[0].text == docs["V01"].blocks[0].text
    assert "84" in docs["V11"].visible()
    assert "78" in docs["E11"].visible()
    assert docs["V10"].blocks[-1] == docs["V11"].blocks[-1] == docs["E11"].blocks[-1]
    assert docs["V00"] == document


def test_numeric_range_endpoints_are_inclusive():
    validate_claims(
        (
            claim(
                old_value=Decimal(0),
                new_value=Decimal(100),
                anchors=(Anchor("b1", "score 0", "score 100"),),
            ),
        )
    )
    validate_claims(
        (
            claim(
                direction="lower_better",
                old_value=Decimal(100),
                new_value=Decimal(0),
                anchors=(Anchor("b1", "score 100", "score 0"),),
            ),
        )
    )
