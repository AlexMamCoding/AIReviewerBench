"""Resumable file-based batch orchestrator. Failure never becomes a control."""

import csv
import html
import shutil
import tempfile
from pathlib import Path

from .common import (
    Rejected,
    canonical,
    digest,
    file_hash,
    identifier,
    jsonl,
    locked,
    now,
    read,
    tree,
    tree_hash,
    write,
)
from .compiler import build, environment
from .project import editor_context, inspect_project, unpack
from .providers import API
from .quality import check_variant, pdf_input, quality_context, validate_ai
from .variants import CONDITIONS, match_neutral_length, materialize, validate_plan

HOME = Path(__file__).resolve().parents[1]
FINISHED = {
    "COMPLETE_AUTO_QC",
    "NEEDS_HUMAN",
    "QC_FAILED",
    "BASELINE_COMPILE_FAILED",
    "VARIANT_FAILED",
    "INPUT_NOT_MATERIALIZED",
    "INPUT_FAILED",
    "EDIT_FAILED",
}


def freeze(root, manifest, config):
    # Hash project code, prompts, input list and config; a changed implementation
    # must use a new run directory rather than silently alter an existing run.
    code = {p.name: file_hash(p) for p in sorted((HOME / "paperpipe").glob("*.py"))}
    prompts = {p.name: p.read_text() for p in sorted((HOME / "prompts").glob("*.txt"))}
    upstream = None
    if config.get("upstream"):
        from .upstream import contract

        upstream = contract(config["upstream"]["root"])
        prompt_name = config["editor"].get("prompt_file", "editor.txt")
        prompts[prompt_name] += (
            "\nCURRENT REPOSITORY RULES (only the operations requested by this profile apply):\n"
            + upstream["transformation_rules_verbatim"]
        )
        if any(c in config.get("conditions", CONDITIONS) for c in ("V01", "V11", "E01", "E11")):
            prompts[prompt_name] += (
                "\nFor current-upstream compatibility, E gold rules must be mean, ratio_percent, difference, or equality. "
                "Each N patch must replace exactly one occurrence of its declared old value with the declared new value, and change nothing else. "
                "Prefer a tiny same-width metric change in a text/table cell; do not change digit count, signs, scientific notation or layout. "
                "List a claim for every N patch, including changed derived numbers. Gold evidence should quote short rendered PDF phrases, not raw TeX markup. "
                "All gold operands/reported numbers must appear in the baseline/edited paper, not merely be inferred from unstated arithmetic.\n"
            )
    spec = {"manifest": manifest, "config": config, "code_hashes": code, "prompts": prompts}
    if upstream:
        spec["upstream_contract"] = upstream
    path = root / "run.json"
    if path.exists() and read(path)["spec"] != spec:
        previous = read(path)["spec"]
        before, after = dict(previous), dict(spec)
        old_code, new_code = dict(before.pop("code_hashes")), dict(after.pop("code_hashes"))
        # Presentation changes must not invalidate completed scientific work.
        # For legacy runs, permit this freeze-function compatibility upgrade
        # only when the verified frozen module is otherwise AST-identical.
        if old_code.get("pipeline.py") != new_code.get("pipeline.py"):
            import ast

            frozen = root / "frozen_code/paperpipe/pipeline.py"

            def scientific_ast(source):
                module = ast.parse(source)
                module.body = [
                    node
                    for node in module.body
                    if not (isinstance(node, ast.FunctionDef) and node.name == "freeze")
                ]
                return ast.dump(module, include_attributes=False)

            if (
                frozen.is_file()
                and file_hash(frozen) == old_code.get("pipeline.py")
                and scientific_ast(frozen.read_text())
                == scientific_ast((HOME / "paperpipe/pipeline.py").read_text())
            ):
                old_code["pipeline.py"] = new_code["pipeline.py"]
        old_code.pop("review_portal.py", None)
        new_code.pop("review_portal.py", None)
        if before != after or old_code != new_code:
            raise Rejected(
                "RUN_CHANGED", "Input/config/scientific code/prompt changed; use a new output root"
            )
        write(
            root / "presentation_compatibility.json",
            {
                "time": now(),
                "scope": "Review UI / freeze compatibility only; original run spec and frozen code preserved",
                "current_code_hashes": code,
                "original_run_hash": read(path)["run_hash"],
            },
        )
    if not path.exists():
        write(
            path,
            {
                "created_at": now(),
                "run_hash": digest(canonical(spec)),
                "spec": spec,
                "stage": "data_processing_not_reviewer_scoring",
            },
        )
        for name in code:
            target = root / "frozen_code/paperpipe" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HOME / "paperpipe" / name, target)
        for name, content in prompts.items():
            target = root / "frozen_code/prompts" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
    return prompts


