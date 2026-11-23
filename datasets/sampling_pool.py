"""ICLR 2026 paper/review identities and initial score evidence."""

import json
import math
import re
from collections import Counter
from pathlib import Path
from statistics import mean

from iclr_reviews import parse_numeric_score, unchanged_initial_rating
from paperpipe.common import canonical, digest, identifier, relative


def rows(path):
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def score(value):
    result = parse_numeric_score(value)
    if result is None or not 0 <= result <= 10:
        raise ValueError(f"Expected a finite initial rating on the 0–10 scale, got {value!r}")
    return result


def archived_scores(path):
    scores = {}
    if path:
        for row in rows(path):
            key = (identifier(row["forum_id"]), identifier(row["review_id"]))
            if key in scores or not isinstance(row["source"], str) or not row["source"].strip():
                raise ValueError(f"Duplicate or unsourced initial rating: {key}")
            scores[key] = {"initial_rating": score(row["initial_rating"]), "source": row["source"]}
    return scores


def official_reviews(paper):
    forum = identifier(paper["forum_id"])
    if paper["year"] != 2026 or paper["venue_id"] != "ICLR.cc/2026/Conference":
        raise ValueError(f"{forum}: expected ICLR 2026 record")
    invitation = f"ICLR.cc/2026/Conference/Submission{paper['submission_number']}/-/Official_Review"
    reviews = {}
    for review in paper["official_reviews"]:
        rid = identifier(review["id"])
        if (
            rid in reviews
            or review["forum_id"] != forum
            or review["reply_to"] != forum
            or invitation not in review["invitations"]
        ):
            raise ValueError(f"{forum}/{rid}: invalid official review binding")
        reviews[rid] = review
    return reviews


def rank(seed, domain, *parts):
    return digest(canonical([seed, domain, *parts]))


def make_pool(index, ratings, seed, mid, high):
    if not (math.isfinite(mid) and math.isfinite(high) and 0 < mid < high <= 10):
        raise ValueError("Cutoffs must satisfy 0 < mid < high <= 10")
    archive = archived_scores(ratings)
    pool, excluded, seen, review_ids = {}, {}, set(), set()
    for paper in rows(index):
        forum = paper["forum_id"]
        if forum in seen:
            raise ValueError(f"Duplicate paper: {forum}")
        seen.add(forum)
        reviews = official_reviews(paper)
        if review_ids.intersection(reviews):
            raise ValueError(f"{forum}: review ID belongs to multiple papers")
        review_ids.update(reviews)
        initial = {}
        for rid, review in reviews.items():
            from_note = unchanged_initial_rating(review)
            historical = archive.pop((forum, rid), None)
            if (
                historical
                and from_note
                and historical["initial_rating"] != from_note["initial_rating"]
            ):
                raise ValueError(f"{forum}/{rid}: conflicting initial ratings")
            if evidence := historical or from_note:
                initial[rid] = {**evidence, "initial_rating": score(evidence["initial_rating"])}
        if len(reviews) < 2:
            excluded[forum] = {"reason": "fewer_than_two_official_reviews"}
            continue
        if missing := sorted(reviews.keys() - initial.keys()):
            excluded[forum] = {"reason": "missing_initial_ratings", "review_ids": missing}
            continue
        files = paper.get("files") or {}
        if not files.get("pdf") or not re.fullmatch("[a-f0-9]{64}", files.get("pdf_sha256", "")):
            excluded[forum] = {"reason": "missing_manuscript_version"}
            continue
        average = mean(v["initial_rating"] for v in initial.values())
        pair = sorted(reviews, key=lambda rid: rank(seed, "reviews", forum, rid))[:2]
        pool[forum] = {
            "year": 2026,
            "forum_id": forum,
            "title": paper["title"],
            "source_url": paper["source_url"],
            "pdf": str(relative(files["pdf"])),
            "pdf_sha256": files["pdf_sha256"],
            "reviews": [reviews[rid] for rid in pair],
            "initial_scores": initial,
            "mean_initial_rating": average,
            "stratum": "H" if average >= high else "M" if average >= mid else "L",
        }
    if archive:
        raise ValueError(f"Ratings outside this index: {next(iter(archive))}")
    counts = dict(Counter(p["stratum"] for p in pool.values()))
    return pool, excluded, counts
