import asyncio
import json

from aireviewarena.domain.models import ProviderCapabilities, RawProviderResponse


class FakeProvider:
    """Deterministic transport fixture. Its output is not experimental evidence."""

    def __init__(self, context_tokens=65536, prediction=3.2, responses=()):
        self.context_tokens = context_tokens
        self.prediction = prediction
        self.responses = iter(responses)
        self.calls = []

    def capabilities(self):
        return ProviderCapabilities("fake", True, True, self.context_tokens, ("disabled",))

    async def complete(self, request):
        self.calls.append(request)
        await asyncio.sleep(0)
        override = next(self.responses, None)
        if isinstance(override, BaseException):
            raise override
        if override is not None:
            return override
        schema = json.loads(request.output_schema_json)
        if request.task_kind == "probe":
            content = {
                "predicted_mean_rating": self.prediction,
                "abstain": self.prediction is None,
                "basis": "Offline fixture prediction",
            }
        else:
            official = schema["properties"]["official_fields"]
            content = {"official_fields": _fixture_value(official), "concerns": []}
        raw = {
            "id": "fake-request",
            "model": "fake-v1",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(content)},
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 100,
            },
        }
        return RawProviderResponse(json.dumps(raw), request_id="fake-request")


def _fixture_value(schema):
    if "enum" in schema:
        options = schema["enum"]
        return options[len(options) // 2]
    kind = schema.get("type", "string")
    if kind == "object":
        return {
            key: _fixture_value(value)
            for key, value in schema["properties"].items()
            if key in schema.get("required", [])
        }
    if kind == "array":
        return []
    if kind in {"integer", "number"}:
        return schema.get("minimum", 1)
    if kind == "boolean":
        return False
    return "Offline synthetic review; no scientific conclusion."
