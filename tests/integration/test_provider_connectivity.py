import asyncio
import json

import httpx
import pytest

from aireviewarena.adapters.config import Provider
from aireviewarena.adapters.providers.openai_compatible import OpenAICompatibleProvider
from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.application.provider_connectivity import connectivity_smoke
from aireviewarena.domain.models import RawProviderResponse


class ConnectivityFixture:
    def __init__(self):
        self.calls = []

    async def complete(self, request):
        self.calls.append(request)
        return RawProviderResponse(
            json.dumps(
                {
                    "id": "fixture-request",
                    "model": "test-model",
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": '{"status":"ok"}'}}
                    ],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 5},
                }
            )
        )


def test_connectivity_is_independent_of_paper_labels_and_is_single_use(tmp_path):
    provider = ConnectivityFixture()
    config = Provider(kind="deepseek", model="test-model", max_output_tokens=128)
    prices = {
        "model": "test-model",
        "currency": "USD",
        "as_of": "2026-11-15",
        "source_url": "https://api-docs.deepseek.com/quick_start/pricing/",
        "input_per_million": 1.32,
        "output_per_million": 3.96,
    }
    result = asyncio.run(connectivity_smoke(tmp_path, config, prices, provider))
    assert result["status"] == "succeeded"
    assert result["estimated_cost_usd"] > 0
    again = asyncio.run(connectivity_smoke(tmp_path, config, prices, provider))
    assert again["status"] == "succeeded" and again["reused"] is True
    assert len(provider.calls) == 1
    assert "manuscript" not in provider.calls[0].messages[-1][1]
    assert not (tmp_path / "papers").exists()


def test_unknown_smoke_is_not_silently_retried(tmp_path):
    from aireviewarena.adapters.providers.openai_compatible import ProviderError

    class UnknownFixture:
        async def complete(self, request):
            raise ProviderError("response lost", delivery_unknown=True)

    config = Provider(kind="deepseek", model="test-model", max_output_tokens=128)
    prices = {
        "model": "test-model",
        "currency": "USD",
        "as_of": "2026-11-15",
        "source_url": "https://api-docs.deepseek.com/quick_start/pricing/",
        "input_per_million": 1.32,
        "output_per_million": 3.96,
    }
    first = asyncio.run(connectivity_smoke(tmp_path, config, prices, UnknownFixture()))
    assert first["status"] == "unknown_outcome"
    assert first["budget_committed_usd"] > 0
    again = asyncio.run(connectivity_smoke(tmp_path, config, prices, ConnectivityFixture()))
    assert again["status"] == "unknown_outcome" and again["reused"] is True


@pytest.fixture
def smoke_config():
    return Provider(
        kind="deepseek",
        model="test-model",
        max_output_tokens=128,
        api_key_env="ARA_CONNECTIVITY_TEST_TOKEN",
    )


@pytest.fixture
def smoke_prices():
    return {
        "model": "test-model",
        "currency": "USD",
        "as_of": "2026-11-15",
        "source_url": "https://api-docs.deepseek.com/quick_start/pricing/",
        "input_per_million": 1.32,
        "output_per_million": 3.96,
    }


class ResponseFixture:
    def __init__(self, raw, request_id=None):
        self.raw, self.request_id, self.calls = raw, request_id, 0

    async def complete(self, request):
        self.calls += 1
        return RawProviderResponse(self.raw, request_id=self.request_id)


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        '"not an envelope"',
        "null",
        "broken",
        '{"choices": [null]}',
        '{"choices": [{"finish_reason": "stop", "message": null}]}',
        json.dumps(
            {
                "model": "wrong-model",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"status":"ok"}'}}],
            }
        ),
        json.dumps(
            {
                "model": "test-model",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"status":"wrong"}'}}
                ],
            }
        ),
        json.dumps(
            {
                "model": "test-model",
                "choices": [{"finish_reason": "length", "message": {"content": '{"status":"ok"}'}}],
            }
        ),
    ],
)
def test_invalid_delivery_finishes_without_retry(tmp_path, smoke_config, smoke_prices, raw):
    provider = ResponseFixture(raw)
    event = asyncio.run(connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider))
    assert event["status"] == "invalid_output"
    assert event["finished_at"] and event["budget_committed_usd"] > 0
    again = asyncio.run(connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider))
    assert again["status"] == "invalid_output" and again["reused"]
    assert provider.calls == 1


