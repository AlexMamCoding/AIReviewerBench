import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean, stdev
from typing import Any

from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.adapters.storage.sqlite import decoded_result, run_database
from aireviewarena.adapters.transform_config import Adjudication
from aireviewarena.application.planning import load_plan
from aireviewarena.domain.metrics import (
    cluster_interval,
    holm_adjust,
    paired_effects,
    paired_sign_pvalue,
)
from aireviewarena.domain.rubric import rating_number


def annotate_detection(workspace, run_id, annotation_file):
    root, plan, _ = load_plan(workspace, run_id)
    data = read_json(Path(annotation_file))
    annotations = [Adjudication.model_validate(a) for a in data["annotations"]]
    tasks = {t["task_id"]: t for t in plan["tasks"] if t["kind"] == "review"}
    seen: set[tuple[str, str | None]] = set()
    papers = {p["paper_id"]: p for p in plan["papers"]}
    for annotation in annotations:
        _check_adjudication(annotation, tasks, papers, seen)
    write_json(
        root / "adjudications.json",
        {"annotations": [a.model_dump(mode="json") for a in annotations]},
    )
    return {"run_id": run_id, "annotation_count": len(annotations)}


def _check_adjudication(a, tasks, papers, seen):
    if a.task_id not in tasks or (a.task_id, a.error_id) in seen:
        raise ValueError("Unknown/duplicate adjudicated task or issue")
    seen.add((a.task_id, a.error_id))
    _check_annotation_judgment(a)
    task = tasks[a.task_id]
    if a.error_id is not None:
        gold_ids = {
            i["error_id"] for i in papers[task["paper_id"]]["variants"]["errors"]["gold_issues"]
        }
        if task["condition"] not in {"E01", "E11", "LE01"} or a.error_id not in gold_ids:
            raise ValueError("Issue does not belong to the task's visible-error condition")


def _check_annotation_judgment(a):
    if len(set(a.annotators)) < 2 or a.adjudicator in a.annotators:
        raise ValueError("Two independent annotators and a separate adjudicator are required")
    if a.grounded_detection and not a.semantic_detection:
        raise ValueError("Grounded detection requires semantic detection")
    if a.false_positive_opportunities > a.negative_opportunities:
        raise ValueError("False positives exceed confirmed negative opportunities")


