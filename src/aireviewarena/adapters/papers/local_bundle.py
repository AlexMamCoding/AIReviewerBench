import mimetypes
from pathlib import Path
from typing import Any

from aireviewarena.adapters.storage.filesystem import digest

ARCHIVE_EXTENSIONS = {
    ".tex",
    ".bib",
    ".bbl",
    ".sty",
    ".cls",
    ".png",
    ".jpg",
    ".jpeg",
    ".pdf",
    ".eps",
    ".svg",
    ".csv",
    ".tsv",
    ".npy",
    ".npz",
    ".py",
    ".r",
    ".m",
    ".sh",
    ".ipynb",
}
MAX_BYTES = 256 * 1024 * 1024
MAX_FILES = 5000


def inventory(root: Path):
    if not root.is_dir():
        raise ValueError("Paper bundle must be a local directory")
    accepted: list[dict[str, Any]] = []
    excluded: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Symlink rejected: {path.relative_to(root)}")
        if path.is_file():
            _inventory_file(root, path, accepted, excluded)
    if len(accepted) > MAX_FILES or sum(f["size"] for f in accepted) > MAX_BYTES:
        raise ValueError("Paper bundle exceeds resource limits")
    return accepted, excluded


def _inventory_file(root, path, accepted, excluded):
    relative = path.relative_to(root).as_posix()
    if path.suffix.lower() not in ARCHIVE_EXTENSIONS:
        excluded.append(relative)
        return
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"File too large: {relative}")
    accepted.append(
        {
            "path": relative,
            "size": path.stat().st_size,
            "mime": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            "sha256": digest(path.read_bytes()),
        }
    )
