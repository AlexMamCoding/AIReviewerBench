import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath


class Rejected(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def now():
    return datetime.datetime.now(datetime.UTC).isoformat()


def canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(canonical(value))
        tmp = Path(stream.name)
    os.replace(tmp, path)


def jsonl(path, rows):
    # Only physical LF separates records; U+2028 in a paper is legal JSON text.
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        for row in rows:
            stream.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
        tmp = Path(stream.name)
    os.replace(tmp, path)


def identifier(text):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", text) or text in (".", ".."):
        raise Rejected("INVALID_ID", "Unsafe paper ID")
    return text


def relative(text):
    p = PurePosixPath(text)
    if not text or p.is_absolute() or ".." in p.parts or "\\" in text or str(p) != text:
        raise Rejected("UNSAFE_PATH", f"Invalid project-relative path: {text}")
    return p


def tree(root):
    root = Path(root)
    result = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise Rejected("UNSAFE_LINK", str(path))
        if path.is_file():
            result.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": file_hash(path),
                }
            )
    return result


def tree_hash(root):
    return digest(canonical(tree(root)))


def is_pointer(path):
    with Path(path).open("rb") as stream:
        return stream.read(80).startswith(b"version https://git-lfs.github.com/spec/v1")


@contextlib.contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
