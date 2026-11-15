import json
import subprocess
import sys
from pathlib import Path


def cli(*args, cwd):
    result = subprocess.run(
        [sys.executable, "-m", "aireviewarena", *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_offline_full_loop_and_idempotent_resume(tmp_path):
    root = Path(__file__).resolve().parents[2]
    demo = cli("demo", "--workspace", tmp_path / "work", cwd=root)
    run_id = demo["run_id"]
    work = tmp_path / "work"
    assert demo["statuses"] == {"succeeded": 22}
    report = json.loads((work / "runs" / run_id / "reports" / "analysis.json").read_text())
    assert report["effects"]["packaging"]["n_papers"] == 1
    assert report["detection"]["status"] == "awaiting_adjudication"
    before = list((work / "runs" / run_id / "attempts").iterdir())
    cli("--workspace", work, "resume", "--run-id", run_id, cwd=root)
    assert len(list((work / "runs" / run_id / "attempts").iterdir())) == len(before)
    exported = work / "runs" / run_id / "export" / "benchmark"
    assert (exported / "attempts.jsonl").exists()
    requests = list((work / "runs" / run_id / "requests").glob("*.json"))
    assert len(requests) == 22
    for request in requests:
        payload = request.read_text()
        assert "PRIVATE_SENTINEL" not in payload
        assert "gold_issues" not in payload
        assert "V11" not in payload
        assert "human_ratings" not in payload
    assert "Five independent trials" in "".join(p.read_text() for p in requests)