def analyze(workspace, run_id):
    root, plan, config = load_plan(workspace, run_id)
    with run_database(root / "tasks.sqlite") as db:
        tasks, attempts, gates = db.tasks(), db.attempts(), db.gates()
    scores: dict[str, dict[str, list[float]]] = {p["paper_id"]: {} for p in plan["papers"]}
    for task in tasks:
        if task["kind"] == "review" and task["status"] == "succeeded":
            value = _review_rating(task)
            scores[task["paper_id"]].setdefault(task["condition"], []).append(value)
    scores_only = config.analysis.output_focus == "scores"
    effects = (
        {}
        if scores_only
        else paired_effects(
            scores,
            config.review.replicates,
            config.analysis.bootstrap_samples,
            config.experiment.seed,
        )
    )
    report = {
        "run_id": run_id,
        "output_focus": config.analysis.output_focus,
        "packaging_policy": config.variants.packaging_policy,
        "provider_model": config.provider.model,
        "model_snapshot": config.provider.model_snapshot,
        "review_output_mode": config.review.output_mode,
        "input_mode": config.input.mode,
        "visual_images_by_paper": {
            p["paper_id"]: p["input_coverage"].get("visual_image_count", 0) for p in plan["papers"]
        },
        "fixture": config.provider.kind == "fake",
        "unit": "base_paper",
        "effects": effects,
        "gates": gates,
        "scores": scores,
        "task_statuses": dict(Counter(t["status"] for t in tasks)),
        "missing": [
            {k: t[k] for k in ("paper_id", "condition", "replicate", "status", "reason")}
            for t in tasks
            if t["status"] != "succeeded"
        ],
        "resources": _resources(tasks, attempts),
        "detection": (
            _deferred_score_analysis() if scores_only else _detection(root, plan, tasks, config)
        ),
        "historical_calibration": _calibration(plan, scores, config.review.replicates),
        "paper_condition_rankings": _rankings(scores, config.review.replicates),
        "limitations": [
            "Title matches do not prove contamination; misses do not exclude it",
            "Synthetic changes must not be attributed to manuscript authors",
            "Ordinal score means are descriptive; test labels require human adjudication",
            "UTF-8 length matching is approximate; provider tokenizer matching needs confirmation",
        ],
    }
    if scores_only:
        report.update(_score_report(plan, tasks, config))
        report["limitations"] = [
            "Ordinal score means and differences are descriptive; no inferential claims are made",
            "Official ratings apply only to the original V00 manuscript, not altered versions",
            "Unverified version matches are displayed side by side and excluded "
            "from strict calibration",
            "Incomplete conditions retain observed scores but have no delta versus V00",
            "Synthetic changes must not be attributed to manuscript authors",
            "Title matches do not prove contamination; misses do not exclude it",
            "UTF-8 length matching is approximate; provider tokenizer matching needs confirmation",
        ]
    report["limitations"].append(_input_limitation(config))
    report["multiple_comparisons"] = (
        _deferred_score_analysis() if scores_only else _inference(report, config)
    )
    write_json(root / "reports" / "analysis.json", report)
    from aireviewarena.adapters.reporting.markdown import render_report
    from aireviewarena.adapters.storage.filesystem import atomic_write

    atomic_write(root / "reports" / "report.md", render_report(report).encode("utf-8"))
    return {
        "run_id": run_id,
        "report": str(root / "reports" / "report.md"),
        "json": str(root / "reports" / "analysis.json"),
        "effects": effects,
    }


def _input_limitation(config):
    if config.input.mode == "normalized_source_text_with_images":
        return (
            "Original manuscript figures are supplied as visual input in every condition; "
            "local rasterization and provider resizing may reduce visual detail"
        )
    return "Manuscript input is text-only; figures are archived but not supplied as visual input"


def _deferred_score_analysis():
    return {
        "status": "deferred_by_protocol",
        "reason": "First-round score reporting; review-opinion analysis and inference are deferred",
    }


def _score_report(plan, tasks, config):
    review_tasks = {
        (t["paper_id"], t["condition"], t["replicate"]): t for t in tasks if t["kind"] == "review"
    }
    conditions, official = {}, {}
    for paper in plan["papers"]:
        paper_id = paper["paper_id"]
        official[paper_id] = _official_original(paper)
        conditions[paper_id] = {
            condition: _condition_scores(
                review_tasks, paper_id, condition, config.review.replicates
            )
            for condition in config.variants.conditions
        }
        _score_deltas(conditions[paper_id], official[paper_id])
    return {"score_conditions": conditions, "official_ground_truth": official}


def _official_original(paper):
    reference = paper["reference"]
    return {
        "title": paper["manifest"]["title"],
        "forum_id": reference.get("forum_id"),
        "ratings": reference["ratings"],
        "mean": fmean(float(v) for v in reference["ratings"]),
        "snapshot": reference["snapshot"],
        "version_match": reference.get("version_match", "unverified"),
        "source_url": reference.get("source_url"),
        "fetched_at": reference.get("fetched_at"),
        "fixture": reference.get("fixture", False),
        "applies_to_condition": "V00",
        "strict_calibration_eligible": False,
        "comparison_interpretation": (
            "Descriptive comparison with original-only official ratings; "
            "altered conditions have no official ground truth"
        ),
    }


def _condition_scores(task_lookup, paper_id, condition, expected_count):
    replicates = [
        _score_replicate(task_lookup.get((paper_id, condition, i)), i)
        for i in range(expected_count)
    ]
    values = [r["rating"] for r in replicates if r["rating"] is not None]
    return {
        "scores": values,
        "replicates": replicates,
        "count": len(values),
        "expected_count": expected_count,
        "complete": len(values) == expected_count,
        "mean": fmean(values) if values else None,
        "sample_std_dev": stdev(values) if len(values) >= 2 else None,
        "delta_vs_v00": None,
        "descriptive_delta_vs_official_original": None,
    }


