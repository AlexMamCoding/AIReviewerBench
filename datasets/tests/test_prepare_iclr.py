"""Offline orchestration checks for selection, public evidence, and export integrity."""

from __future__ import annotations

import importlib.util
import json
from concurrent.futures import Future
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def pipeline(monkeypatch):
    directory = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(directory))
    spec = importlib.util.spec_from_file_location(
        "prepare_iclr_under_test", directory / "prepare_iclr.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def submission(forum="paper1", *, venue="ICLR.cc/2024/Conference", pdf=True):
    return {
        "id": forum,
        "forum": forum,
        "number": 1,
        "readers": ["everyone"],
        "content": {
            "title": {"value": "A public example paper"},
            "venueid": {"value": venue},
            "pdf": {"value": f"/pdf?id={forum}" if pdf else None},
        },
    }


def review(forum="paper1"):
    return {
        "id": "review1",
        "forum": forum,
        "replyto": forum,
        "readers": ["everyone"],
        "invitations": ["ICLR.cc/2024/Conference/Submission1/-/Official_Review"],
        "content": {
            "summary": {"value": "A detailed public review."},
            "rating": {"value": "6: Weak accept"},
            "confidence": {"value": "4: Confident"},
        },
    }


def test_selection_is_stable_across_source_order(pipeline):
    notes = [submission(f"paper{index}") for index in range(40)]
    first = pipeline.ordered_candidates(notes, 2024, seed=17)
    permuted = notes[::2] + notes[1::2]
    assert first == pipeline.ordered_candidates(list(reversed(permuted)), 2024, seed=17)
    assert first != pipeline.ordered_candidates(notes, 2024, seed=18)
    assert first != pipeline.ordered_candidates(notes, 2025, seed=17)


def test_eligibility_excludes_withdrawn_desk_rejected_and_missing_pdf(pipeline):
    notes = [
        submission("accepted"),
        submission("rejected", venue="ICLR.cc/2024/Conference/Rejected_Submission"),
        submission("withdrawn", venue="ICLR.cc/2024/Conference/Withdrawn_Submission"),
        submission("desk", venue="ICLR.cc/2024/Conference/Desk_Rejected_Submission"),
        submission("missing", pdf=False),
    ]
    assert {n["id"] for n in pipeline.ordered_candidates(notes, 2024, 1)} == {
        "accepted",
        "rejected",
    }
    assert [n["id"] for n in pipeline.ordered_candidates(notes, 2024, 1, True)] == ["accepted"]


@pytest.mark.parametrize("forum", ["../escape", "paper/name", "", "paper?query=1"])
def test_selection_rejects_unsafe_file_ids(pipeline, forum):
    with pytest.raises(ValueError, match="Unsafe"):
        pipeline.ordered_candidates([submission(forum)], 2024, 1)


def test_public_projection_removes_private_fields_and_expanded_details(pipeline):
    source = submission()
    source["details"] = {"replies": [{"content": {"private": "secret"}}]}
    source["tauthor"] = "~ActualPrivateIdentity1"
    source["content"].update(
        abstract={"value": "Public abstract", "readers": ["everyone"]},
        private_rating={"value": 10, "readers": ["ICLR.cc/2024/Conference/Program_Chairs"]},
        empty_readers={"value": "Hidden", "readers": []},
        invalid_readers={"value": "Hidden", "readers": "everyone"},
        private_override={"value": "Hidden", "readers": ["everyone"], "nonreaders": ["everyone"]},
        plain_field="Public plain value",
    )
    before = deepcopy(source)
    projected = pipeline.public_note(source)
    assert "details" not in projected
    assert "tauthor" not in projected
    assert "private_rating" not in projected["content"]
    assert "empty_readers" not in projected["content"]
    assert "invalid_readers" not in projected["content"]
    assert "private_override" not in projected["content"]
    assert projected["content"]["abstract"] == source["content"]["abstract"]
    assert projected["content"]["plain_field"] == "Public plain value"
    assert source == before


@pytest.mark.parametrize(
    "changes",
    [
        {"readers": []},
        {"readers": ["~PrivateReader1"]},
        {"ddate": 1234},
        {"readers": "everyone"},
        {"nonreaders": ["everyone"]},
    ],
)
def test_public_projection_excludes_private_or_deleted_notes(pipeline, changes):
    assert pipeline.public_note({**submission(), **changes}) is None


@pytest.fixture
def exported(pipeline, tmp_path):
    directory = tmp_path / "2024"
    raw_path = directory / "raw" / "paper1.json"
    pipeline.write_json(raw_path, {"submission": submission(), "notes": [review()]})
    pdf_path = directory / "pdf" / "paper1.pdf"
    text_path = directory / "texts" / "paper1.txt"
    pipeline.write_text(pdf_path, "%PDF-1.4\nOffline hash fixture.\n")
    pipeline.write_text(text_path, "Extracted scientific text.\n" * 10)
    record = pipeline.standardize_paper(submission(), [review()], 2024)
    record["files"] = {
        "pdf": "pdf/paper1.pdf",
        "text": "texts/paper1.txt",
        "pdf_sha256": pipeline.sha256(pdf_path),
        "text_sha256": pipeline.sha256(text_path),
    }
    record["provenance"] = {
        "raw_path": "raw/paper1.json",
        "raw_sha256": pipeline.sha256(raw_path),
    }
    pipeline.write_json(directory / "records" / "paper1.json", record)
    results = [{"forum_id": "paper1", "status": "complete", "eligible": True}]
    config = {"year": 2024, "seed": 7, "accepted_only": False, "count": 1}
    pipeline.export_year(directory, results, config)
    return directory, record, results, config


def test_exports_rebuild_from_raw_scores_and_preserve_review_labels(pipeline, exported):
    directory, record, _, _ = exported
    assert pipeline.read_json(directory / "papers.json") == [record]
    rows = [json.loads(line) for line in (directory / "reviews.jsonl").read_text().splitlines()]
    assert rows[0]["scores"]["rating"] == {"value": 6, "label": "6: Weak accept"}
    assert pipeline.verify_year(directory, 1) == {
        "year": 2024,
        "papers": 1,
        "reviews": 1,
        "verified": True,
    }


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_jsonl_preserves_unicode_separators_inside_review_text(pipeline, exported, separator):
    directory, record, results, config = exported
    raw_path = directory / "raw" / "paper1.json"
    raw = pipeline.read_json(raw_path)
    raw["notes"][0]["content"]["summary"] = {"value": f"First{separator}second"}
    pipeline.write_json(raw_path, raw)
    rebuilt = pipeline.standardize_paper(raw["submission"], raw["notes"], 2024)
    rebuilt.update(files=record["files"], provenance=record["provenance"])
    rebuilt["provenance"]["raw_sha256"] = pipeline.sha256(raw_path)
    pipeline.write_json(directory / "records" / "paper1.json", rebuilt)
    pipeline.export_year(directory, results, config)
    assert pipeline.verify_year(directory, 1)["verified"] is True


@pytest.mark.parametrize("relative_path", ["pdf/paper1.pdf", "texts/paper1.txt", "raw/paper1.json"])
def test_verify_detects_artifact_hash_changes(pipeline, exported, relative_path):
    directory, _, _, _ = exported
    path = directory / relative_path
    path.write_bytes(path.read_bytes() + b"corruption")
    with pytest.raises(ValueError, match="hash mismatch"):
        pipeline.verify_year(directory, 1)


@pytest.mark.parametrize("field", ["rating_mean", "rating_count", "official_review_count"])
def test_verify_rejects_summary_counts_or_scores_inconsistent_with_raw(pipeline, exported, field):
    directory, record, results, config = exported
    record[field] = 999
    pipeline.write_json(directory / "records" / "paper1.json", record)
    pipeline.export_year(directory, results, config)
    with pytest.raises(ValueError):
        pipeline.verify_year(directory, 1)


def test_verify_rejects_review_edits_even_when_exports_agree(pipeline, exported):
    directory, record, results, config = exported
    record["official_reviews"][0]["content"]["summary"] = "A rewritten review."
    pipeline.write_json(directory / "records" / "paper1.json", record)
    pipeline.export_year(directory, results, config)
    with pytest.raises(ValueError, match="original public snapshot"):
        pipeline.verify_year(directory, 1)


def test_verify_rejects_disagreement_between_json_and_jsonl(pipeline, exported):
    directory, _, _, _ = exported
    pipeline.write_text(directory / "papers.jsonl", "")
    with pytest.raises(ValueError, match="JSON/JSONL"):
        pipeline.verify_year(directory, 1)


@pytest.mark.parametrize("bad_metadata", ["broken JSON", "[]", "{}"])
def test_corrupt_pdf_cache_metadata_is_a_cache_miss(pipeline, tmp_path, bad_metadata):
    pdf_path, metadata = tmp_path / "paper.pdf", tmp_path / "paper.json"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    metadata.write_text(bad_metadata)
    assert pipeline.cached_pdf(pdf_path, metadata) is None


@pytest.mark.parametrize("has_rating", [True, False])
def test_prepare_one_retains_official_scores_when_pdf_fails(
    pipeline, monkeypatch, tmp_path, has_rating
):
    downloads = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_notes(self, params):
            return iter([review()] if has_rating else [])

        def download_pdf(self, url, path):
            downloads.append(url)
            raise RuntimeError("A simulated unavailable PDF")

    monkeypatch.setattr(pipeline, "OpenReviewClient", FakeClient)
    result = pipeline.prepare_one((submission(), 2024, str(tmp_path)))
    record_path = tmp_path / "records" / "paper1.json"
    if has_rating:
        assert result["eligible"] is True
        assert result["status"] == "failed"
        assert result["stage"] == "pdf"
        assert pipeline.read_json(record_path)["ratings"] == [6]
        assert len(downloads) == 1
    else:
        assert result["status"] == "excluded"
        assert result["reason"] == "no_public_rating"
        assert not record_path.exists()
        assert downloads == []


def install_serial_pool(pipeline, monkeypatch, submitted, completion_order="all"):
    class SerialPool:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, function, task):
            submitted.append(task[0]["id"])
            future = Future()
            future.set_result(function(task))
            return future

    monkeypatch.setattr(pipeline, "ProcessPoolExecutor", SerialPool)
    if completion_order == "newest_first":

        def newest_first(pending, **kwargs):
            done = {next(reversed(pending))}
            return done, set(pending) - done

        monkeypatch.setattr(pipeline, "wait", newest_first)


