"""Inspect and safely extract an arXiv source download without executing it.

arXiv serves single TeX files or tar collections, usually gzip compressed:
https://info.arxiv.org/help/unpack.html

The destination contains only the submitted files. Store the returned manifest
beside that directory, along with the original download and retrieval metadata.
An arXiv source snapshot does not establish that a complete Overleaf project or
its editing/version history was made public.
"""

from __future__ import annotations

import ctypes
import errno
import gzip
import hashlib
import os
import re
import sys
import tarfile
import tempfile
import zlib
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import BinaryIO

DEFAULT_MAX_MEMBERS = 10_000
DEFAULT_MAX_UNCOMPRESSED_BYTES = 1024**3
_CHUNK_SIZE = 1024**2
_PROBE_SIZE = 64 * 1024
_TEX_PATTERN = re.compile(
    rb"\\(?:documentclass|documentstyle|begin\s*\{document\}|input|bye|"
    rb"def|newcommand|section|chapter|font)(?![A-Za-z])"
)
SOURCE_SCOPE_NOTE = (
    "This is the public arXiv submission snapshot. It may omit author-local files "
    "and does not guarantee a complete Overleaf project or any Overleaf editing history."
)


class SourceArchiveError(ValueError):
    """The download is invalid, unsafe, or exceeds an extraction limit."""


def _copy_bounded(source: BinaryIO, target: BinaryIO, limit: int) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(min(_CHUNK_SIZE, limit - size + 1)):
        size += len(chunk)
        if size > limit:
            raise SourceArchiveError(f"Uncompressed size exceeds limit ({limit} bytes)")
        target.write(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


def _text_like(prefix: bytes) -> bool:
    # TeX submissions can use Latin-1 and other legacy encodings; UTF-8 decoding
    # is deliberately not a condition for preserving or recognizing them.
    return (
        bool(prefix)
        and b"\x00" not in prefix
        and not any(byte < 9 or 13 < byte < 32 for byte in prefix)
    )


def _kind(name: str, prefix: bytes) -> str:
    stripped = prefix.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"%PDF-"):
        return "pdf"
    if not _text_like(prefix):
        return "binary"
    if stripped.lower().startswith((b"<!doctype html", b"<html")):
        return "html"
    suffix = Path(name).suffix.lower()
    if suffix in {".tex", ".ltx", ".latex"} or (
        suffix in {"", ".txt"} and _TEX_PATTERN.search(prefix)
    ):
        return "tex"
    return "text"


def _member_path(name: str, *, is_directory: bool) -> PurePosixPath | None:
    if (
        not name
        or "\x00" in name
        or "\\" in name
        or name.startswith("/")
        or PureWindowsPath(name).drive
        or ".." in name.split("/")
    ):
        raise SourceArchiveError(f"Unsafe archive path: {name!r}")
    path = PurePosixPath(name)
    if len(path.parts) > 100:
        raise SourceArchiveError(f"Archive path exceeds 100 directory levels: {name!r}")
    if not path.parts:
        if is_directory:
            return None  # Conventional tar root entry: '.' or './'.
        raise SourceArchiveError(f"Empty archive file path: {name!r}")
    return path


def _file_record(path: Path, relative: str, size: int, digest: str) -> dict:
    with path.open("rb") as handle:
        kind = _kind(relative, handle.read(_PROBE_SIZE))
    return {"path": relative, "size_bytes": size, "sha256": digest, "kind": kind}


def _extract_tar(
    archive: tarfile.TarFile,
    staging: Path,
    max_members: int,
    max_bytes: int,
) -> tuple[list[dict], int]:
    seen: set[str] = set()
    records = []
    total_size = 0
    member_count = 0
    for member in archive:
        member_count += 1
        if member_count > max_members:
            raise SourceArchiveError(f"Archive member count exceeds limit ({max_members})")
        if not (member.isfile() or member.isdir()) or member.issparse():
            raise SourceArchiveError(f"Unsupported archive member type: {member.name!r}")
        relative = _member_path(member.name, is_directory=member.isdir())
        name = relative.as_posix() if relative is not None else "."
        if name in seen:
            raise SourceArchiveError(f"Duplicate archive path: {name!r}")
        seen.add(name)
        if relative is None:
            continue
        path = staging.joinpath(*relative.parts)
        # No archive-controlled links are ever created. Check directory/file
        # collisions explicitly rather than letting later members overwrite.
        if any(staging.joinpath(*parent.parts).is_file() for parent in relative.parents):
            raise SourceArchiveError(f"Conflicting archive path: {name!r}")
        if member.isdir():
            if path.is_file():
                raise SourceArchiveError(f"Conflicting archive path: {name!r}")
            path.mkdir(parents=True, exist_ok=True)
            continue
        if path.exists():
            raise SourceArchiveError(f"Conflicting archive path: {name!r}")
        if member.size < 0 or member.size > max_bytes - total_size:
            raise SourceArchiveError(f"Uncompressed size exceeds limit ({max_bytes} bytes)")
        path.parent.mkdir(parents=True, exist_ok=True)
        source = archive.extractfile(member)
        if source is None:
            raise SourceArchiveError(f"Cannot read archive file: {name!r}")
        with source, path.open("xb") as output:
            size, digest = _copy_bounded(source, output, max_bytes - total_size)
        if size != member.size:
            raise SourceArchiveError(f"Truncated archive file: {name!r}")
        total_size += size
        records.append(_file_record(path, name, size, digest))
    return records, member_count