@pytest.mark.parametrize("status", [401, 429, 503])
def test_http_failure_is_redacted_and_uses_one_slot(
    tmp_path, monkeypatch, smoke_config, smoke_prices, status
):
    dummy_token = "synthetic-only-credential"
    monkeypatch.setenv(smoke_config.api_key_env, dummy_token)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text="Rejected " + dummy_token)

    provider = OpenAICompatibleProvider(smoke_config, httpx.MockTransport(handler))
    event = asyncio.run(connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider))
    assert event["status"] == "failed" and event["http_status"] == status
    again = asyncio.run(connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider))
    assert again["reused"] and len(requests) == 1
    directory = tmp_path / "provider_preflight/connectivity"
    assert "[REDACTED]" in (directory / "raw_error.txt").read_text()
    assert all(dummy_token not in p.read_text() for p in directory.iterdir() if p.is_file())


def test_provider_metadata_and_error_reason_do_not_archive_credentials(
    tmp_path, monkeypatch, smoke_config, smoke_prices
):
    from aireviewarena.adapters.providers.openai_compatible import ProviderError

    dummy_token = "synthetic-only-credential"
    monkeypatch.setenv(smoke_config.api_key_env, dummy_token)
    raw = asyncio.run(ConnectivityFixture().complete(None)).raw_json
    success = ResponseFixture(raw, request_id=dummy_token)
    event = asyncio.run(
        connectivity_smoke(tmp_path / "success", smoke_config, smoke_prices, success)
    )
    assert event["provider_request_id"] == "[REDACTED]"

    class ErrorFixture:
        async def complete(self, request):
            raise ProviderError("Rejected " + dummy_token)

    failure = asyncio.run(
        connectivity_smoke(tmp_path / "failure", smoke_config, smoke_prices, ErrorFixture())
    )
    assert dummy_token not in failure["reason"]


def test_interrupted_or_unexpected_failure_never_reuses_delivery_slot(
    tmp_path, smoke_config, smoke_prices
):
    class UnexpectedFixture:
        async def complete(self, request):
            raise RuntimeError("delivery state unavailable")

    event = asyncio.run(
        connectivity_smoke(tmp_path, smoke_config, smoke_prices, UnexpectedFixture())
    )
    assert event["status"] == "unknown_outcome" and event["reason"] == "RuntimeError"
    path = tmp_path / "provider_preflight/connectivity/event.json"
    saved = read_json(path)
    saved["status"] = "running"
    write_json(path, saved)
    provider = ConnectivityFixture()
    recovered = asyncio.run(connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider))
    assert recovered["status"] == "unknown_outcome" and provider.calls == []
    assert read_json(path)["status"] == "unknown_outcome"


def test_identity_pricing_and_budget_errors_prevent_delivery(tmp_path, smoke_config, smoke_prices):
    provider = ConnectivityFixture()
    with pytest.raises(ValueError, match="price/model"):
        asyncio.run(
            connectivity_smoke(
                tmp_path, smoke_config, {**smoke_prices, "model": "another-model"}, provider
            )
        )
    with pytest.raises(ValueError, match="budget"):
        asyncio.run(
            connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider, budget_usd=0)
        )
    assert provider.calls == []
    assert not (tmp_path / "provider_preflight/connectivity/event.json").exists()
    asyncio.run(connectivity_smoke(tmp_path, smoke_config, smoke_prices, provider))
    changed = smoke_config.model_copy(update={"temperature": 0.5})
    with pytest.raises(ValueError, match="another identity"):
        asyncio.run(connectivity_smoke(tmp_path, changed, smoke_prices, provider))
    assert len(provider.calls) == 1
