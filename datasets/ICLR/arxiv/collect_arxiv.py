#!/usr/bin/env python3
"""Find verified arXiv sources and build an aligned subset of the ICLR dataset."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path

from arxiv_client import ArxivClient, ArxivRateLimitError
from arxiv_match import (
    MATCH_RULES_VERSION,
    compare_authors,
    normalize_abstract,
    normalize_title,
    parse_atom_feed,
    select_match,
    title_search_query,
)
from arxiv_source import _publish_without_replacing, extract_source

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))
from prepare_iclr import read_json, read_jsonl, sha256, write_json, write_text  # noqa: E402


def now():
    return datetime.now(UTC).isoformat()


def chunks(items, size):
    for index in range(0, len(items), size):
        yield items[index : index + size]


def fallback_query(paper):
    stop = {
        "learning",
        "neural",
        "networks",
        "network",
        "model",
        "models",
        "training",
        "towards",
        "toward",
        "rethinking",
        "using",
        "through",
        "based",
        "efficient",
        "understanding",
        "with",
        "from",
        "that",
        "this",
        "their",
        "and",
        "for",
    }
    words = list(dict.fromkeys(re.findall(r"[a-zA-Z][a-zA-Z0-9]{3,}", paper["title"].lower())))
    distinctive = sorted((word for word in words if word not in stop), key=len, reverse=True)[:3]
    if len(distinctive) < 2:
        distinctive = words[:3]
    terms = [f'ti:"{word}"' for word in distinctive]
    authors = paper.get("authors") or []
    if authors and len(authors[0].split()) > 1 and "anonymous" not in authors[0].lower():
        surname = re.sub(r"[^\w -]", "", authors[0].split()[-1])
        terms.append(f'au:"{surname}"')
    return " AND ".join(terms) or title_search_query(paper["title"])


def relevant_candidates(paper, candidates):
    title = normalize_title(paper["title"])
    abstract = normalize_abstract(paper.get("abstract"))
    relevant = []
    for candidate in candidates:
        title_ratio = SequenceMatcher(
            None, title, normalize_title(candidate["title"]), autojunk=False
        ).ratio()
        if title_ratio >= 0.70:
            relevant.append(candidate)
            continue
        # A renamed paper can have an identical abstract and the same authors.
        # This only retains evidence; select_match applies stricter thresholds.
        authors = compare_authors(paper.get("authors"), candidate.get("authors"))
        if abstract and authors["complete_author_match"]:
            other = normalize_abstract(candidate.get("abstract", candidate.get("summary")))
            if other and SequenceMatcher(None, abstract, other, autojunk=False).ratio() >= 0.90:
                relevant.append(candidate)
    return relevant


def index_cached_candidates(feeds):
    """Index validated feed metadata without changing candidate dictionaries."""
    index = {}
    for feed in feeds:
        provenance = {key: value for key, value in feed.items() if key != "candidates"}
        for candidate in feed["candidates"]:
            entry = index.setdefault(
                candidate["arxiv_id"], {"candidate": candidate, "provenance": []}
            )
            entry["provenance"].append(provenance)
    return index


def augment_cached_searches(paper, searches, candidate_index):
    known = {c["arxiv_id"] for search in searches for c in search["candidates"]}
    additions = relevant_candidates(
        paper,
        [entry["candidate"] for key, entry in candidate_index.items() if key not in known],
    )
    if not additions:
        return searches
    return searches + [
        {
            "kind": "cached_metadata_reassessment",
            "retrieved_at": now(),
            "candidate_count": len(additions),
            "candidates": additions,
            "cache_provenance": {
                c["arxiv_id"]: candidate_index[c["arxiv_id"]]["provenance"] for c in additions
            },
        }
    ]


def search_batch(client, papers, query_function):
    """Split overfull query batches rather than treating truncated results as complete."""
    query = " OR ".join(f"({query_function(paper)})" for paper in papers)
    xml = client.query(query, max_results=100)
    candidates = parse_atom_feed(xml)
    if len(candidates) >= 100 and len(papers) > 1:
        middle = len(papers) // 2
        left = search_batch(client, papers[:middle], query_function)
        right = search_batch(client, papers[middle:], query_function)
        return {**left, **right}
    if len(candidates) >= 100:
        # Single-paper broad searches may still need more than one page.
        for start in range(100, 1000, 100):
            more = parse_atom_feed(client.query(query, start=start, max_results=100))
            candidates.extend(more)
            if len(more) < 100:
                break
        else:
            raise RuntimeError("Search remains truncated after 1000 candidates")
    return {
        paper["forum_id"]: {
            "query": query_function(paper),
            "batch_query": query,
            "retrieved_at": now(),
            "candidate_count": len(candidates),
            "candidates": relevant_candidates(paper, candidates),
        }
        for paper in papers
    }


def state_path(directory, forum_id):
    return directory / "metadata" / "matches" / f"{forum_id}.json"


def discover(client, papers, directory, batch_size, candidate_index=None):
    states = {}
    pending = []
    for paper in papers:
        path = state_path(directory, paper["forum_id"])
        if path.exists():
            state = read_json(path)
            if state["iclr_title"] != paper["title"]:
                raise ValueError("The input title changed; use a new output directory")
            if state["discovery_status"] != "error":
                searches = augment_cached_searches(paper, state["searches"], candidate_index or {})
                if (
                    state.get("match_rules_version") != MATCH_RULES_VERSION
                    or searches != state["searches"]
                ):
                    candidates = [c for search in searches for c in search["candidates"]]
                    selection = select_match(paper, candidates)
                    if state["source_status"] == "complete" and (
                        selection["status"] != "matched"
                        or selection["candidate"]["arxiv_id"]
                        != state["match"]["candidate"]["arxiv_id"]
                    ):
                        raise ValueError("Updated matching rules conflict with an existing source")
                    state.update(
                        match=selection,
                        discovery_status=selection["status"],
                        match_rules_version=MATCH_RULES_VERSION,
                        reassessed_at=now(),
                        searches=searches,
                    )
                    write_json(path, state)
                states[paper["forum_id"]] = state
                continue
        pending.append(paper)
    for batch in chunks(pending, batch_size):
        try:
            responses = search_batch(client, batch, lambda p: title_search_query(p["title"]))
        except Exception as error:
            for paper in batch:
                state = {
                    "schema_version": "iclr-arxiv-1.0",
                    "forum_id": paper["forum_id"],
                    "year": paper["year"],
                    "iclr_title": paper["title"],
                    "discovery_status": "error",
                    "error": str(error),
                    "searched_at": now(),
                    "source_status": "not_attempted",
                    "searches": [],
                }
                states[paper["forum_id"]] = state
                write_json(state_path(directory, paper["forum_id"]), state)
            raise RuntimeError(
                "arXiv metadata retrieval failed; rerun to resume cached queries"
            ) from error
        unresolved = []
        for paper in batch:
            response = responses[paper["forum_id"]]
            selection = select_match(paper, response["candidates"])
            if selection["status"] != "matched":
                unresolved.append(paper)
        fallback_error = None
        try:
            second = search_batch(client, unresolved, fallback_query) if unresolved else {}
        except Exception as error:
            second = {}
            fallback_error = str(error)
        unresolved_ids = {paper["forum_id"] for paper in unresolved}
        for paper in batch:
            forum = paper["forum_id"]
            searches = [responses[forum]] + ([second[forum]] if forum in second else [])
            candidates = [c for response in searches for c in response["candidates"]]
            selection = select_match(paper, candidates)
            state = {
                "schema_version": "iclr-arxiv-1.0",
                "match_rules_version": MATCH_RULES_VERSION,
                "forum_id": forum,
                "year": paper["year"],
                "iclr_title": paper["title"],
                "discovery_status": selection["status"],
                "match": selection,
                "searched_at": now(),
                "searches": searches,
                "source_status": "not_attempted",
                "openreview_arxiv_version_match": "unverified",
            }
            if fallback_error is not None and forum in unresolved_ids:
                state.update(discovery_status="error", error=fallback_error)
            states[forum] = state
            write_json(state_path(directory, forum), state)
            print(f"[{paper['year']}] match {forum}: {selection['status']}", flush=True)
        write_json(
            directory / "discovery_progress.json",
            dict(Counter(state["discovery_status"] for state in states.values())),
        )
        if fallback_error is not None:
            raise RuntimeError("arXiv fallback search failed; saved successful results for resume")
    write_json(
        directory / "discovery_progress.json",
        dict(Counter(state["discovery_status"] for state in states.values())),
    )
    return states


def copy_verified(source, destination, digest=None):
    expected = digest or sha256(source)
    if destination.exists():
        if sha256(destination) != expected:
            raise FileExistsError(f"Existing output differs from source: {destination}")
        return
    if sha256(source) != expected:
        raise ValueError(f"Input hash mismatch: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    os.close(fd)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


def validate_source(directory, manifest):
    source = directory / "source"
    if directory.is_symlink() or source.is_symlink():
        raise ValueError("Symlink in source directory")
    entries = list(source.rglob("*"))
    if any(path.is_symlink() for path in entries) or (directory / "source_archive").is_symlink():
        raise ValueError("Symlink in source tree")
    expected = {record["path"] for record in manifest["files"]}
    actual = {path.relative_to(source).as_posix() for path in entries if path.is_file()}
    if actual != expected:
        raise ValueError("Source tree inventory differs from manifest")
    for record in manifest["files"]:
        path = directory / "source" / record["path"]
        if not path.is_file() or path.is_symlink() or sha256(path) != record["sha256"]:
            raise ValueError(f"Source tree changed or incomplete: {record['path']}")
    if sha256(directory / "source_archive") != manifest["archive_sha256"]:
        raise ValueError("Source archive hash mismatch")


def obtain_source(client, state, directory):
    forum = state["forum_id"]
    target = directory / "arxiv_doc" / forum
    if target.exists():
        metadata = read_json(target / "arxiv_metadata.json")
        if metadata["arxiv_id"] != state["match"]["candidate"]["arxiv_id"]:
            raise ValueError("Existing source directory refers to a different arXiv version")
        if metadata != state["match"]["candidate"]:
            raise ValueError("Existing arXiv metadata differs from saved match")
        saved_digest = state.get("source_manifest_sha256")
        if saved_digest and sha256(target / "source_manifest.json") != saved_digest:
            raise ValueError("Existing source manifest differs from saved hash")
        manifest = read_json(target / "source_manifest.json")
        validate_source(target, manifest)
        return manifest
    candidate = state["match"]["candidate"]
    archive = client.download_source(candidate["arxiv_id"])
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".source-", dir=target.parent) as temporary:
        stage = Path(temporary) / forum
        stage.mkdir()
        manifest = extract_source(Path(archive["path"]), stage / "source")
        state["download"] = {key: value for key, value in archive.items() if key != "path"}
        if manifest["status"] != "latex_source":
            # Keep availability evidence but do not publish this as a TeX source folder.
            write_json(directory / "metadata" / "unavailable_sources" / f"{forum}.json", manifest)
            return manifest
        copy_verified(Path(archive["path"]), stage / "source_archive", archive["sha256"])
        write_json(stage / "source_manifest.json", manifest)
        write_json(stage / "arxiv_metadata.json", candidate)
        _publish_without_replacing(stage, target)
    return manifest


def copy_paper(paper, original, destination):
    forum = paper["forum_id"]
    for kind in ("pdf", "text"):
        relative = paper["files"][kind]
        copy_verified(original / relative, destination / relative, paper["files"][f"{kind}_sha256"])
    copy_verified(
        original / paper["provenance"]["raw_path"],
        destination / paper["provenance"]["raw_path"],
        paper["provenance"]["raw_sha256"],
    )
    for relative in (
        f"records/{forum}.json",
        f"texts/{forum}.txt.meta.json",
        f"metadata/pdf/{forum}.json",
    ):
        copy_verified(original / relative, destination / relative)


def export_subset(papers, states, directory):
    selected = [
        paper
        for paper in papers
        if states.get(paper["forum_id"], {}).get("source_status") == "complete"
    ]
    write_json(directory / "papers.json", selected)
    write_text(
        directory / "papers.jsonl",
        "".join(json.dumps(paper, ensure_ascii=False) + "\n" for paper in selected),
    )
    write_text(
        directory / "reviews.jsonl",
        "".join(
            json.dumps(
                {"schema_version": paper["schema_version"], "year": paper["year"], **review},
                ensure_ascii=False,
            )
            + "\n"
            for paper in selected
            for review in paper["official_reviews"]
        ),
    )
    rows = [states[paper["forum_id"]] for paper in papers if paper["forum_id"] in states]
    write_text(
        directory / "arxiv_matches.jsonl",
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
    )
    summary = {
        "updated_at": now(),
        "match_rules_version": MATCH_RULES_VERSION,
        "input_papers": len(papers),
        "source_papers": len(selected),
        "official_reviews": sum(paper["official_review_count"] for paper in selected),
        "discovery_counts": dict(Counter(row["discovery_status"] for row in rows)),
        "source_counts": dict(Counter(row["source_status"] for row in rows)),
        "source_scope": "Public arXiv submission files; not private Overleaf history",
        "openreview_arxiv_version_match": "unverified",
        "status": "complete"
        if len(rows) == len(papers)
        and all(
            row["discovery_status"] != "error"
            and row["source_status"] not in {"error", "pending"}
            and not (
                row["discovery_status"] == "matched" and row["source_status"] == "not_attempted"
            )
            for row in rows
        )
        else "incomplete",
    }
    write_json(directory / "manifest.json", summary)
    return summary


def materialize(client, papers, states, original, directory):
    for paper in papers:
        state = states[paper["forum_id"]]
        if state["discovery_status"] != "matched":
            continue
        try:
            manifest = obtain_source(client, state, directory)
            state["source_status"] = manifest["status"]
            if manifest["status"] == "latex_source":
                copy_paper(paper, original, directory)
                state.update(
                    source_status="complete",
                    arxiv_doc=f"arxiv_doc/{paper['forum_id']}",
                    source_manifest_sha256=sha256(
                        directory / "arxiv_doc" / paper["forum_id"] / "source_manifest.json"
                    ),
                    completed_at=now(),
                )
                state.pop("error", None)
        except ArxivRateLimitError as error:
            state.update(source_status="error", error=f"{type(error).__name__}: {error}")
            write_json(state_path(directory, paper["forum_id"]), state)
            export_subset(papers, states, directory)
            raise RuntimeError("arXiv requires a longer cooldown; collection stopped") from error
        except Exception as error:
            state.update(source_status="error", error=f"{type(error).__name__}: {error}")
        write_json(state_path(directory, paper["forum_id"]), state)
        summary = export_subset(papers, states, directory)
        print(
            f"[{paper['year']}] source {paper['forum_id']}: {state['source_status']} "
            f"({summary['source_papers']} ready)",
            flush=True,
        )
    return export_subset(papers, states, directory)


def verify_subset(directory, original):
    papers = read_json(directory / "papers.json")
    if read_jsonl(directory / "papers.jsonl") != papers:
        raise ValueError("Paper JSON/JSONL exports differ")
    expected_reviews = [
        {"schema_version": p["schema_version"], "year": p["year"], **review}
        for p in papers
        for review in p["official_reviews"]
    ]
    if read_jsonl(directory / "reviews.jsonl") != expected_reviews:
        raise ValueError("Review JSONL differs from paper records")
    expected = {paper["forum_id"] for paper in papers}
    for folder, suffix in (("pdf", ".pdf"), ("texts", ".txt")):
        if {path.stem for path in (directory / folder).glob(f"*{suffix}")} != expected:
            raise ValueError(f"Subset {folder} contains missing or extra papers")
    for paper in papers:
        forum = paper["forum_id"]
        if paper != read_json(original / "records" / f"{forum}.json"):
            raise ValueError("Copied review record differs from original dataset")
        if paper != read_json(directory / "records" / f"{forum}.json"):
            raise ValueError("Copied individual record differs from original dataset")
        raw = directory / paper["provenance"]["raw_path"]
        if sha256(raw) != paper["provenance"]["raw_sha256"]:
            raise ValueError("Copied raw review snapshot hash mismatch")
        for kind in ("pdf", "text"):
            if sha256(directory / paper["files"][kind]) != paper["files"][f"{kind}_sha256"]:
                raise ValueError("Copied PDF/text hash differs from original dataset")
        source = directory / "arxiv_doc" / forum
        state = read_json(state_path(directory, forum))
        if sha256(source / "source_manifest.json") != state["source_manifest_sha256"]:
            raise ValueError("Source manifest hash mismatch")
        validate_source(source, read_json(source / "source_manifest.json"))
        if state["source_status"] != "complete" or state["discovery_status"] != "matched":
            raise ValueError("Unverified match in source subset")
        metadata = read_json(source / "arxiv_metadata.json")
        if metadata != state["match"]["candidate"]:
            raise ValueError("arXiv metadata differs from saved match")
        if select_match(paper, [metadata])["status"] != "matched":
            raise ValueError("Saved arXiv match no longer corroborates the paper")
    return {"year": int(directory.name), "papers": len(papers), "verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", type=int, nargs="+", choices=(2024, 2025), default=[2024, 2025])
    parser.add_argument("--input", type=Path, default=ROOT.parent)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--limit", type=int, help="Process the first N original papers per year")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 20 or (args.limit is not None and args.limit < 1):
        parser.error("batch-size must be 1..20 and limit positive")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / ".collect.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.verify_only:
            results = [verify_subset(args.output / str(y), args.input / str(y)) for y in args.years]
            write_json(args.output / "verification.json", {"verified_at": now(), "years": results})
            print(json.dumps(results))
            return 0
        summaries = []
        with ArxivClient(args.output / ".cache") as client:
            for year in args.years:
                original, destination = args.input / str(year), args.output / str(year)
                if read_json(original / "manifest.json")["status"] != "complete":
                    raise ValueError("The original ICLR collection must be complete first")
                papers = read_json(original / "papers.json")
                if args.limit is not None:
                    papers = papers[: args.limit]
                candidate_index = index_cached_candidates(client.cached_metadata())
                states = discover(client, papers, destination, args.batch_size, candidate_index)
                summary = materialize(client, papers, states, original, destination)
                verify_subset(destination, original)
                summaries.append({"year": year, **summary})
        write_json(
            args.output / "collection_summary.json", {"updated_at": now(), "years": summaries}
        )
        print(json.dumps(summaries, ensure_ascii=False, indent=2), flush=True)
        return 0 if all(summary["status"] == "complete" for summary in summaries) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError) as error:
        print(f"Stopped: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        print("Interrupted; rerun the same command to resume.", file=sys.stderr, flush=True)
        raise SystemExit(130) from None
