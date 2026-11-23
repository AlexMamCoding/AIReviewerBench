#!/usr/bin/env python3
"""Fetch reproducible ICLR samples, public official reviews, and full PDF text.

No LLM calls. Credentials and session tokens are held only in memory.
"""

from __future__ import annotations

import argparse
import fcntl
import getpass
import hashlib
import json
import os
import re
import sys
import tempfile
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path

from iclr_openreview import AuthenticationError, OpenReviewClient
from iclr_reviews import standardize_paper
from iclr_text import extract_pdf

ROOT = Path(__file__).resolve().parent
API = "https://api2.openreview.net"
_TOKEN = None
_INTERVAL = 0.5


def now():
    return datetime.now(UTC).isoformat()


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def write_text(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path):
    # JSONL uses LF delimiters; U+0085/U+2028/U+2029 can occur inside JSON strings.
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def value(field):
    return field.get("value") if isinstance(field, dict) else field


def public_note(note):
    """Authenticated retrieval must not publish any nonpublic notes/fields."""
    readers = note.get("readers")
    if (
        not isinstance(readers, list)
        or "everyone" not in readers
        or "everyone" in note.get("nonreaders", [])
        or note.get("ddate")
    ):
        return None
    result = dict(note)
    result.pop("details", None)
    result.pop("tauthor", None)
    result["content"] = {
        key: field
        for key, field in note.get("content", {}).items()
        if not isinstance(field, dict)
        or (
            "everyone" not in field.get("nonreaders", [])
            and (
                "readers" not in field
                or (isinstance(field["readers"], list) and "everyone" in field["readers"])
            )
        )
    }
    return result


def ordered_candidates(notes, year, seed, accepted_only=False):
    candidates = []
    for note in notes:
        content = note.get("content", {})
        venue = str(value(content.get("venueid")) or "")
        if not value(content.get("pdf")):
            continue
        if any(tag in venue for tag in ("Withdrawn", "Desk_Rejected")):
            continue
        if accepted_only and venue != f"ICLR.cc/{year}/Conference":
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]+", note.get("id", "")):
            raise ValueError("Unsafe or missing OpenReview forum ID")
        candidates.append(note)
    return sorted(
        candidates,
        key=lambda note: hashlib.sha256(f"{seed}:{year}:{note['id']}".encode()).hexdigest(),
    )


def catalog(client, year, year_dir):
    path = year_dir / "metadata" / "catalog.json"
    if path.exists():
        return read_json(path)["notes"]
    venue = f"ICLR.cc/{year}/Conference"
    group_response = client.get_json("/groups", {"id": venue})
    group = group_response["groups"][0]
    invitation = value(group["content"].get("submission_id")) or f"{venue}/-/Submission"
    write_json(
        year_dir / "metadata" / "venue.json",
        {"id": group["id"], "submission_invitation": invitation},
    )
    print(f"[{year}] fetching submission catalog", flush=True)
    notes = []
    for note in client.iter_notes({"invitation": invitation}):
        if (public := public_note(note)) is not None:
            notes.append(public)
    write_json(path, {"retrieved_at": now(), "invitation": invitation, "notes": notes})
    print(f"[{year}] catalog cached: {len(notes)} public submissions", flush=True)
    return notes


def worker_init(token, interval):
    global _TOKEN, _INTERVAL
    _TOKEN, _INTERVAL = token, interval


def cached_pdf(path, metadata):
    if not path.exists() or not metadata.exists():
        return None
    try:
        info = read_json(metadata)
    except (ValueError, OSError):
        return None
    if not isinstance(info, dict):
        return None
    if info.get("sha256") == sha256(path):
        return info
    return None


