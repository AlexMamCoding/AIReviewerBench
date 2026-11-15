import asyncio
import uuid
from dataclasses import asdict

from aireviewarena.adapters.providers.openai_compatible import ProviderError
from aireviewarena.adapters.review_output import unwrap_response
from aireviewarena.adapters.storage.filesystem import atomic_write, write_json
from aireviewarena.application.execution import response_cost
from aireviewarena.application.planning import estimate_reservation, make_request, plan, prepare
from aireviewarena.bootstrap import make_provider
from aireviewarena.domain.rubric import rating_number
from aireviewarena.domain.screening import parse_prediction


def preflight(workspace, config_path, paid_smoke=False):
    summary = plan(workspace, config_path, dry_run=True)
    summary.update({"preflight": "passed", "provider_called": False})
    if not paid_smoke:
        return summary
    config, rubric, capabilities, pricing, _, public, prompts = prepare(workspace, config_path)
    request = make_request("probe", prompts["probe"], public, title="Synthetic connectivity test")
    reservation = estimate_reservation(request, config, pricing)
    if reservation > config.execution.total_budget_usd:
        raise ValueError("Smoke request exceeds configured budget")
    directory = workspace / "preflight" / ("smoke-" + uuid.uuid4().hex)
    event = {"status": "running", "reserved_usd": reservation, "cost_usd": None}
    write_json(directory / "request.json", asdict(request))
    write_json(directory / "event.json", event)
    try:
        response = asyncio.run(make_provider(config.provider).complete(request))
    except ProviderError as error:
        event.update(
            {
                "status": "unknown_outcome" if error.delivery_unknown else "failed",
                "cost_usd": None,
                "reason": str(error),
            }
        )
        write_json(directory / "event.json", event)
        raise ValueError(f"Smoke request failed; audit record: {directory}") from error
    atomic_write(directory / "raw_response.json", response.raw_json.encode())
    cost, usage = response_cost(response.raw_json, pricing)
    event.update({"status": "completed", "cost_usd": cost, "usage": usage})
    try:
        text, data = unwrap_response(response.raw_json)
        if data.get("model") != capabilities["expected_returned_model"]:
            raise ValueError("Smoke response model differs from capability snapshot")
        values = [rating_number(v) for v in rubric["rating_allowed_values"]]
        parse_prediction(text, min(values), max(values))
    except (ValueError, KeyError, TypeError) as error:
        event.update({"status": "invalid_output", "reason": str(error)})
        write_json(directory / "event.json", event)
        raise ValueError(f"Smoke response failed validation; audit record: {directory}") from error
    write_json(directory / "event.json", event)
    summary.update({"provider_called": True, "smoke_artifacts": str(directory), "cost_usd": cost})
    return summary
