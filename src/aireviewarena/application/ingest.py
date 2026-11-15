from pathlib import Path

from aireviewarena.adapters.papers.latex import LatexParser
from aireviewarena.adapters.papers.local_bundle import inventory
from aireviewarena.adapters.storage.filesystem import (
    atomic_write,
    digest,
    put_document,
    read_json,
    safe_id,
    write_json,
)


def ingest(workspace: Path, paper_dir: Path, paper_id: str, main_tex: str, metadata: dict):
    safe_id(paper_id)
    files, excluded = inventory(paper_dir)
    sources = {
        f["path"]: (paper_dir / f["path"]).read_text(encoding="utf-8")
        for f in files
        if Path(f["path"]).suffix in {".tex", ".bib", ".bbl", ".sty", ".cls"}
    }
    parser = LatexParser(sources)
    document = parser.parse(main_tex)
    manifest = {
        "paper_id": paper_id,
        "title": document.title,
        "main_tex": main_tex,
        "files": files,
        "bundle_hash": digest(files),
        "metadata": metadata,
        "parser_version": document.parser_version,
    }
    manifest["document_hash"] = digest(__import__("dataclasses").asdict(document))
    destination = workspace / "papers" / paper_id / "manifest.json"
    if destination.exists():
        if read_json(destination) != manifest:
            raise ValueError("Immutable paper ID already exists with different content/metadata")
        return manifest
    key = put_document(workspace, document)
    for file in files:
        target = workspace / "raw" / paper_id / file["path"]
        atomic_write(target, (paper_dir / file["path"]).read_bytes())
        target.chmod(0o444)
    coverage = {
        "input_mode": "normalized_source_text",
        "visible_files": sorted(parser.seen),
        "macro_source_files": sorted(parser.macro_sources),
        "uninterpreted_style_files": sorted(parser.uninterpreted_style_files),
        "archived_not_visible": [f["path"] for f in files if f["path"] not in parser.seen],
        "excluded_files": excluded,
        "warnings": parser.warnings,
        "visual_content_visible": False,
        "limitations": [
            "TeX is preserved as text; no rendered figures or equation rendering",
            "Complex TeX requires manual coverage review before formal use",
        ],
        "block_count": len(document.blocks),
        "full_text_extracted": not parser.uninterpreted_style_files,
        "coverage_status": "manual_review_required",
    }
    write_json(workspace / "normalized" / key / "input_coverage.json", coverage)
    write_json(destination, manifest)
    return manifest
