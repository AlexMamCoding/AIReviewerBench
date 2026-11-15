import json
from pathlib import Path

import pytest
from conftest import update_config

from aireviewarena.adapters.providers.fake import FakeProvider
from aireviewarena.adapters.storage.filesystem import canonical, get_document, read_json, write_json
from aireviewarena.application.execution import execute
from aireviewarena.application.planning import load_request, plan


def test_score_only_plan_keeps_paired_replicates_and_executes_in_fresh_contexts(prepared):
    workspace, config_path = prepared
    default_run = plan(workspace, config_path)["run_id"]
    default_root = workspace / "runs" / default_run
    default_plan = read_json(default_root / "run_plan.json")
    update_config(
        config_path,
        "review",
        output_mode="score_only",
        prompt=str(Path("prompts/score_only_v1.txt").resolve()),
    )
    run_id = plan(workspace, config_path)["run_id"]
    root = workspace / "runs" / run_id
    frozen = read_json(root / "run_plan.json")
    tasks = frozen["tasks"]
    reviews = [task for task in tasks if task["kind"] == "review"]
    assert len(tasks) == 22
    assert len(reviews) == 21
    conditions = {"V00", "V10", "V01", "V11", "E01", "E11", "L00"}
    assert {(task["condition"], task["replicate"]) for task in reviews} == {
        (condition, replicate) for condition in conditions for replicate in range(3)
    }
    assert [task["task_id"] for task in tasks if task["kind"] == "probe"] == [
        task["task_id"] for task in default_plan["tasks"] if task["kind"] == "probe"
    ]
    default_requests = {
        task["task_id"] for task in default_plan["tasks"] if task["kind"] == "review"
    }
    assert default_requests.isdisjoint(task["task_id"] for task in reviews)
    assert frozen["prompts"]["review"] == Path("prompts/score_only_v1.txt").read_text()
    assert frozen["public_rubric"] == default_plan["public_rubric"]
    for task in reviews:
        request = load_request(root, task["task_id"])
        official = json.loads(request.output_schema_json)["properties"]["official_fields"]
        assert set(official["properties"]) == {"rating", "confidence"}
        document_key = frozen["papers"][0]["variants"]["conditions"][task["condition"]]
        document = get_document(workspace, document_key)
        assert request.messages == (
            (
                "system",
                frozen["prompts"]["review"]
                + "\nRubric:\n"
                + canonical(frozen["public_rubric"])
                + "\nJSON schema:\n"
                + request.output_schema_json,
            ),
            ("user", "<manuscript>\n" + document.visible() + "\n</manuscript>"),
        )
    provider = FakeProvider()
    assert execute(workspace, run_id, provider=provider)["statuses"] == {"succeeded": 22}
    assert len(provider.calls) == 22
    assert len({id(request.messages) for request in provider.calls}) == 22
    for task in reviews:
        result = read_json(root / "results" / f"{task['task_id']}.json")
        assert set(result) == {"official_fields", "concerns"}
        assert result == {"official_fields": {"rating": 6, "confidence": 3}, "concerns": []}


@pytest.mark.parametrize("legacy_index", [False, True])
def test_plan_rejects_packaging_policy_that_differs_from_built_variants(prepared, legacy_index):
    workspace, config_path = prepared
    if legacy_index:
        path = workspace / "private_labels" / "synthetic001" / "variants.json"
        index = read_json(path)
        del index["packaging_policy"]
        write_json(path, index)
    update_config(config_path, "experiment", protocol_version="synthetic-evidence-v1")
    update_config(
        config_path,
        "variants",
        packaging_policy="synthetic_evidence",
        supplementary_evidence_labels=str(workspace / "private_provenance.json"),
    )
    with pytest.raises(ValueError, match="packaging policy"):
        plan(workspace, config_path, dry_run=True)
    assert not (workspace / "runs").exists()
