"""Normalization checks using small synthetic OpenReview API2 note fixtures."""

from __future__ import annotations

from copy import deepcopy

import pytest

from datasets.iclr_reviews import (
    SCHEMA_VERSION,
    parse_numeric_score,
    standardize_paper,
    unwrap_content,
)


@pytest.fixture
def submission():
    return {
        "id": "paper1",
        "forum": "paper1",
        "number": 123,
        "content": {
            "title": {"value": "A synthetic paper"},
            "authors": {"value": ["A. Author", "B. Author"]},
            "authorids": {"value": ["~A_Author1", "~B_Author1"]},
            "abstract": {"value": "An abstract."},
            "keywords": {"value": ["example"]},
        },
    }


def test_profile_authors_preserve_raw_objects_and_normalize_explicit_fields(submission):
    author = {
        "fullname": "Example Author",
        "username": "~Example_Author1",
        "institutions": [{"name": "Example"}],
    }
    submission["content"]["authors"] = {"value": [author]}
    submission["content"].pop("authorids")
    result = standardize_paper(submission, [], 2027)
    assert result["authors"] == ["Example Author"]
    assert result["author_ids"] == ["~Example_Author1"]
    assert result["content"]["authors"] == [author]


def note(note_id="r1", kind="Official_Review", year=2024, **changes):
    result = {
        "id": note_id,
        "forum": "paper1",
        "replyto": "paper1",
        "invitations": [f"ICLR.cc/{year}/Conference/Submission123/-/{kind}"],
        "signatures": [f"ICLR.cc/{year}/Conference/Submission123/Reviewer_AbCd"],
        "cdate": 1700000000000,
        "tmdate": 1700000000100,
        "content": {
            "summary": {"value": "The authors study an example."},
            "strengths": {"value": "A useful experiment."},
            "weaknesses": {"value": "Limited evaluation."},
            "questions": {"value": "What happens in another setting?"},
            "rating": {"value": "6: Weak accept", "readers": ["everyone"]},
            "confidence": {"value": "4: Confident"},
            "soundness": {"value": "3: Good"},
            "presentation": {"value": "2: Fair"},
            "contribution": {"value": "3: Good"},
            "code_of_conduct": {"value": "Yes"},
            "unexpected_form_field": {"value": ["Additional actual content"]},
        },
    }
    result.update(changes)
    return result


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("6: Weak accept", 6),
        (" 4.5 : Detailed label", 4.5),
        ("3 - Good", 3),
        ("2 (Fair)", 2),
        ({"value": "8: Accept", "readers": ["everyone"]}, 8),
        (10, 10),
        (3.5, 3.5),
        ("0", 0),
        (None, None),
        (True, None),
        ("", None),
        ("Accept", None),
        ("Rating: 8", None),
        ("8/10", None),
        ("6.1.2", None),
        (float("nan"), None),
        (float("inf"), None),
        ({}, None),
        ([6], None),
    ],
)
def test_parse_numeric_scores_without_imputation(value, expected):
    assert parse_numeric_score(value) == expected


def test_unwrap_preserves_nested_and_nonwrapper_content():
    original = {
        "nested": {"value": {"value": "actual nested data"}, "readers": ["everyone"]},
        "plain": "plain value",
        "structured": {"a": 1},
        "empty": {"value": None},
    }
    result = unwrap_content(original)
    assert result == {
        "nested": {"value": "actual nested data"},
        "plain": "plain value",
        "structured": {"a": 1},
        "empty": None,
    }
    result["nested"]["value"] = "edited output"
    assert original["nested"]["value"]["value"] == "actual nested data"
    assert unwrap_content(None) == {}


