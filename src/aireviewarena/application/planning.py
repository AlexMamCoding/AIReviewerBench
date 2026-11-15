import datetime as dt
import os
import random
import uuid
from dataclasses import asdict
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

from aireviewarena.adapters.config import Config, Pricing, load_config
from aireviewarena.adapters.reference_data.openreview import load_rubric
from aireviewarena.adapters.review_output import PROBE_SCHEMA, review_schema
from aireviewarena.adapters.storage.filesystem import (
    canonical,
    digest,
    get_document,
    read_json,
    safe_id,
    write_json,
)
from aireviewarena.adapters.storage.sqlite import run_database
from aireviewarena.adapters.visual_input import paper_visuals
from aireviewarena.application.build_variants import (
    paper_manifest,
    validate_variants,
    variant_index,
)
from aireviewarena.domain.models import ImageInput, ModelRequest
from aireviewarena.domain.rubric import rating_number
from aireviewarena.domain.variants import estimate_tokens


class _GuidelinesText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def _public_rubric(path, data):
    if data.get("official"):
        parser = _GuidelinesText()
        parser.feed((path.parent / data["guidelines_file"]).read_text(encoding="utf-8"))
        guidelines = "\n".join(parser.parts)
    else:
        guidelines = data["guidelines"]
    return {"guidelines": guidelines, "official_schema": data["official_schema"]}


def _pricing(config):
    pricing = read_json(Path(config.execution.pricing_snapshot))
    Pricing.model_validate(pricing)
    if pricing.get("model") != config.provider.model:
        raise ValueError("Pricing snapshot model mismatch")
    if config.provider.kind != "fake" and not pricing.get("source_url"):
        raise ValueError("Formal pricing requires a source URL")
    return pricing


def _capability(config):
    p = config.provider
    if p.kind == "fake":
        return {
            "model": "fake-v1",
            "context_tokens": p.context_tokens,
            "fixture": True,
            "expected_returned_model": "fake-v1",
            "thinking_modes": ["disabled"],
        }
    if not p.capability_snapshot:
        raise ValueError("A verified, dated provider capability snapshot is required")
    data = read_json(Path(p.capability_snapshot))
    checks = (
        data.get("verified") is True,
        data.get("model") == p.model,
        bool(data.get("as_of")),
        bool(data.get("source_url")),
        data.get("json_object") is True,
        data.get("tool_choice_none") is True,
        p.context_tokens <= data.get("context_tokens", 0),
        p.max_output_tokens <= data.get("max_output_tokens", 0),
        p.thinking_mode in data.get("thinking_modes", []),
        bool(data.get("expected_returned_model")),
    )
    if not all(checks):
        raise ValueError("Configuration exceeds or contradicts verified provider capabilities")
    if config.input.mode == "normalized_source_text_with_images" and not data.get("vision"):
        raise ValueError("Visual input requires verified model vision capabilities")
    if "REQUIRED_" in p.model + p.model_snapshot:
        raise ValueError("Model/version placeholders must be resolved")
    if not os.environ.get(p.api_key_env):
        raise ValueError(f"Missing environment variable: {p.api_key_env}")
    return data


def _reference(path, rubric, formal):
    data = read_json(Path(path))
    if data.get("snapshot") != "latest_public_snapshot" or not data.get("ratings"):
        raise ValueError("Historical ratings must identify a nonempty latest_public_snapshot")
    values = tuple(Decimal(str(r)) for r in data["ratings"])
    bounds = [rating_number(v) for v in rubric["rating_allowed_values"]]
    if not all(v.is_finite() and min(bounds) <= v <= max(bounds) for v in values):
        raise ValueError("Invalid historical rating")
    if formal and (not data.get("source_url") or data.get("fixture")):
        raise ValueError("Formal historical ratings require archived official provenance")
    return data


def _paper_entries(workspace, config, rubric):
    split = read_json(Path(config.experiment.split_manifest))
    entries, seen, source_splits = [], set(), {}
    for item in split["papers"]:
        paper = safe_id(item["paper_id"])
        if paper in seen or item["split"] not in {"development", "test", "pilot"}:
            raise ValueError("Duplicate paper or invalid split")
        seen.add(paper)
        manifest = paper_manifest(workspace, paper)
        source = manifest["bundle_hash"]
        if source in source_splits:
            raise ValueError("Same base paper appears under multiple IDs/splits")
        source_splits[source] = item["split"]
        validate_variants(
            workspace, paper, require_human=True, formal=config.provider.kind != "fake"
        )
        index = variant_index(workspace, paper)
        if set(index["conditions"]) != set(config.variants.conditions):
            raise ValueError("Built conditions differ from configured conditions")
        if index.get("packaging_policy", "content_preserving") != config.variants.packaging_policy:
            raise ValueError("Built packaging policy differs from configured packaging policy")
        reference = _reference(item["reference_file"], rubric, config.provider.kind != "fake")
        human = read_json(workspace / "private_labels" / paper / "human_validation.json")
        images, visual_manifest = paper_visuals(workspace, config, paper, manifest["document_hash"])
        coverage = _input_coverage(
            workspace, manifest["document_hash"], config, images, visual_manifest
        )
        entries.append(
            {
                "paper_id": paper,
                "split": item["split"],
                "manifest": manifest,
                "variants": index,
                "reference": reference,
                "human_validation": human,
                "input_coverage": coverage,
                "visual_input": visual_manifest,
            }
        )
    if not entries:
        raise ValueError("Split manifest contains no papers")
    return entries


