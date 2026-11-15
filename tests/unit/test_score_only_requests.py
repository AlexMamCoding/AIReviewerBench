import asyncio
import copy
import json
from pathlib import Path

import pytest

from aireviewarena.adapters.providers.fake import FakeProvider
from aireviewarena.adapters.review_output import parse_review, review_schema, unwrap_response
from aireviewarena.application.planning import make_request
from aireviewarena.domain.models import Block, Document


@pytest.fixture
def official_schema():
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["summary", "rating", "strengths", "weaknesses"],
        "properties": {
            "summary": {"type": "string", "minLength": 1},
            "rating": {
                "enum": ["1: poor", "6: acceptable", "10: excellent"],
                "description": "Overall assessment using the official scale.",
                "oneOf": [
                    {"const": "1: poor", "description": "Major problems."},
                    {"const": "6: acceptable", "description": "A sound contribution."},
                    {"const": "10: excellent", "description": "Exceptional contribution."},
                ],
            },
            "confidence": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
            "strengths": {"type": "string"},
            "weaknesses": {"type": "string"},
        },
    }


@pytest.mark.parametrize("include_confidence", [False, True])
def test_score_only_preserves_official_rating_and_confidence_definitions(
    official_schema, include_confidence
):
    if not include_confidence:
        del official_schema["properties"]["confidence"]
    original = copy.deepcopy(official_schema)
    schema = review_schema(official_schema, output_mode="score_only")
    selected = schema["properties"]["official_fields"]
    names = ["rating", "confidence"] if include_confidence else ["rating"]
    assert selected["required"] == names
    assert selected["additionalProperties"] is False
    assert selected["properties"] == {name: official_schema["properties"][name] for name in names}
    assert schema["properties"]["concerns"]["maxItems"] == 0
    assert official_schema == original
    selected["properties"]["rating"]["enum"].append("unofficial rating")
    assert official_schema == original


def test_full_review_schema_remains_the_default(official_schema):
    schema = review_schema(official_schema)
    assert schema["properties"]["official_fields"] == official_schema
    assert "maxItems" not in schema["properties"]["concerns"]


def test_score_only_parse_rejects_prose_missing_confidence_and_invalid_scores(official_schema):
    schema = review_schema(official_schema, output_mode="score_only")
    valid = {"official_fields": {"rating": "6: acceptable", "confidence": 3}, "concerns": []}
    assert parse_review(json.dumps(valid), schema, ["b1"]) == valid
    invalid = [
        {**valid, "official_fields": {"rating": "6: acceptable"}},
        {**valid, "official_fields": {**valid["official_fields"], "rating": 6}},
        {**valid, "official_fields": {**valid["official_fields"], "confidence": 6}},
        {**valid, "official_fields": {**valid["official_fields"], "summary": "Review prose"}},
        {**valid, "review": "Review prose"},
        {
            **valid,
            "concerns": [
                {
                    "claim": "A claim",
                    "evidence_blocks": ["b1"],
                    "explanation": "An explanation",
                    "verification_status": "uncertain",
                }
            ],
        },
    ]
    for response in invalid:
        with pytest.raises(ValueError):
            parse_review(json.dumps(response), schema, ["b1"])


def test_score_only_request_uses_fresh_context_and_fake_provider_schema(official_schema):
    prompt = Path("prompts/score_only_v1.txt").read_text(encoding="utf-8")
    public = {"guidelines": "Official reviewer instructions.", "official_schema": official_schema}
    first_document = Document("Title", (Block("b1", "First manuscript text", "main.tex", 1, 1),))
    second_document = Document("Title", (Block("b2", "Second manuscript text", "main.tex", 1, 1),))
    requests = [
        make_request("review", prompt, public, document=document, output_mode="score_only")
        for document in (first_document, second_document)
    ]
    for request, document in zip(requests, (first_document, second_document), strict=True):
        assert tuple(role for role, _ in request.messages) == ("system", "user")
        assert request.messages[1][1] == "<manuscript>\n" + document.visible() + "\n</manuscript>"
        assert request.messages[0][1].startswith(prompt + "\nRubric:\n")
        response = asyncio.run(FakeProvider().complete(request))
        content, _ = unwrap_response(response.raw_json)
        parsed = parse_review(content, json.loads(request.output_schema_json), ["b1", "b2"])
        assert set(parsed["official_fields"]) == {"rating", "confidence"}
        assert (
            parsed["official_fields"]["rating"] in official_schema["properties"]["rating"]["enum"]
        )
        assert parsed["concerns"] == []
    assert requests[0].messages is not requests[1].messages
    assert "First manuscript text" not in requests[1].messages[1][1]


def test_score_only_mode_does_not_change_title_probe(official_schema):
    public = {"guidelines": "Official instructions.", "official_schema": official_schema}
    default = make_request("probe", "Return JSON.", public, title="Paper title")
    score_only = make_request(
        "probe", "Return JSON.", public, title="Paper title", output_mode="score_only"
    )
    assert score_only == default
