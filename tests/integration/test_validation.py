from pathlib import Path

import pytest

from aireviewarena.adapters.config import load_config
from aireviewarena.adapters.storage.filesystem import get_document, read_json, write_json
from aireviewarena.application.build_variants import build_variants, validate_variants
from aireviewarena.application.execution import execute
from aireviewarena.application.planning import plan
from aireviewarena.application.preflight import preflight


def test_missing_or_stale_approval_stops_planning(prepared):
    workspace, path = prepared
    approval = workspace / "private_labels/synthetic001/human_validation.json"
    saved = read_json(approval)
    approval.unlink()
    with pytest.raises(FileNotFoundError):
        plan(workspace, path)
    saved["variant_hashes"]["V11"] = "incorrect"
    write_json(approval, saved)
    with pytest.raises(ValueError, match="Approval"):
        plan(workspace, path)


def test_composition_tampering_and_invisible_gold_are_rejected(prepared):
    workspace, path = prepared
    index_path = workspace / "private_labels/synthetic001/variants.json"
    saved = read_json(index_path)
    saved["conditions"]["V11"] = saved["conditions"]["V10"]
    write_json(index_path, saved)
    with pytest.raises(ValueError, match="recomposition"):
        validate_variants(workspace, "synthetic001")
    policy_path = Path(read_json(path)["variants"]["error_policy"])
    policy = read_json(policy_path)
    issue = policy["papers"]["synthetic001"]["gold_issues"][0]
    issue["evidence_blocks"] = ["figure-only-not-visible"]
    write_json(policy_path, policy)
    with pytest.raises(ValueError, match="not visible"):
        build_variants(workspace, "synthetic001", load_config(path))


def test_modified_request_fails_before_provider_call(prepared):
    workspace, path = prepared
    run_id = plan(workspace, path)["run_id"]
    requests = workspace / "runs" / run_id / "requests"
    frozen = read_json(workspace / "runs" / run_id / "run_plan.json")
    probe_id = frozen["papers"][0]["probe_task_id"]
    request_path = requests / (probe_id + ".json")
    data = read_json(request_path)
    data["messages"][-1][-1] += " secret appended after planning"
    write_json(request_path, data)
    with pytest.raises(ValueError, match="task identity"):
        execute(workspace, run_id)


def test_preflight_is_free_and_reports_approximate_length(prepared):
    workspace, path = prepared
    result = preflight(workspace, path)
    assert result["provider_called"] is False
    assert result["preflight"] == "passed"
    assert not (workspace / "runs").exists()
    assert not (workspace / "preflight").exists()


def test_explicit_smoke_preserves_usage_and_rejects_invalid_response(prepared, monkeypatch):
    workspace, path = prepared
    result = preflight(workspace, path, paid_smoke=True)
    event = read_json(Path(result["smoke_artifacts"]) / "event.json")
    assert result["provider_called"] is True and result["cost_usd"] == 0
    assert event["usage"]["prompt_tokens"] == 100
    from aireviewarena.adapters.providers.fake import FakeProvider
    from aireviewarena.application import preflight as module

    monkeypatch.setattr(module, "make_provider", lambda _: FakeProvider(prediction=99))
    with pytest.raises(ValueError, match="validation"):
        preflight(workspace, path, paid_smoke=True)


def test_paid_preflight_retains_unknown_delivery_state(prepared, monkeypatch):
    from aireviewarena.adapters.providers.openai_compatible import ProviderError
    from aireviewarena.application import preflight as module

    workspace, path = prepared

    class LostResponse:
        async def complete(self, request):
            raise ProviderError("read timeout", delivery_unknown=True)

    monkeypatch.setattr(module, "make_provider", lambda _: LostResponse())
    with pytest.raises(ValueError, match="Smoke request failed"):
        preflight(workspace, path, paid_smoke=True)
    events = [read_json(p) for p in (workspace / "preflight").glob("*/event.json")]
    assert events[0]["status"] == "unknown_outcome"
    assert events[0]["cost_usd"] is None


def test_documents_contain_title_but_not_private_paths(prepared):
    workspace, _ = prepared
    manifest = read_json(workspace / "papers/synthetic001/manifest.json")
    doc = get_document(workspace, manifest["document_hash"])
    assert doc.blocks[0].kind == "title"
    assert doc.title in doc.visible()


@pytest.mark.parametrize(
    "rule,operands", [("difference", [70, 68]), ("ratio_percent", [70, 72]), ("equality", [70])]
)
def test_error_rules_are_recomputed_before_review(prepared, rule, operands):
    workspace, path = prepared
    config = load_config(path)
    policy_path = Path(config.variants.error_policy)
    data = read_json(policy_path)
    issue = data["papers"]["synthetic001"]["gold_issues"][0]
    issue.update(rule=rule, operands=operands)
    write_json(policy_path, data)
    assert build_variants(workspace, "synthetic001", config)["human"] == "pending"