def _input_coverage(workspace, document_hash, config, images, visual_manifest):
    coverage = read_json(workspace / "normalized" / document_hash / "input_coverage.json")
    if not images:
        return coverage
    supplied = {image.source for image in images}
    return {
        **coverage,
        "input_mode": config.input.mode,
        "visual_content_visible": True,
        "visual_image_count": len(images),
        "visual_manifest_hash": visual_manifest["manifest_hash"],
        "visual_sources": sorted(supplied),
        "archived_not_visible": [
            source for source in coverage.get("archived_not_visible", []) if source not in supplied
        ],
        "limitations": ["Figure rasterization and provider resizing may lose detail"],
    }


def make_request(
    kind,
    prompt,
    rubric_public,
    document=None,
    title=None,
    output_mode="full_review",
    image_inputs=(),
):
    if kind == "probe":
        schema = PROBE_SCHEMA
        material = "Title:\n" + title
    else:
        schema = review_schema(rubric_public["official_schema"], output_mode)
        material = "<manuscript>\n" + document.visible() + "\n</manuscript>"
        if image_inputs:
            material += "\n\nOriginal manuscript figures follow in this order:\n" + "\n".join(
                f"Image {i + 1}: {image.source}" for i, image in enumerate(image_inputs)
            )
    system = (
        prompt + "\nRubric:\n" + canonical(rubric_public) + "\nJSON schema:\n" + canonical(schema)
    )
    return ModelRequest(
        kind, (("system", system), ("user", material)), canonical(schema), image_inputs
    )


def task_identity(request, config, replicate):
    provider = config.provider.model_dump(
        mode="json", exclude={"api_key_env", "timeout_seconds", "capability_snapshot"}
    )
    return digest(
        {
            "visible_request": asdict(request),
            "provider": provider,
            "input_mode": config.input.mode,
            "schema_version": "1",
            "replicate_id": replicate,
        }
    )


def estimate_reservation(request, config, pricing):
    input_count = _input_token_bound(request)
    return (
        input_count * float(pricing["input_per_million"])
        + config.provider.max_output_tokens * float(pricing["output_per_million"])
    ) / 1_000_000


def context_size(request, config):
    return _input_token_bound(request) + config.provider.max_output_tokens


def _input_token_bound(request):
    text = {
        "messages": request.messages,
        "output_schema_json": request.output_schema_json,
        "task_kind": request.task_kind,
    }
    # Official Flash vision guide caps each image at 1024 inference tokens.
    # Base64 bytes are HTTP transport and must not be counted as text tokens.
    return estimate_tokens(canonical(text)) + 256 + 1024 * len(request.image_inputs)


def prepare(workspace, config_path):
    config = load_config(Path(config_path))
    rubric = load_rubric(Path(config.experiment.rubric_snapshot), config.provider.kind == "fake")
    capabilities, pricing = _capability(config), _pricing(config)
    papers = _paper_entries(workspace, config, rubric)
    public = _public_rubric(Path(config.experiment.rubric_snapshot), rubric)
    prompts = {
        "probe": Path(config.review.title_prompt).read_text(encoding="utf-8"),
        "review": Path(config.review.prompt).read_text(encoding="utf-8"),
    }
    for text in prompts.values():
        if "json" not in text.lower():
            raise ValueError("Prompts must explicitly request JSON output")
    return config, rubric, capabilities, pricing, papers, public, prompts


