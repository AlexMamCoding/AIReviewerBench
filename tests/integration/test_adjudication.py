import copy

import pytest

from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.application.analyze import analyze, annotate_detection
from aireviewarena.application.execution import execute
from aireviewarena.application.export import export_benchmark
from aireviewarena.application.planning import plan


def annotations_for(plan):
    annotations = []
    for task in plan["tasks"]:
        if task["kind"] != "review":
            continue
        condition = task["condition"]
        is_error = condition in {"E01", "E11"}
        annotations.append(
            {
                "task_id": task["task_id"],
                "error_id": "synthetic_mean_conflict" if is_error else None,
                "semantic_detection": is_error,
                "grounded_detection": condition == "E01",
                "false_alarm": False,
                "unsupported_allegation": False,
                "negative_opportunities": 1,
                "false_positive_opportunities": 0,
                "annotators": ["a", "b"],
                "adjudicator": "c",
                "rationale": "Synthetic annotation fixture for software verification.",
            }
        )
    return annotations


def test_human_annotations_produce_paper_masking_and_explicit_denominators(prepared):
    workspace, config = prepared
    run_id = plan(workspace, config)["run_id"]
    execute(workspace, run_id)
    root = workspace / "runs" / run_id
    frozen = read_json(root / "run_plan.json")
    path = workspace / "annotations.json"
    records = annotations_for(frozen)
    write_json(path, {"annotations": records})
    annotate_detection(workspace, run_id, path)
    analyze(workspace, run_id)
    detection = read_json(root / "reports/analysis.json")["detection"]
    assert detection["status"] == "adjudicated"
    assert detection["masking_drop"]["estimate"] == 1
    assert detection["masking_drop"]["n_papers"] == 1
    assert detection["conditions"]["E11"]["semantic_recall"] == 1
    assert detection["conditions"]["E11"]["grounded_recall"] == 0
    assert detection["false_alarm_review_denominator"] == 21
    export_benchmark(workspace, run_id)
    assert (root / "export/benchmark/annotations.jsonl").read_text()
    records = [a for a in records if a["error_id"] is None]
    write_json(path, {"annotations": records})
    annotate_detection(workspace, run_id, path)
    analyze(workspace, run_id)
    detection = read_json(root / "reports/analysis.json")["detection"]
    assert detection["status"] == "partial"
    assert detection["masking_drop"]["estimate"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"task_id": "missing"},
        {"grounded_detection": True, "semantic_detection": False},
        {"annotators": ["a", "a"]},
        {"adjudicator": "a"},
        {"false_positive_opportunities": 2},
        {"error_id": "unknown-issue"},
    ],
)
def test_bad_annotation_never_becomes_ground_truth(prepared, changes):
    workspace, config = prepared
    run_id = plan(workspace, config)["run_id"]
    frozen = read_json(workspace / "runs" / run_id / "run_plan.json")
    annotation = copy.deepcopy(annotations_for(frozen)[0])
    annotation.update(changes)
    path = workspace / "bad.json"
    write_json(path, {"annotations": [annotation]})
    with pytest.raises(ValueError):
        annotate_detection(workspace, run_id, path)
