"""Run the unmodified README demo/analyze/export/resume in a disposable workspace."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    repo = Path(__file__).resolve().parents[3]
    rows = []
    with tempfile.TemporaryDirectory(prefix="aireviewerbench-readme-") as tmp:
        workspace = Path(tmp) / "demo"

        def call(*args):
            result = subprocess.run(
                [sys.executable, "-m", "aireviewarena", *map(str, args)],
                cwd=repo,
                text=True,
                capture_output=True,
                timeout=120,
            )
            rows.append(
                {
                    "command": ["uv", "run", "ara", *map(str, args)],
                    "returncode": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            if result.returncode:
                raise RuntimeError(rows[-1])
            return json.loads(result.stdout)

        result = call("demo", "--workspace", workspace)
        run_id = result["run_id"]
        call("--workspace", workspace, "analyze", "--run-id", run_id)
        call("--workspace", workspace, "export", "--run-id", run_id, "--profile", "benchmark")
        call("--workspace", workspace, "resume", "--run-id", run_id)
        report = workspace / "runs" / run_id / "reports/report.md"
        assert report.is_file()
        note = {
            "status": "PASS",
            "workspace_removed_after_validation": True,
            "scope": "Unmodified upstream README fake-provider workflow; not a real-paper/human approval",
            "commands": rows,
            "report_excerpt": report.read_text()[:1200],
        }
        target = repo / "datasets/processing/reports/upstream_readme_validation.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(note, ensure_ascii=False, indent=2) + "\n")
        print(
            "PASS: README demo -> analyze -> benchmark export -> resume; disposable results removed"
        )


if __name__ == "__main__":
    main()