def save_state(folder, state, status, **fields):
    state.update(status=status, updated_at=now(), **fields)
    write(folder / "state.json", state)
    if (folder.parents[1] / "run.json").exists():
        progress(folder.parents[1])


def progress(root):
    root = Path(root)
    states = [read(p) for p in sorted((root / "papers").glob("*/state.json"))]
    run = read(root / "run.json")
    counts = {}
    for row in states:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    result = {
        "time": now(),
        "total": len(run["spec"]["manifest"]["papers"]),
        "seen": len(states),
        "finished": sum(s["status"] in FINISHED for s in states),
        "statuses": counts,
        "baseline_compiled": sum(s.get("baseline_compiled", False) for s in states),
        "variants_compiled": sum(s.get("variants_compiled", 0) for s in states),
        "complete_auto_candidates": sum(s["status"] == "COMPLETE_AUTO_QC" for s in states),
        "human_approved": sum(
            (p.parent / "human.json").exists() for p in (root / "papers").glob("*/state.json")
        ),
    }
    write(root / "progress.json", result)
    with (root / "progress.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "paper_id",
                "status",
                "baseline_compiled",
                "variants_compiled",
                "updated_at",
            ],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(states)
    rows = "".join(
        "<tr><td>"
        + "</td><td>".join(
            html.escape(str(s.get(k, "")))
            for k in ("paper_id", "status", "active", "variants_compiled")
        )
        + "</td></tr>"
        for s in states
    )
    (root / "progress.html").write_text(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="10">'
        "<title>Paper processing</title><style>body{font:16px system-ui;max-width:1000px;margin:40px auto}td,th{padding:8px;border-bottom:1px solid #ddd}progress{width:100%}</style>"
        f'<h1>论文处理进度</h1><progress max="{result["total"] or 1}" value="{result["finished"]}"></progress>'
        f"<pre>{html.escape(str(result))}</pre><table><tr><th>论文</th><th>状态</th><th>当前条件</th><th>已编译条件</th></tr>{rows}</table>"
    )
    print(
        f"[{now()}] 已结束 {result['finished']}/{result['total']} | V00 {result['baseline_compiled']} | 条件PDF {result['variants_compiled']} | 自动候选 {result['complete_auto_candidates']}",
        flush=True,
    )
    return result


def intake(item, folder):
    if item.get("source_binding"):
        binding = item["source_binding"]
        if (
            file_hash(item["original_pdf"]) != item["original_pdf_sha256"]
            or tree(item["source"]) != binding["source_tree"]
        ):
            raise Rejected("DATA_INDEX_BINDING_CHANGED", item["paper_id"])
    target = folder / "input"
    receipt = folder / "input_manifest.json"
    if receipt.exists():
        inspection = read(receipt)
        if tree_hash(target) != inspection["source_hash"]:
            raise Rejected("INPUT_SNAPSHOT_CHANGED", str(target))
        return inspection
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        staging = Path(temp) / "source"
        unpack(item["source"], staging)
        inspection = inspect_project(staging, item.get("main"))
        staging.rename(target)
    write(receipt, inspection)
    return inspection


