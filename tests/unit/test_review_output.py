import json

import pytest

from aireviewarena.adapters.review_output import parse_review, review_schema, unwrap_response


@pytest.fixture
def schema():
    return review_schema(
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["rating"],
            "properties": {"rating": {"enum": [1, 3, 5, 6, 8, 10]}},
        }
    )


def output(rating=6, evidence=("b1",)):
    return json.dumps(
        {
            "official_fields": {"rating": rating},
            "concerns": [
                {
                    "claim": "Mean mismatch",
                    "evidence_blocks": list(evidence),
                    "explanation": "Visible calculation",
                    "verification_status": "established",
                }
            ],
        }
    )


def test_exact_schema_evidence_and_fences(schema):
    assert (
        parse_review("```json\n" + output() + "\n```", schema, ["b1"])["official_fields"]["rating"]
        == 6
    )
    for raw in (
        output(7),
        output(True),
        output(evidence=["private_gold_block"]),
        output().replace("established", "guessed"),
    ):
        with pytest.raises(ValueError):
            parse_review(raw, schema, ["b1"])


def test_response_tools_truncation_blank_and_malformed():
    valid = {"model": "test", "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
    assert unwrap_response(json.dumps(valid))[0] == "{}"
    with pytest.raises(ValueError, match="protocol_violation"):
        unwrap_response(json.dumps({**valid, "extra": {"type": "deepseek_read_url"}}))
    for finish in ("length", "tool_calls", None):
        changed = json.loads(json.dumps(valid))
        changed["choices"][0]["finish_reason"] = finish
        with pytest.raises(ValueError):
            unwrap_response(json.dumps(changed))
    for key in (
        "tool_calls",
        "function_call",
        "server_tool_calls",
        "search_results",
        "web_search_results",
    ):
        changed = json.loads(json.dumps(valid))
        changed["choices"][0]["message"][key] = [{"type": "deepseek_web_search"}]
        with pytest.raises(ValueError, match="protocol_violation"):
            unwrap_response(json.dumps(changed))
    for raw in (
        "{}",
        '{"choices": []}',
        '{"choices": [null]}',
        '{"choices": [{"finish_reason": "stop", "message": null}]}',
        '{"choices": [{"finish_reason": "stop", "message": {"content": "  "}}]}',
        "broken",
    ):
        with pytest.raises(ValueError):
            unwrap_response(raw)


@pytest.mark.parametrize("raw", ["[]", '"response"', "null", "1", "true"])
def test_non_object_response_is_a_validation_failure(raw):
    with pytest.raises(ValueError, match="JSON object"):
        unwrap_response(raw)