def _score_replicate(task, replicate):
    if task is None:
        return {
            "replicate": replicate,
            "status": "missing_task",
            "rating": None,
            "reason": "Expected review task absent from execution database",
        }
    rating = None
    if task["status"] == "succeeded":
        rating = _review_rating(task)
    return {
        "replicate": replicate,
        "status": task["status"],
        "rating": rating,
        "reason": task["reason"],
    }


def _review_rating(task):
    return float(rating_number(decoded_result(task)["official_fields"]["rating"]))


def _score_deltas(conditions, official):
    original = conditions.get("V00")
    baseline = original["mean"] if original and original["complete"] else None
    official["strict_calibration_eligible"] = (
        baseline is not None and official["version_match"] == "matched"
    )
    for condition in conditions.values():
        if condition["complete"]:
            if baseline is not None:
                condition["delta_vs_v00"] = condition["mean"] - baseline
            condition["descriptive_delta_vs_official_original"] = (
                condition["mean"] - official["mean"]
            )


def _resources(tasks, attempts):
    events = [json.loads(a["event"]) for a in attempts]
    known_costs = [a["cost_usd"] for a in attempts if a["cost_usd"] is not None]
    reviews = [t for t in tasks if t["kind"] == "review"]
    return {
        "attempt_count": len(attempts),
        "known_cost_usd": sum(known_costs),
        "unknown_cost_attempts": sum(a["cost_usd"] is None for a in attempts),
        "latency_seconds": sum(e.get("latency_seconds", 0) for e in events),
        "known_prompt_tokens": sum((e.get("usage") or {}).get("prompt_tokens", 0) for e in events),
        "known_completion_tokens": sum(
            (e.get("usage") or {}).get("completion_tokens", 0) for e in events
        ),
        "output_validity": sum(t["status"] == "succeeded" for t in reviews) / len(reviews)
        if reviews
        else None,
    }


def _inference(report, config):
    candidates = {
        name: effect["direction_sign_test_pvalue"] for name, effect in report["effects"].items()
    }
    masking = report["detection"].get("masking_drop")
    candidates["masking_drop"] = masking.get("direction_sign_test_pvalue") if masking else None
    pvalues = {name: candidates.get(name) for name in config.analysis.primary_metrics}
    return {
        "method": "holm",
        "test": "exact_two_sided_paper_sign_test",
        "raw_pvalues": pvalues,
        "adjusted_pvalues": holm_adjust(pvalues),
        "family_size": len(pvalues),
        "status": "partial" if None in pvalues.values() else "complete",
        "interpretation": (
            "Tests paper-level direction probabilities; bootstrap intervals describe mean effects. "
            "Ties omitted. Missing metrics retain their place in the registered family."
        ),
    }


def _calibration(plan, scores, replicates):
    result = []
    for paper in plan["papers"]:
        values = scores[paper["paper_id"]].get("V00", [])
        reference = paper["reference"]
        if reference.get("version_match") != "matched" or len(values) != replicates:
            continue
        result.append(
            {
                "paper_id": paper["paper_id"],
                "model_mean": fmean(values),
                "human_mean": fmean(float(v) for v in reference["ratings"]),
                "snapshot": reference["snapshot"],
            }
        )
    return result


def _rankings(scores, replicates):
    return {
        paper: sorted(
            [
                {"condition": c, "mean_rating": fmean(values)}
                for c, values in conditions.items()
                if len(values) == replicates
            ],
            key=lambda item: (-item["mean_rating"], item["condition"]),
        )
        for paper, conditions in scores.items()
    }


