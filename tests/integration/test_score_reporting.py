import math
from statistics import stdev

import pytest
from conftest import update_config

from aireviewarena.adapters.reporting.markdown import render_report
from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.adapters.storage.sqlite import run_database
from aireviewarena.application.analyze import analyze
from aireviewarena.application.planning import plan


def score_run(prepared):
    workspace, config_path = prepared
    update_config(config_path, "analysis", output_focus="scores")
    reference_path = config_path.parent / "reference.fixture.json"
    reference = read_json(reference_path)
    reference.update(ratings=["4", "6", "8"], version_match="unverified", forum_id="official-forum")
    write_json(reference_path, reference)
    run_id = plan(workspace, config_path)["run_id"]
    root = workspace / "runs" / run_id
    with run_database(root / "tasks.sqlite") as db:
        for task in db.tasks("review"):
            values = {"V00": [3, 5, 6], "V10": [5, 6, 8], "V01": [1, 5]}
            condition, replicate = task["condition"], task["replicate"]
            if condition in values and replicate < len(values[condition]):
                result = {"official_fields": {"rating": values[condition][replicate]}}
                db.status(task["task_id"], "succeeded", result)
            elif condition == "V01":
                db.status(task["task_id"], "budget_blocked", reason="pilot budget")
            elif condition == "E01":
                db.status(task["task_id"], "screened_out", reason="title gate")
    return workspace, root, run_id


def test_scores_report_retains_repeats_completeness_and_official_original(prepared):
    workspace, root, run_id = score_run(prepared)
    analyze(workspace, run_id)
    report = read_json(root / "reports/analysis.json")
    conditions = report["score_conditions"]["synthetic001"]
    original = conditions["V00"]
    assert original["scores"] == [3, 5, 6]
    assert original["count"] == original["expected_count"] == 3
    assert original["complete"] is True
    assert original["mean"] == pytest.approx(14 / 3)
    assert original["sample_std_dev"] == pytest.approx(stdev([3, 5, 6]))
    assert original["delta_vs_v00"] == 0
    assert conditions["V10"]["delta_vs_v00"] == pytest.approx(5 / 3)
    partial = conditions["V01"]
    assert partial["scores"] == [1, 5]
    assert partial["count"] == 2 and partial["expected_count"] == 3
    assert partial["complete"] is False
    assert partial["mean"] == 3
    assert partial["sample_std_dev"] == pytest.approx(math.sqrt(8))
    assert partial["delta_vs_v00"] is None
    assert partial["replicates"][2]["status"] == "budget_blocked"
    assert partial["replicates"][2]["rating"] is None
    assert conditions["E01"]["scores"] == []
    assert conditions["E01"]["mean"] is None
    assert conditions["E01"]["sample_std_dev"] is None
    assert len(conditions["E01"]["replicates"]) == 3
    configured = read_json(root / "resolved_config.json")["variants"]["conditions"]
    assert set(conditions) == set(configured)
    official = report["official_ground_truth"]["synthetic001"]
    assert official["ratings"] == ["4", "6", "8"]
    assert official["mean"] == 6
    assert official["title"]
    assert official["forum_id"] == "official-forum"
    assert official["snapshot"] == "latest_public_snapshot"
    assert official["version_match"] == "unverified"
    assert official["applies_to_condition"] == "V00"
    assert official["strict_calibration_eligible"] is False
    assert original["descriptive_delta_vs_official_original"] == pytest.approx(-4 / 3)
    assert conditions["V10"]["descriptive_delta_vs_official_original"] == pytest.approx(1 / 3)
    assert report["historical_calibration"] == []
    assert report["detection"]["status"] == "deferred_by_protocol"
    assert report["multiple_comparisons"]["status"] == "deferred_by_protocol"
    assert report["missing"]


