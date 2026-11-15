import asyncio
import json

import httpx
import pytest

from aireviewarena.adapters.config import Provider
from aireviewarena.adapters.providers.deepseek import DeepSeekProvider
from aireviewarena.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    ProviderError,
)
from aireviewarena.domain.models import ModelRequest


@pytest.mark.parametrize(
    "kind,adapter",
    [("deepseek", DeepSeekProvider), ("openai_compatible", OpenAICompatibleProvider)],
)
def test_transport_contract_is_closed_book_and_preserves_raw(monkeypatch, kind, adapter):
    monkeypatch.setenv("TEST_API_KEY", "private-test-secret")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200, json={"id": "exact", "choices": []}, headers={"x-request-id": "request-id"}
        )

    config = Provider(kind=kind, model="test-model", api_key_env="TEST_API_KEY")
    provider = adapter(config, transport=httpx.MockTransport(handler))
    request = ModelRequest("probe", (("system", "Return JSON"), ("user", "Title only")), "{}")
    result = asyncio.run(provider.complete(request))
    body = json.loads(seen[0].content)
    assert body["messages"] == [
        {"role": "system", "content": "Return JSON"},
        {"role": "user", "content": "Title only"},
    ]
    assert body["tool_choice"] == "none" and "tools" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert body["stream"] is False
    assert body["max_tokens"] == 4096
    assert result.request_id == "request-id"
    assert "private-test-secret" not in result.raw_json
    if kind == "deepseek":
        assert body["thinking"] == {"type": "disabled"}
    else:
        assert "thinking" not in body


@pytest.mark.parametrize(
    "status,transient", [(429, True), (503, True), (400, False), (401, False), (413, False)]
)
def test_http_classification(monkeypatch, status, transient):
    monkeypatch.setenv("TEST_API_KEY", "private-test-secret")
    provider = DeepSeekProvider(
        Provider(kind="deepseek", api_key_env="TEST_API_KEY"),
        transport=httpx.MockTransport(lambda _: httpx.Response(status, text="raw failure")),
    )
    with pytest.raises(ProviderError) as result:
        asyncio.run(
            provider.complete(
                ModelRequest("probe", (("system", "Return JSON"), ("user", "Title")), "{}")
            )
        )
    assert result.value.transient is transient
    assert result.value.raw_body == "raw failure"
    assert result.value.delivery_unknown is False


@pytest.mark.parametrize(
    "error_type,transient,delivery_unknown",
    [
        (httpx.ConnectTimeout, True, False),
        (httpx.ConnectError, True, False),
        (httpx.ReadTimeout, False, True),
        (httpx.WriteTimeout, False, True),
        (httpx.ReadError, False, True),
        (httpx.WriteError, False, True),
        (httpx.CloseError, False, True),
        (httpx.PoolTimeout, False, True),
    ],
)
def test_transport_failure_preserves_unknown_delivery(
    monkeypatch, error_type, transient, delivery_unknown
):
    monkeypatch.setenv("TEST_API_KEY", "offline-placeholder")

    def handler(request):
        raise error_type("simulated transport failure", request=request)

    provider = DeepSeekProvider(
        Provider(kind="deepseek", api_key_env="TEST_API_KEY"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ProviderError) as result:
        asyncio.run(
            provider.complete(
                ModelRequest("probe", (("system", "Return JSON"), ("user", "Title")), "{}")
            )
        )
    assert result.value.transient is transient
    assert result.value.delivery_unknown is delivery_unknown
    assert isinstance(result.value.__cause__, error_type)


def test_repeated_review_calls_never_send_previous_outputs_or_session_ids(monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "offline-placeholder")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "PREVIOUS_RESPONSE_SENTINEL"}}]}
        )

    provider = DeepSeekProvider(
        Provider(kind="deepseek", api_key_env="TEST_API_KEY"),
        transport=httpx.MockTransport(handler),
    )

    async def run_two():
        for text in ("first isolated paper", "second isolated paper"):
            await provider.complete(
                ModelRequest("review", (("system", "fixed rules"), ("user", text)), "{}")
            )

    asyncio.run(run_two())
    assert len(bodies) == 2
    for body, expected in zip(
        bodies, ("first isolated paper", "second isolated paper"), strict=True
    ):
        assert body["messages"] == [
            {"role": "system", "content": "fixed rules"},
            {"role": "user", "content": expected},
        ]
        assert "PREVIOUS_RESPONSE_SENTINEL" not in json.dumps(body)
        assert (
            not {"previous_response_id", "conversation_id", "thread_id", "session_id"} & body.keys()
        )
