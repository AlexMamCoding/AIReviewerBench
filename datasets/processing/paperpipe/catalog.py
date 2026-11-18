"""Read the existing 2024/2025/2027 dataset indexes without crawling or rewriting them."""

from pathlib import Path

from .common import Rejected, file_hash, identifier, is_pointer, read, tree
from .project import inspect_project


def catalog(dataset, years, papers=None, limit=None, main=None, source_only=True):
    dataset = Path(dataset).resolve()
    wanted, found, selected, excluded = set(papers or []), set(), [], []
    if limit is not None and limit < 1:
        raise Rejected("INVALID_LIMIT", "limit must be positive")
    for year in years:
        base = dataset / str(year)
        index = base / "papers.jsonl"
        if not index.is_file():
            raise Rejected("YEAR_NOT_INDEXED", str(index))
        import json

        with index.open() as stream:
            records = [json.loads(line) for line in stream if line.strip()]
        if len({row["forum_id"] for row in records}) != len(records):
            raise Rejected("DUPLICATE_PAPER", str(index))
        for record in records:
            forum = record["forum_id"]
            if record["year"] != int(year):
                raise Rejected("DATA_INDEX_BINDING_CHANGED", forum)
            subset = dataset / "arxiv" / str(year)
            bundle = subset / "metadata/bundles" / (forum + ".json")
            directory = subset / "arxiv_doc" / forum
            item = (
                read(bundle)
                if bundle.is_file()
                else {
                    "paper_id": identifier(f"iclr{year}_{forum}"),
                    "forum_id": forum,
                    "year": int(year),
                    "title": record["title"],
                    "source": str(directory / "source"),
                    "original_pdf": str(base / record["files"]["pdf"]),
                    "original_pdf_sha256": record["files"]["pdf_sha256"],
                    "openreview_pdf": str(base / record["files"]["pdf"]),
                    "reference_record": str(base / "records" / (forum + ".json")),
                    "pdf_role": "openreview_reference_unverified",
                    "assignment": None,
                }
            )
            if item["forum_id"] != forum or item["year"] != int(year):
                raise Rejected("DATA_INDEX_BINDING_CHANGED", forum)
            meta_path = directory / "arxiv_metadata.json"
            if meta_path.is_file() and not is_pointer(meta_path):
                metadata = read(meta_path)
                item.setdefault("arxiv_id", metadata["arxiv_id"])
            aliases = {forum, item["paper_id"], item.get("arxiv_id")}
            if wanted and not (wanted & aliases):
                continue
            found.update(wanted & aliases)
            source = Path(item["source"])
            if not source.is_dir():
                item["input_availability"] = "MISSING_SOURCE"
                if source_only and not wanted:
                    excluded.append({"paper_id": item["paper_id"], "reason": "MISSING_SOURCE"})
                    continue
            else:
                pointers = [p for p in source.rglob("*") if p.is_file() and is_pointer(p)]
                pdf = Path(item["original_pdf"])
                item["input_availability"] = (
                    "LFS_POINTER"
                    if pointers or (pdf.is_file() and is_pointer(pdf))
                    else "MATERIALIZED"
                )
                if item["input_availability"] == "MATERIALIZED":
                    if not pdf.is_file() or file_hash(pdf) != item["original_pdf_sha256"]:
                        raise Rejected("DATA_INDEX_BINDING_CHANGED", str(pdf))
                    # Never treat a current OpenReview PDF as a pinned arXiv version.
                    item.setdefault(
                        "source_binding",
                        {
                            "source_tree": tree(source),
                            "pdf_role": item.get("pdf_role", "openreview_reference_unverified"),
                            "openreview_arxiv_version_match": "unverified",
                        },
                    )
                    if main:
                        item["main"] = inspect_project(source, main)["main"]
                    elif not item.get("main"):
                        try:
                            item["main"] = inspect_project(source)["main"]
                        except Rejected as exc:
                            if exc.code != "AMBIGUOUS_MAIN":
                                raise
                            item["input_availability"] = "MAIN_SELECTION_REQUIRED"
                            item["main_selection_detail"] = str(exc)
            selected.append(item)
    if wanted - found:
        raise Rejected("PAPER_NOT_INDEXED", ", ".join(sorted(wanted - found)))
    if limit is not None:
        selected = selected[:limit]
    if not selected:
        raise Rejected("EMPTY_SELECTION", "No indexed papers selected")
    return {
        "schema_version": 1,
        "dataset_root": str(dataset),
        "years": list(years),
        "papers": selected,
        "excluded_without_source": excluded,
    }
