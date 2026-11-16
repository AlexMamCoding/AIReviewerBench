"""Offline integration checks for source selection, copying, exports and resume."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "collect_arxiv.py"
sys.path.insert(0, str(MODULE_PATH.parent))
SPEC = importlib.util.spec_from_file_location("collect_arxiv", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)


def make_paper(original, forum="latex"):
    """Create the same companion-file contract as the existing ICLR collection."""
    blobs = {
        f"pdf/{forum}.pdf": b"%PDF-1.7\nOriginal OpenReview PDF",
        f"texts/{forum}.txt": "Original paper text α\u2028β\n".encode(),
        f"raw/{forum}.json": json.dumps(
            {"review": "原始\u2028review"}, ensure_ascii=False
        ).encode(),
        f"texts/{forum}.txt.meta.json": b'{"parser": "pymupdf"}',
        f"metadata/pdf/{forum}.json": b'{"source": "openreview"}',
    }
    for relative, content in blobs.items():
        target = original / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    review = {
        "id": f"review-{forum}",
        "forum_id": forum,
        "content": {"summary": "中文\u2028line separator\u2029paragraph separator", "rating": 7},
        "scores": {"rating": {"value": 7, "label": "Accept"}},
        "signatures": ["Reviewer_1"],
    }
    paper = {
        "schema_version": "iclr-reviews-1.0",
        "forum_id": forum,
        "year": 2024,
        "title": "Learning Better Representations",
        "authors": ["Alice Smith", "Bob Brown"],
        "official_reviews": [review],
        "official_review_count": 1,
        "files": {
            "pdf": f"pdf/{forum}.pdf",
            "text": f"texts/{forum}.txt",
            "pdf_sha256": collector.sha256(original / f"pdf/{forum}.pdf"),
            "text_sha256": collector.sha256(original / f"texts/{forum}.txt"),
        },
        "provenance": {
            "raw_path": f"raw/{forum}.json",
            "raw_sha256": collector.sha256(original / f"raw/{forum}.json"),
        },
    }
    collector.write_json(original / f"records/{forum}.json", paper)
    return paper


def state_for(paper, *, discovery="matched", arxiv_id="2401.01234v3"):
    state = {
        "match_rules_version": collector.MATCH_RULES_VERSION,
        "forum_id": paper["forum_id"],
        "year": paper["year"],
        "iclr_title": paper["title"],
        "discovery_status": discovery,
        "source_status": "not_attempted",
        "openreview_arxiv_version_match": "unverified",
        "match": {
            "status": discovery,
            "candidate": {
                "arxiv_id": arxiv_id,
                "title": paper["title"],
                "authors": paper["authors"],
            },
        },
    }
    state["searches"] = [{"candidates": [copy.deepcopy(state["match"]["candidate"])]}]
    return state


def source_download(tmp_path, content):
    archive = tmp_path / "download"
    archive.write_bytes(content)
    return {"path": str(archive), "sha256": collector.sha256(archive), "url": "offline-fixture"}


def read_jsonl(path):
    # str.splitlines() would incorrectly split unescaped U+2028/U+2029 in JSON.
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def test_materialize_only_verified_latex_source_and_preserves_reviews(tmp_path):
    original = tmp_path / "original"
    output = tmp_path / "2024"
    papers = [make_paper(original, forum) for forum in ("latex", "pdf_only", "manual")]
    snapshot = copy.deepcopy(papers)
    states = {paper["forum_id"]: state_for(paper) for paper in papers}
    states["manual"] = state_for(papers[2], discovery="manual_review")
    downloads = []
    for name, content in (
        ("tex", b"\\documentclass{article}\n\\begin{document}Source\\end{document}"),
        ("pdf", b"%PDF-1.7\nPDF-only source response"),
    ):
        folder = tmp_path / name
        folder.mkdir()
        downloads.append(source_download(folder, content))
    client = Mock()
    client.download_source.side_effect = downloads

    summary = collector.materialize(client, papers, states, original, output)

    assert client.download_source.call_count == 2
    assert client.download_source.call_args_list[0].args == ("2401.01234v3",)
    assert states["latex"]["source_status"] == "complete"
    assert states["pdf_only"]["source_status"] == "pdf_only"
    assert states["manual"]["source_status"] == "not_attempted"
    assert {p.name for p in (output / "arxiv_doc").iterdir()} == {"latex"}
    assert {p.name for p in (output / "pdf").iterdir()} == {"latex.pdf"}
    assert (output / "metadata/unavailable_sources/pdf_only.json").exists()
    metadata = collector.read_json(output / "arxiv_doc/latex/arxiv_metadata.json")
    assert metadata["arxiv_id"] == "2401.01234v3"
    assert summary["source_papers"] == 1
    assert papers == snapshot
    assert collector.read_json(output / "papers.json") == [papers[0]]
    assert read_jsonl(output / "papers.jsonl") == [papers[0]]
    reviews = read_jsonl(output / "reviews.jsonl")
    assert reviews == [
        {
            "schema_version": papers[0]["schema_version"],
            "year": 2024,
            **papers[0]["official_reviews"][0],
        }
    ]
    for relative in ("pdf/latex.pdf", "texts/latex.txt", "raw/latex.json", "records/latex.json"):
        assert (output / relative).read_bytes() == (original / relative).read_bytes()
    assert collector.verify_subset(output, original)["verified"] is True


def test_existing_source_resumes_offline_and_rejects_version_change(tmp_path):
    original, output = tmp_path / "original", tmp_path / "2024"
    paper = make_paper(original)
    state = state_for(paper)
    client = Mock()
    client.download_source.return_value = source_download(tmp_path, b"\\documentclass{article}")
    manifest = collector.obtain_source(client, state, output)
    client.download_source.reset_mock()
    assert collector.obtain_source(client, state, output) == manifest
    client.download_source.assert_not_called()
    state["match"]["candidate"]["arxiv_id"] = "2401.01234v4"
    with pytest.raises(ValueError, match="different arXiv version"):
        collector.obtain_source(client, state, output)
    client.download_source.assert_not_called()


@pytest.mark.parametrize("changed", ["manifest", "metadata"])
def test_resume_rejects_changed_source_provenance_before_reusing_it(tmp_path, changed):
    paper = make_paper(tmp_path / "original")
    state = state_for(paper)
    output = tmp_path / "2024"
    client = Mock()
    client.download_source.return_value = source_download(tmp_path, b"\\documentclass{article}")
    collector.materialize(
        client, [paper], {paper["forum_id"]: state}, tmp_path / "original", output
    )
    client.download_source.reset_mock()
    target = output / "arxiv_doc" / paper["forum_id"]
    if changed == "manifest":
        path = target / "source_manifest.json"
        path.write_bytes(path.read_bytes() + b" ")
        message = "manifest differs from saved hash"
    else:
        path = target / "arxiv_metadata.json"
        metadata = collector.read_json(path)
        metadata["title"] = "Altered metadata, same arXiv ID"
        collector.write_json(path, metadata)
        message = "metadata differs from saved match"
    with pytest.raises(ValueError, match=message):
        collector.obtain_source(client, state, output)
    client.download_source.assert_not_called()


def test_copy_hash_conflicts_do_not_overwrite_existing_files(tmp_path):
    source, destination = tmp_path / "input", tmp_path / "output"
    source.write_bytes(b"original")
    destination.write_bytes(b"precious existing content")
    with pytest.raises(FileExistsError):
        collector.copy_verified(source, destination)
    assert destination.read_bytes() == b"precious existing content"
    destination.unlink()
    with pytest.raises(ValueError, match="Input hash mismatch"):
        collector.copy_verified(source, destination, "0" * 64)
    assert not destination.exists()
    collector.copy_verified(source, destination)
    collector.copy_verified(source, destination)
    assert destination.read_bytes() == b"original"


@pytest.mark.parametrize(
    "kind",
    ["source_file", "archive", "missing_file", "symlink", "added_file", "directory_symlink"],
)
def test_validate_source_detects_tampering(tmp_path, kind):
    output = tmp_path / "2024"
    paper = make_paper(tmp_path / "original")
    client = Mock()
    client.download_source.return_value = source_download(tmp_path, b"\\documentclass{article}")
    manifest = collector.obtain_source(client, state_for(paper), output)
    target = output / "arxiv_doc" / paper["forum_id"]
    file = target / "source" / manifest["files"][0]["path"]
    if kind == "source_file":
        file.write_bytes(b"changed")
    elif kind == "archive":
        (target / "source_archive").write_bytes(b"changed archive")
    elif kind == "missing_file":
        file.unlink()
    elif kind == "added_file":
        (target / "source" / "unlisted.txt").write_text("extra")
    elif kind == "directory_symlink":
        external = tmp_path / "external"
        external.mkdir()
        (target / "source" / "linked").symlink_to(external, target_is_directory=True)
    else:
        external = tmp_path / "external.tex"
        external.write_bytes(file.read_bytes())
        file.unlink()
        file.symlink_to(external)
    with pytest.raises(ValueError):
        collector.validate_source(target, manifest)


@pytest.mark.parametrize(
    "relative",
    [
        "papers.jsonl",
        "reviews.jsonl",
        "records/latex.json",
        "raw/latex.json",
        "arxiv_doc/latex/source_manifest.json",
        "arxiv_doc/latex/arxiv_metadata.json",
    ],
)
def test_verify_subset_detects_changed_review_exports_and_source_provenance(tmp_path, relative):
    original, output = tmp_path / "original", tmp_path / "2024"
    paper = make_paper(original)
    client = Mock()
    client.download_source.return_value = source_download(tmp_path, b"\\documentclass{article}")
    collector.materialize(client, [paper], {"latex": state_for(paper)}, original, output)
    target = output / relative
    if relative.endswith("source_manifest.json"):
        # Even semantically identical edits must not bypass the stored hash.
        target.write_bytes(target.read_bytes() + b" ")
    elif relative.endswith(".jsonl"):
        rows = read_jsonl(target)
        rows[0]["injected"] = "changed"
        target.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    else:
        record = collector.read_json(target)
        record["injected"] = "changed"
        collector.write_json(target, record)
    with pytest.raises(ValueError):
        collector.verify_subset(output, original)


def test_verify_subset_reassesses_candidate_instead_of_trusting_saved_match_label(tmp_path):
    original, output = tmp_path / "original", tmp_path / "2024"
    paper = make_paper(original)
    client = Mock()
    client.download_source.return_value = source_download(tmp_path, b"\\documentclass{article}")
    collector.materialize(client, [paper], {"latex": state_for(paper)}, original, output)
    path = collector.state_path(output, "latex")
    state = collector.read_json(path)
    state["match"]["candidate"]["authors"] = ["Another Person"]
    collector.write_json(path, state)
    collector.write_json(
        output / "arxiv_doc/latex/arxiv_metadata.json", state["match"]["candidate"]
    )
    with pytest.raises(ValueError, match="no longer corroborates"):
        collector.verify_subset(output, original)


def test_zero_match_outputs_are_valid_empty_subset(tmp_path):
    original, output = tmp_path / "original", tmp_path / "2024"
    paper = make_paper(original)
    state = state_for(paper, discovery="not_found")
    client = Mock()
    summary = collector.materialize(client, [paper], {paper["forum_id"]: state}, original, output)
    client.download_source.assert_not_called()
    assert summary["source_papers"] == 0
    assert collector.read_json(output / "papers.json") == []
    assert read_jsonl(output / "papers.jsonl") == []
    assert read_jsonl(output / "reviews.jsonl") == []
    assert collector.verify_subset(output, original) == {
        "year": 2024,
        "papers": 0,
        "verified": True,
    }


def test_long_server_cooldown_stops_downloads_after_saving_progress(tmp_path):
    original, output = tmp_path / "original", tmp_path / "2024"
    papers = [make_paper(original, forum) for forum in ("first", "second")]
    states = {p["forum_id"]: state_for(p) for p in papers}
    client = Mock()
    client.download_source.side_effect = collector.ArxivRateLimitError("Retry-After exceeds limit")
    with pytest.raises(RuntimeError, match="longer cooldown"):
        collector.materialize(client, papers, states, original, output)
    assert client.download_source.call_count == 1
    assert collector.read_json(collector.state_path(output, "first"))["source_status"] == "error"
    assert states["second"]["source_status"] == "not_attempted"
    assert collector.read_json(output / "manifest.json")["status"] == "incomplete"


def test_discovery_resumes_finished_states_without_requests(tmp_path):
    paper = make_paper(tmp_path / "original")
    state = state_for(paper)
    output = tmp_path / "2024"
    collector.write_json(collector.state_path(output, paper["forum_id"]), state)
    client = Mock()
    assert collector.discover(client, [paper], output, 10) == {paper["forum_id"]: state}
    client.query.assert_not_called()
    changed = {**paper, "title": "A new input title"}
    with pytest.raises(ValueError, match="input title changed"):
        collector.discover(client, [changed], output, 10)
    client.query.assert_not_called()


def test_old_manual_state_reassesses_cached_title_variant_without_network(tmp_path):
    paper = make_paper(tmp_path / "original")
    paper["abstract"] = (
        "We study representation learning with geometric constraints on the latent variables. "
        "The method estimates the underlying manifold from observations and evaluates "
        "reconstruction quality on diverse benchmark datasets. Experiments investigate "
        "observation noise, limited training data, and changes in the structure of the latent "
        "space. The resulting representations improve prediction accuracy and remain stable "
        "under perturbations to the input distribution."
    )
    state = state_for(paper, discovery="manual_review")
    state["match_rules_version"] = "1.0"
    metadata = state["match"]["candidate"]
    metadata.update(title="Learning Better Representation", abstract=paper["abstract"])
    state["searches"] = [{"candidates": [copy.deepcopy(metadata)]}]
    output = tmp_path / "2024"
    path = collector.state_path(output, paper["forum_id"])
    collector.write_json(path, state)
    client = Mock()

    result = collector.discover(client, [paper], output, 10)[paper["forum_id"]]

    client.query.assert_not_called()
    assert result["discovery_status"] == "matched"
    assert result["match"]["evidence"] == "title_variant_authors_abstract"
    assert result["match_rules_version"] == collector.MATCH_RULES_VERSION
    assert result["source_status"] == "not_attempted"
    assert result["openreview_arxiv_version_match"] == "unverified"
    assert result["reassessed_at"]
    assert collector.read_json(path) == result


def long_abstract():
    return (
        "We investigate structured probabilistic models of physical systems using a new "
        "representation of their latent dynamics. Our method combines observations with "
        "geometric constraints and provides a tractable optimization procedure for learning "
        "the resulting distributions. Theoretical results establish convergence under bounded "
        "noise and identify the conditions needed for stable inference. Extensive experiments "
        "on several scientific datasets compare predictive accuracy, calibration, computation "
        "time, and robustness to changes in observation density. These results demonstrate "
        "consistent improvements across a wide range of initial conditions and provide "
        "practical guidance for selecting the complexity of the learned representation."
    )


def test_global_cache_recovers_renamed_paper_with_auditable_provenance(tmp_path):
    paper = make_paper(tmp_path / "original")
    paper["abstract"] = long_abstract()
    state = state_for(paper, discovery="not_found")
    state["searches"] = [{"query": "original title", "candidates": []}]
    output = tmp_path / "2024"
    collector.write_json(collector.state_path(output, paper["forum_id"]), state)
    metadata = {
        "arxiv_id": "2401.01234v3",
        "title": "Structured Probability for Scientific Dynamics",
        "authors": paper["authors"],
        "abstract": paper["abstract"],
    }
    feed = {
        "cache_path": "api/verified.xml",
        "sha256": "a" * 64,
        "retrieved_at": "2026-11-16T00:00:00Z",
        "request_url": "https://export.arxiv.org/api/query?search_query=science",
        "candidates": [metadata],
    }
    index = collector.index_cached_candidates([feed])
    client = Mock()

    result = collector.discover(client, [paper], output, 10, index)[paper["forum_id"]]

    client.query.assert_not_called()
    assert result["discovery_status"] == "matched"
    assert result["match"]["evidence"] == "author_abstract_identity"
    assert result["match"]["candidate"] == collector.select_match(paper, [metadata])["candidate"]
    addition = result["searches"][-1]
    assert addition["kind"] == "cached_metadata_reassessment"
    assert addition["cache_provenance"][metadata["arxiv_id"]][0]["sha256"] == "a" * 64
    # Repeated offline runs add neither duplicate metadata nor new timestamps.
    assert collector.discover(client, [paper], output, 10, index)[paper["forum_id"]] == result


@pytest.mark.parametrize("difference", ["abstract", "authors"])
def test_low_title_similarity_requires_both_authors_and_abstract_to_retain(difference):
    paper = {
        "title": "Learning Better Representations",
        "authors": ["Alice Smith", "Bob Brown"],
        "abstract": long_abstract(),
    }
    metadata = {
        **paper,
        "title": "Structured Probability for Scientific Dynamics",
        "arxiv_id": "2401.01234v3",
    }
    assert collector.relevant_candidates(paper, [metadata]) == [metadata]
    metadata[difference] = (
        "An unrelated experiment." if difference == "abstract" else ["Another Person"]
    )
    assert collector.relevant_candidates(paper, [metadata]) == []


def test_global_cache_preserves_saved_metadata_for_existing_version(tmp_path):
    paper = make_paper(tmp_path / "original")
    state = state_for(paper)
    state.update(match_rules_version="1.0", source_status="complete")
    metadata = state["searches"][0]["candidates"][0]
    output = tmp_path / "2024"
    collector.write_json(collector.state_path(output, paper["forum_id"]), state)
    updated_metadata = {**metadata, "comment": "New metadata from a different cached query"}
    index = collector.index_cached_candidates([{"candidates": [updated_metadata]}])
    result = collector.discover(Mock(), [paper], output, 10, index)[paper["forum_id"]]
    assert result["match"]["candidate"] == collector.select_match(paper, [metadata])["candidate"]
    assert result["searches"] == state["searches"]


def test_global_cache_ambiguity_does_not_overwrite_completed_source_state(tmp_path):
    paper = make_paper(tmp_path / "original")
    state = state_for(paper)
    state["source_status"] = "complete"
    output = tmp_path / "2024"
    path = collector.state_path(output, paper["forum_id"])
    collector.write_json(path, state)
    before = path.read_bytes()
    ambiguous = {**state["match"]["candidate"], "arxiv_id": "2401.99999v1"}
    index = collector.index_cached_candidates([{"candidates": [ambiguous]}])
    with pytest.raises(ValueError, match="conflict with an existing source"):
        collector.discover(Mock(), [paper], output, 10, index)
    assert path.read_bytes() == before


@pytest.mark.parametrize("conflict", ["different_version", "unmatched_authors"])
def test_completed_source_identity_conflict_fails_cached_reassessment(tmp_path, conflict):
    paper = make_paper(tmp_path / "original")
    state = state_for(paper)
    state.update(match_rules_version="1.0", source_status="complete")
    metadata = state["searches"][0]["candidates"][0]
    if conflict == "different_version":
        metadata["arxiv_id"] = "2401.01234v4"
    else:
        metadata["authors"] = ["Another Person"]
    output = tmp_path / "2024"
    path = collector.state_path(output, paper["forum_id"])
    collector.write_json(path, state)
    before = path.read_bytes()
    client = Mock()
    with pytest.raises(ValueError, match="conflict with an existing source"):
        collector.discover(client, [paper], output, 10)
    client.query.assert_not_called()
    assert path.read_bytes() == before


def test_fallback_failure_preserves_successful_matches_and_error_state_for_resume(
    tmp_path, monkeypatch
):
    papers = [make_paper(tmp_path / "original", forum) for forum in ("matched", "missing")]
    metadata = state_for(papers[0])["match"]["candidate"]
    responses = {
        "matched": {"query": "exact first title", "candidates": [metadata]},
        "missing": {"query": "exact second title", "candidates": []},
    }
    search = Mock(side_effect=[responses, RuntimeError("Temporary fallback failure")])
    monkeypatch.setattr(collector, "search_batch", search)
    client = Mock()
    output = tmp_path / "2024"
    with pytest.raises(RuntimeError, match="fallback search failed"):
        collector.discover(client, papers, output, 10)

    matched = collector.read_json(collector.state_path(output, "matched"))
    missing = collector.read_json(collector.state_path(output, "missing"))
    assert matched["discovery_status"] == "matched"
    assert missing["discovery_status"] == "error"
    assert missing["error"] == "Temporary fallback failure"
    assert missing["searches"] == [responses["missing"]]
    assert collector.read_json(output / "discovery_progress.json") == {"matched": 1, "error": 1}

    retry_response = {"missing": {"candidates": [metadata]}}
    retry = Mock(return_value=retry_response)
    monkeypatch.setattr(collector, "search_batch", retry)
    states = collector.discover(client, papers, output, 10)
    assert retry.call_count == 1
    assert [paper["forum_id"] for paper in retry.call_args.args[1]] == ["missing"]
    assert all(state["discovery_status"] == "matched" for state in states.values())
    client.query.assert_not_called()


def candidate(index=1):
    return {"arxiv_id": f"2401.{index:05d}v1", "title": "Learning Better Representations"}


def test_truncated_batch_recursively_splits_queries(monkeypatch):
    papers = [
        {"forum_id": "one", "title": "Learning Better Representations"},
        {"forum_id": "two", "title": "Learning Better Representations"},
    ]
    feeds = {
        "overflow": [candidate(i) for i in range(1, 101)],
        "left": [candidate(101)],
        "right": [candidate(102)],
    }
    client = Mock()
    client.query.side_effect = list(feeds)
    monkeypatch.setattr(collector, "parse_atom_feed", feeds.__getitem__)
    result = collector.search_batch(client, papers, lambda p: f'ti:"{p["forum_id"]}"')
    assert client.query.call_count == 3
    assert result["one"]["candidates"] == [candidate(101)]
    assert result["two"]["candidates"] == [candidate(102)]
    assert " OR " in client.query.call_args_list[0].args[0]
    assert " OR " not in client.query.call_args_list[1].args[0]


def test_single_truncated_search_paginates(monkeypatch):
    papers = [{"forum_id": "one", "title": "Learning Better Representations"}]
    feeds = {"first": [candidate(i) for i in range(1, 101)], "second": [candidate(101)]}
    client = Mock()
    client.query.side_effect = list(feeds)
    monkeypatch.setattr(collector, "parse_atom_feed", feeds.__getitem__)
    result = collector.search_batch(client, papers, lambda p: 'ti:"learning"')
    assert result["one"]["candidate_count"] == 101
    assert client.query.call_args_list[1].kwargs == {"start": 100, "max_results": 100}