def edit_plan(api, context, system, fake, config, folder, inspection):
    feedback = None
    raw_plan = None
    for attempt in range(config["editor"].get("max_plan_repairs", 0) + 1):
        request = (
            context
            if feedback is None
            else {
                **context,
                "technical_validation_feedback": feedback,
                "previous_invalid_plan": raw_plan,
                "repair_scope": "Repair schema/anchor/arithmetic compliance only. No reviewer scores exist.",
            }
        )
        raw_plan = api.call(
            "editor" if attempt == 0 else f"editor-repair-{attempt}", request, system, fake
        )
        write(folder / f"edits/provider_plan_{attempt}.json", raw_plan)
        if set(raw_plan) == {"unable"}:
            raise Rejected("EDITOR_ABSTAIN", str(raw_plan["unable"]))
        try:
            plan = match_neutral_length(raw_plan)
            validate_plan(plan, config.get("conditions", CONDITIONS))
            if config.get("upstream"):
                from .upstream import contract, validate_with_upstream

                validate_with_upstream(
                    folder / "input",
                    plan,
                    contract(config["upstream"]["root"]),
                    folder / "edits/upstream_compatibility.json",
                )
            write(folder / "edits/provider_plan.json", raw_plan)
            return raw_plan, plan
        except (Rejected, ValueError, KeyError, TypeError) as exc:
            feedback = {"code": getattr(exc, "code", type(exc).__name__), "detail": str(exc)}
            write(folder / f"edits/validation_failure_{attempt}.json", feedback)
            if attempt == config["editor"].get("max_plan_repairs", 0):
                raise Rejected("EDIT_PLAN_REJECTED", str(feedback)) from exc


