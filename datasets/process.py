#!/usr/bin/env python3
"""Dataset construction and human sampling CLI."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "processing"))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["sample"]:
        from sample_iclr import main as sampling

        return sampling(argv[1:])
    if argv in (["--help"], ["-h"]):
        print("ICLR 2026 human sampling: datasets/process.py sample --help\n")
    from paperpipe.dataset_cli import main as processing

    return processing(argv)


if __name__ == "__main__":
    raise SystemExit(main())