def prepare_one(task):
    submission, year, root_string = task
    directory = Path(root_string)
    forum = submission["id"]
    snapshot = directory / "raw" / f"{forum}.json"
    record_path = directory / "records" / f"{forum}.json"
    stage, eligible = "reviews", None
    try:
        with OpenReviewClient(token=_TOKEN, interval=_INTERVAL) as client:
            if snapshot.exists():
                raw = read_json(snapshot)
            else:
                notes = []
                for note in client.iter_notes({"forum": forum}):
                    if (public := public_note(note)) is not None:
                        notes.append(public)
                raw = {
                    "retrieved_at": now(),
                    "source_url": f"{API}/notes?forum={forum}",
                    "public_only": True,
                    "submission": submission,
                    "notes": notes,
                }
                write_json(snapshot, raw)
            record = standardize_paper(raw["submission"], raw["notes"], year)
            if record["rating_count"] == 0:
                return {"forum_id": forum, "status": "excluded", "reason": "no_public_rating"}
            eligible = True
            record["provenance"] = {
                "retrieved_at": raw["retrieved_at"],
                "api_base": API,
                "raw_path": f"raw/{forum}.json",
                "raw_sha256": sha256(snapshot),
                "snapshot": "latest_public_notes_at_retrieval",
                "pdf_review_version_match": "unverified",
            }
            # Retain official scores even if downloading or extraction later fails.
            write_json(record_path, record)
            stage = "pdf"
            pdf_path = directory / "pdf" / f"{forum}.pdf"
            pdf_metadata = directory / "metadata" / "pdf" / f"{forum}.json"
            pdf_info = cached_pdf(pdf_path, pdf_metadata)
            if pdf_info is None:
                # Pin to the attachment in the frozen submission where possible.
                attachment = value(raw["submission"].get("content", {}).get("pdf"))
                pdf_url = attachment if str(attachment).startswith(("/pdf", "https://")) else None
                pdf_url = pdf_url or f"{API}/pdf?id={forum}"
                pdf_info = client.download_pdf(pdf_url, pdf_path)
                pdf_info.update(source_url=pdf_url, retrieved_at=now())
                write_json(pdf_metadata, pdf_info)
            stage = "text"
            text_path = directory / "texts" / f"{forum}.txt"
            text_info = extract_pdf(pdf_path, text_path)
            record["files"] = {
                "pdf": f"pdf/{forum}.pdf",
                "text": f"texts/{forum}.txt",
                "pdf_sha256": sha256(pdf_path),
                "text_sha256": sha256(text_path),
                "pdf_bytes": pdf_path.stat().st_size,
                "page_count": text_info["page_count"],
                "text_characters": text_info["character_count"],
                "text_extractor": text_info["extractor"],
                "text_extractor_version": text_info["extractor_version"],
            }
            write_json(record_path, record)
            return {"forum_id": forum, "status": "complete", "eligible": True}
    except AuthenticationError:
        raise
    except Exception as exc:
        # API errors never serialize response bodies, tokens or account identifiers.
        return {
            "forum_id": forum,
            "status": "failed",
            "eligible": eligible,
            "stage": stage,
            "error_type": type(exc).__name__,
        }


def export_year(directory, results, config):
    selected = [r for r in results if r.get("eligible")]
    records = [read_json(directory / "records" / f"{r['forum_id']}.json") for r in selected]
    write_json(directory / "papers.json", records)
    write_text(
        directory / "papers.jsonl",
        "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n" for r in records),
    )
    reviews = [
        {"schema_version": r["schema_version"], "year": r["year"], **review}
        for r in records
        for review in r["official_reviews"]
    ]
    write_text(
        directory / "reviews.jsonl",
        "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n" for r in reviews),
    )
    complete = sum(r["status"] == "complete" for r in results)
    summary = {
        "updated_at": now(),
        **config,
        "complete_papers": complete,
        "selected_papers": len(selected),
        "official_reviews": len(reviews),
        "excluded_candidates": sum(r["status"] == "excluded" for r in results),
        "failed_candidates": sum(r["status"] == "failed" for r in results),
        "status": "complete" if complete == config["count"] else "incomplete",
        "pdf_review_version_match": "unverified",
        "selection": results,
    }
    write_json(directory / "manifest.json", summary)
    return summary


def prepare_year(client, args, year):
    directory = args.output / str(year)
    config = {"year": year, "seed": args.seed, "accepted_only": args.accepted_only}
    plan_path = directory / "metadata" / "selection_plan.json"
    notes = catalog(client, year, directory)
    candidates = ordered_candidates(notes, year, args.seed, args.accepted_only)
    plan = {**config, "candidate_ids": [n["id"] for n in candidates]}
    if plan_path.exists() and read_json(plan_path) != plan:
        raise ValueError("Selection settings differ from frozen plan; use a new --output directory")
    write_json(plan_path, plan)
    config["count"] = args.count
    results, position, selected = [], 0, 0
    completed = {}
    with ProcessPoolExecutor(
        max_workers=args.workers,
        initializer=worker_init,
        initargs=(client.token, args.interval),
    ) as pool:
        pending = {}
        while selected < args.count:
            while (
                len(pending) < args.workers
                and selected + len(pending) < args.count
                and position < len(candidates)
            ):
                task = (candidates[position], year, str(directory))
                pending[pool.submit(prepare_one, task)] = position
                position += 1
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                index = pending.pop(future)
                result = future.result()
                completed[index] = result
                if result.get("eligible"):
                    selected += 1
                print(
                    f"[{year}] selected {selected}/{args.count}: "
                    f"{result['forum_id']} {result['status']}"
                    + (
                        f" ({result.get('stage')}: {result.get('error_type')})"
                        if result["status"] == "failed"
                        else ""
                    ),
                    flush=True,
                )
            results = [completed[index] for index in sorted(completed)]
            # Unknown eligibility is a retrieval failure, not a sampling exclusion.
            if any(r["status"] == "failed" and r.get("eligible") is None for r in results):
                export_year(directory, results, config)
                for future in pending:
                    future.cancel()
                raise RuntimeError("Review retrieval failed; rerun to retry the same candidates")
            if len(results) % 5 == 0 or selected == args.count:
                export_year(directory, results, config)
    return export_year(directory, results, config)