def mock_year(pipeline, monkeypatch, tmp_path, result_for_id, count=250, completion_order="all"):
    notes = [submission(f"paper{index}") for index in range(300)]
    monkeypatch.setattr(pipeline, "catalog", lambda *args: notes)
    monkeypatch.setattr(pipeline, "prepare_one", lambda task: result_for_id(task[0]["id"]))
    snapshots = []

    def export(directory, results, config):
        snapshots.append(deepcopy(results))
        return {"selection": deepcopy(results), "count": config["count"]}

    monkeypatch.setattr(pipeline, "export_year", export)
    submitted = []
    install_serial_pool(pipeline, monkeypatch, submitted, completion_order)
    args = SimpleNamespace(
        output=tmp_path, seed=13, accepted_only=False, count=count, workers=8, interval=0
    )
    return args, submitted, snapshots, notes


@pytest.mark.parametrize("completion_order", ["all", "newest_first"])
def test_preparation_stops_at_exactly_250_eligible_papers(
    pipeline, monkeypatch, tmp_path, completion_order
):
    def result(forum):
        if forum in excluded:
            return {"forum_id": forum, "status": "excluded", "reason": "no_public_rating"}
        if forum in text_failed:
            return {
                "forum_id": forum,
                "status": "failed",
                "eligible": True,
                "stage": "text",
                "error_type": "PDFExtractionError",
            }
        return {"forum_id": forum, "status": "complete", "eligible": True}

    args, submitted, _, notes = mock_year(
        pipeline, monkeypatch, tmp_path, result, completion_order=completion_order
    )
    ordered = pipeline.ordered_candidates(notes, 2024, args.seed)
    excluded = {note["id"] for note in ordered[:3]}
    text_failed = {note["id"] for note in ordered[3:5]}
    summary = pipeline.prepare_year(SimpleNamespace(token=None), args, 2024)
    assert len(submitted) == 253
    assert len(set(submitted)) == 253
    assert [result["forum_id"] for result in summary["selection"]] == [
        note["id"] for note in ordered[:253]
    ]
    assert sum(bool(result.get("eligible")) for result in summary["selection"]) == 250
    assert {result["forum_id"] for result in summary["selection"] if result.get("eligible")} == {
        note["id"] for note in ordered[3:253]
    }


def test_unknown_eligibility_failure_stops_sampling_without_replacement(
    pipeline, monkeypatch, tmp_path
):
    def result(forum):
        return {
            "forum_id": forum,
            "status": "failed",
            "eligible": None,
            "stage": "reviews",
            "error_type": "OpenReviewError",
        }

    args, submitted, snapshots, _ = mock_year(pipeline, monkeypatch, tmp_path, result)
    with pytest.raises(RuntimeError, match="same candidates"):
        pipeline.prepare_year(SimpleNamespace(token=None), args, 2024)
    assert len(submitted) == args.workers
    assert len(snapshots) == 1


def test_frozen_selection_plan_rejects_seed_change(pipeline, monkeypatch, tmp_path):
    args, submitted, _, _ = mock_year(
        pipeline,
        monkeypatch,
        tmp_path,
        lambda forum: {"forum_id": forum, "status": "complete", "eligible": True},
        count=2,
    )
    pipeline.prepare_year(SimpleNamespace(token=None), args, 2024)
    args.seed += 1
    with pytest.raises(ValueError, match="frozen plan"):
        pipeline.prepare_year(SimpleNamespace(token=None), args, 2024)
    assert len(submitted) == 2
