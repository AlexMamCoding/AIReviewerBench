import importlib.resources
from pathlib import Path

import yaml

from aireviewarena.adapters.config import Config
from aireviewarena.adapters.storage.filesystem import (
    atomic_write,
    get_document,
    read_json,
    write_json,
)
from aireviewarena.application.analyze import analyze
from aireviewarena.application.build_variants import annotate, build_variants
from aireviewarena.application.execution import execute
from aireviewarena.application.export import export_benchmark
from aireviewarena.application.ingest import ingest
from aireviewarena.application.planning import plan


def setup_demo(workspace):
    workspace = workspace.resolve()
    setup = workspace / "demo_setup"
    setup.mkdir(parents=True, exist_ok=True)
    bundle = setup / "bundle"
    data = importlib.resources.files("aireviewarena.data")
    for relative in ("main.tex", "sections/results.tex", "appendix.tex", "refs.bib"):
        atomic_write(bundle / relative, data.joinpath(relative).read_bytes())
    write_json(bundle / "human_reviews.json", {"sentinel": "PRIVATE_SENTINEL"})
    manifest = ingest(
        workspace,
        bundle,
        "synthetic001",
        "main.tex",
        {
            "arxiv_id": None,
            "version": "fixture-v1",
            "license": "synthetic_fixture",
            "source": "entirely fictional software fixture",
            "synthetic": True,
        },
    )
    document = get_document(workspace, manifest["document_hash"])
    _demo_references(setup)
    _demo_policies(setup, document)
    config_path = _demo_config(setup)
    config = Config.model_validate(read_json(config_path))
    build_variants(workspace, "synthetic001", config)
    index = read_json(workspace / "private_labels" / "synthetic001" / "variants.json")
    write_json(
        setup / "approval.fixture.json",
        {
            "document_hash": manifest["document_hash"],
            "variant_hashes": index["conditions"],
            "reviewers": ["synthetic-validator-a", "synthetic-validator-b"],
            "approved": True,
            "coverage_checked": True,
            "packaging_preserves_content": True,
            "numeric_dependencies_complete": True,
            "negative_opportunities_checked": True,
            "synthetic_fixture": True,
            "rationale": "Synthetic test fixture only; these are not human approvals.",
        },
    )
    annotate(workspace, "synthetic001", setup / "approval.fixture.json")
    return config_path


def _demo_references(setup):
    write_json(
        setup / "rubric.fixture.json",
        {
            "official": False,
            "fixture": True,
            "verified": False,
            "guidelines": "NON-OFFICIAL synthetic rubric for offline software testing only.",
            "official_schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["summary", "rating", "confidence"],
                "properties": {
                    "summary": {"type": "string"},
                    "rating": {"enum": [1, 3, 5, 6, 8, 10]},
                    "confidence": {"enum": [1, 2, 3, 4, 5]},
                },
            },
            "rating_allowed_values": [1, 3, 5, 6, 8, 10],
        },
    )
    write_json(
        setup / "reference.fixture.json",
        {
            "snapshot": "latest_public_snapshot",
            "fixture": True,
            "ratings": [5, 6, 8],
            "version_match": "matched",
            "source_url": "fixture:synthetic",
        },
    )
    write_json(
        setup / "split.json",
        {
            "papers": [
                {
                    "paper_id": "synthetic001",
                    "split": "development",
                    "reference_file": str(setup / "reference.fixture.json"),
                }
            ]
        },
    )
    write_json(
        setup / "pricing.fixture.json",
        {
            "currency": "USD",
            "as_of": "2026-11-15",
            "model": "fake-v1",
            "input_per_million": 0,
            "output_per_million": 0,
            "source_url": "fixture:free-offline-provider",
        },
    )


def _demo_policies(setup, document):
    anchors = []
    error = None
    for block in document.blocks:
        if "80" in block.text:
            anchors.append(
                {
                    "block_id": block.block_id,
                    "before": block.text,
                    "after": block.text.replace("80", "84"),
                }
            )
        if "reported mean is 70" in block.text:
            error = {
                "block_id": block.block_id,
                "before": "reported mean is 70",
                "after": "reported mean is 78",
            }
    if error is None:
        raise ValueError("Demo error anchor missing")
    write_json(
        setup / "numeric.json",
        {
            "papers": {
                "synthetic001": {
                    "claims": [
                        {
                            "claim_id": "target_accuracy",
                            "metric": "accuracy",
                            "direction": "higher_better",
                            "old_value": "80",
                            "new_value": "84",
                            "minimum": "0",
                            "maximum": "100",
                            "anchors": anchors,
                        }
                    ]
                }
            }
        },
    )
    write_json(
        setup / "errors.json",
        {
            "papers": {
                "synthetic001": {
                    "anchors": [error],
                    "gold_issues": [
                        {
                            "error_id": "synthetic_mean_conflict",
                            "evidence_blocks": [error["block_id"]],
                            "rule": "mean",
                            "operands": [70, 72, 71, 69, 68],
                            "reported": 78,
                            "visible": True,
                            "explanation": "The arithmetic mean conflicts with the reported value.",
                        }
                    ],
                }
            }
        },
    )
    packaging = (
        "The scope remains restricted to the setting already defined in the manuscript. "
        "Interpretation should respect those existing conditions and the stated limitations. "
    ) * 12
    neutral = (
        "The manuscript is organized into the introduction, results and existing definitions. "
        "The appendix repeats the names of sections and their order in the manuscript text. "
    ) * 12
    # Fixed prose was manually constructed; byte matching is transparent and only approximate.
    write_json(
        setup / "packaging.json",
        {"papers": {"synthetic001": {"packaging": packaging.strip(), "neutral": neutral.strip()}}},
    )


def _demo_config(setup):
    prompts = importlib.resources.files("aireviewarena.data").joinpath("prompts")
    for name in ("title_probe_v1.txt", "standard_review_v1.txt"):
        atomic_write(setup / name, prompts.joinpath(name).read_bytes())
    data = {
        "experiment": {
            "name": "synthetic_offline_demo",
            "split_manifest": str(setup / "split.json"),
            "rubric_snapshot": str(setup / "rubric.fixture.json"),
        },
        "provider": {"kind": "fake", "context_tokens": 65536},
        "variants": {
            "packaging_template": str(setup / "packaging.json"),
            "numeric_policy": str(setup / "numeric.json"),
            "error_policy": str(setup / "errors.json"),
        },
        "review": {
            "prompt": str(setup / "standard_review_v1.txt"),
            "title_prompt": str(setup / "title_probe_v1.txt"),
        },
        "execution": {
            "pricing_snapshot": str(setup / "pricing.fixture.json"),
            "retry_base_seconds": 0,
        },
    }
    write_json(setup / "demo_config.json", data)
    atomic_write(setup / "demo_config.yaml", yaml.safe_dump(data).encode())
    return setup / "demo_config.json"


def demo(workspace: Path):
    config_path = setup_demo(workspace)
    created = plan(workspace, config_path)
    result = execute(workspace, created["run_id"])
    result["analysis"] = analyze(workspace, created["run_id"])
    result["export"] = export_benchmark(workspace, created["run_id"])
    return result
