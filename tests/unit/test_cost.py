import json

from aireviewarena.application.execution import response_cost


def test_cache_price_and_unknown_usage():
    pricing = {"input_per_million": 2, "cached_input_per_million": 0.2, "output_per_million": 4}
    raw = json.dumps(
        {"usage": {"prompt_tokens": 1000, "completion_tokens": 500, "prompt_cache_hit_tokens": 500}}
    )
    assert round(response_cost(raw, pricing)[0], 7) == 0.0031
    assert response_cost("{}", pricing)[0] is None
    assert response_cost("broken", pricing)[0] is None
    assert (
        response_cost('{"usage": {"prompt_tokens": true, "completion_tokens": 0}}', pricing)[0]
        is None
    )
    assert (
        response_cost('{"usage": {"prompt_tokens": -1, "completion_tokens": 0}}', pricing)[0]
        is None
    )


def test_non_object_usage_envelopes_remain_unpriced():
    pricing = {"input_per_million": 2, "output_per_million": 4}
    for raw in ("[]", '"response"', "null", "1", "true"):
        assert response_cost(raw, pricing) == (None, None)
