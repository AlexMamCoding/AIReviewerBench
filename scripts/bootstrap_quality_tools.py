"""Fetch the exact upstream revisions recorded in quality_tools.lock.json."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    pins = json.loads((ROOT / "scripts/quality_tools.lock.json").read_text())
    for name, commit in pins.items():
        target = ROOT / ".tools" / name
        if not target.exists():
            subprocess.run(
                ["git", "clone", "--quiet", f"https://github.com/unclebob/{name}.git", str(target)],
                check=True,
            )
        subprocess.run(["git", "checkout", "--quiet", "--detach", commit], cwd=target, check=True)
        actual = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=target, text=True
        ).strip()
        if actual != commit:
            raise RuntimeError(f"Unexpected checkout for {name}")
        print(f"{name}: {actual}")


if __name__ == "__main__":
    main()
