import asyncio
import json

import pytest
from conftest import update_config

from aireviewarena.adapters.providers.fake import FakeProvider
from aireviewarena.adapters.providers.openai_compatible import ProviderError
from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.adapters.storage.sqlite import run_database
from aireviewarena.application.analyze import analyze
from aireviewarena.application.execution import execute
from aireviewarena.application.planning import load_request, plan
from aireviewarena.domain.models import RawProviderResponse


def task_rows(workspace, run_id):
    with run_database(workspace / "runs" / run_id / "tasks.sqlite") as db:
        return db.tasks(), db.attempts()


def test_title_match_cannot_be_bypassed_by_run(prepared):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider(prediction=6.3)
    result = execute(workspace, run_id, provider=provider)
    assert len(provider.calls) == 1
    assert result["statuses"] == {"succeeded": 1, "screened_out": 21}
    assert result["gates"] == {"synthetic001": "title_match_excluded"}
    execute(workspace, run_id, provider=provider)
    assert len(provider.calls) == 1


@pytest.mark.parametrize("prediction", [None, 99])
def test_indeterminate_excludes_without_calling_review(prepared, prediction):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider(prediction=prediction)
    result = execute(workspace, run_id, provider=provider)
    assert len(provider.calls) == 1
    assert result["gates"]["synthetic001"] == "title_probe_indeterminate"


def test_context_overflow_excludes_entire_paper(prepared):
    workspace, path = prepared
    update_config(path, "provider", context_tokens=4500)
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider()
    assert execute(workspace, run_id, provider=provider)["statuses"] == {"context_exceeded": 22}
    assert provider.calls == []


def test_budget_reservation_prevents_calls(prepared):
    workspace, path = prepared
    pricing_path = read_json(path)["execution"]["pricing_snapshot"]
    pricing = read_json(__import__("pathlib").Path(pricing_path))
    pricing.update(input_per_million=100, output_per_million=100)
    write_json(__import__("pathlib").Path(pricing_path), pricing)
    update_config(path, "execution", total_budget_usd=0.01)
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider()
    result = execute(workspace, run_id, provider=provider)
    assert result["statuses"] == {"budget_blocked": 1, "planned": 21}
    assert provider.calls == []


@pytest.mark.parametrize(
    "status,transient,expected", [(429, True, 2), (500, True, 2), (401, False, 1)]
)
def test_transient_only_retries_are_recorded(prepared, status, transient, expected):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider(responses=(ProviderError("HTTP failure", transient, status),))
    execute(workspace, run_id, probe_only=True, provider=provider)
    _, attempts = task_rows(workspace, run_id)
    assert len(provider.calls) == expected
    assert len(attempts) == expected
    assert attempts[0]["cost_usd"] is None
    assert attempts[0]["status"] == "failed"


def test_crash_is_unknown_and_explicit_retry_keeps_cost_record(prepared):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider(responses=(SystemExit("simulated process crash"),))
    with pytest.raises(SystemExit):
        execute(workspace, run_id, probe_only=True, provider=provider)
    paused = execute(workspace, run_id, probe_only=True, provider=provider)
    assert paused["statuses"]["unknown_outcome"] == 1
    assert len(provider.calls) == 1
    result = execute(workspace, run_id, probe_only=True, retry_unknown=True, provider=provider)
    assert result["statuses"]["succeeded"] == 1
    assert len(provider.calls) == 2
    _, attempts = task_rows(workspace, run_id)
    assert attempts[0]["status"] == "unknown_outcome"


