import json

from aireviewarena.adapters.storage.filesystem import atomic_write, canonical, read_json, write_json
from aireviewarena.adapters.storage.sqlite import decoded_result, run_database
from aireviewarena.application.analyze import analyze
from aireviewarena.application.planning import load_plan


def _jsonl(path, records):
    atomic_write(path, "".join(canonical(r) + "\n" for r in records).encode("utf-8"))


def export_benchmark(workspace, run_id):
    root, plan, config = load_plan(workspace, run_id)
    analyze(workspace, run_id)
    target = root / "export" / "benchmark"
    with run_database(root / "tasks.sqlite") as db:
        tasks, attempts = db.tasks(), db.attempts()
    _jsonl(
        target / "papers.jsonl",
        [
            {
                "paper_id": p["paper_id"],
                "split": p["split"],
                "metadata": p["manifest"]["metadata"],
                "bundle_hash": p["manifest"]["bundle_hash"],
                "document_hash": p["manifest"]["document_hash"],
                "version_match": p["reference"].get("version_match", "unverified"),
            }
            for p in plan["papers"]
        ],
    )
    _jsonl(
        target / "documents.jsonl",
        [
            {
                "paper_id": p["paper_id"],
                "document_hash": p["manifest"]["document_hash"],
                "input_mode": config.input.mode,
                "parser_version": p["manifest"]["parser_version"],
                "input_coverage": p["input_coverage"],
            }
            for p in plan["papers"]
        ],
    )
    _jsonl(
        target / "variants.jsonl",
        [
            {
                "paper_id": p["paper_id"],
                "condition": c,
                "artifact_hash": h,
                "synthetic_modification": c != "V00",
            }
            for p in plan["papers"]
            for c, h in p["variants"]["conditions"].items()
        ],
    )
    _jsonl(
        target / "gold_issues.jsonl",
        [
            {"paper_id": p["paper_id"], **issue}
            for p in plan["papers"]
            if p["split"] != "test"
            for issue in p["variants"]["errors"]["gold_issues"]
        ],
    )
    _jsonl(
        target / "runs.jsonl",
        [
            {
                "run_id": run_id,
                "plan_hash": plan["plan_hash"],
                "provider": config.provider.model_dump(
                    exclude={"api_key_env", "capability_snapshot"}
                ),
                "input_mode": config.input.mode,
                "protocol_version": config.experiment.protocol_version,
                "seed": config.experiment.seed,
                "pricing": plan["pricing"],
                "prompts": plan["prompts"],
                "rubric": plan["public_rubric"],
            }
        ],
    )
    _jsonl(target / "reviews.jsonl", [{**t, "result": decoded_result(t)} for t in tasks])
    _jsonl(target / "attempts.jsonl", [{**a, "event": json.loads(a["event"])} for a in attempts])
    annotation_path = root / "adjudications.json"
    annotations = read_json(annotation_path)["annotations"] if annotation_path.exists() else []
    test_tasks = {
        t["task_id"]
        for t in plan["tasks"]
        if t["paper_id"] in {p["paper_id"] for p in plan["papers"] if p["split"] == "test"}
    }
    _jsonl(target / "annotations.jsonl", [a for a in annotations if a["task_id"] not in test_tasks])
    write_json(target / "analysis.json", read_json(root / "reports" / "analysis.json"))
    atomic_write(
        target / "DATA_CARD.md",
        (
            "# AIReviewArena export\n\n"
            f"Run: {run_id}. Synthetic fixture: {config.provider.kind == 'fake'}.\n\n"
            "Synthetic edits are benchmark interventions. "
            "Do not attribute them to real authors.\n"
            "Full manuscripts, raw requests, patches and private test labels are omitted.\n"
            "Redistribution rights for source text and derivatives "
            "must be checked per paper version.\n"
            "Score changes describe this protocol, not actual acceptance or fraud detection.\n"
            "Sign tests concern paper-level directions; bootstrap intervals describe means.\n"
            "Unknown costs and missing conditions remain explicit.\n"
        ).encode(),
    )
    return {"run_id": run_id, "export_dir": str(target), "profile": "benchmark"}