def test_paper_schema_keeps_all_review_evidence_and_metadata(submission):
    review = note()
    result = standardize_paper(submission, [review], 2024)
    assert result["schema_version"] == SCHEMA_VERSION
    assert result["forum_id"] == "paper1"
    assert result["year"] == 2024
    assert result["title"] == "A synthetic paper"
    assert result["authors"] == ["A. Author", "B. Author"]
    assert result["author_ids"] == ["~A_Author1", "~B_Author1"]
    assert result["abstract"] == "An abstract."
    assert result["content"]["keywords"] == ["example"]
    assert result["official_review_count"] == result["rating_count"] == 1
    assert result["ratings"] == [6]
    assert result["rating_mean"] == 6
    normalized = result["official_reviews"][0]
    assert normalized["raw_content"] == review["content"]
    assert normalized["content"] == unwrap_content(review["content"])
    assert normalized["content"]["unexpected_form_field"] == ["Additional actual content"]
    assert normalized["scores"]["rating"] == {"value": 6, "label": "6: Weak accept"}
    assert normalized["scores"]["confidence"]["value"] == 4
    assert normalized["scores"]["soundness"]["value"] == 3
    assert normalized["scores"]["presentation"]["value"] == 2
    assert normalized["scores"]["contribution"]["value"] == 3
    assert normalized["signatures"] == review["signatures"]
    assert normalized["timestamps"]["cdate"] == review["cdate"]
    assert normalized["timestamps"]["tmdate"] == review["tmdate"]
    assert normalized["timestamps"]["mdate"] is None
    assert normalized["source_url"] == "https://openreview.net/forum?id=paper1&noteId=r1"


@pytest.mark.parametrize(
    "invitation",
    [
        "ICLR.cc/2025/Conference/Submission123/-/Official_Review",
        "ICLR.cc/2024/Workshop/Submission123/-/Official_Review",
        "NeurIPS.cc/2024/Conference/Submission123/-/Official_Review",
        "ICLR.cc/2024/Conference/Submission124/-/Official_Review",
        "ICLR.cc/2024/Conference/Submission123/-/Official_Review_Revision",
        "ICLR.cc/2024/Conference/Submission123/-/Unofficial_Review",
        "ICLR.cc/2024/Conference/Submission123/-/Official_Comment",
        "ICLR.cc/2024/Conference/Submission123/-/Public_Comment",
        "ICLR.cc/2024/Conference/Submission123/-/Rebuttal",
        "ICLR.cc/2024/Conference/-/Official_Review",
        "prefix/ICLR.cc/2024/Conference/Submission123/-/Official_Review",
        "ICLR.cc/2024/Conference/Submission123/-/Official_Review/trailing",
    ],
)
def test_requires_exact_conference_year_submission_and_stage(submission, invitation):
    result = standardize_paper(submission, [note(invitations=[invitation])], 2024)
    assert result["official_reviews"] == []
    assert result["ratings"] == []
    assert result["rating_mean"] is None


def test_decisions_meta_reviews_and_author_comments_never_count_as_reviews(submission):
    notes = [
        note("r1"),
        note("decision", "Decision", content={"decision": {"value": "Accept (poster)"}}),
        note("meta", "Meta_Review", content={"metareview": {"value": "The panel agreed."}}),
        note("author", "Official_Comment", signatures=["ICLR.cc/2024/Conference/Authors"]),
        note("rebuttal", "Rebuttal"),
    ]
    result = standardize_paper(submission, notes, 2024)
    assert result["official_review_count"] == 1
    assert result["ratings"] == [6]
    assert result["decisions"][0]["content"]["decision"] == "Accept (poster)"
    assert result["meta_reviews"][0]["content"]["metareview"] == "The panel agreed."
    assert "scores" not in result["decisions"][0]
    assert "scores" not in result["meta_reviews"][0]


def test_missing_ratings_are_not_imputed_or_included_in_mean(submission):
    notes = [
        note("a", content={"rating": {"value": "8: Accept"}}),
        note("b", content={"rating": {"value": "3: Reject"}}),
        note("c", content={"rating": {"value": None}}),
        note("d", content={"rating": {"value": "Accept"}}),
        note("e", content={"summary": {"value": "No score provided."}}),
    ]
    result = standardize_paper(submission, notes, 2024)
    assert result["official_review_count"] == 5
    assert result["rating_count"] == 2
    assert result["ratings"] == [8, 3]
    assert result["rating_mean"] == 5.5
    assert result["official_reviews"][2]["scores"]["rating"] == {"value": None, "label": None}
    assert result["official_reviews"][3]["scores"]["rating"] == {
        "value": None,
        "label": "Accept",
    }