def _publish_without_replacing(staging: Path, destination: Path) -> None:
    """Publish atomically and fail even if an empty destination races us."""
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise OSError(errno.ENOSYS, "Atomic no-replace rename is unavailable")
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        # AT_FDCWD = -100, RENAME_NOREPLACE = 1.
        result = rename(-100, os.fsencode(staging), -100, os.fsencode(destination), 1)
        if result:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), os.fspath(destination))
    elif os.name == "nt":
        os.rename(staging, destination)  # Windows rename never replaces a destination.
    else:
        raise OSError(errno.ENOSYS, "Atomic no-replace publication requires Linux or Windows")


def extract_source(
    archive_path: Path,
    destination: Path,
    *,
    max_members: int = DEFAULT_MAX_MEMBERS,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> dict:
    """Extract a tar, gzip, or single-file download into a new destination.

    Preserves all regular files and directories with their relative names and
    bytes, ignoring archive ownership, modes, and timestamps. Links, devices,
    sparse files, duplicate names, and traversal paths are rejected. Gzip output
    has a separate bounded allowance for tar headers/padding; extracted file
    bytes must fit ``max_uncompressed_bytes``. No submitted code is executed.

    Return a JSON-serializable manifest. ``status`` is ``latex_source`` when TeX
    is found, ``pdf_only`` when PDFs but no TeX are found, and ``no_tex`` otherwise.
    This is source detection, not a compilation or project-completeness check.
    A standalone TeX file is named ``main.tex``; a standalone PDF is named
    ``document.pdf``; other single files become ``source.txt``/``source.bin``.
    The existing destination is never reused or replaced, including empty dirs.
    """
    if max_members < 1 or max_uncompressed_bytes < 1:
        raise ValueError("Extraction limits must be positive")
    archive_path = Path(archive_path)
    destination = Path(destination)
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "Destination already exists", str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Tar padding, long filenames, and PAX records consume space beyond file data.
    container_limit = max_uncompressed_bytes + max_members * 4096 + 10240
    with tempfile.TemporaryDirectory(
        prefix=f".{destination.name}.extract-", dir=destination.parent
    ) as temporary:
        work = Path(temporary)
        staging = work / "source"
        staging.mkdir()
        try:
            with archive_path.open("rb") as original:
                archive_size = os.fstat(original.fileno()).st_size
                if archive_size > container_limit:
                    raise SourceArchiveError("Source download exceeds container size limit")
                digest = hashlib.file_digest(original, "sha256").hexdigest()
                original.seek(0)
                compressed = original.read(2) == b"\x1f\x8b"
                original.seek(0)
                payload = archive_path
                if compressed:
                    payload = work / "decompressed"
                    with gzip.GzipFile(fileobj=original) as decoded, payload.open("xb") as output:
                        _copy_bounded(decoded, output, container_limit)
            with payload.open("rb") as handle:
                prefix = handle.read(_PROBE_SIZE)
            if not prefix:
                raise SourceArchiveError("Empty source download")
            try:
                archive = tarfile.open(payload, mode="r:")
            except tarfile.ReadError as error:
                if prefix[257:262] == b"ustar":
                    raise SourceArchiveError("Invalid tar archive") from error
                archive = None
            if archive is not None:
                with archive:
                    records, member_count = _extract_tar(
                        archive, staging, max_members, max_uncompressed_bytes
                    )
                archive_format = "tar_gzip" if compressed else "tar"
            else:
                kind = _kind("", prefix)
                if kind == "html":
                    raise SourceArchiveError("HTML response is not an arXiv source download")
                name = {
                    "tex": "main.tex",
                    "pdf": "document.pdf",
                    "text": "source.txt",
                    "binary": "source.bin",
                }[kind]
                with payload.open("rb") as source, (staging / name).open("xb") as output:
                    size, file_digest = _copy_bounded(source, output, max_uncompressed_bytes)
                records = [_file_record(staging / name, name, size, file_digest)]
                member_count = 1
                archive_format = f"gzip_{kind}" if compressed else kind
        except (tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error) as error:
            raise SourceArchiveError(f"Invalid source archive: {error}") from error

        records.sort(key=lambda record: record["path"])
        tex_files = [record["path"] for record in records if record["kind"] == "tex"]
        pdf_files = [record["path"] for record in records if record["kind"] == "pdf"]
        manifest = {
            "schema_version": 1,
            "archive_sha256": digest,
            "archive_size_bytes": archive_size,
            "archive_format": archive_format,
            "status": "latex_source" if tex_files else "pdf_only" if pdf_files else "no_tex",
            "has_tex": bool(tex_files),
            "tex_files": tex_files,
            "pdf_files": pdf_files,
            "files": records,
            "file_count": len(records),
            "archive_member_count": member_count,
            "total_uncompressed_bytes": sum(record["size_bytes"] for record in records),
            "source_scope_note": SOURCE_SCOPE_NOTE,
        }
        _publish_without_replacing(staging, destination)
        return manifest
