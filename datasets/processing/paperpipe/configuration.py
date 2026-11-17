"""Resolve portable JSON configuration before freezing a run."""

import os
import re
from pathlib import Path

from .common import Rejected, read

PROCESSING_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PROCESSING_ROOT.parents[1]


def load_config(path):
    values = dict(os.environ)
    values.update(REPO_ROOT=str(REPO_ROOT), PROCESSING_ROOT=str(PROCESSING_ROOT))
    values.setdefault("TECTONIC_CACHE", str(PROCESSING_ROOT / ".runtime-cache/tectonic"))

    def expand(value):
        if isinstance(value, dict):
            return {key: expand(item) for key, item in value.items()}
        if isinstance(value, list):
            return [expand(item) for item in value]
        if not isinstance(value, str):
            return value

        def replace(match):
            name = match.group(1)
            if not values.get(name):
                raise Rejected("CONFIG_ENV_MISSING", f"Set {name} before loading {path}")
            return values[name]

        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", replace, value)

    return expand(read(path))
