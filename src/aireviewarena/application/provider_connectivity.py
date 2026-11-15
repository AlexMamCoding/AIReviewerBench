"""One synthetic connectivity call, independent of manuscript experiment gates."""

import datetime as dt
import fcntl
import json
import os
import time
from dataclasses import asdict

from aireviewarena.adapters.config import Pricing
from aireviewarena.adapters.providers.openai_compatible import ProviderError
from aireviewarena.adapters.review_output import unwrap_response
from aireviewarena.adapters.storage.filesystem import atomic_write, digest, read_json, write_json
from aireviewarena.application.execution import response_cost
from aireviewarena.domain.models import ModelRequest


def _connectivity_request():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["status"],
        "properties": {"status": {"const": "ok"}},
    }
    return ModelRequest(
        "connectivity",
        (
            (
                "system",
                "This is a synthetic API connectivity check. Do not use tools. Return JSON only.",
            ),
            ("user", 'Return exactly {"status":"ok"}.'),
        ),
        json.dumps(schema, sort_keys=True),
    )


async def connectivity_smoke(workspace, config, pricing, provider, budget_usd=20):
    """A single campaign slot is reused, including failure and unknown outcomes."""
    Pricing.model_validate(pricing)
    if pricing["model"] != config.model:
        raise ValueError("Connectivity price/model mismatch")
    directory = workspace / "provider_preflight" / "connectivity"
    directory.mkdir(parents=True, exist_ok=True)
    request = _connectivity_request()
    identity = digest({"request": asdict(request), "provider": config.model_dump(mode="json")})
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = directory / "event.json"
        if path.exists():
            previous = read_json(path)
            if previous["identity"] != identity:
                raise ValueError("Single approved connectivity slot already has another identity")
            if previous["status"] == "running":
                previous["status"] = "unknown_outcome"
                write_json(path, previous)
            return {**previous, "reused": True}
        event = _begin_connectivity(directory, config, request, pricing, identity, budget_usd)
        return await _send_connectivity(directory, config, request, pricing, provider, event)


def _begin_connectivity(directory, config, request, pricing, identity, budget_usd):
    byte_bound = len(json.dumps(asdict(request)).encode()) + 256
    reserved = (
        byte_bound * float(pricing["input_per_million"])
        + config.max_output_tokens * float(pricing["output_per_million"])
    ) / 1_000_000
    if reserved > budget_usd:
        raise ValueError("Connectivity reservation exceeds authorized campaign budget")
    event = {
        "identity": identity,
        "kind": "synthetic_connectivity",
        "status": "running",
        "model": config.model,
        "started_at": dt.datetime.now(dt.UTC).isoformat(),
        "reserved_usd": reserved,
        "estimated_cost_usd": None,
        "budget_committed_usd": reserved,
        "reused": False,
        "pricing": pricing,
        "cost_basis": "estimate from frozen rates, not a billing receipt",
    }
    write_json(directory / "request.json", asdict(request))
    write_json(directory / "provider_config.json", config.model_dump(mode="json"))
    write_json(directory / "event.json", event)
    return event


async def _send_connectivity(directory, config, request, pricing, provider, event):
    started = time.monotonic()
    try:
        response = await provider.complete(request)
    except ProviderError as error:
        event.update(
            status="unknown_outcome" if error.delivery_unknown else "failed",
            reason=_redact(str(error), config),
            http_status=error.status_code,
        )
        if error.raw_body:
            atomic_write(directory / "raw_error.txt", _redact(error.raw_body, config).encode())
    except Exception as error:
        event.update(status="unknown_outcome", reason=type(error).__name__)
    else:
        raw = _redact(response.raw_json, config)
        atomic_write(directory / "raw_response.json", raw.encode())
        cost, usage = response_cost(raw, pricing)
        event.update(
            estimated_cost_usd=cost,
            usage=usage,
            http_status=response.status_code,
            budget_committed_usd=cost if cost is not None else event["reserved_usd"],
            provider_request_id=_redact(response.request_id, config)
            if response.request_id
            else None,
        )
        _validate_connectivity(raw, config.model, event)
    event.update(
        latency_seconds=time.monotonic() - started, finished_at=dt.datetime.now(dt.UTC).isoformat()
    )
    write_json(directory / "event.json", event)
    return event


def _validate_connectivity(raw, requested_model, event):
    try:
        content, data = unwrap_response(raw)
        event["model_returned_id"] = data.get("model")
        if data.get("model") != requested_model or json.loads(content) != {"status": "ok"}:
            raise ValueError("Connectivity output/model mismatch")
        event["status"] = "succeeded"
    except (ValueError, KeyError, TypeError) as error:
        event.update(status="invalid_output", reason=str(error))


def _redact(text, config):
    credential = os.environ.get(config.api_key_env)
    return text.replace(credential, "[REDACTED]") if credential else text
