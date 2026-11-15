import pytest

from aireviewarena.adapters.config import Config, Provider
from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.application.planning import _capability, _pricing


@pytest.mark.parametrize(
    "url",
    [
        "/relative",
        "ftp://example.org",
        "https://user:secret@example.org",
        "https://example.org?secret=key",
        "https://example.org#fragment",
    ],
)
def test_provider_rejects_unsafe_endpoint_identity(url):
    with pytest.raises(ValueError):
        Provider(base_url=url)


def test_parameter_capabilities_do_not_silently_drop_options(prepared, monkeypatch):
    workspace, path = prepared
    config = Config.model_validate(read_json(path))
    capability = workspace / "capabilities.json"
    write_json(
        capability,
        {
            "model": "test",
            "verified": True,
            "as_of": "2026-11-15",
            "source_url": "https://api-docs.deepseek.com",
            "json_object": True,
            "tool_choice_none": True,
            "context_tokens": 65536,
            "max_output_tokens": 4096,
            "thinking_modes": ["disabled"],
            "expected_returned_model": "test",
        },
    )
    provider = Provider(
        kind="deepseek",
        model="test",
        model_snapshot="UNPINNED",
        capability_snapshot=str(capability),
    )
    changed = config.model_copy(update={"provider": provider})
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-fixture-secret")
    assert _capability(changed)["model"] == "test"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with pytest.raises(ValueError, match="environment"):
        _capability(changed)
    bad = provider.model_copy(update={"context_tokens": 1000000})
    with pytest.raises(ValueError, match="capabilities"):
        _capability(config.model_copy(update={"provider": bad}))
    with pytest.raises(ValueError):
        Provider(kind="deepseek", base_url="https://other.example")
    with pytest.raises(ValueError):
        Provider(thinking_mode="enabled", temperature=0)
    with pytest.raises(ValueError):
        Provider(kind="openai_compatible", thinking_mode="enabled", temperature=None)


def test_missing_prices_are_never_zero(prepared):
    _, path = prepared
    config = Config.model_validate(read_json(path))
    from pathlib import Path

    prices = Path(config.execution.pricing_snapshot)
    data = read_json(prices)
    for change in (
        {"input_per_million": None},
        {"output_per_million": -1},
        {"model": "different"},
        {"currency": "EUR"},
    ):
        write_json(prices, {**data, **change})
        with pytest.raises(ValueError):
            _pricing(config)
