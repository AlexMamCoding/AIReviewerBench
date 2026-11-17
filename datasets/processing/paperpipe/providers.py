"""No browsing/tools. Explicit paid execution; immutable requests and outcomes."""

import os
import time
from pathlib import Path

import httpx

from .common import Rejected, canonical, digest, locked, now, read, write


class API:
    def __init__(
        self, config, root, execute=False, retry_unknown=False, transport=None, budget_root=None
    ):
        self.config, self.root = config, Path(root)
        self.execute, self.retry_unknown = execute, retry_unknown
        self.transport = transport
        self.budget_root = Path(budget_root or self.root)

    def call(self, role, context, system, fake_value=None):
        c = self.config
        if len(canonical(context)) > c.get("max_input_bytes", 250000):
            raise Rejected(
                "INPUT_TOO_LONG",
                "No silent truncation; increase budget/context or split the project explicitly",
            )
        payload = {
            "model": c["model"],
            "temperature": c.get("temperature", 0),
            "max_tokens": c.get("max_output_tokens", 8192),
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": canonical(context).decode()},
            ],
            "response_format": {"type": "json_object"},
            "tool_choice": "none",
        }
        if c.get("deepseek", False):
            payload["thinking"] = {"type": "disabled"}
        key = digest(canonical({"role": role, "provider": c, "request": payload}))
        folder = self.root / role / key
        folder.mkdir(parents=True, exist_ok=True)
        record = folder / "result.json"
        if record.exists():
            previous = read(record)
            if previous["status"] == "SUCCESS":
                return previous["parsed"]
            if previous["status"] in ("IN_FLIGHT", "UNKNOWN_OUTCOME") and not self.retry_unknown:
                raise Rejected(
                    "UNKNOWN_OUTCOME",
                    "Inspect API receipt; retry requires explicit --retry-unknown",
                )
            if previous["status"] == "INVALID_OUTPUT":
                raise Rejected(
                    "INVALID_API_OUTPUT",
                    "Saved invalid response; change the frozen plan in a new run",
                )
        write(folder / "request.json", payload)
        if c["kind"] == "fake":
            if fake_value is None:
                raise Rejected(
                    "FAKE_FIXTURE_REQUIRED", "Fake provider needs an explicit fixture value"
                )
            write(
                record, {"status": "SUCCESS", "parsed": fake_value, "fixture": True, "time": now()}
            )
            return fake_value
        if not self.execute:
            raise Rejected("API_EXECUTION_REQUIRED", "Real calls require --execute-api")
        if not os.environ.get(c.get("api_key_env", "DEEPSEEK_API_KEY")):
            raise Rejected("API_KEY_MISSING", "API key environment variable is empty")
        url = c["base_url"].rstrip("/") + "/chat/completions"
        if not url.startswith("https://"):
            raise Rejected("INVALID_API_URL", "HTTPS API endpoint required")
        # Persist reservation before send; an interrupted send is never silently duplicated.
        reservation = len(canonical(payload)) + c.get("max_output_tokens", 8192)
        attempt = {
            "status": "IN_FLIGHT",
            "time": now(),
            "paid_reservation": True,
            "reserved_tokens": reservation,
        }
        # Preserve all retries/unknown receipts instead of overwriting history.
        existing = len(list(folder.glob("attempt-*.json")))
        attempt_file = folder / f"attempt-{existing + 1:03d}.json"
        with locked(self.budget_root / ".api-budget.lock"):
            receipts = list(self.budget_root.rglob("attempt-*.json"))
            sent = sum(read(p).get("paid_reservation", False) for p in receipts)
            tokens = sum(read(p).get("reserved_tokens", 0) for p in receipts)
            if sent >= c.get("max_calls", 1000) or tokens + reservation > c.get(
                "max_reserved_tokens", 10000000
            ):
                raise Rejected(
                    "API_BUDGET_EXCEEDED", "Frozen run-wide call/token reservation limit reached"
                )
            write(attempt_file, attempt)
            write(record, attempt)
        if sent:
            time.sleep(c.get("interval_seconds", 1))
        try:
            with httpx.Client(
                timeout=c.get("timeout_seconds", 180),
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.post(
                    url,
                    json=payload,
                    headers={
                        "Authorization": "Bearer "
                        + os.environ[c.get("api_key_env", "DEEPSEEK_API_KEY")]
                    },
                )
            (folder / f"response-{existing + 1:03d}.txt").write_text(response.text)
            if response.status_code != 200:
                attempt.update(status="HTTP_ERROR", http_status=response.status_code)
                write(attempt_file, attempt)
                write(record, attempt)
                raise Rejected(
                    "API_HTTP_ERROR",
                    f"HTTP {response.status_code}; saved receipt, no automatic resend",
                )
            body = response.json()
            choice = body["choices"][0]
            if choice.get("finish_reason") != "stop" or choice["message"].get("tool_calls"):
                raise ValueError("Incomplete or tool-bearing response")
            import json

            parsed = json.loads(choice["message"]["content"])
            if not isinstance(parsed, dict):
                raise ValueError("Expected JSON object")
            # Observed provider envelope, not a semantic/schema repair. Raw
            # response stays unchanged and the exact removal is recorded.
            if parsed.get("type") == "json_object":
                parsed = {k: v for k, v in parsed.items() if k != "type"}
                attempt["removed_provider_metadata"] = {"type": "json_object"}
            attempt.update(
                status="SUCCESS",
                parsed=parsed,
                usage=body.get("usage"),
                returned_model=body.get("model"),
                system_fingerprint=body.get("system_fingerprint"),
            )
            if (
                c.get("expected_returned_model")
                and body.get("model") != c["expected_returned_model"]
            ):
                raise ValueError("Returned model differs from frozen expected model")
        except httpx.TransportError:
            attempt.update(status="UNKNOWN_OUTCOME")
            write(attempt_file, attempt)
            write(record, attempt)
            raise Rejected(
                "UNKNOWN_OUTCOME", "Transport failed; delivery/billing is unknown"
            ) from None
        except Rejected:
            raise
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            attempt.update(status="INVALID_OUTPUT")
            write(attempt_file, attempt)
            write(record, attempt)
            raise Rejected("INVALID_API_OUTPUT", str(exc)) from exc
        write(attempt_file, attempt)
        write(record, attempt)
        return attempt["parsed"]
