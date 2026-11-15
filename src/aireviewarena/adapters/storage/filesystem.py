import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from aireviewarena.domain.models import Block, Document


def canonical(value) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
        default=_encode,
    )


def _encode(value):
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def digest(value) -> str:
    content = value if isinstance(value, bytes) else canonical(value).encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def atomic_write(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value):
    atomic_write(path, (canonical(value) + "\n").encode("utf-8"))


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def safe_id(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", value):
        raise ValueError(f"Invalid identifier: {value!r}")
    return value


def put_document(workspace: Path, document: Document) -> str:
    data = asdict(document)
    key = digest(data)
    path = workspace / "normalized" / key / "document.json"
    if path.exists() and read_json(path) != json.loads(canonical(data)):
        raise ValueError("Content-addressed artifact mismatch")
    write_json(path, data)
    write_json(
        path.parent / "position_map.json",
        {
            b.block_id: {
                "source": b.source,
                "line_start": b.line_start,
                "line_end": b.line_end,
                "kind": b.kind,
            }
            for b in document.blocks
        },
    )
    return key


def get_document(workspace: Path, key: str) -> Document:
    data = read_json(workspace / "normalized" / safe_id(key) / "document.json")
    if digest(data) != key:
        raise ValueError("Document hash verification failed")
    return Document(
        data["title"], tuple(Block(**b) for b in data["blocks"]), data["parser_version"]
    )
