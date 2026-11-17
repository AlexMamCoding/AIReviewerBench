"""Opt-in actual offline bwrap compilation; no paid API or author manuscripts."""

import os
from pathlib import Path

import pytest
from paperpipe.cli import direct
from paperpipe.common import Rejected, file_hash, read, write
from paperpipe.configuration import load_config
from paperpipe.demo import fixture
from paperpipe.pipeline import approve, export, run
from paperpipe.quality import pdf_input

pytestmark = pytest.mark.skipif(
    os.environ.get("PAPERPIPE_INTEGRATION") != "1",
    reason="Set PAPERPIPE_INTEGRATION=1 for actual isolated compilation",
)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("real-compile")
    manifest = fixture(root / "input")
    config = load_config(Path(__file__).parents[1] / "configs/local.bwrap.fake.json")
    result = run(root / "run", manifest, config)
    assert result["complete_auto_candidates"] == 1, read(
        root / "run/papers/fictional_demo/state.json"
    )
    return root / "run", manifest, config


def test_actual_seven_pdf_outputs_and_original_assets(built):
    root, manifest, _ = built
    folder = root / "papers/fictional_demo"
    outputs = read(folder / "variants.json")
    assert len(outputs) == 7 and all(o["status"] == "AUTO_PASS" for o in outputs)
    assert all(Path(o["pdf"]).read_bytes().startswith(b"%PDF-") for o in outputs)
    assert all(o["environment_hash"] == outputs[0]["environment_hash"] for o in outputs)
    for o in outputs:
        if o["condition"] != "V00":
            assert file_hash(
                folder / "variants" / o["condition"] / "source/figure.pdf"
            ) == file_hash(folder / "input/figure.pdf")
    assert "65.0" in read(folder / "variants/V01/input.json")["text"]
    e = read(folder / "variants/E11/programmatic.json")["gold_issues"][0]
    assert e["visible"] and e["expected"] == "4" and e["reported"] == "3.0"
    assert "Original Supplement" in read(folder / "variants/V11/input.json")["text"]


def test_actual_resume_reuses_pdfs_and_api_receipts(built):
    root, manifest, config = built
    pdfs = [Path(o["pdf"]) for o in read(root / "papers/fictional_demo/variants.json")]
    receipts = list(root.rglob("result.json"))
    before = {str(p): (p.stat().st_mtime_ns, file_hash(p)) for p in pdfs + receipts}
    assert run(root, manifest, config)["complete_auto_candidates"] == 1
    assert {str(p): (p.stat().st_mtime_ns, file_hash(p)) for p in pdfs + receipts} == before


def test_fake_data_never_enters_approved_export_and_hashes_are_checked(built):
    root, _, _ = built
    outputs = read(root / "papers/fictional_demo/variants.json")
    annotation = {
        "variant_hashes": {o["condition"]: o["pdf_sha256"] for o in outputs},
        "approved": True,
        "reviewers": ["TEST_FIXTURE_NOT_A_PERSON"],
        "profile": "exploratory_qc",
        "reason": "Unit-test fixture, not human scientific acceptance",
    }
    approve(root, "fictional_demo", annotation)
    result = export(root)
    assert result["candidate_conditions"] == 7 and result["approved_conditions"] == 0
    annotation["variant_hashes"]["V00"] = "changed"
    with pytest.raises(Rejected):
        approve(root, "fictional_demo", annotation)


def test_direct_pipeline_reads_actual_pdf(built, tmp_path):
    root, _, _ = built
    baseline = root / "papers/fictional_demo/baseline/paper.pdf"
    result = direct(
        {"papers": [{"paper_id": "one", "original_pdf": str(baseline)}]}, tmp_path / "direct"
    )
    assert result["pdf_ready"] == 1 and result["failed"] == 0
    assert read(tmp_path / "direct/inputs/one.json")["all_pages"] is True


def test_actual_ai_scientist_load_paper_without_unrelated_llm_dependencies(built):
    root, _, config = built
    scientist = os.environ.get("AI_SCIENTIST_ROOT")
    if not scientist:
        pytest.skip("Set AI_SCIENTIST_ROOT for the optional parser integration")
    result = pdf_input(
        root / "papers/fictional_demo/baseline/paper.pdf",
        parser="ai_scientist",
        scientist_root=scientist,
    )
    assert "fictional" in result["text"].lower()
    assert result["parser_evidence"]["source_sha256"]


def test_actual_bad_baseline_excludes_pair_before_editor(tmp_path):
    manifest = fixture(tmp_path / "input")
    main = Path(manifest["papers"][0]["source"]) / "main.tex"
    main.write_text(main.read_text().replace("\\maketitle", "\\undefinedPaperpipeCommand"))
    config = load_config(Path(__file__).parents[1] / "configs/local.bwrap.fake.json")
    result = run(tmp_path / "run", manifest, config)
    assert result["statuses"] == {"BASELINE_COMPILE_FAILED": 1}
    assert not list((tmp_path / "run").rglob("result.json"))
    assert read(tmp_path / "run/exports/summary.json")["candidate_conditions"] == 0


def test_packaging_profile_and_skip_completed_resume(tmp_path):
    manifest = fixture(tmp_path / "input")
    plan_path = Path(manifest["papers"][0]["fake_plan"])
    write(plan_path, {"packaging": read(plan_path)["packaging"]})
    config = load_config(Path(__file__).parents[1] / "configs/local.bwrap.fake.json")
    config.update(conditions=["V00", "V10"], verify_invariance=True)
    config["editor"]["prompt_file"] = "packaging_editor.txt"
    config["upstream"] = {"root": str(Path(__file__).resolve().parents[3])}
    result = run(tmp_path / "run", manifest, config, max_new=1)
    assert result["complete_auto_candidates"] == 1
    paths = list((tmp_path / "run").rglob("*.pdf"))
    times = {str(p): p.stat().st_mtime_ns for p in paths}
    run(tmp_path / "run", manifest, config, max_new=1)
    assert read(tmp_path / "run/last_execution.json")["skipped_completed"] == 1
    assert {str(p): p.stat().st_mtime_ns for p in paths} == times
    assert (
        read(tmp_path / "run/papers/fictional_demo/variants/V10/invariance.json")["status"]
        == "PASS"
    )
