"""Offline replay of the human audit protocol through the user-facing entry point."""

import copy
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

DATASETS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DATASETS))
from initial_ratings import creation_rating  # noqa: E402
from process import main  # noqa: E402
from sampling_design import initial_capacity, quota  # noqa: E402


def record(i, rating, base):
    forum = f"paper{i}"
    content = f"fixture PDF version {i}".encode()
    filename = f"{forum}.pdf"
    (base / filename).write_bytes(content)
    return {
        "year": 2026,
        "venue_id": "ICLR.cc/2026/Conference",
        "submission_number": i,
        "forum_id": forum,
        "source_url": f"forum/{forum}",
        "title": forum,
        "files": {"pdf": filename, "pdf_sha256": hashlib.sha256(content).hexdigest()},
        "official_reviews": [
            {
                "forum_id": forum,
                "id": f"{forum}r{j}",
                "reply_to": forum,
                "source_url": f"forum/{forum}/r{j}",
                "invitations": [f"ICLR.cc/2026/Conference/Submission{i}/-/Official_Review"],
                "timestamps": {"tcdate": 100, "tmdate": 100},
                "content": {"summary": "fixture"},
                "scores": {"rating": {"value": rating}},
            }
            for j in range(3)
        ],
    }


@pytest.fixture
def setup(tmp_path, capsys):
    index = tmp_path / "papers.jsonl"
    papers = [record(i, 8 if i <= 90 else 5 if i <= 150 else 3, tmp_path) for i in range(1, 201)]
    excluded = record(201, 8, tmp_path)
    excluded["official_reviews"][0]["timestamps"]["tmdate"] += 1
    papers.append(excluded)
    index.write_text("".join(json.dumps(p) + "\n" for p in papers))
    root = tmp_path / "audit"

    def call(action, *args):
        assert main(["sample", action, "--root", str(root), *map(str, args)]) == 0
        return json.loads(capsys.readouterr().out)

    return root, index, call


def complete(form, targets):
    seen = Counter()
    for pair in form["pairs"]:
        h = pair["stratum"]
        pair["checked_by"] = "synthetic-test"
        for item in pair["items"]:
            item.update(verdict="human_led", evidence="offline test evidence")
        if seen[h] >= targets[h]:
            pair["items"][2]["verdict"] = "not_human_led"
        seen[h] += 1


def test_six_round_replay(setup):
    root, index, call = setup
    start = call("init", "--index", index, "--rounds", 6)
    assert start["indexed"] == 201 and start["eligible"] == 200
    assert start["prior"]["H"] == pytest.approx([2.25, 2.75])
    assert start["pool_shares"] == {"H": 0.45, "M": 0.30, "L": 0.25}
    seen = set()
    examples = [(6, 5, 3), (6, 4, 4), (6, 6, 4), (9, 4, 2), (8, 5, 2), (9, 4, 2)]
    for i, good in enumerate(examples, 1):
        drawn = call("draw")
        path = Path(drawn["fill_form"])
        form = json.loads(path.read_text())
        forums = {p["forum_id"] for p in form["pairs"]}
        assert not seen.intersection(forums) and len(forums) == 20
        seen.update(forums)
        if i >= 4:
            assert drawn["quota"] == {"H": 10, "M": 6, "L": 4}
        assert all(
            len({t["id"] for t in p["items"] if t["role"] == "review"}) == 2 for p in form["pairs"]
        )
        complete(form, dict(zip(("H", "M", "L"), good, strict=True)))
        path.write_text(json.dumps(form))
        assert call("draw") == drawn and json.loads(path.read_text()) == form
        report = call("submit", "--round", i)
        assert call("submit", "--round", i) == report
    assert report["posterior"]["H"]["alpha"] == 46.25
    assert report["posterior"]["H"]["beta"] == 8.75
    assert report["posterior"]["M"]["qualified"] == 28
    assert report["posterior"]["L"]["qualified"] == 17
    assert call("export")["qualified"] == 89
    exported = [json.loads(s) for s in (root / "qualified.jsonl").read_text().splitlines()]
    assert all(
        row["audit"]["outcome"] == "qualified" and len(row["reviews"]) == 2 for row in exported
    )
    assert "hypothetical_next_batch" in report
    with pytest.raises(SystemExit):
        call("draw")


