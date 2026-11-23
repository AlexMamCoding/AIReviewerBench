"""Collect publicly verifiable creation-time ratings for a frozen ICLR 2026 index."""

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path

from iclr_openreview import OpenReviewClient
from iclr_reviews import parse_numeric_score, unchanged_initial_rating
from prepare_iclr import public_note, read_json, read_jsonl, sha256, write_json, write_text


def creation_rating(client, review):
    created = review["timestamps"]["tcdate"]
    if type(created) is not int or created <= 0:
        return None
    if initial := unchanged_initial_rating(review):
        rating, source = initial["initial_rating"], initial["source"]
    else:
        data = client.get_json(
            "/notes/edits", {"note.id": review["id"], "sort": "tcdate:asc", "limit": 2}
        )
        edits = data["edits"]
        if not edits or (len(edits) > 1 and edits[1].get("tcdate") == created):
            return None
        edit = edits[0]
        note = edit.get("note", {})
        if (
            edit.get("tcdate") != created
            or edit.get("tmdate") != created
            or public_note(edit) is None
            or note.get("id") != review["id"]
            or not edit.get("id")
        ):
            return None
        visible = public_note({**note, "readers": note.get("readers", edit["readers"])})
        if visible is None:
            return None
        rating = parse_numeric_score(visible["content"].get("rating"))
        source = f"https://api2.openreview.net/notes/edits?id={edit['id']}"
    if rating is None:
        return None
    return {
        "forum_id": review["forum_id"],
        "review_id": review["id"],
        "initial_rating": rating,
        "source": source,
    }


def collect(client, index, output):
    fingerprint = sha256(index)
    cache = output.with_name(output.name + ".cache") / fingerprint
    results, total = [], 0
    for paper in read_jsonl(index):
        if paper["year"] != 2026 or paper["venue_id"] != "ICLR.cc/2026/Conference":
            raise ValueError("Expected a frozen ICLR 2026 index")
        for review in paper["official_reviews"]:
            path = cache / (hashlib.sha256(review["id"].encode()).hexdigest() + ".json")
            if path.is_file():
                row = read_json(path)
            else:
                row = creation_rating(client, review)
                write_json(path, row)
            total += 1
            if row is not None:
                results.append(row)
    write_text(output, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in results))
    return {"resolved": len(results), "total": total, "index_sha256": fingerprint}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--login", action="store_true")
    args = parser.parse_args()
    if args.output.resolve() == args.index.resolve():
        parser.error("Output must differ from the paper index")
    token = os.getenv("OPENREVIEW_TOKEN")
    user, password = os.getenv("OPENREVIEW_USERNAME"), os.getenv("OPENREVIEW_PASSWORD")
    if args.login:
        user, password, token = (
            getpass.getpass("OpenReview login ID: "),
            getpass.getpass("Password: "),
            None,
        )
    with OpenReviewClient(user, password, token) as client:
        print(json.dumps(collect(client, args.index, args.output)))


if __name__ == "__main__":
    main()