def process(item, folder, config, prompts, identity, execute=False, retry_unknown=False):
    state = (
        read(folder / "state.json")
        if (folder / "state.json").exists()
        else {"paper_id": item["paper_id"]}
    )
    state.pop("error", None)
    # Completed states are verified again through cached build/QC records on resume.
    save_state(folder, state, "INTAKE")
    try:
        inspection = intake(item, folder)
        original = None
        if item.get("original_pdf"):
            destination = folder / "original.pdf"
            if not destination.exists():
                pdf_input(item["original_pdf"])
                shutil.copyfile(item["original_pdf"], destination)
            elif file_hash(destination) != file_hash(item["original_pdf"]):
                raise Rejected("ORIGINAL_PDF_CHANGED", str(destination))
            original = pdf_input(
                destination, folder / "original_input.json", **config.get("pdf", {})
            )
        engine = item.get("engine", config["compiler"]["engine"])
        save_state(folder, state, "BASELINE")
        baseline = build(
            folder / "input",
            folder / "baseline",
            inspection["main"],
            engine,
            config["compiler"],
            identity,
        )
        if baseline["status"] != "COMPILED":
            save_state(folder, state, "BASELINE_COMPILE_FAILED", baseline_compiled=False)
            return
        base_input = pdf_input(
            baseline["pdf"], folder / "baseline/input.json", **config.get("pdf", {})
        )
        save_state(folder, state, "EDIT", baseline_compiled=True)
        if original:
            # Descriptive drift record; not a proof of scientific equivalence.
            import difflib

            write(
                folder / "baseline/original_comparison.json",
                {
                    "original_sha256": original["pdf_sha256"],
                    "baseline_sha256": base_input["pdf_sha256"],
                    "byte_identical": original["pdf_sha256"] == base_input["pdf_sha256"],
                    "original_pages": original["page_count"],
                    "baseline_pages": base_input["page_count"],
                    "normalized_text_identical": " ".join(original["text"].split())
                    == " ".join(base_input["text"].split()),
                    "text_similarity": difflib.SequenceMatcher(
                        None, original["text"].split(), base_input["text"].split(), autojunk=False
                    ).ratio(),
                    "scientific_equivalence": "UNVERIFIED",
                    "paired_reference": "same_source_recompiled_V00",
                },
            )
        fake = read(item["fake_plan"]) if item.get("fake_plan") else None
        api = API(
            config["editor"],
            folder / "attempts",
            execute,
            retry_unknown,
            budget_root=folder.parents[1],
        )
        context = editor_context(
            folder / "input", inspection, config["editor"].get("text_suffixes")
        )
        if config["editor"].get("use_pdf_evidence"):
            context["baseline_pdf_text"] = base_input["text"]
        raw_plan, plan = edit_plan(
            api,
            context,
            prompts[config["editor"].get("prompt_file", "editor.txt")],
            fake,
            config,
            folder,
            inspection,
        )
        write(
            folder / "edits/length_derivation.json",
            {
                "method": "complete_neutral_sentence_repetition_v1",
                "raw_plan_sha256": digest(canonical(raw_plan)),
                "final_plan_sha256": digest(canonical(plan)),
                "changed_only_neutral": {k: v for k, v in raw_plan.items() if k != "neutral"}
                == {k: v for k, v in plan.items() if k != "neutral"},
                "neutral_changed": raw_plan.get("neutral") != plan.get("neutral"),
                "length_unit": "UTF8_bytes_not_provider_tokens",
            },
        )
        validate_plan(plan, config.get("conditions", CONDITIONS))
        write(folder / "edits/plan.json", plan)
        outputs = []
        conditions = tuple(config.get("conditions", CONDITIONS))
        for condition in conditions:
            variant = folder / "variants" / condition
            variant.mkdir(parents=True, exist_ok=True)
            save_state(folder, state, "VARIANTS", active=condition)
            source = variant / "source"
            if condition == "V00":
                compiled, parsed = baseline, base_input
            else:
                if not source.exists():
                    with tempfile.TemporaryDirectory(dir=variant) as temp:
                        stage = Path(temp) / "source"
                        diff = materialize(
                            folder / "input", stage, inspection["main"], condition, plan
                        )
                        stage.rename(source)
                    (variant / "source.diff").write_text(diff)
                    write(
                        variant / "source_manifest.json",
                        {"files": tree(source), "source_hash": tree_hash(source)},
                    )
                elif tree_hash(source) != read(variant / "source_manifest.json")["source_hash"]:
                    raise Rejected("VARIANT_SNAPSHOT_CHANGED", condition)
                compiled = build(
                    source, variant, inspection["main"], engine, config["compiler"], identity
                )
                if compiled["status"] != "COMPILED":
                    outputs.append({"condition": condition, "status": "COMPILE_FAILED"})
                    continue
                parsed = pdf_input(compiled["pdf"], variant / "input.json", **config.get("pdf", {}))
            program = check_variant(condition, plan, parsed, base_input)
            invariance = None
            if config.get("verify_invariance"):
                from .invariance import verify

                invariance = verify(
                    folder / "input",
                    source,
                    inspection["main"],
                    condition,
                    plan,
                    baseline["pdf"],
                    compiled["pdf"],
                    variant / "invariance.json",
                )
            write(variant / "programmatic.json", program)
            qa = {"decision": "PASS" if condition == "V00" else "NOT_RUN", "findings": []}
            if condition != "V00" and program["status"] == "PASS":
                quality_api = API(
                    config["quality"],
                    folder / "attempts",
                    execute,
                    retry_unknown,
                    budget_root=folder.parents[1],
                )
                qa = validate_ai(
                    quality_api.call(
                        "quality-" + condition,
                        quality_context(condition, plan, parsed, base_input),
                        prompts["quality.txt"],
                        {"decision": "PASS", "findings": []},
                    )
                )
            write(variant / "ai_quality.json", qa)
            outputs.append(
                {
                    "condition": condition,
                    "status": "AUTO_PASS"
                    if program["status"] == "PASS" and qa["decision"] == "PASS"
                    else "NEEDS_HUMAN"
                    if program["status"] == "PASS" and qa["decision"] == "NEEDS_HUMAN"
                    else "QC_FAILED",
                    "pdf": compiled["pdf"],
                    "pdf_sha256": compiled["pdf_sha256"],
                    "baseline_pdf_sha256": baseline["pdf_sha256"],
                    "source_hash": compiled["spec"]["source_hash"],
                    "environment_hash": digest(canonical(compiled["spec"]["environment"])),
                    "plan_hash": digest(canonical(plan)),
                    "synthetic_edit": condition != "V00",
                }
            )
            if invariance:
                outputs[-1]["invariance_status"] = invariance["status"]
                if invariance["status"] != "PASS" and outputs[-1]["status"] == "AUTO_PASS":
                    outputs[-1]["status"] = "NEEDS_HUMAN"
            state["variants_compiled"] = sum("pdf" in o for o in outputs)
        write(folder / "variants.json", outputs)
        write(
            folder / "pre_review.json",
            {
                "paper_id": item["paper_id"],
                "reviewer_called": False,
                "upstream_contract": read(folder / "edits/upstream_compatibility.json")["status"]
                if config.get("upstream")
                else "NOT_REQUIRED",
                "conditions": conditions,
                "strategy": config.get("strategy"),
                "inputs": outputs,
                "ready": len(outputs) == len(conditions)
                and all(o["status"] == "AUTO_PASS" for o in outputs),
            },
        )
        all_auto = len(outputs) == len(conditions) and all(
            o["status"] == "AUTO_PASS" for o in outputs
        )
        status = (
            "COMPLETE_AUTO_QC"
            if all_auto
            else "VARIANT_FAILED"
            if any(o["status"] == "COMPILE_FAILED" for o in outputs)
            else "QC_FAILED"
            if any(o["status"] == "QC_FAILED" for o in outputs)
            else "NEEDS_HUMAN"
        )
        save_state(
            folder,
            state,
            status,
            variants_compiled=sum("pdf" in o for o in outputs),
            active=None,
            fixture=config["editor"]["kind"] == "fake",
            human_validation="PENDING",
            scientific_equivalence_to_original="UNVERIFIED",
        )
    except Rejected as exc:
        status = (
            exc.code
            if exc.code
            in (
                "INPUT_NOT_MATERIALIZED",
                "UNKNOWN_OUTCOME",
                "API_EXECUTION_REQUIRED",
                "API_BUDGET_EXCEEDED",
            )
            else "EDIT_FAILED"
            if state["status"] == "EDIT"
            else "INPUT_FAILED"
        )
        save_state(folder, state, status, error={"code": exc.code, "detail": str(exc)})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        save_state(
            folder, state, "INPUT_FAILED", error={"code": type(exc).__name__, "detail": str(exc)}
        )