def test_latest_revision_counts_once_even_when_input_is_unsorted(submission):
    earlier = note("revision", tmdate=100, content={"rating": {"value": "3: Reject"}})
    latest = note("revision", tmdate=200, content={"rating": {"value": "6: Weak accept"}})
    result = standardize_paper(submission, [latest, earlier, deepcopy(latest)], 2024)
    assert result["official_review_count"] == 1
    assert result["ratings"] == [6]
    assert result["official_reviews"][0]["timestamps"]["tmdate"] == 200


def test_latest_revision_uses_server_modification_date(submission):
    earlier = note("revision", tmdate=100, mdate=9999, content={"rating": "3: Reject"})
    latest = note("revision", tmdate=200, mdate=50, content={"rating": "6: Weak accept"})
    assert standardize_paper(submission, [latest, earlier], 2024)["ratings"] == [6]


def test_deleted_revision_suppresses_previous_rating(submission):
    earlier = note("deleted", tmdate=100)
    deleted = note("deleted", tmdate=200, ddate=200)
    result = standardize_paper(submission, [deleted, earlier], 2024)
    assert result["official_reviews"] == []
    assert result["rating_count"] == 0


def test_multiple_invitations_keep_original_official_review(submission):
    review = note()
    review["invitations"].append("ICLR.cc/2024/Conference/Submission123/-/Official_Review_Revision")
    result = standardize_paper(submission, [review], 2024)
    assert result["official_review_count"] == 1
    assert result["official_reviews"][0]["invitations"] == review["invitations"]


def test_conflicting_official_stages_are_not_counted(submission):
    review = note()
    review["invitations"].append("ICLR.cc/2024/Conference/Submission123/-/Decision")
    result = standardize_paper(submission, [review], 2024)
    assert result["official_review_count"] == 0
    assert result["decisions"] == []


def test_invalid_records_and_other_forums_are_excluded(submission):
    notes = [
        note("other", forum="other_paper"),
        note(None),
        note(""),
        note("no_forum", forum=None),
        {"content": {"rating": "10: Accept"}},
        None,
    ]
    result = standardize_paper(submission, notes, 2024)
    assert result["official_review_count"] == 0


def test_empty_and_null_content_is_still_a_review_without_scores(submission):
    result = standardize_paper(submission, [note(content=None)], 2024)
    assert result["official_review_count"] == 1
    assert result["rating_count"] == 0
    assert result["rating_mean"] is None
    assert result["official_reviews"][0]["content"] == {}
    assert result["official_reviews"][0]["raw_content"] is None


def test_api1_shaped_fields_supported_without_weakening_invitation_check(submission):
    review = note(invitations=None, content={"rating": "8: Accept", "review": "Useful."})
    review["invitation"] = "ICLR.cc/2024/Conference/Submission123/-/Official_Review"
    result = standardize_paper(submission, [review], 2024)
    assert result["ratings"] == [8]
    assert result["official_reviews"][0]["content"]["review"] == "Useful."


def test_year_2025_uses_its_own_exact_venue(submission):
    result = standardize_paper(submission, [note(year=2024), note("2025", year=2025)], 2025)
    assert result["year"] == 2025
    assert result["venue_id"] == "ICLR.cc/2025/Conference"
    assert [r["id"] for r in result["official_reviews"]] == ["2025"]


def test_submission_without_number_still_requires_correct_forum(submission):
    submission.pop("number")
    result = standardize_paper(submission, [note(), note("other", forum="other")], 2024)
    assert result["official_review_count"] == 1
    assert result["submission_number"] is None


def test_input_is_not_mutated_or_aliased(submission):
    notes = [note()]
    originals = deepcopy((submission, notes))
    result = standardize_paper(submission, notes, 2024)
    result["authors"].append("Output-only author")
    result["official_reviews"][0]["raw_content"]["rating"]["value"] = "Changed"
    result["official_reviews"][0]["signatures"].append("Output-only signature")
    assert (submission, notes) == originals


@pytest.mark.parametrize("year", [True, "2024", 24, None])
def test_invalid_year_rejected(submission, year):
    with pytest.raises(ValueError, match="year"):
        standardize_paper(submission, [], year)


def test_submission_identifier_required():
    with pytest.raises(ValueError, match="forum or id"):
        standardize_paper({}, [], 2024)