def test_unknown_and_frozen_versions(setup):
    root, index, call = setup
    call("init", "--index", index)
    with pytest.raises(SystemExit):
        call("init", "--index", index, "--prior-strength", 8)
    path = Path(call("draw")["fill_form"])
    with pytest.raises(SystemExit):
        call("submit")
    form = json.loads(path.read_text())
    complete(form, dict.fromkeys("HML", 20))
    for p in form["pairs"][12:15]:
        p["items"][1]["verdict"] = "not_human_led"
    for p in form["pairs"][15:]:
        p["items"][0]["verdict"] = "unknown"
    altered = copy.deepcopy(form)
    altered["pairs"][0]["items"][1]["id"] = "another-review"
    path.write_text(json.dumps(altered))
    with pytest.raises(SystemExit):
        call("submit")
    pdf = Path(form["pairs"][0]["items"][0]["content"])
    original = pdf.read_bytes()
    pdf.write_bytes(b"changed")
    path.write_text(json.dumps(form))
    with pytest.raises(SystemExit):
        call("submit")
    pdf.write_bytes(original)
    stats = call("submit")["posterior"]
    for h, item in stats.items():
        assert item["beta"] == pytest.approx(
            5 * (1 - {"H": 0.45, "M": 0.3, "L": 0.25}[h]) + item["unqualified"] + item["unknown"]
        )
    assert [sum(s[k] for s in stats.values()) for k in ("qualified", "unqualified", "unknown")] == [
        12,
        3,
        5,
    ]
    with pytest.raises(SystemExit):
        call("export")
    assert not (root / "qualified.jsonl").exists()


def test_adaptive_reranking_and_capacity():
    initial_capacity({"H": 30, "M": 30, "L": 40}, 5)
    stats = {h: {"mean": i / 3, "checked": 20} for i, h in enumerate("HML")}
    assert quota({"counts": dict.fromkeys("HML", 60), "config": {"rounds": 5}}, stats, 3) == {
        "H": 4,
        "M": 6,
        "L": 10,
    }
    with pytest.raises(ValueError, match="Insufficient"):
        initial_capacity({"H": 100, "M": 30, "L": 20}, 6)


def test_historical_sources_and_exclusion(setup):
    root, index, call = setup
    ratings = index.parent / "initial.jsonl"
    ratings.write_text(
        json.dumps(
            {
                "forum_id": "paper201",
                "review_id": "paper201r0",
                "initial_rating": 2,
                "source": "test snapshot v1",
            }
        )
        + "\n"
    )
    summary = call("init", "--index", index, "--initial-ratings", ratings)
    assert summary["eligible"] == 201
    pair = json.loads((root / "sampling.json").read_text())["pool"]["paper201"]
    assert pair["mean_initial_rating"] == 6 and pair["stratum"] == "M"


def test_creation_edit_must_be_public_and_at_creation(tmp_path):
    review = record(1, 8, tmp_path)["official_reviews"][0]
    client = Mock()
    assert creation_rating(client, review)["initial_rating"] == 8
    client.get_json.assert_not_called()
    review["timestamps"]["tmdate"] += 100
    edit = {
        "id": "edit1",
        "readers": ["everyone"],
        "tcdate": 100,
        "tmdate": 100,
        "note": {"id": review["id"], "content": {"rating": {"value": 4}}},
    }
    client.get_json.return_value = {"edits": [edit]}
    assert creation_rating(client, review)["initial_rating"] == 4
    for patch in (
        {"tcdate": 99},
        {"tmdate": 200},
        {"readers": ["restricted"]},
        {
            "note": {
                "id": review["id"],
                "content": {"rating": {"value": 4, "readers": ["restricted"]}},
            }
        },
    ):
        client.get_json.return_value = {"edits": [{**edit, **patch}]}
        assert creation_rating(client, review) is None


def test_final_minimum_counts_only_verified_pairs(setup):
    root, index, call = setup
    call("init", "--index", index, "--rounds", 5, "--min-qualified-low", 1)
    for number in range(1, 6):
        path = Path(call("draw")["fill_form"])
        form = json.loads(path.read_text())
        complete(form, {"H": 20, "M": 20, "L": 0})
        path.write_text(json.dumps(form))
        report = call("submit", "--round", number)
    assert report["qualified_shortfall"] == {"L": 1, "M": 0}
    with pytest.raises(SystemExit):
        call("export")
    assert not (root / "qualified.jsonl").exists()


def test_pair_selection_is_input_order_independent(setup):
    root, index, call = setup
    call("init", "--index", index)
    before = json.loads((root / "sampling.json").read_text())
    papers = [json.loads(line) for line in reversed(index.read_text().splitlines())]
    for paper in papers:
        paper["official_reviews"].reverse()
    other_index = index.with_name("reordered.jsonl")
    other_index.write_text("".join(json.dumps(p) + "\n" for p in papers))
    other_root = root.with_name("other")
    assert main(["sample", "init", "--root", str(other_root), "--index", str(other_index)]) == 0
    after = json.loads((other_root / "sampling.json").read_text())
    assert before["pool"] == after["pool"]