def validate_manifest(manifest):
    seen = set()
    for item in manifest["papers"]:
        identifier(item["paper_id"])
        if item["paper_id"] in seen:
            raise Rejected("DUPLICATE_PAPER", item["paper_id"])
        seen.add(item["paper_id"])
        for key in ("source", "original_pdf", "fake_plan"):
            if item.get(key) and not Path(item[key]).is_absolute():
                raise Rejected("ABSOLUTE_PATH_REQUIRED", key)


def completed_valid(folder, item, conditions=CONDITIONS):
    if (
        not (folder / "state.json").exists()
        or read(folder / "state.json")["status"] != "COMPLETE_AUTO_QC"
    ):
        return False
    if item.get("source_binding") and (
        tree(item["source"]) != item["source_binding"]["source_tree"]
        or file_hash(item["original_pdf"]) != item["original_pdf_sha256"]
    ):
        raise Rejected("DATA_INDEX_BINDING_CHANGED", item["paper_id"])
    if tree_hash(folder / "input") != read(folder / "input_manifest.json")["source_hash"]:
        raise Rejected("INPUT_SNAPSHOT_CHANGED", item["paper_id"])
    variants = read(folder / "variants.json")
    if [v["condition"] for v in variants] != list(conditions) or any(
        o["status"] != "AUTO_PASS" or file_hash(o["pdf"]) != o["pdf_sha256"] for o in variants
    ):
        raise Rejected("COMPLETED_OUTPUT_CHANGED", item["paper_id"])
    return True