def _tasks(workspace, config, papers, public, prompts):
    tasks, requests, exclusions = [], {}, {}
    rng = random.Random(config.experiment.seed)
    paper_order = rng.sample(papers, k=len(papers))
    for paper in paper_order:
        request = make_request("probe", prompts["probe"], public, title=paper["manifest"]["title"])
        task = _task(request, config, paper["paper_id"], None, 0)
        tasks.append(task)
        requests[task["task_id"]] = request
        paper["probe_task_id"] = task["task_id"]
    # Rotate a shuffled condition order across papers and repetitions, then shuffle paper order
    # in each position. This interleaves conditions throughout the run.
    conditions = rng.sample(list(config.variants.conditions), k=len(config.variants.conditions))
    paper_indices = {paper["paper_id"]: index for index, paper in enumerate(paper_order)}
    visuals = {
        p["paper_id"]: paper_visuals(
            workspace, config, p["paper_id"], p["manifest"]["document_hash"]
        )[0]
        for p in paper_order
    }
    for replicate in range(config.review.replicates):
        for position in range(len(conditions)):
            for paper in rng.sample(paper_order, k=len(paper_order)):
                index = paper_indices[paper["paper_id"]]
                condition = conditions[(position + index + replicate) % len(conditions)]
                key = paper["variants"]["conditions"][condition]
                document = get_document(workspace, key)
                request = make_request(
                    "review",
                    prompts["review"],
                    public,
                    document=document,
                    output_mode=config.review.output_mode,
                    image_inputs=visuals[paper["paper_id"]],
                )
                _check_body_limit(request, config)
                if context_size(request, config) > config.provider.context_tokens:
                    exclusions[paper["paper_id"]] = "context_exceeded"
                task = _task(request, config, paper["paper_id"], condition, replicate)
                tasks.append(task)
                requests[task["task_id"]] = request
    for ordinal, task in enumerate(tasks):
        task["ordinal"] = ordinal
    return tasks, requests, exclusions


def _check_body_limit(request, config):
    if request.image_inputs:
        from aireviewarena.adapters.providers.deepseek import DeepSeekProvider

        payload = DeepSeekProvider(config.provider).payload(request)
        if len(canonical(payload).encode("utf-8")) > 48 * 1024**2:
            raise ValueError("Inline multimodal request exceeds the official 48 MiB body limit")


def _task(request, config, paper, condition, replicate):
    return {
        "task_id": task_identity(request, config, replicate),
        "kind": request.task_kind,
        "paper_id": paper,
        "condition": condition,
        "replicate": replicate,
        "ordinal": 0,
    }


def plan(workspace, config_path, dry_run=False):
    config, rubric, capabilities, pricing, papers, public, prompts = prepare(workspace, config_path)
    tasks, requests, exclusions = _tasks(workspace, config, papers, public, prompts)
    estimate = sum(estimate_reservation(r, config, pricing) for r in requests.values())
    summary = {
        "paper_count": len(papers),
        "condition_count": len(config.variants.conditions),
        "review_calls_upper_bound": sum(t["kind"] == "review" for t in tasks),
        "probe_calls": sum(t["kind"] == "probe" for t in tasks),
        "estimated_max_cost_usd_per_attempt": estimate,
        "exclusions": exclusions,
        "pending_human_confirmations": [],
        "dry_run": dry_run,
    }
    if dry_run:
        return summary
    run_id = "run-" + uuid.uuid4().hex[:16]
    root = workspace / "runs" / run_id
    root.mkdir(parents=True)
    frozen = {
        "run_id": run_id,
        "created_at": dt.datetime.now(dt.UTC).isoformat(),
        "config": config.model_dump(mode="json"),
        "rubric": rubric,
        "capabilities": capabilities,
        "pricing": pricing,
        "papers": papers,
        "tasks": tasks,
        "exclusions": exclusions,
        "public_rubric": public,
        "prompts": prompts,
        "summary": summary,
        "estimation_method": (
            "Text UTF-8 byte bound plus 256 overhead and 1024 tokens per image; "
            "base64 transport bytes excluded from inference token counts"
        ),
    }
    frozen["plan_hash"] = digest(frozen)
    for task_id, request in requests.items():
        write_json(root / "requests" / f"{task_id}.json", asdict(request))
    write_json(root / "run_plan.json", frozen)
    write_json(root / "resolved_config.json", config.model_dump(mode="json"))
    with run_database(root / "tasks.sqlite") as db:
        db.add_tasks(tasks)
        for task in tasks:
            if task["paper_id"] in exclusions:
                db.status(
                    task["task_id"], "context_exceeded", reason="All paired conditions excluded"
                )
    return {**summary, "run_id": run_id}


def load_plan(workspace, run_id):
    root = workspace / "runs" / safe_id(run_id)
    data = read_json(root / "run_plan.json")
    expected = data.pop("plan_hash")
    if digest(data) != expected:
        raise ValueError("Frozen run plan hash mismatch")
    data["plan_hash"] = expected
    return root, data, Config.model_validate(data["config"])


def load_request(root, task_id):
    data = read_json(root / "requests" / f"{safe_id(task_id)}.json")
    return ModelRequest(
        data["task_kind"],
        tuple(tuple(m) for m in data["messages"]),
        data["output_schema_json"],
        tuple(ImageInput(**image) for image in data.get("image_inputs", [])),
    )
