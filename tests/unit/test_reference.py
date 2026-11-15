import pytest
from jsonschema import Draft202012Validator

from aireviewarena.adapters.reference_data.openreview import extract_official_schema
from aireviewarena.domain.rubric import rating_number


def test_invitation_choices_and_other_fields_have_one_source():
    invitation = {
        "edit": {
            "note": {
                "content": {
                    "rating": {
                        "value": {
                            "param": {
                                "type": "string",
                                "enum": ["1: reject", "6: weak accept", "10: outstanding"],
                            }
                        }
                    },
                    "confidence": {
                        "value": {"param": {"type": "string", "enum": ["1: unsure", "5: expert"]}}
                    },
                    "summary": {"value": {"param": {"type": "string"}}},
                    "optional_note": {"optional": True, "value": {"param": {"type": "string"}}},
                }
            }
        }
    }
    schema = extract_official_schema(invitation)
    assert schema["properties"]["rating"]["enum"] == [
        "1: reject",
        "6: weak accept",
        "10: outstanding",
    ]
    assert set(schema["required"]) == {"rating", "confidence", "summary"}
    assert rating_number("6: weak accept") == 6
    with pytest.raises(ValueError):
        extract_official_schema(
            {"edit": {"note": {"content": {"rating": {"value": {"param": {"type": "integer"}}}}}}}
        )
    with pytest.raises(ValueError):
        rating_number("accept")


def official_content():
    # Representative JSON from the publicly archived ICLR 2025 child invitation.
    content = {
        name: {"value": {"param": {"type": "string", "maxLength": 200000}}}
        for name in ("summary", "strengths", "weaknesses", "questions")
    }
    scores = {"soundness": [1, 2, 3, 4], "presentation": [1, 2, 3, 4], "contribution": [1, 2, 3, 4]}
    scores.update(rating=[1, 3, 5, 6, 8, 10], confidence=[1, 2, 3, 4, 5])
    content.update(
        {
            name: {
                "description": f"Official {name} question",
                "value": {
                    "param": {
                        "type": "integer",
                        "enum": [
                            {"value": value, "description": f"Choice {value}"} for value in values
                        ],
                    }
                },
            }
            for name, values in scores.items()
        }
    )
    content["flag_for_ethics_review"] = {
        "description": "Please click all that apply.",
        "value": {
            "param": {"type": "string[]", "enum": ["No ethics review needed.", "Yes, Other"]}
        },
    }
    content["details_of_ethics_concerns"] = {
        "value": {"param": {"type": "string", "maxLength": 20000, "optional": True}}
    }
    content.update(
        {
            name: {"value": {"param": {"type": "string", "enum": ["Yes"], "optional": optional}}}
            for name, optional in (
                ("code_of_conduct", False),
                ("first_time_reviewer", True),
                ("llm_written", True),
            )
        }
    )
    return content


@pytest.mark.parametrize("super_invitation", [False, True])
def test_actual_official_form_preserves_typed_choices_arrays_and_optional_fields(super_invitation):
    content = official_content()
    invitation = {"edit": {"note": {"content": content}}}
    if super_invitation:
        invitation = {"edit": {"invitation": invitation}}
    schema = extract_official_schema(invitation)
    assert len(schema["properties"]) == 14
    rating = schema["properties"]["rating"]
    assert rating["type"] == "integer"
    assert rating["enum"] == [1, 3, 5, 6, 8, 10]
    assert rating["description"] == "Official rating question"
    assert rating["oneOf"][0] == {"const": 1, "description": "Choice 1"}
    ethics = schema["properties"]["flag_for_ethics_review"]
    assert ethics["type"] == "array"
    assert ethics["items"]["enum"] == ["No ethics review needed.", "Yes, Other"]
    assert not {"details_of_ethics_concerns", "first_time_reviewer", "llm_written"} & set(
        schema["required"]
    )
    assert "code_of_conduct" in schema["required"]
    assert schema["properties"]["summary"]["maxLength"] == 200000
    validator = Draft202012Validator(schema)
    valid = {name: "Review text" for name in ("summary", "strengths", "weaknesses", "questions")}
    valid.update(
        soundness=3,
        presentation=3,
        contribution=3,
        rating=6,
        confidence=4,
        flag_for_ethics_review=["No ethics review needed."],
        code_of_conduct="Yes",
    )
    validator.validate(valid)
    for changes in (
        {"rating": "6"},
        {"rating": 7},
        {"flag_for_ethics_review": "No ethics review needed."},
        {"flag_for_ethics_review": ["Unknown option"]},
    ):
        assert not validator.is_valid({**valid, **changes})


def test_official_numeric_ranges_and_fixed_title_are_preserved():
    content = official_content()
    content["title"] = {"value": "Official Review"}
    content["scaled_score"] = {
        "description": "A bounded score",
        "value": {"param": {"type": "number", "range": [0, 1], "optional": True}},
    }
    schema = extract_official_schema({"edit": {"note": {"content": content}}})
    assert "title" not in schema["properties"]
    score = schema["properties"]["scaled_score"]
    assert score == {"type": "number", "description": "A bounded score", "minimum": 0, "maximum": 1}
    validator = Draft202012Validator(score)
    assert validator.is_valid(0.5)
    assert not validator.is_valid(1.5)


def test_unrecognized_or_unsupported_official_forms_fail_closed():
    with pytest.raises(ValueError, match="recognized review form"):
        extract_official_schema({"edit": None})
    content = official_content()
    content["unknown"] = {"value": {"param": {"type": "object"}}}
    with pytest.raises(ValueError, match="manual schema"):
        extract_official_schema({"edit": {"note": {"content": content}}})
    for options in ([], [{"description": "Missing value"}], "not choices"):
        content = official_content()
        content["rating"]["value"]["param"]["enum"] = options
        with pytest.raises(ValueError):
            extract_official_schema({"edit": {"note": {"content": content}}})


def test_legacy_official_form_still_preserves_labeled_choices():
    content = {
        "rating": {"value-dropdown": {"1": "Reject", "6": "Accept"}},
        "summary": {"value-regex": ".*", "optional": True},
    }
    schema = extract_official_schema({"reply": {"content": content}})
    assert schema["properties"]["rating"]["enum"] == ["1", "6"]
    assert schema["required"] == ["rating"]