@pytest.mark.parametrize("transient", [False, True])
def test_unknown_delivery_pauses_and_preserves_reservation_until_explicit_retry(
    prepared, transient
):
    workspace, path = prepared
    pricing_path = __import__("pathlib").Path(read_json(path)["execution"]["pricing_snapshot"])
    pricing = read_json(pricing_path)
    pricing.update(input_per_million=1, output_per_million=1)
    write_json(pricing_path, pricing)
    run_id = plan(workspace, path)["run_id"]
    provider = FakeProvider(
        responses=(ProviderError("ReadTimeout", transient=transient, delivery_unknown=True),)
    )
    result = execute(workspace, run_id, provider=provider)
    assert result["statuses"] == {"unknown_outcome": 1, "planned": 21}
    assert result["gates"] == {}
    assert len(provider.calls) == 1
    tasks, attempts = task_rows(workspace, run_id)
    assert tasks[0]["status"] == attempts[0]["status"] == "unknown_outcome"
    assert attempts[0]["cost_usd"] is None
    assert attempts[0]["reserved_usd"] > 0
    assert result["budget_committed_usd"] == attempts[0]["reserved_usd"]
    event = json.loads(attempts[0]["event"])
    assert event["delivery_unknown"] is True
    assert event["error"] == "ReadTimeout"

    execute(workspace, run_id, provider=provider)
    assert len(provider.calls) == 1
    resumed = execute(workspace, run_id, probe_only=True, retry_unknown=True, provider=provider)
    assert resumed["statuses"] == {"succeeded": 1, "planned": 21}
    assert len(provider.calls) == 2
    _, attempts = task_rows(workspace, run_id)
    assert len(attempts) == 2
    assert attempts[0]["status"] == "unknown_outcome"
    assert resumed["budget_committed_usd"] >= attempts[0]["reserved_usd"]


def test_saved_response_recovers_without_second_call(prepared):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    root = workspace / "runs" / run_id
    tasks, _ = task_rows(workspace, run_id)
    task = tasks[0]
    request = load_request(root, task["task_id"])
    provider = FakeProvider()
    response = asyncio.run(provider.complete(request))
    (root / "attempts" / "interrupted").mkdir(parents=True)
    (root / "attempts" / "interrupted" / "raw_response.json").write_text(response.raw_json)
    with run_database(root / "tasks.sqlite") as db:
        db.status(task["task_id"], "running")
        db.attempt("interrupted", task["task_id"], "running", 0, None, {})
    execute(workspace, run_id, probe_only=True, provider=provider)
    assert len(provider.calls) == 1
    assert task_rows(workspace, run_id)[0][0]["status"] == "succeeded"


def test_plan_is_frozen_and_dry_run_is_read_only(prepared):
    workspace, path = prepared
    assert plan(workspace, path, dry_run=True)["review_calls_upper_bound"] == 21
    assert not (workspace / "runs").exists()
    run_id = plan(workspace, path)["run_id"]
    frozen = read_json(workspace / "runs" / run_id / "run_plan.json")
    assert len({t["task_id"] for t in frozen["tasks"]}) == 22
    update_config(path, "provider", model="changed-after-freeze")
    assert execute(workspace, run_id)["statuses"] == {"succeeded": 22}


def test_concurrency_changes_neither_task_set_nor_paired_report(prepared):
    workspace, path = prepared
    update_config(path, "review", concurrency=1)
    first = plan(workspace, path)["run_id"]
    execute(workspace, first)
    update_config(path, "review", concurrency=4)
    second = plan(workspace, path)["run_id"]
    execute(workspace, second)
    a, _ = task_rows(workspace, first)
    b, _ = task_rows(workspace, second)
    assert {t["task_id"] for t in a} == {t["task_id"] for t in b}
    assert analyze(workspace, first)["effects"] == analyze(workspace, second)["effects"]


def test_invalid_rating_and_external_tool_calls_are_not_accepted(prepared):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    execute(workspace, run_id, probe_only=True)
    tasks, _ = task_rows(workspace, run_id)
    review = next(t for t in tasks if t["kind"] == "review")
    request = load_request(workspace / "runs" / run_id, review["task_id"])
    good = asyncio.run(FakeProvider().complete(request))
    invalid = json.loads(good.raw_json)
    content = json.loads(invalid["choices"][0]["message"]["content"])
    content["official_fields"]["rating"] = 7
    invalid["choices"][0]["message"]["content"] = json.dumps(content)
    tool = json.loads(good.raw_json)
    tool["choices"][0]["message"]["server_tool_calls"] = [{"type": "deepseek_web_search"}]
    provider = FakeProvider(
        responses=(RawProviderResponse(json.dumps(invalid)), RawProviderResponse(json.dumps(tool)))
    )
    result = execute(workspace, run_id, provider=provider)
    assert result["statuses"]["invalid_output"] == 1
    assert result["statuses"]["protocol_violation"] == 1
    report = analyze(workspace, run_id)
    assert any(e["n_papers"] == 0 for e in report["effects"].values())