def verify_year(directory, expected):
    manifest = read_json(directory / "manifest.json")
    records = read_json(directory / "papers.json")
    jsonl = read_jsonl(directory / "papers.jsonl")
    if records != jsonl or len(records) != expected:
        raise ValueError("Paper JSON/JSONL count or contents mismatch")
    if len({r["forum_id"] for r in records}) != expected:
        raise ValueError("Duplicate paper IDs")
    review_count = 0
    for record in records:
        files = record["files"]
        for kind in ("pdf", "text"):
            if sha256(directory / files[kind]) != files[f"{kind}_sha256"]:
                raise ValueError(f"{record['forum_id']}: {kind} hash mismatch")
        if not record["ratings"]:
            raise ValueError("Missing official rating")
        raw = directory / record["provenance"]["raw_path"]
        if sha256(raw) != record["provenance"]["raw_sha256"]:
            raise ValueError("Raw evidence hash mismatch")
        snapshot = read_json(raw)
        rebuilt = standardize_paper(snapshot["submission"], snapshot["notes"], record["year"])
        if rebuilt["official_reviews"] != record["official_reviews"]:
            raise ValueError("Reviews differ from original public snapshot")
        for key in ("rating_count", "official_review_count"):
            if rebuilt[key] != record[key]:
                raise ValueError("Review counts differ from original public snapshot")
        if (
            rebuilt["ratings"] != record["ratings"]
            or rebuilt["rating_mean"] != record["rating_mean"]
        ):
            raise ValueError("Scores differ from original public snapshot")
        if any(record.get(key) != value for key, value in rebuilt.items()):
            raise ValueError("Paper metadata or decisions differ from original public snapshot")
        review_count += record["official_review_count"]
    review_rows = read_jsonl(directory / "reviews.jsonl")
    expected_rows = [
        {"schema_version": r["schema_version"], "year": r["year"], **review}
        for r in records
        for review in r["official_reviews"]
    ]
    if review_rows != expected_rows or manifest["complete_papers"] != expected:
        raise ValueError("Review export or completion manifest mismatch")
    return {
        "year": int(directory.name),
        "papers": expected,
        "reviews": review_count,
        "verified": True,
    }


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--years", type=int, nargs="+", choices=(2024, 2025, 2026), default=[2024, 2025]
    )
    parser.add_argument("--count", type=int, default=250)
    parser.add_argument("--seed", type=int, default=20261116)
    parser.add_argument(
        "--workers", type=int, default=3, help="Independent PDF extraction processes"
    )
    parser.add_argument(
        "--interval", type=float, default=0.5, help="Minimum request spacing per worker"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "ICLR")
    parser.add_argument("--accepted-only", action="store_true")
    parser.add_argument(
        "--login", action="store_true", help="Prompt privately for OpenReview credentials"
    )
    parser.add_argument(
        "--verify-only", action="store_true", help="Offline hash and official-score audit"
    )
    args = parser.parse_args()
    if args.count < 1 or not 1 <= args.workers <= 8 or args.interval < 0:
        parser.error("count >= 1, 1 <= workers <= 8, interval >= 0 required")
    args.output = args.output.resolve()
    return args


def main():
    args = parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / ".prepare.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.verify_only:
            report = [verify_year(args.output / str(y), args.count) for y in args.years]
            write_json(args.output / "verification.json", {"verified_at": now(), "years": report})
            print(json.dumps(report, ensure_ascii=False), flush=True)
            return 0
        username = os.environ.get("OPENREVIEW_USERNAME")
        password = os.environ.get("OPENREVIEW_PASSWORD")
        token = os.environ.get("OPENREVIEW_TOKEN")
        if args.login:
            username = getpass.getpass("OpenReview login ID: ")
            password = getpass.getpass("OpenReview password: ")
            token = None
        with OpenReviewClient(
            username=username, password=password, token=token, interval=args.interval
        ) as client:
            username = password = token = None
            summaries = [prepare_year(client, args, year) for year in args.years]
        if any(s["status"] != "complete" for s in summaries):
            print("Incomplete: inspect each year's manifest.json and rerun to retry.", flush=True)
            return 1
        report = [verify_year(args.output / str(y), args.count) for y in args.years]
        write_json(args.output / "verification.json", {"verified_at": now(), "years": report})
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AuthenticationError, RuntimeError, ValueError, OSError) as error:
        print(f"Stopped: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Interrupted; rerun the same command to resume.", file=sys.stderr, flush=True)
        sys.exit(130)