def run(root, manifest, config, execute=False, retry_unknown=False, max_new=None, assignment=None):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    validate_manifest(manifest)
    with locked(root / ".run.lock"):
        prompts = freeze(root, manifest, config)
        env_path = root / "compiler_environment.json"
        identity = environment(config["compiler"])
        if env_path.exists() and read(env_path) != identity:
            raise Rejected("COMPILER_ENVIRONMENT_CHANGED", "Use a new run directory")
        write(env_path, identity)
        processed, skipped = 0, 0
        for item in manifest["papers"]:
            if assignment and item.get("assignment") != assignment:
                continue
            folder = root / "papers" / item["paper_id"]
            if completed_valid(folder, item, config.get("conditions", CONDITIONS)):
                skipped += 1
                print("SKIP_COMPLETED", item["paper_id"], flush=True)
                continue
            if max_new is not None and processed >= max_new:
                break
            folder.mkdir(parents=True, exist_ok=True)
            processed += 1
            try:
                process(item, folder, config, prompts, identity, execute, retry_unknown)
            except KeyboardInterrupt:
                old = read(folder / "state.json")
                save_state(folder, old, "INTERRUPTED")
                progress(root)
                raise
            progress(root)
        export(root)
        write(
            root / "last_execution.json",
            {
                "time": now(),
                "newly_processed": processed,
                "skipped_completed": skipped,
                "assignment": assignment,
                "max_new": max_new,
            },
        )
    return progress(root)


def approve(root, paper, annotation):
    folder = Path(root) / "papers" / identifier(paper)
    outputs = read(folder / "variants.json")
    conditions = read(Path(root) / "run.json")["spec"]["config"].get("conditions", CONDITIONS)
    if len(outputs) != len(conditions) or any(
        o.get("status") not in ("AUTO_PASS", "NEEDS_HUMAN") for o in outputs
    ):
        raise Rejected(
            "NOT_APPROVABLE", "All selected conditions need valid artifacts and no hard failure"
        )
    hashes = {o["condition"]: o["pdf_sha256"] for o in outputs}
    if annotation.get("variant_hashes") != hashes or annotation.get("approved") is not True:
        raise Rejected("ANNOTATION_HASH_MISMATCH", "Approval must bind all final PDF hashes")
    reviewers = annotation.get("reviewers", [])
    if (
        not reviewers
        or len(set(reviewers)) != len(reviewers)
        or not all(isinstance(r, str) and r.strip() for r in reviewers)
    ):
        raise Rejected("INVALID_ANNOTATION", "Provide distinct real reviewer IDs")
    if annotation.get("profile") == "formal" and (
        len(reviewers) < 2 or annotation.get("source_pdf_equivalence_checked") is not True
    ):
        raise Rejected(
            "FORMAL_REQUIRES_TWO_REVIEWERS",
            "Formal export needs two reviewers and source/PDF equivalence check",
        )
    if annotation.get("profile") not in ("formal", "exploratory_qc") or not annotation.get(
        "reason"
    ):
        raise Rejected("INVALID_ANNOTATION", "Specify profile and reason")
    for output in outputs:
        if file_hash(output["pdf"]) != output["pdf_sha256"]:
            raise Rejected("ANNOTATION_HASH_MISMATCH", "PDF changed before approval")
    write(folder / "human.json", {**annotation, "recorded_at": now()})
    export(root)


