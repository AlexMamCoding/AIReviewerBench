import shutil
from pathlib import Path

import pytest
from paperpipe.common import file_hash, read, write
from paperpipe.demo import fixture
from paperpipe.pipeline import export
from paperpipe.review_portal import render
from paperpipe.strategies import strategy


@pytest.fixture
def profile(tmp_path):
    manifest = fixture(tmp_path / "input")
    manifest["papers"][0].update(year=2025, title="Example <safe> title")
    root = tmp_path / "datasets/ICLR/processed/test-profile"
    write(
        root / "run.json",
        {
            "spec": {
                "manifest": manifest,
                "config": {
                    "conditions": ["V00", "V10"],
                    "strategy": strategy("S01"),
                    "editor": {"kind": "api"},
                    "quality": {"kind": "api"},
                },
            }
        },
    )
    folder = root / "papers/fictional_demo"
    baseline = folder / "baseline/paper.pdf"
    baseline.parent.mkdir(parents=True)
    shutil.copyfile(Path(manifest["papers"][0]["source"]) / "figure.pdf", baseline)
    variants = [
        {
            "condition": condition,
            "status": "AUTO_PASS",
            "pdf": str(baseline),
            "pdf_sha256": file_hash(baseline),
            "baseline_pdf_sha256": file_hash(baseline),
        }
        for condition in ("V00", "V10")
    ]
    write(folder / "variants.json", variants)
    return root, folder, variants


def test_failed_condition_cannot_leave_unpaired_pre_review_input(profile):
    root, folder, variants = profile
    variants[1] = {"condition": "V10", "status": "COMPILE_FAILED"}
    write(folder / "variants.json", variants)
    result = export(root)
    assert result["candidate_conditions"] == 1  # Kept for inspection only.
    assert (root / "exports/pre_review_inputs.jsonl").read_text() == ""
    assert (root / "exports/paired_pdf.jsonl").read_text() == ""


def test_needs_human_is_excluded_from_automatic_pre_review_input(profile):
    root, folder, variants = profile
    variants[1]["status"] = "NEEDS_HUMAN"
    write(folder / "variants.json", variants)
    export(root)
    assert (root / "exports/pre_review_inputs.jsonl").read_text() == ""


def test_two_condition_approved_profile_is_counted_without_becoming_seven(profile):
    root, folder, variants = profile
    write(
        folder / "human.json",
        {
            "approved": True,
            "profile": "exploratory_qc",
            "variant_hashes": {v["condition"]: v["pdf_sha256"] for v in variants},
        },
    )
    result = export(root)
    assert result["complete_approved_papers"] == 1
    assert result["approved_conditions"] == 2
    assert len((root / "exports/pre_review_inputs.jsonl").read_text().splitlines()) == 2
    assert len((root / "exports/complete_profiles.jsonl").read_text().splitlines()) == 1
    assert (root / "exports/complete_seven.jsonl").read_text() == ""


def test_title_portal_groups_multiple_runs_and_escapes_titles(profile):
    root, _, _ = profile
    write(root.parent / "second/run.json", read(root / "run.json"))
    datasets = root.parents[2]
    result = render(datasets)
    assert result["paper_count"] == 1
    index = read(datasets / "review_index.json")
    assert len(index["papers"]) == 2 and len(index["catalog"]) == 1
    page = (datasets / "review/papers/fictional_demo.html").read_text()
    assert "Example &lt;safe&gt; title" in page
    assert "test-profile" in page and "second" in page
    assert "策略 Prompt 索引" in page
    assert 'id="size"' in (datasets / "index.html").read_text()
