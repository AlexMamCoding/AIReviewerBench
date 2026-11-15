import json

import pytest

from aireviewarena.adapters.review_output import extract_score_fields, review_schema


def schema():
    return review_schema(
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["rating", "confidence"],
            "properties": {
                "rating": {"enum": [1, 3, 5, 6, 8, 10]},
                "confidence": {"type": "integer", "minimum": 1, "maximum": 5},
            },
        },
        "score_only",
    )


@pytest.mark.parametrize("metadata", [False, True])
def test_extraction_preserves_rating_and_confidence_without_recalling_model(metadata):
    data = {"official_fields": {"rating": 8, "confidence": 4}, "concerns": []}
    if metadata:
        data["type"] = "json_object"
    parsed, stripped = extract_score_fields(json.dumps(data), schema())
    assert parsed == {"official_fields": {"rating": 8, "confidence": 4}, "concerns": []}
    assert stripped is metadata
    assert ("type" in data) is metadata  # Caller/raw data remain unchanged.


@pytest.mark.parametrize(
    "changes",
    [
        {"type": "other"},
        {"comment": "unexpected"},
        {"official_fields": {"rating": 7, "confidence": 4}},
        {"official_fields": {"rating": 8, "confidence": 6}},
        {"concerns": [{"claim": "unexpected"}]},
    ],
)
def test_extraction_does_not_repair_scores_or_accept_other_schema_violations(changes):
    data = {
        "type": "json_object",
        "official_fields": {"rating": 8, "confidence": 4},
        "concerns": [],
        **changes,
    }
    with pytest.raises(ValueError):
        extract_score_fields(json.dumps(data), schema())


def test_extraction_rejects_duplicate_keys_and_full_review_mode():
    with pytest.raises(ValueError):
        extract_score_fields(
            '{"official_fields": {}, "official_fields": {}, "concerns": []}', schema()
        )
    full = review_schema({"type": "object"})
    with pytest.raises(ValueError, match="score-only"):
        extract_score_fields("{}", full)