def export(root):
    root = Path(root)
    candidates, pairs, complete, failures, pre_review = [], [], [], [], []
    spec = read(root / "run.json")["spec"]
    conditions = spec["config"].get("conditions", CONDITIONS)
    fixtures = (
        spec["config"]["editor"]["kind"] == "fake" or spec["config"]["quality"]["kind"] == "fake"
    )
    for item in spec["manifest"]["papers"]:
        folder = root / "papers" / item["paper_id"]
        state = (
            read(folder / "state.json")
            if (folder / "state.json").exists()
            else {"status": "PENDING"}
        )
        if not (folder / "variants.json").exists():
            failures.append({"paper_id": item["paper_id"], **state})
            continue
        variants = read(folder / "variants.json")
        annotation = read(folder / "human.json") if (folder / "human.json").exists() else None
        hashes = {v["condition"]: v.get("pdf_sha256") for v in variants}
        profile_complete = [v["condition"] for v in variants] == list(conditions) and all(
            v.get("pdf") and v["status"] in ("AUTO_PASS", "NEEDS_HUMAN") for v in variants
        )
        approved = bool(
            profile_complete
            and annotation
            and annotation.get("approved")
            and annotation.get("variant_hashes") == hashes
            and not fixtures
        )
        good = []
        for v in variants:
            if "pdf" not in v or v["status"] not in ("AUTO_PASS", "NEEDS_HUMAN"):
                failures.append({"paper_id": item["paper_id"], **v})
                continue
            if file_hash(v["pdf"]) != v["pdf_sha256"]:
                raise Rejected("EXPORT_HASH_MISMATCH", v["pdf"])
            if file_hash(folder / "baseline/paper.pdf") != v["baseline_pdf_sha256"]:
                raise Rejected("EXPORT_HASH_MISMATCH", "Baseline modified")
            row = {
                "paper_id": item["paper_id"],
                "year": item.get("year"),
                "strategy": spec["config"].get("strategy"),
                **v,
                "baseline_pdf": str((folder / "baseline/paper.pdf").resolve()),
                "original_pdf": str((folder / "original.pdf").resolve())
                if (folder / "original.pdf").exists()
                else None,
                "reference_record": item.get("reference_record"),
                "qc_profile": annotation["profile"]
                if approved
                else "synthetic_fixture"
                if fixtures
                else "automated_candidate",
                "human_approved": approved,
                "official_rating_is_variant_ground_truth": False,
            }
            candidates.append(row)
            good.append(row)
            if approved:
                pairs.append(row)
        if profile_complete and all(v["status"] == "AUTO_PASS" for v in good):
            pre_review.extend(good)
        if profile_complete and approved:
            complete.append(
                {
                    "paper_id": item["paper_id"],
                    "conditions": [v["condition"] for v in good],
                    "variant_hashes": hashes,
                    "qc_profile": annotation["profile"],
                }
            )
    jsonl(root / "exports/paired_candidates.jsonl", candidates)
    jsonl(
        root / "exports/pre_review_inputs.jsonl",
        pre_review,
    )
    jsonl(root / "exports/paired_pdf.jsonl", pairs)
    jsonl(root / "exports/complete_profiles.jsonl", complete)
    jsonl(root / "exports/complete_seven.jsonl", [r for r in complete if len(r["conditions"]) == 7])
    jsonl(root / "exports/failures.jsonl", failures)
    write(
        root / "exports/summary.json",
        {
            "candidate_conditions": len(candidates),
            "approved_conditions": len(pairs),
            "complete_approved_papers": len(complete),
            "failures": len(failures),
            "synthetic_fixture": fixtures,
            "profile_conditions": list(conditions),
        },
    )
    (root / "exports/DATA_CARD.md").write_text(
        "# Paired PDF dataset\n\n"
        "Candidates are not human-approved. Original PDFs and same-source recompiled V00 controls are distinct. "
        "Synthetic metric changes are benchmark interventions, not experiments performed by authors. "
        "Official scores only describe their saved source snapshot. Compilation failures and missing conditions are retained. "
        "Fake-editor or fake-QA runs cannot enter the human-approved dataset.\n"
    )
    return read(root / "exports/summary.json")
