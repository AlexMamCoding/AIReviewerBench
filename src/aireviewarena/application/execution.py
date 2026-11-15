import asyncio
import datetime as dt
import fcntl
import json
import re
import time
import uuid
from dataclasses import asdict
from decimal import Decimal
from typing import TypeGuard

from aireviewarena.adapters.providers.openai_compatible import ProviderError
from aireviewarena.adapters.review_output import parse_review, unwrap_response
from aireviewarena.adapters.storage.filesystem import atomic_write, write_json
from aireviewarena.adapters.storage.sqlite import decoded_result, run_database
from aireviewarena.application.planning import (
    estimate_reservation,
    load_plan,
    load_request,
    task_identity,
)
from aireviewarena.bootstrap import make_provider
from aireviewarena.domain.models import ProbePrediction
from aireviewarena.domain.rubric import rating_number
from aireviewarena.domain.screening import parse_prediction, title_gate


def execute(workspace, run_id, probe_only=False, retry_unknown=False, provider=None):
    root, plan, config = load_plan(workspace, run_id)
    with (root / ".coordinator.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another coordinator is executing this run") from error
        with run_database(root / "tasks.sqlite") as db:
            coordinator = Coordinator(
                root, plan, config, db, provider or make_provider(config.provider)
            )
            coordinator.recover(retry_unknown)
            asyncio.run(coordinator.run(probe_only))
            return {
                "run_id": run_id,
                "statuses": db.counts(),
                "gates": db.gates(),
                "budget_committed_usd": db.committed_budget(),
            }