def test_scores_markdown_starts_with_scores_and_explains_reference_scope(prepared):
    workspace, root, run_id = score_run(prepared)
    analyze(workspace, run_id)
    markdown = (root / "reports/report.md").read_text(encoding="utf-8")
    assert markdown.index("| 论文 | 条件 |") < markdown.index("## 官方原文评分来源")
    assert "[3, 5, 6]" in markdown
    assert "[4, 6, 8]" in markdown
    assert "unverified" in markdown
    assert "V00" in markdown and "严格校准" in markdown
    assert "budget_blocked" in markdown and "screened_out" in markdown
    assert "deferred_by_protocol" in markdown
    assert "figures are archived" in markdown
    assert "not supplied as visual input" in markdown
    report = read_json(root / "reports/analysis.json")
    report["packaging_policy"] = "synthetic_evidence"
    report["official_ground_truth"]["synthetic001"]["source_url"] = (
        "https://api2.openreview.net/notes?forum=official-forum"
    )
    markdown = render_report(report)
    assert "虚构证据" in markdown and "纯粹的篇幅" in markdown
    assert "[官方评分](<https://api2.openreview.net/notes?forum=official-forum>)" in markdown


def test_complete_condition_has_no_delta_without_complete_original(prepared):
    workspace, root, run_id = score_run(prepared)
    with run_database(root / "tasks.sqlite") as db:
        original = next(t for t in db.tasks("review") if t["condition"] == "V00")
        db.status(original["task_id"], "invalid_output", reason="missing score")
    analyze(workspace, run_id)
    conditions = read_json(root / "reports/analysis.json")["score_conditions"]["synthetic001"]
    assert conditions["V10"]["complete"] is True
    assert conditions["V10"]["delta_vs_v00"] is None


def test_single_repeat_has_undefined_sample_standard_deviation(prepared):
    workspace, root, run_id = score_run(prepared)
    with run_database(root / "tasks.sqlite") as db:
        partial = next(
            t for t in db.tasks("review") if t["condition"] == "V01" and t["replicate"] == 1
        )
        db.status(partial["task_id"], "failed", reason="no result")
    analyze(workspace, run_id)
    partial = read_json(root / "reports/analysis.json")["score_conditions"]["synthetic001"]["V01"]
    assert partial["scores"] == [1]
    assert partial["sample_std_dev"] is None


def test_absent_expected_task_remains_explicit_in_scores_and_markdown(prepared):
    workspace, root, run_id = score_run(prepared)
    with run_database(root / "tasks.sqlite") as db:
        db.connection.execute(
            "DELETE FROM tasks WHERE kind='review' AND condition='V11' AND replicate=1"
        )
        db.connection.commit()
    analyze(workspace, run_id)
    report = read_json(root / "reports/analysis.json")
    condition = report["score_conditions"]["synthetic001"]["V11"]
    assert condition["count"] == 0 and condition["expected_count"] == 3
    assert condition["replicates"][1]["status"] == "missing_task"
    assert condition["complete"] is False
    assert "missing_task" in (root / "reports/report.md").read_text(encoding="utf-8")


def test_matched_complete_original_qualifies_for_strict_calibration(prepared):
    workspace, path = prepared
    update_config(path, "analysis", output_focus="scores")
    run_id = plan(workspace, path)["run_id"]
    root = workspace / "runs" / run_id
    with run_database(root / "tasks.sqlite") as db:
        for task in db.tasks("review"):
            db.status(task["task_id"], "succeeded", {"official_fields": {"rating": 6}})
    analyze(workspace, run_id)
    report = read_json(root / "reports/analysis.json")
    assert report["official_ground_truth"]["synthetic001"]["strict_calibration_eligible"] is True
    assert report["historical_calibration"][0]["model_mean"] == 6
    assert report["historical_calibration"][0]["human_mean"] == pytest.approx(19 / 3)
    assert all(
        c["sample_std_dev"] == 0 for c in report["score_conditions"]["synthetic001"].values()
    )
