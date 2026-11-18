#!/usr/bin/env python3
"""Dataset construction CLI, alongside the unchanged ara experiment CLI."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "processing"))
from paperpipe.dataset_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
