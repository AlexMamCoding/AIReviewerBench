"""Extraction boundaries and provenance for downloaded arXiv source snapshots."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).parents[1] / "arxiv_source.py"
SPEC = importlib.util.spec_from_file_location("arxiv_source", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
arxiv_source = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(arxiv_source)
extract_source = arxiv_source.extract_source
SourceArchiveError = arxiv_source.SourceArchiveError


def make_tar(path: Path, members: list[tuple[str, bytes | None]], *, gzip: bool = True) -> Path:
    with tarfile.open(path, "w:gz" if gzip else "w") as archive:
        for name, content in members:
            member = tarfile.TarInfo(name)
            if content is None:
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            else:
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
    return path


def test_complete_project_preserved_and_hashed(tmp_path):
    members = [
        ("./", None),
        ("main.tex", b"\\documentclass{article}\n\\begin{document}x\\end{document}"),
        ("sections/中文.tex", "Unicode: αβγ".encode()),
        ("figures/图.png", b"\x89PNG\r\n\x1a\n\x00example"),
        ("figures/plot.pdf", b"%PDF-1.7\nfigure"),
        ("refs.bib", b"@article{ref, title={Title}}"),
        ("custom.sty", b"\\newcommand{\\foo}{bar}"),
        ("empty", None),
        ("ancillary/data.bin", b"\x00\x01\x02"),
    ]
    archive = make_tar(tmp_path / "download", members)
    destination = tmp_path / "source"
    result = extract_source(archive, destination)

    assert result["status"] == "latex_source"
    assert result["has_tex"] is True
    assert result["archive_format"] == "tar_gzip"
    assert result["archive_sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert result["archive_size_bytes"] == archive.stat().st_size
    assert "sections/中文.tex" in result["tex_files"]
    assert "custom.sty" not in result["tex_files"]
    assert result["pdf_files"] == ["figures/plot.pdf"]
    expected = {name: content for name, content in members if content is not None}
    assert result["file_count"] == len(expected)
    assert result["archive_member_count"] == len(members)
    assert result["total_uncompressed_bytes"] == sum(map(len, expected.values()))
    for record in result["files"]:
        content = expected[record["path"]]
        assert (destination / record["path"]).read_bytes() == content
        assert record["size_bytes"] == len(content)
        assert record["sha256"] == hashlib.sha256(content).hexdigest()
    assert (destination / "empty").is_dir()
    assert "Overleaf" in result["source_scope_note"]
    json.dumps(result, ensure_ascii=False)
    assert not list(tmp_path.glob(".source.extract-*"))


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize(
    ("content", "filename", "status"),
    [
        (
            b"\\documentclass{article}\n\\begin{document}Paper\\end{document}",
            "main.tex",
            "latex_source",
        ),
        (b"Plain TeX text. \\bye", "main.tex", "latex_source"),
        ("% 注释\n\\input plain\n你好\\bye".encode(), "main.tex", "latex_source"),
        (b"%PDF-1.7\nexample", "document.pdf", "pdf_only"),
        (b"This is an ancillary note, with no TeX source.", "source.txt", "no_tex"),
        (b"\x00\x01\xff", "source.bin", "no_tex"),
    ],
)
def test_single_file_formats(tmp_path, compressed, content, filename, status):
    archive = tmp_path / "arxiv_download"
    archive.write_bytes(gzip.compress(content) if compressed else content)
    result = extract_source(archive, tmp_path / "source")
    assert result["status"] == status
    assert result["has_tex"] == (status == "latex_source")
    assert result["file_count"] == 1
    assert (tmp_path / "source" / filename).read_bytes() == content


@pytest.mark.parametrize(
    "bad_name",
    ["../escape", "/tmp/escape", "a/../../escape", "C:/escape", "C:escape", "a\\..\\escape"],
)
def test_traversal_rejected_without_publishing_partial_tree(tmp_path, bad_name):
    archive = make_tar(tmp_path / "download", [("safe.tex", b"text"), (bad_name, b"bad")])
    with pytest.raises(SourceArchiveError, match="Unsafe archive path"):
        extract_source(archive, tmp_path / "source")
    assert not (tmp_path / "source").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["download"]


@pytest.mark.parametrize(
    "member_type",
    [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE],
)
def test_links_and_devices_are_rejected(tmp_path, member_type):
    path = tmp_path / "download"
    with tarfile.open(path, "w") as archive:
        member = tarfile.TarInfo("linked")
        member.type = member_type
        member.linkname = "../outside"
        archive.addfile(member)
    with pytest.raises(SourceArchiveError, match="Unsupported archive member type"):
        extract_source(path, tmp_path / "source")
    assert not (tmp_path / "source").exists()


@pytest.mark.parametrize(
    "first,second", [("main.tex", "main.tex"), ("main.tex", "./main.tex"), ("a/b.tex", "a//b.tex")]
)
def test_duplicate_members_rejected(tmp_path, first, second):
    archive = make_tar(tmp_path / "download", [(first, b"first"), (second, b"second")])
    with pytest.raises(SourceArchiveError, match="Duplicate archive path"):
        extract_source(archive, tmp_path / "source")
    assert not (tmp_path / "source").exists()


@pytest.mark.parametrize(
    "members", [[("a", b"file"), ("a/b", b"child")], [("a/b", b"child"), ("a", b"file")]]
)
def test_parent_file_conflicts_are_rejected(tmp_path, members):
    archive = make_tar(tmp_path / "download", members)
    with pytest.raises(SourceArchiveError, match="Conflicting archive path"):
        extract_source(archive, tmp_path / "source")


@pytest.mark.parametrize(
    "members,status",
    [
        ([("paper.pdf", b"%PDF-1.7\nbody")], "pdf_only"),
        ([("paper.tex", b"%PDF-1.7\nbody")], "pdf_only"),
        ([("readme.txt", b"No source here"), ("refs.bib", b"@article{x}")], "no_tex"),
        (
            [("style.sty", b"\\newcommand{\\foo}{bar}"), ("class.cls", b"\\input{article.cls}")],
            "no_tex",
        ),
        ([], "no_tex"),
    ],
)
def test_archives_without_tex_are_not_claimed_as_source(tmp_path, members, status):
    archive = make_tar(tmp_path / "download", members, gzip=False)
    result = extract_source(archive, tmp_path / "source")
    assert result["status"] == status
    assert result["has_tex"] is False
    assert result["tex_files"] == []


def test_archive_size_limit_is_cumulative(tmp_path):
    archive = make_tar(tmp_path / "download", [("a.tex", b"a" * 6), ("b.tex", b"b" * 6)])
    with pytest.raises(SourceArchiveError, match="size exceeds limit"):
        extract_source(archive, tmp_path / "source", max_uncompressed_bytes=10)
    assert not (tmp_path / "source").exists()


def test_gzip_expansion_is_bounded(tmp_path):
    archive = tmp_path / "download"
    archive.write_bytes(gzip.compress(b"x" * 100_000))
    with pytest.raises(SourceArchiveError, match="size exceeds limit"):
        extract_source(archive, tmp_path / "source", max_uncompressed_bytes=10, max_members=1)
    assert not (tmp_path / "source").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["download"]


def test_member_limit_includes_directories(tmp_path):
    archive = make_tar(tmp_path / "download", [("a", None), ("a/b.tex", b"source")])
    with pytest.raises(SourceArchiveError, match="member count"):
        extract_source(archive, tmp_path / "source", max_members=1)


def test_extreme_directory_depth_is_rejected(tmp_path):
    archive = make_tar(tmp_path / "download", [("a/" * 101 + "main.tex", b"source")])
    with pytest.raises(SourceArchiveError, match="directory levels"):
        extract_source(archive, tmp_path / "source")
    assert not list(tmp_path.glob(".source.extract-*"))


def test_truncated_tar_is_rejected(tmp_path):
    archive = make_tar(tmp_path / "download", [("main.tex", b"a" * 5000)], gzip=False)
    archive.write_bytes(archive.read_bytes()[:1024])
    with pytest.raises(SourceArchiveError, match="Invalid source archive"):
        extract_source(archive, tmp_path / "source")
    assert not (tmp_path / "source").exists()


@pytest.mark.parametrize("existing", ["empty_directory", "directory", "file", "symlink"])
def test_existing_destination_is_never_replaced(tmp_path, existing):
    archive = make_tar(tmp_path / "download", [("main.tex", b"source")])
    destination = tmp_path / "source"
    if existing.endswith("directory"):
        destination.mkdir()
        if existing == "directory":
            (destination / "unrelated").write_text("keep")
    elif existing == "symlink":
        destination.symlink_to(tmp_path / "nonexistent")
    else:
        destination.write_text("keep")
    with pytest.raises(FileExistsError):
        extract_source(archive, destination)
    if existing == "directory":
        assert (destination / "unrelated").read_text() == "keep"
    elif existing == "file":
        assert destination.read_text() == "keep"
    elif existing == "symlink":
        assert destination.is_symlink()


def test_concurrent_destination_creation_is_not_overwritten(tmp_path, monkeypatch):
    archive = make_tar(tmp_path / "download", [("main.tex", b"source")])
    destination = tmp_path / "source"
    publish = arxiv_source._publish_without_replacing

    def race(staging, target):
        target.mkdir()
        publish(staging, target)

    monkeypatch.setattr(arxiv_source, "_publish_without_replacing", race)
    with pytest.raises(FileExistsError):
        extract_source(archive, destination)
    assert list(destination.iterdir()) == []
    assert not list(tmp_path.glob(".source.extract-*"))


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html><body>Rate limited</body></html>",
        gzip.compress(b"\\documentclass{article}")[:-5],
    ],
)
def test_invalid_responses_fail_without_partial_output(tmp_path, content):
    archive = tmp_path / "download"
    archive.write_bytes(content)
    with pytest.raises(SourceArchiveError):
        extract_source(archive, tmp_path / "source")
    assert not (tmp_path / "source").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["download"]
