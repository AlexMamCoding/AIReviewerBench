"""Run pinned upstream gates and retain raw evidence; missing evidence fails closed."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from edn_format import Keyword, loads

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "docs/quality"


def command(name, arguments, env):
    result = subprocess.run(arguments, cwd=ROOT, env=env, capture_output=True, text=True)
    (REPORTS / (name + ".stdout.txt")).write_text(result.stdout)
    (REPORTS / (name + ".stderr.txt")).write_text(result.stderr)
    return {"command": arguments, "exit_code": result.returncode}


def field(data, name):
    return data.get(Keyword(name))


def crap_gate(path):
    entries = field(loads(path.read_text()), "entries")
    if not entries:
        return {"passed": False, "reason": "No CRAP entries"}
    violations = [
        {"namespace": field(e, "namespace"), "name": field(e, "name"), "crap": field(e, "crap")}
        for e in entries
        if field(e, "crap") is None or field(e, "crap") >= 10
    ]
    return {
        "passed": not violations,
        "violations": violations,
        "threshold": "strictly less than 10",
        "function_count": len(entries),
    }


def dry_gate(path):
    candidates = field(loads(path.read_text()), "candidates")
    return {
        "passed": candidates is not None and not candidates,
        "threshold": 0.8,
        "candidate_count": len(candidates) if candidates is not None else None,
    }


def mutation_gate(directory):
    files = list(directory.glob("*.edn"))
    counts = {"killed": 0, "survived": 0, "uncovered": 0}
    for path in files:
        for form in field(loads(path.read_text()), "forms") or []:
            for key in counts:
                counts[key] += field(form, key) or 0
    return {
        "passed": bool(files) and counts["survived"] == counts["uncovered"] == 0,
        "counts": counts,
        "scope": "domain rules and review output validation",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mutation", action="store_true")
    args = parser.parse_args()
    REPORTS.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    roots = [str(ROOT / ".tools" / name / "src") for name in ("crapper", "dryer", "mutator")]
    env["PYTHONPATH"] = os.pathsep.join([*roots, str(ROOT / "src")])
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    summary = {"tools": json.loads((ROOT / "scripts/quality_tools.lock.json").read_text())}
    for name, expected in summary["tools"].items():
        actual = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT / ".tools" / name, text=True
        ).strip()
        if actual != expected:
            raise RuntimeError(f"Quality tool revision mismatch: {name}")
    summary["grammar_compatibility"] = "bundled language pack 0.11.0; acquisition adapter only"
    summary["coverage"] = command(
        "coverage",
        [sys.executable, "-m", "coverage", "run", "--source=src/aireviewarena", "-m", "pytest"],
        env,
    )
    summary["lcov"] = command(
        "lcov",
        [sys.executable, "-m", "coverage", "lcov", "-o", "target/coverage/python/lcov.info"],
        env,
    )
    summary["crapper"] = command(
        "crapper",
        [
            sys.executable,
            "scripts/quality_tool_runner.py",
            "crapper",
            "--use-existing-coverage",
            "src",
        ],
        env,
    )
    summary["dryer"] = command(
        "dryer",
        [sys.executable, "scripts/quality_tool_runner.py", "dryer", "--threshold", "0.8", "src"],
        env,
    )
    for name, path, evaluator in (
        ("crap", ROOT / ".metrics/crap.edn", crap_gate),
        ("dry", ROOT / ".metrics/dry.edn", dry_gate),
    ):
        summary[name] = (
            evaluator(path) if path.exists() else {"passed": False, "reason": "Tool report missing"}
        )
        if path.exists():
            (REPORTS / path.name).write_bytes(path.read_bytes())
    if args.mutation:
        summary["mutator"] = command(
            "mutator",
            [
                sys.executable,
                "scripts/quality_tool_runner.py",
                "mutator",
                "--use-existing-coverage",
                "--mutate-all",
                "--max-workers",
                "4",
                "--test-command",
                ".venv/bin/python -m pytest -q tests/unit",
                "src/aireviewarena/domain",
                "src/aireviewarena/adapters/review_output.py",
            ],
            env,
        )
    summary["mutation"] = mutation_gate(ROOT / ".metrics/mutate")
    if not args.mutation:
        summary["mutation"].update(
            passed=False, reason="Mutation was not executed in this invocation"
        )
    raw_mutation = ROOT / ".metrics/mutate"
    if raw_mutation.exists():
        (REPORTS / "mutate").mkdir(exist_ok=True)
        for path in raw_mutation.glob("*.edn"):
            (REPORTS / "mutate" / path.name).write_bytes(path.read_bytes())
    summary["commands_passed"] = all(
        value.get("exit_code", 0) == 0 for value in summary.values() if isinstance(value, dict)
    )
    (REPORTS / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return (
        0
        if summary["commands_passed"]
        and all(summary[k]["passed"] for k in ("crap", "dry", "mutation"))
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