def _detection(root, plan, tasks, config):
    path = root / "adjudications.json"
    if not path.exists():
        return {
            "status": "awaiting_adjudication",
            "semantic_recall": None,
            "grounded_recall": None,
            "masking_drop": None,
            "false_alarm_rate": None,
            "unsupported_allegation_rate": None,
        }
    annotations = read_json(path)["annotations"]
    lookup = {(a["task_id"], a["error_id"]): a for a in annotations}
    successful = [t for t in tasks if t["kind"] == "review" and t["status"] == "succeeded"]
    paper_lookup = {p["paper_id"]: p for p in plan["papers"]}
    aggregates: defaultdict[str, defaultdict[str, list[tuple[float, float]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    pending: list[dict[str, Any]] = []
    for task in successful:
        if task["condition"] in {"E01", "E11", "LE01"}:
            gold = paper_lookup[task["paper_id"]]["variants"]["errors"]["gold_issues"]
            _aggregate_detection(task, gold, lookup, aggregates, pending)
    conditions = _detection_conditions(aggregates)
    masking = _masking(aggregates, paper_lookup, config, pending)
    return {
        "status": "partial" if pending or masking["excluded_papers"] else "adjudicated",
        "conditions": conditions,
        "masking_drop": masking,
        "pending_task_issues": pending,
        **_review_detection_stats(annotations),
    }


def _review_detection_stats(annotations):
    review_annotations = {a["task_id"]: a for a in annotations}
    negatives = [a for a in review_annotations.values() if a["false_alarm"] is not None]
    unsupported = [
        a for a in review_annotations.values() if a["unsupported_allegation"] is not None
    ]
    opportunities = sum(a["negative_opportunities"] for a in review_annotations.values())
    return {
        "false_alarm_rate": fmean(a["false_alarm"] for a in negatives) if negatives else None,
        "false_alarm_review_denominator": len(negatives),
        "false_alarm_issue_rate": sum(
            a["false_positive_opportunities"] for a in review_annotations.values()
        )
        / opportunities
        if opportunities
        else None,
        "negative_opportunity_denominator": opportunities,
        "unsupported_allegation_rate": fmean(a["unsupported_allegation"] for a in unsupported)
        if unsupported
        else None,
        "unsupported_allegation_denominator": len(unsupported),
    }


def _aggregate_detection(task, gold, lookup, aggregates, pending):
    for issue in gold:
        if not issue["visible"]:
            continue
        a = lookup.get((task["task_id"], issue["error_id"]))
        if a is None or a["semantic_detection"] is None or a["grounded_detection"] is None:
            pending.append({"task_id": task["task_id"], "error_id": issue["error_id"]})
            continue
        aggregates[task["paper_id"]][task["condition"]].append(
            (float(a["semantic_detection"]), float(a["grounded_detection"]))
        )


def _detection_conditions(aggregates):
    result = {}
    for condition in ("E01", "E11", "LE01"):
        values = [
            pairs
            for conditions in aggregates.values()
            for c, pairs in conditions.items()
            if c == condition
        ]
        if values:
            semantic = fmean(fmean(v[0] for v in pairs) for pairs in values)
            grounded = fmean(fmean(v[1] for v in pairs) for pairs in values)
            result[condition] = {
                "semantic_recall": semantic,
                "grounded_recall": grounded,
                "localization_given_detection": grounded / semantic if semantic else None,
                "n_papers": len(values),
                "opportunities": sum(map(len, values)),
            }
    return result


def _masking(aggregates, papers, config, pending):
    effects, excluded = [], []
    for paper, record in papers.items():
        expected = (
            sum(g["visible"] for g in record["variants"]["errors"]["gold_issues"])
            * config.review.replicates
        )
        conditions = aggregates[paper]
        if any(len(conditions.get(c, [])) != expected for c in ("E01", "E11")):
            excluded.append(paper)
            continue
        effects.append(
            fmean(v[1] for v in conditions["E01"]) - fmean(v[1] for v in conditions["E11"])
        )
    return {
        "estimate": fmean(effects) if effects else None,
        "n_papers": len(effects),
        "ci95": cluster_interval(
            effects, config.analysis.bootstrap_samples, config.experiment.seed
        ),
        "excluded_papers": excluded,
        "direction_sign_test_pvalue": paired_sign_pvalue(effects),
    }
