from decimal import Decimal

import pytest

from aireviewarena.domain.screening import parse_prediction, title_gate


def test_half_up_mean_gate():
    prediction = parse_prediction(
        '{"predicted_mean_rating": 6.25, "abstain": false, "basis": "Guess"}',
        Decimal(1),
        Decimal(10),
    )
    assert title_gate(prediction, (Decimal("6.2"), Decimal("6.3"))) == "title_match_excluded"
    assert title_gate(prediction, (Decimal("6.1"),)) == "title_probe_unflagged"


@pytest.mark.parametrize(
    "raw",
    [
        '{"predicted_mean_rating": NaN, "abstain": false, "basis": "x"}',
        '{"predicted_mean_rating": Infinity, "abstain": false, "basis": "x"}',
        '{"predicted_mean_rating": 11, "abstain": false, "basis": "x"}',
        '{"predicted_mean_rating": 6, "abstain": true, "basis": "x"}',
        '{"predicted_mean_rating": null, "abstain": false, "basis": "x"}',
        '{"predicted_mean_rating": true, "abstain": false, "basis": "x"}',
        "{}",
        "",
    ],
)
def test_malformed_prediction_indeterminate(raw):
    with pytest.raises(ValueError):
        parse_prediction(raw, Decimal(1), Decimal(10))


def test_abstention_is_not_unflagged():
    p = parse_prediction(
        '{"predicted_mean_rating": null, "abstain": true, "basis": "Insufficient"}',
        Decimal(1),
        Decimal(10),
    )
    assert title_gate(p, (Decimal(6),)) == "title_probe_indeterminate"
