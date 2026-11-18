"""Safe project intake, explicit entry points, and deterministic file inventories."""

import re
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path

from .common import Rejected, canonical, digest, is_pointer, relative, tree

MAX_FILES = 20000
MAX_BYTES = 1024**3
TEXT_SUFFIXES = {".tex", ".bib", ".bbl", ".sty", ".cls", ".bst"}


def unpack(source, destination):
    """All copies are disposable. No author code is executed."""
    source, destination = Path(source), Path(destination)
    if source.is_symlink():
        raise Rejected("UNSAFE_LINK", str(source))
    if source.is_dir():
        files = tree(source)
        if len(files) > MAX_FILES or sum(f["bytes"] for f in files) > MAX_BYTES:
            raise Rejected("INPUT_TOO_LARGE", "Project exceeds intake limits")
        shutil.copytree(source, destination)
    elif source.is_file() and zipfile.is_zipfile(source):
        destination.mkdir()
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_BYTES:
                raise Rejected("INPUT_TOO_LARGE", "ZIP exceeds intake limits")
            seen = set()
            for info in infos:
                name = info.filename.rstrip("/")
                relative(name)
                if name in seen or stat.S_ISLNK(info.external_attr >> 16):
                    raise Rejected("UNSAFE_ARCHIVE", "Duplicate or linked ZIP member")
                seen.add(name)
                if not info.is_dir():
                    target = destination / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    elif source.is_file() and tarfile.is_tarfile(source):
        destination.mkdir()
        with tarfile.open(source) as archive:
            infos = archive.getmembers()
            if len(infos) > MAX_FILES or sum(i.size for i in infos) > MAX_BYTES:
                raise Rejected("INPUT_TOO_LARGE", "Tar exceeds intake limits")
            seen = set()
            for info in infos:
                name = info.name.rstrip("/")
                relative(name)
                if name in seen or not (info.isfile() or info.isdir()) or info.issparse():
                    raise Rejected("UNSAFE_ARCHIVE", "Unsupported or repeated tar member")
                seen.add(name)
                if info.isfile():
                    target = destination / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(info) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        raise Rejected("INVALID_PROJECT", "Expected directory, ZIP, or tar source bundle")
    # Never persist credentials accidentally bundled with a project.
    for path in destination.rglob("*"):
        if path.is_file() and (
            path.name == ".env" or ".git" in path.parts or path.name.endswith(".pem")
        ):
            raise Rejected("PRIVATE_FILE_IN_PROJECT", str(path.relative_to(destination)))


def inspect_project(root, main=None):
    root = Path(root)
    files = tree(root)
    pointers = [f["path"] for f in files if is_pointer(root / f["path"])]
    if pointers:
        raise Rejected("INPUT_NOT_MATERIALIZED", "Git LFS pointers: " + ", ".join(pointers[:8]))
    candidates = []
    dependencies = []
    for info in files:
        path = root / info["path"]
        if path.suffix.lower() != ".tex":
            continue
        text = path.read_text(encoding="utf-8")
        visible = re.sub(r"(?<!\\)%[^\n]*", "", text)
        if re.search(r"\\documentclass(?:\[[^]]*\])?\{", visible):
            candidates.append(info["path"])
        for command, target in re.findall(
            r"\\(input|include|includegraphics|bibliography)(?:\[[^]]*\])?\{([^}]+)\}", visible
        ):
            options = [target]
            if not Path(target).suffix:
                options += [
                    target + s
                    for s in (
                        (".tex",)
                        if command in ("input", "include")
                        else (".bib",)
                        if command == "bibliography"
                        else (".pdf", ".png", ".jpg", ".eps")
                    )
                ]
            found = [
                str(p.relative_to(root))
                for option in options
                for p in (root / option, path.parent / option)
                if p.is_file() and p.is_relative_to(root)
            ]
            dependencies.append(
                {
                    "from": info["path"],
                    "command": command,
                    "target": target,
                    "resolved": sorted(set(found)),
                    "status": "FOUND" if found else "UNRESOLVED_STATIC",
                }
            )
    if main is None:
        if len(candidates) != 1:
            raise Rejected("AMBIGUOUS_MAIN", f"Provide main explicitly; candidates={candidates}")
        main = candidates[0]
    relative(main)
    if main not in candidates:
        raise Rejected("INVALID_MAIN", "main must be a documentclass entry point")
    return {
        "files": files,
        "source_hash": digest(canonical(files)),
        "main": main,
        "main_candidates": candidates,
        "dependencies": dependencies,
        "static_inspection_limit": "Macros/graphicspath may require compiler resolution.",
    }


def editor_context(root, inspection, suffixes=None):
    """JSON scores/labels and executable scripts never enter the editing prompt."""
    root = Path(root)
    return {
        "main": inspection["main"],
        "files": inspection["files"],
        "text_files": [
            {
                "path": f["path"],
                "sha256": f["sha256"],
                "text": (root / f["path"]).read_text(encoding="utf-8"),
            }
            for f in inspection["files"]
            if Path(f["path"]).suffix.lower() in (set(suffixes) if suffixes else TEXT_SUFFIXES)
        ],
        "image_editing": "unsupported; preserve assets and choose text/table-only intervention",
    }
