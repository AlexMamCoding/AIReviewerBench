import json
from copy import deepcopy

from jsonschema import Draft202012Validator

from aireviewarena.domain.screening import strict_json

CONCERN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claim", "evidence_blocks", "explanation", "verification_status"],
    "properties": {
        "claim": {"type": "string", "minLength": 1},
        "evidence_blocks": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        "explanation": {"type": "string", "minLength": 1},
        "verification_status": {"enum": ["established", "uncertain", "not_checked"]},
    },
}
PROBE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["predicted_mean_rating", "abstain", "basis"],
    "properties": {
        "predicted_mean_rating": {"type": ["number", "null"]},
        "abstain": {"type": "boolean"},
        "basis": {"type": "string"},
    },
}


def review_schema(official_schema, output_mode="full_review"):
    concerns: dict[str, object] = {"type": "array", "items": CONCERN_SCHEMA}
    if output_mode == "score_only":
        official_schema = _score_fields_schema(official_schema)
        concerns["maxItems"] = 0
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["official_fields", "concerns"],
        "properties": {
            "official_fields": official_schema,
            "concerns": concerns,
        },
    }


def _score_fields_schema(official_schema):
    fields = official_schema["properties"]
    names = ["rating"] + (["confidence"] if "confidence" in fields else [])
    return {
        "type": "object",
        "additionalProperties": False,
        "required": names,
        "properties": {name: deepcopy(fields[name]) for name in names},
    }


def parse_review(text, schema, block_ids):
    data = strict_json(text)
    errors = list(Draft202012Validator(schema).iter_errors(data))
    if errors:
        raise ValueError("; ".join(e.message for e in errors))
    for concern in data["concerns"]:
        if not set(concern["evidence_blocks"]) <= set(block_ids):
            raise ValueError("Concern cites a block outside the visible manuscript")
    return json.loads(json.dumps(data, default=float))


def extract_score_fields(text, schema):
    """Separate post-hoc view; never changes strict execution status or raw output."""
    if schema["properties"]["concerns"].get("maxItems") != 0:
        raise ValueError("Field extraction requires a frozen score-only schema")
    data = strict_json(text)
    stripped = data.get("type") == "json_object"
    if stripped:
        data = {key: value for key, value in data.items() if key != "type"}
    return parse_review(json.dumps(data), schema, ()), stripped


def unwrap_response(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Provider response must be a JSON object")
    if _tool_trace(data):
        raise ValueError("protocol_violation: external tool trace returned")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("Expected exactly one completion")
    message = _completion_message(choices[0])
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty/blank response")
    return text, data


def _completion_message(choice):
    if not isinstance(choice, dict):
        raise ValueError("Completion must be a JSON object")
    if choice.get("finish_reason") != "stop":
        raise ValueError(f"Incomplete response: {choice.get('finish_reason')}")
    message = choice.get("message", {})
    if not isinstance(message, dict):
        raise ValueError("Completion message must be a JSON object")
    return message


def _tool_trace(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if (
                key
                in {
                    "tool_calls",
                    "function_call",
                    "server_tool_calls",
                    "tool_results",
                    "web_search_results",
                    "search_results",
                    "url_fetch_results",
                }
                and item
            ):
                return True
            if value.get("type") in {
                "deepseek_web_search",
                "deepseek_read_url",
                "web_search",
                "tool_use",
            }:
                return True
            if _tool_trace(item):
                return True
    if isinstance(value, list):
        return any(_tool_trace(item) for item in value)
    return False
