"""Lossless review content and conservative score summaries for public ICLR notes.

This module does not fetch data. ``standardize_paper`` consumes OpenReview note
snapshots and keeps only official reviews for the requested conference and forum.
Scores describe the latest supplied version of each review note, not necessarily
its initial, pre-discussion rating. Raw API responses are saved by the downloader.
"""

from __future__ import annotations

import math
import re
from copy import deepcopy
from statistics import mean
from typing import Any
from urllib.parse import urlencode

SCHEMA_VERSION = "iclr-reviews-1.0"
SCORE_FIELDS = ("rating", "confidence", "soundness", "presentation", "contribution")
TIMESTAMP_FIELDS = ("cdate", "mdate", "tcdate", "tmdate", "odate", "pdate", "ddate")
_NUMERIC_LABEL = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(?::|\(|-\s|$)")


def unwrap_content(content: Any) -> dict[str, Any]:
    """Copy API2 field values without discarding unknown review form fields.

    Unwrap only the outer ``{value: ...}`` of each field. Nested values can be
    structured user content and must retain their original shape.
    """
    if not isinstance(content, dict):
        return {}
    return {
        key: deepcopy(value["value"] if isinstance(value, dict) and "value" in value else value)
        for key, value in content.items()
    }


def parse_numeric_score(value: Any) -> int | float | None:
    """Read a numeric score or the numeric prefix of an OpenReview score label.

    Missing, boolean, non-finite and unparseable values remain null. No score is
    inferred from a textual recommendation, clipped, rescaled or imputed.
    """
    if isinstance(value, dict) and "value" in value:
        value = value["value"]
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        match = _NUMERIC_LABEL.match(value)
        if not match:
            return None
        value = float(match.group(1))
    elif not isinstance(value, (int, float)):
        return None
    try:
        if not math.isfinite(value):
            return None
        return int(value) if value == int(value) else value
    except (OverflowError, ValueError):
        return None


def unchanged_initial_rating(review):
    """Unedited public note, using OpenReview server timestamps."""
    times = review["timestamps"]
    created = times.get("tcdate")
    if type(created) is int and created > 0 and created == times.get("tmdate"):
        value = parse_numeric_score(review["scores"]["rating"]["value"])
        if value is not None:
            return {
                "initial_rating": value,
                "source": f"{review['source_url']} (tcdate=tmdate={created})",
            }
    return None


def _invitations(note: dict[str, Any]) -> list[str]:
    values = note.get("invitations") or []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        values = []
    invitation = note.get("invitation")
    if isinstance(invitation, str):
        values = [*values, invitation]
    return list(dict.fromkeys(value for value in values if isinstance(value, str)))


def _revision_order(note: dict[str, Any]) -> tuple[int | float, int | float]:
    def timestamp(name: str) -> int | float:
        value = note.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(value):
                return value
        return -1

    # tmdate is the server's modification time; mdate may be a venue-supplied
    # display date. Both are retained in each standardized record.
    server_time = timestamp("tmdate")
    displayed_time = timestamp("mdate")
    creation_time = max(timestamp("tcdate"), timestamp("cdate"))
    return (
        server_time if server_time >= 0 else max(displayed_time, creation_time),
        displayed_time,
    )


def _latest_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Count a note ID once; a later supplied record breaks timestamp ties."""
    latest: dict[str, dict[str, Any]] = {}
    for note in notes:
        if not isinstance(note, dict):
            continue
        note_id = note.get("id")
        # ID-less records cannot be attributed or reliably de-duplicated.
        if not isinstance(note_id, str) or not note_id:
            continue
        previous = latest.get(note_id)
        if previous is None or _revision_order(note) >= _revision_order(previous):
            latest[note_id] = note
    return sorted(latest.values(), key=lambda note: note["id"])


def _record(note: dict[str, Any]) -> dict[str, Any]:
    forum_id = note["forum"]
    return {
        "id": note["id"],
        "forum_id": forum_id,
        "reply_to": note.get("replyto"),
        "source_url": "https://openreview.net/forum?"
        + urlencode({"id": forum_id, "noteId": note["id"]}),
        "signatures": deepcopy(note.get("signatures") or []),
        "invitations": _invitations(note),
        "timestamps": {field: note.get(field) for field in TIMESTAMP_FIELDS},
        "content": unwrap_content(note.get("content")),
        "raw_content": deepcopy(note.get("content")),
    }


def standardize_paper(
    submission: dict[str, Any], notes: list[dict[str, Any]], year: int
) -> dict[str, Any]:
    """Return schema ``iclr-reviews-1.0`` without conflating comments and reviews.

    An official review must belong to this forum and have the exact invitation
    ``ICLR.cc/{year}/Conference/SubmissionN/-/Official_Review``. When the
    submission number is present, N must also match it. Decisions and meta
    reviews are retained separately under their exact corresponding invitations.
    Deleted notes and duplicate versions never add ratings. Every review's full
    form content is retained, including any newly introduced or optional fields.

    ``ratings``, ``rating_mean`` and ``rating_count`` use only parseable ratings;
    ``official_review_count`` also includes reviews with a missing rating.
    Original labels are stored beside numeric scores and in the review content.
    All timestamps remain OpenReview's original Unix milliseconds.
    """
    if isinstance(year, bool) or not isinstance(year, int) or not 1000 <= year <= 9999:
        raise ValueError("year must be a four-digit integer")
    forum_id = submission.get("forum") or submission.get("id")
    if not isinstance(forum_id, str) or not forum_id:
        raise ValueError("submission must have a non-empty forum or id")

    venue_id = f"ICLR.cc/{year}/Conference"
    submission_number = submission.get("number")
    number_pattern = r"[1-9]\d*"
    if submission_number is not None:
        number_string = str(submission_number)
        if not re.fullmatch(number_pattern, number_string):
            raise ValueError("submission number must be a positive integer")
        number_pattern = re.escape(number_string)
    invitation_pattern = re.compile(
        rf"{re.escape(venue_id)}/Submission{number_pattern}/-/"
        r"(Official_Review|Decision|Meta_Review)"
    )

    official_reviews = []
    decisions = []
    meta_reviews = []
    buckets = {
        "Official_Review": official_reviews,
        "Decision": decisions,
        "Meta_Review": meta_reviews,
    }
    for note in _latest_notes(notes):
        if note.get("forum") != forum_id or note.get("ddate") is not None:
            continue
        kinds = {
            match.group(1)
            for invitation in _invitations(note)
            if (match := invitation_pattern.fullmatch(invitation))
        }
        # Conflicting official types are malformed evidence, not an opportunity
        # to add the same note to both the rating and decision collections.
        if len(kinds) != 1:
            continue
        kind = kinds.pop()
        record = _record(note)
        if kind == "Official_Review":
            record["scores"] = {
                field: {
                    "value": parse_numeric_score(record["content"].get(field)),
                    "label": deepcopy(record["content"].get(field)),
                }
                for field in SCORE_FIELDS
            }
        buckets[kind].append(record)

    content = unwrap_content(submission.get("content"))
    ratings = [
        review["scores"]["rating"]["value"]
        for review in official_reviews
        if review["scores"]["rating"]["value"] is not None
    ]
    authors = deepcopy(content.get("authors"))
    author_ids = deepcopy(content.get("authorids"))
    # Newer public forms may return explicit author profile objects. Keep the
    # original objects in content and normalize only these schema fields.
    if isinstance(authors, list) and any(isinstance(a, dict) for a in authors):
        original_authors = authors
        authors = [a["fullname"] if isinstance(a, dict) else a for a in authors]
        if author_ids is None and all(
            isinstance(a, dict) and isinstance(a.get("username"), str) for a in original_authors
        ):
            author_ids = [a["username"] for a in original_authors]
    return {
        "schema_version": SCHEMA_VERSION,
        "forum_id": forum_id,
        "year": year,
        "venue_id": venue_id,
        "submission_number": submission_number,
        "title": deepcopy(content.get("title")),
        "authors": authors,
        "author_ids": author_ids,
        "abstract": deepcopy(content.get("abstract")),
        "source_url": "https://openreview.net/forum?" + urlencode({"id": forum_id}),
        "content": content,
        "official_reviews": official_reviews,
        "official_review_count": len(official_reviews),
        "ratings": ratings,
        "rating_count": len(ratings),
        "rating_mean": mean(ratings) if ratings else None,
        "decisions": decisions,
        "meta_reviews": meta_reviews,
    }
