from pathlib import Path

from .common import Rejected, file_hash, read

HOME = Path(__file__).resolve().parents[1]


def strategies():
    rows = read(HOME / "prompts/strategies.json")["strategies"]
    if len({r["id"] for r in rows}) != len(rows):
        raise Rejected("DUPLICATE_STRATEGY", "Strategy IDs must be unique")
    return rows


def strategy(identifier):
    for row in strategies():
        if row["id"] == identifier:
            return {**row, "prompt_sha256": file_hash(HOME / "prompts" / row["prompt"])}
    raise Rejected("UNKNOWN_STRATEGY", identifier)