class Coordinator:
    def __init__(self, root, plan, config, db, provider):
        self.root, self.plan, self.config = root, plan, config
        self.db, self.provider = db, provider
        self.last_start = 0.0
        self.rate_lock = asyncio.Lock()

    def recover(self, retry_unknown):
        task_map = {t["task_id"]: t for t in self.db.tasks()}
        for attempt in self.db.attempts():
            if attempt["status"] == "running":
                self._recover_attempt(attempt, task_map[attempt["task_id"]])
        if retry_unknown:
            for task in self.db.tasks():
                if task["status"] == "unknown_outcome":
                    self.db.status(
                        task["task_id"], "planned", reason="Explicit retry of unknown outcome"
                    )

    def _recover_attempt(self, attempt, task):
        directory = self.root / "attempts" / attempt["attempt_id"]
        raw = directory / "raw_response.json"
        event = json.loads(attempt["event"])
        if raw.exists():
            self._finalize(
                task,
                attempt["attempt_id"],
                raw.read_text(encoding="utf-8"),
                attempt["reserved_usd"],
                event,
            )
            return
        event.update(
            {
                "status": "unknown_outcome",
                "cost_usd": None,
                "reason": "Request may have reached provider before interruption",
            }
        )
        write_json(directory / "event.json", event)
        self.db.attempt(
            attempt["attempt_id"],
            task["task_id"],
            "unknown_outcome",
            attempt["reserved_usd"],
            None,
            event,
        )
        self.db.status(task["task_id"], "unknown_outcome", reason=event["reason"])

    async def run(self, probe_only):
        await self._batch(self.db.tasks("probe"))
        self._apply_gates()
        if not probe_only:
            await self._batch(self.db.tasks("review"))

    def _apply_gates(self):
        tasks = {t["task_id"]: t for t in self.db.tasks("probe")}
        for paper in self.plan["papers"]:
            task = tasks[paper["probe_task_id"]]
            if task["status"] in {"planned", "running", "budget_blocked", "unknown_outcome"}:
                continue
            result = decoded_result(task)
            if task["status"] == "succeeded" and result is not None:
                raw_value = result["predicted_mean_rating"]
                prediction = ProbePrediction(
                    Decimal(raw_value) if raw_value is not None else None,
                    result["abstain"],
                    result["basis"],
                )
                ratings = tuple(Decimal(str(r)) for r in paper["reference"]["ratings"])
                decision = title_gate(prediction, ratings)
            else:
                decision = "title_probe_indeterminate"
            self.db.gate(paper["paper_id"], decision)
            if decision != "title_probe_unflagged":
                self._exclude_paper(paper["paper_id"], decision)

    def _exclude_paper(self, paper_id, decision):
        for task in self.db.tasks("review"):
            if task["paper_id"] == paper_id and task["status"] in {"planned", "budget_blocked"}:
                self.db.status(task["task_id"], "screened_out", reason=decision)

    async def _batch(self, tasks):
        eligible = [t for t in tasks if t["status"] in {"planned", "budget_blocked"}]
        if tasks and tasks[0]["kind"] == "review":
            gates = self.db.gates()
            eligible = [t for t in eligible if gates.get(t["paper_id"]) == "title_probe_unflagged"]
        for start in range(0, len(eligible), self.config.review.concurrency):
            batch = eligible[start : start + self.config.review.concurrency]
            await asyncio.gather(*(self._execute_task(task) for task in batch))

    async def _execute_task(self, task):
        request = load_request(self.root, task["task_id"])
        if task_identity(request, self.config, task["replicate"]) != task["task_id"]:
            raise ValueError("Saved request no longer matches its frozen task identity")
        already = sum(a["task_id"] == task["task_id"] for a in self.db.attempts())
        for attempt_number in range(already, self.config.execution.max_attempts):
            await self._rate_limit()
            reserved = estimate_reservation(request, self.config, self.plan["pricing"])
            if self.db.committed_budget() + reserved > self.config.execution.total_budget_usd:
                self.db.status(
                    task["task_id"],
                    "budget_blocked",
                    reason="Insufficient conservative reservation",
                )
                return
            attempt_id, event = self._begin(task, request, reserved)
            started = time.monotonic()
            try:
                response = await self.provider.complete(request)
            except ProviderError as error:
                if error.delivery_unknown:
                    event.update(
                        {
                            "delivery_unknown": True,
                            "error": str(error),
                            "latency_seconds": time.monotonic() - started,
                        }
                    )
                    self._unknown(task, attempt_id, reserved, event, error)
                    return
                self._error(task, attempt_id, reserved, event, error, started)
                if not error.transient or attempt_number + 1 >= self.config.execution.max_attempts:
                    return
                self.db.status(
                    task["task_id"], "planned", reason="Transient failure awaiting retry"
                )
                await asyncio.sleep(
                    min(30, self.config.execution.retry_base_seconds * 2**attempt_number)
                )
                continue
            except Exception as error:
                self._unknown(task, attempt_id, reserved, event, error)
                return
            event.update(
                {
                    "latency_seconds": time.monotonic() - started,
                    "provider_request_id": response.request_id,
                    "http_status": response.status_code,
                }
            )
            atomic_write(
                self.root / "attempts" / attempt_id / "raw_response.json",
                response.raw_json.encode("utf-8"),
            )
            self._finalize(task, attempt_id, response.raw_json, reserved, event)
            return
        self.db.status(task["task_id"], "failed", reason="Maximum attempts exhausted")

    async def _rate_limit(self):
        async with self.rate_lock:
            if self.config.provider.kind != "fake":
                delay = max(
                    0,
                    60 / self.config.execution.requests_per_minute
                    - (time.monotonic() - self.last_start),
                )
                await asyncio.sleep(delay)
            self.last_start = time.monotonic()

    def _begin(self, task, request, reserved):
        attempt_id = "attempt-" + uuid.uuid4().hex
        directory = self.root / "attempts" / attempt_id
        event = {
            "attempt_id": attempt_id,
            "task_id": task["task_id"],
            "status": "running",
            "started_at": dt.datetime.now(dt.UTC).isoformat(),
            "reserved_usd": reserved,
            "cost_usd": None,
            "usage": None,
        }
        write_json(directory / "request.json", asdict(request))
        write_json(directory / "event.json", event)
        self.db.attempt(attempt_id, task["task_id"], "running", reserved, None, event)
        self.db.status(task["task_id"], "running")
        return attempt_id, event

    def _finalize(self, task, attempt_id, raw, reserved, event):
        result, reason = None, None
        cost, usage = response_cost(raw, self.plan["pricing"])
        event.update({"cost_usd": cost, "usage": usage})
        try:
            text, data = unwrap_response(raw)
            event["model_returned_id"] = data.get("model")
            if data.get("model") != self.plan["capabilities"]["expected_returned_model"]:
                raise ValueError("protocol_violation: model version drift")
            result = self._parse(task, text)
            status = "succeeded"
        except (ValueError, KeyError, TypeError, IndexError) as error:
            reason = str(error)
            status = "protocol_violation" if "protocol_violation" in reason else "invalid_output"
        event.update(
            {"status": status, "reason": reason, "finished_at": dt.datetime.now(dt.UTC).isoformat()}
        )
        write_json(self.root / "attempts" / attempt_id / "event.json", event)
        self.db.attempt(attempt_id, task["task_id"], status, reserved, cost, event)
        self.db.status(task["task_id"], status, result=result, reason=reason)
        if result is not None:
            write_json(self.root / "results" / f"{task['task_id']}.json", result)

    def _parse(self, task, text):
        if task["kind"] == "probe":
            values = [rating_number(v) for v in self.plan["rubric"]["rating_allowed_values"]]
            return asdict(parse_prediction(text, min(values), max(values)))
        request = load_request(self.root, task["task_id"])
        block_ids = re.findall(r"^\[(b-[\w-]+)\]", request.messages[-1][1], re.M)
        return parse_review(text, json.loads(request.output_schema_json), block_ids)

    def _error(self, task, attempt_id, reserved, event, error, started):
        event.update(
            {
                "status": "failed",
                "error": str(error),
                "transient": error.transient,
                "http_status": error.status_code,
                "latency_seconds": time.monotonic() - started,
            }
        )
        if error.raw_body is not None:
            atomic_write(
                self.root / "attempts" / attempt_id / "raw_error.txt", error.raw_body.encode()
            )
        write_json(self.root / "attempts" / attempt_id / "event.json", event)
        self.db.attempt(attempt_id, task["task_id"], "failed", reserved, None, event)
        self.db.status(task["task_id"], "failed", reason=str(error))

    def _unknown(self, task, attempt_id, reserved, event, error):
        event.update(
            {"status": "unknown_outcome", "error_type": type(error).__name__, "cost_usd": None}
        )
        write_json(self.root / "attempts" / attempt_id / "event.json", event)
        self.db.attempt(attempt_id, task["task_id"], "unknown_outcome", reserved, None, event)
        self.db.status(task["task_id"], "unknown_outcome", reason=type(error).__name__)


def response_cost(raw, pricing):
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None, None
        usage = data.get("usage")
        if not isinstance(usage, dict):
            return None, usage
        counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
        if not _valid_usage(counts):
            return None, usage
        prompt, completion = counts
        # The uncached rate is conservative when the provider omits cache accounting.
        cost = (
            prompt * float(pricing["input_per_million"])
            + completion * float(pricing["output_per_million"])
        ) / 1_000_000
        if "cached_input_per_million" in pricing and "prompt_cache_hit_tokens" in usage:
            hits = usage["prompt_cache_hit_tokens"]
            if type(hits) is not int or not 0 <= hits <= prompt:
                return None, usage
            cost -= (
                hits
                * (float(pricing["input_per_million"]) - float(pricing["cached_input_per_million"]))
                / 1_000_000
            )
        return cost, usage
    except (ValueError, TypeError, KeyError):
        return None, None


def _valid_usage(counts: tuple[object, object]) -> TypeGuard[tuple[int, int]]:
    prompt, completion = counts
    return type(prompt) is int and type(completion) is int and min(prompt, completion) >= 0
