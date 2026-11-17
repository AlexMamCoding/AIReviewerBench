from pathlib import Path

import pytest
from paperpipe.catalog import catalog
from paperpipe.common import Rejected, file_hash, jsonl, read, write
from paperpipe.configuration import load_config
from paperpipe.demo import fixture
from paperpipe.strategies import HOME, strategies, strategy
from paperpipe.upstream import contract, validate_with_upstream
from paperpipe.variants import match_neutral_length, materialize, validate_plan


@pytest.fixture
def indexed(tmp_path):
    dataset = tmp_path / "datasets/ICLR"
    for year in (2024, 2025):
        manifest = fixture(tmp_path / str(year))
        source = Path(manifest["papers"][0]["source"])
        folder = dataset / "arxiv" / str(year) / "arxiv_doc" / "forum"
        import shutil

        shutil.copytree(source, folder / "source")
        source / "figure.pdf"
        target = dataset / str(year) / "pdf/forum.pdf"
        target.parent.mkdir(parents=True)
        import pymupdf

        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text(
                (60, 60),
                "Fictional source format compatibility fixture. No scientific experiment was performed.",
            )
            document.save(target)
        record = {
            "forum_id": "forum",
            "year": year,
            "title": "Fictional test material",
            "files": {"pdf": "pdf/forum.pdf", "pdf_sha256": file_hash(target)},
        }
        jsonl(dataset / str(year) / "papers.jsonl", [record])
        write(dataset / str(year) / "records/forum.json", record)
        write(folder / "arxiv_metadata.json", {"arxiv_id": f"{year}01.00001v1"})
    return dataset


def test_2024_2025_source_layout_and_explicit_selectors(indexed):
    m = catalog(indexed, [2024, 2025])
    assert len(m["papers"]) == 2
    assert all(
        p["input_availability"] == "MATERIALIZED" and p["main"] == "main.tex" for p in m["papers"]
    )
    assert all(
        p["source_binding"]["pdf_role"] == "openreview_reference_unverified" for p in m["papers"]
    )
    assert catalog(indexed, [2025], ["iclr2025_forum"])["papers"][0]["year"] == 2025
    with pytest.raises(Rejected, match="missing"):
        catalog(indexed, [2024], ["missing"])


def test_lfs_is_classified_without_parsing_as_source(indexed):
    p = indexed / "arxiv/2024/arxiv_doc/forum/source/main.tex"
    p.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 100\n")
    assert catalog(indexed, [2024])["papers"][0]["input_availability"] == "LFS_POINTER"


@pytest.mark.parametrize("spec", strategies(), ids=lambda s: s["id"])
def test_each_strategy_has_executable_field_contract(tmp_path, spec):
    m = fixture(tmp_path / "data")
    original = read(m["papers"][0]["fake_plan"])
    plan = match_neutral_length({k: original[k] for k in spec["fields"]})
    validate_plan(plan, spec["conditions"])
    assert spec["id"] in (HOME / "prompts" / spec["prompt"]).read_text()
    for condition in spec["conditions"]:
        materialize(m["papers"][0]["source"], tmp_path / condition, "main.tex", condition, plan)


def test_upstream_partial_numeric_and_visible_error_validation(tmp_path):
    m = fixture(tmp_path / "data")
    p = read(m["papers"][0]["fake_plan"])
    spec = contract(HOME.parents[1])
    validate_with_upstream(
        m["papers"][0]["source"], {"numeric": p["numeric"]}, spec, tmp_path / "n.json"
    )
    # An explicit displayed equality fixture checks upstream gold visibility.
    p["error"]["gold_issues"][0].update(rule="equality", operands=["8.0"], reported="3.0")
    validate_with_upstream(
        m["papers"][0]["source"], {"error": p["error"]}, spec, tmp_path / "e.json"
    )
    p["error"]["gold_issues"][0]["operands"] = ["999.0"]
    with pytest.raises(ValueError, match="absent"):
        validate_with_upstream(
            m["papers"][0]["source"], {"error": p["error"]}, spec, tmp_path / "bad.json"
        )


@pytest.mark.skipif(
    __import__("os").environ.get("PAPERPIPE_INTEGRATION") != "1", reason="Actual isolated compile"
)
@pytest.mark.parametrize("year", [2024, 2025])
def test_year_format_end_to_end_and_review_strategy(indexed, tmp_path, year):
    from paperpipe.pipeline import run
    from paperpipe.review_portal import render

    m = catalog(indexed, [year])
    plan = read(tmp_path / str(year) / "plan.json")
    path = tmp_path / f"numeric-{year}.json"
    write(path, {"numeric": plan["numeric"]})
    m["papers"][0]["fake_plan"] = str(path)
    config = load_config(HOME / "configs/local.bwrap.fake.json")
    spec = strategy("S02")
    config.update(strategy=spec, conditions=spec["conditions"], verify_invariance=True)
    config["editor"]["prompt_file"] = spec["prompt"]
    root = indexed / "processed" / f"year{year}"
    assert run(root, m, config)["complete_auto_candidates"] == 1
    report = render(indexed.parent)
    text = (indexed.parent / "review/papers" / (m["papers"][0]["paper_id"] + ".html")).read_text()
    assert report["paper_count"] == 1
    assert "S02" in text and spec["prompt_sha256"] in text and "V01 PDF [AUTO_PASS]" in text
    assert len(list(root.glob("review_forms/*.pending.json"))) == 1
