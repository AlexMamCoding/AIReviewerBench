"""Rebuttal acceptance tests exercise the same public contracts and CLI as a pilot."""

import json
import time
from copy import deepcopy

import httpx
import pytest
from pydantic import ValidationError

from rebuttal.__main__ import FIXTURES, dispatch, export, parser
from rebuttal.contracts import Scenario
from rebuttal.environment.world import Rejected, World
from rebuttal.evaluator.scoring import aggregate, evaluate, paired
from rebuttal.policies.runner import finish, live, turn
from rebuttal.scenarios.history import import_history, read
from rebuttal.skills.examples import propose
from rebuttal.skills.registry import REGISTRY, invoke, register


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path / "w.db")
    yield w
    w.db.close()


def start(w, library="none", config=None, case="gap", track="interactive"):
    return w.reset(
        read(FIXTURES / case / "scenario.json"), config or {}, library=library, track=track
    )


def do(w, run, role, kind, target, payload, **extras):
    action = {
        "expected_sequence": w.state(run)["sequence"],
        "action_id": f"id-{w.state(run)['sequence']}",
        "type": kind,
        "target_id": target,
        "payload": payload,
        **extras,
    }
    return w.step(run, w.session(run, role), action)


def get_score(w, run, case="gap"):
    return evaluate(
        w.manifest(run), w.events(run), w.logs(run), read(FIXTURES / case / "private_rubric.json")
    )


def test_hidden_assets_roles_and_observation(world):
    r = start(world, "sufficient")
    a, v = world.session(r, "author"), world.session(r, "reviewer")
    ref = {"version_id": "v2", "locator": "row-1"}
    assert "seeds=5" in world.read_material(r, a, ref)["text"]
    cue = world.observe(r, v)
    assert "sufficient" not in json.dumps(cue) and "v2" not in json.dumps(cue)
    with pytest.raises(Rejected):
        world.read_material(r, v, ref)
    second = start(world)
    with pytest.raises(Rejected):
        world.observe(second, a)
    turn(world, r, "reviewer")
    turn(world, r, "author")
    assert "seeds=5" in world.read_material(r, v, ref)["text"]


def test_rejection_is_atomic_and_idempotent(world):
    r = start(world)
    first = turn(world, r, "reviewer")
    action = {k: first[k] for k in ("type", "action_id", "target_id", "payload")} | {
        "expected_sequence": 0
    }
    assert first == world.step(r, world.session(r, "reviewer"), action)
    snap = world.state(r)
    for kwargs in [
        {"target_id": "other-review"},
        {"expected_sequence": 0},
        {"action_id": first["action_id"]},
        {"payload": {"readers": ["everyone"]}},
    ]:
        kwargs = {
            "type": "update_review",
            "target_id": "review",
            "payload": first["payload"],
            **kwargs,
        }
        with pytest.raises(ValueError):
            do(world, r, "reviewer", kwargs.pop("type"), kwargs.pop("target_id"), **kwargs)
    with pytest.raises(Rejected):
        do(world, r, "author", "update_review", "review", first["payload"])
    assert world.state(r) == snap and len(world.events(r)) == 1
    assert sum(lg["kind"] == "rejected" for lg in world.logs(r)) == 5


def test_revision_scope_base_ancestry_and_deadline(world, tmp_path):
    r = start(world, "revision")
    turn(world, r, "reviewer")
    with pytest.raises(Rejected):
        do(
            world,
            r,
            "author",
            "publish_revision",
            "paper",
            {"version_id": "v4", "base_version_id": "x"},
        )
    turn(world, r, "author")
    assert world.state(r)["paper"] == "v4"
    finish(world, r)
    with pytest.raises(Rejected):
        do(world, r, "author", "post_author_reply", "q1", {"text": "late"})
    export(world, r, tmp_path / "x")
    diff = read(tmp_path / "x/state.json")["revision_diffs"]["v4"]["table-1"]
    assert "seeds=1 " in diff["before"] and "seeds=5 " in diff["after"]
    s = read(FIXTURES / "gap/scenario.json")
    s["materials"][-1]["allowed_changes"] = []
    with pytest.raises(ValidationError):
        Scenario.model_validate(s)


@pytest.mark.parametrize("config", ["baseline", "skills"])
def test_fork_tracks_and_determinism(world, config):
    r = start(world, config=read(FIXTURES / (config + ".json")))
    first = turn(world, r, "reviewer")
    snap = world.snapshot(r)
    outputs = []
    for lib, delta in (("sufficient", 2), ("insufficient", 0), ("none", 0)):
        branch = world.fork(snap, library=lib)
        finish(world, branch)
        assert first == world.events(branch)[0] and world.replay(branch)["phase"] == "terminal"
        score = get_score(world, branch)
        assert score["targets"][0]["metrics"]["end_to_end"] == 1 and score["score_delta"] == delta
        assert not score["errors"]
        outputs.append(world.state(branch))
    assert world.state(r)["phase"] == "discussion" and outputs[0]["public"] != outputs[1]["public"]
    b = world.fork(snap, library="sufficient")
    assert finish(world, b) == outputs[0]


def test_wrong_closure_and_unrelated_citation(world):
    for lib in ("sufficient", "insufficient"):
        r = start(world, lib)
        while world.state(r)["phase"] != "final":
            state = world.state(r)
            turn(
                world,
                r,
                "reviewer" if state["phase"] == "initial" or state["tick"] % 2 else "author",
            )
        j = deepcopy(world.state(r)["concerns"]["q1"])
        j.update(status="addressed", refs=[{"version_id": "v1", "locator": "table-1"}])
        do(
            world,
            r,
            "reviewer",
            "submit_final_recommendation",
            "review",
            {"score": 9, "judgments": [j], "reason": "claimed solved", "unresolved": []},
        )
        m = get_score(world, r)["targets"][0]["metrics"]
        assert m["end_to_end"] == 0
        assert m["grounded_update"] == 0 if lib == "sufficient" else m["false_closure"] == 1


def test_initial_only_and_failure_denominators(world):
    r = start(world, track="initial")
    finish(world, r)
    report = get_score(world, r)
    m = report["targets"][0]["metrics"]
    assert m["discovery"] == 1 and all(v is None for k, v in m.items() if k != "discovery")
    r = start(world, config={"reviewer": {"max_actions": 1}})
    with pytest.raises(Rejected):
        finish(world, r)
    group = aggregate([get_score(world, r)])[0]
    assert group["incomplete"] == 1 and group["metrics"]["end_to_end"]["papers"] == 0


def demo_skill(obs, params, tools):
    if params["mode"] == "timeout":
        time.sleep(2)
    if params["mode"] == "bad":
        return {"status": "wrong"}
    if params["mode"] == "budget":
        for _ in range(2):
            tools["read_material"]({"version_id": "v1", "locator": "table-1"})
    if params["mode"] == "draft":
        return {
            "status": "ok",
            "action_proposals": [],
            "artifact_proposals": [
                {
                    "base_version_id": "v1",
                    "text": "candidate",
                    "content_type": "text/plain",
                    "refs": [],
                }
            ],
        }
    return {"status": "ok", "action_proposals": [propose("wait", "clock")]}


@pytest.mark.parametrize("mode", ["ok", "timeout", "budget", "bad", "draft"])
def test_external_skill_and_failures(world, mode, monkeypatch):
    m = read(FIXTURES.parent / "skills/author_evidence.json")
    m.update(skill_id="test.plugin", proposable_actions=["wait"], input_schema={"type": "object"})
    if mode == "timeout":
        m["budget"]["timeout_ms"] = 25
    monkeypatch.setattr("rebuttal.skills.registry.REGISTRY", dict(REGISTRY))
    register(m, demo_skill)
    conf = {
        "author": {
            "skills": [{"skill_id": "test.plugin", "version": "1.0.0", "params": {"mode": mode}}]
        }
    }
    r = start(world, config=conf)
    pin = world.manifest(r)["config"]["author"]["skills"][0]
    actor = world.session(r, "author")
    assert invoke(world, r, actor, pin)["status"] == "failed"
    turn(world, r, "reviewer")
    snap = world.state(r)
    assert invoke(world, r, world.session(r, "reviewer"), pin)["status"] == "failed"
    result = invoke(world, r, actor, pin)
    assert result["status"] == ("ok" if mode in ("ok", "draft") else "failed")
    if mode == "draft":
        assert result["pending_drafts"] and world.state(r)["paper"] == "v1"
    assert world.state(r) == snap


def test_unknown_skill_version_and_disabled(world):
    config = read(FIXTURES / "skills.json")
    config["author"]["skills"][0]["version"] = "nonexistent"
    with pytest.raises(ValueError):
        start(world, config=config)
    config = read(FIXTURES / "skills.json")
    for role in ("author", "reviewer"):
        config[role]["skills"][0]["enabled"] = False
    r = start(world, config=config)
    assert finish(world, r) == finish(world, start(world))
    assert not any(e["kind"] == "skill_start" for e in world.logs(r))


def test_archive_screening_fixed_replay_and_output(tmp_path):
    d = FIXTURES / "archive"
    args = (d / "qualified.jsonl", d / "index.jsonl", tmp_path)
    assert import_history(*args)["accepted"] == 0
    assert import_history(*args, include_fixtures=True)["accepted"] == 1
    cmd = [
        "batch",
        "--index",
        str(tmp_path / "index.json"),
        "--out",
        str(tmp_path / "results"),
        "--db",
        str(tmp_path / "w.db"),
    ]
    assert (
        dispatch(parser().parse_args(cmd))
        == dispatch(parser().parse_args(cmd))
        == {"runs": 1, "failures": 0}
    )
    report = read(next((tmp_path / "results").glob("*/scores.json")))
    assert report["targets"][0]["metrics"]["premise_correction"] == 1
    assert report["targets"][0]["metrics"]["discovery"] is None
    assert paired([report], [report])["groups"][0]["metrics"]["premise_correction"]["estimate"] == 0


def test_fresh_live_provider_and_captured_response(world, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    r = start(
        world, "sufficient", config={"author": {"policy": "deepseek", "model": "fixture-author"}}
    )
    turn(world, r, "reviewer")
    seen = []

    def respond(req):
        body = json.loads(req.content)
        seen.append(body)
        assert [x["role"] for x in body["messages"]] == ["system", "user"]
        prompt = json.loads(body["messages"][1]["content"])
        assert prompt["observation"]["actor"] == "author" and "private_rubric" not in str(prompt)
        prop = propose("post_author_reply", "q1", text="Evidence now available.", release=["v2"])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(prop)}}]})

    a = world.session(r, "author")
    obs = world.observe(r, a)
    transport = httpx.MockTransport(respond)
    tools = {"read_material": lambda ref: world.read_material(r, a, ref)}
    decision = live(world, r, a, obs, tools, transport=transport)
    assert decision == live(world, r, a, obs, tools, transport=transport)
    turn(world, r, "author", transport=transport)
    assert len(seen) == 1 and "v2" in world.state(r)["public"]
    assert "offline-fixture" not in json.dumps(world.logs(r))


@pytest.mark.parametrize(
    "mode", ["bad-hash", "late-field", "post-freeze-missing", "rollback", "conflicting-rollback"]
)
def test_historical_visibility_and_rollback(tmp_path, mode):
    import hashlib
    import shutil

    from rebuttal.scenarios.history import write

    d = tmp_path / "archive"
    shutil.copytree(FIXTURES / "archive", d)
    entry = json.loads((d / "index.jsonl").read_text())
    cp = read(d / "bundle.json")

    def descriptor(name, value):
        write(d / name, value)
        return {"file": name, "sha256": hashlib.sha256((d / name).read_bytes()).hexdigest()}

    if mode == "bad-hash":
        cp["notes"][1]["sha256"] = "0" * 64
    elif mode == "late-field":
        reply = read(d / "reply.json")
        reply["fields"]["text"]["visible_since"] = 100
        cp["notes"][1] = descriptor("reply.json", reply)
    else:
        cp["cutoff"] = 25
        if mode != "post-freeze-missing":
            proof = {
                "forum_id": cp["forum_id"],
                "as_of": 25,
                "stage": "rolled_back",
                "version_source": "synthetic:rollback-record",
                "visible_note_versions": {
                    "review-1": "synthetic:edit-review-1",
                    "reply-1": "synthetic:edit-reply-1",
                },
                "public_versions": ["v1"],
                "review_score": 5 if mode == "rollback" else 8,
            }
            cp["visibility_snapshot"] = descriptor("rollback.json", proof)
    entry["bundle"] = descriptor("bundle.json", cp)
    (d / "index.jsonl").write_text(json.dumps(entry) + "\n")
    result = import_history(
        d / "qualified.jsonl", d / "index.jsonl", tmp_path / "output", include_fixtures=True
    )
    assert result["accepted"] == int(mode == "rollback")


def test_unknown_delivery_is_not_reissued_and_known_failure_can_resume(world, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    for unknown in (True, False):
        r = start(
            world,
            config={"reviewer": {"policy": "deepseek", "model": "fixture", "max_model_calls": 2}},
            track="initial",
        )
        calls = []

        def respond(req, unknown=unknown, calls=calls):
            calls.append(1)
            if len(calls) == 1:
                if unknown:
                    raise httpx.ReadTimeout("synthetic")
                return httpx.Response(429, json={"error": "rate limit"})
            p = propose("submit_initial_review", "review", score=6, reason="reviewed", judgments=[])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(p)}}]})

        transport = httpx.MockTransport(respond)
        with pytest.raises(Exception, match="ReadTimeout|429"):
            finish(world, r, transport=transport)
        if unknown:
            with pytest.raises(Rejected):
                finish(world, r, transport=transport)
            assert len(calls) == 1
        else:
            assert finish(world, r, transport=transport)["phase"] == "terminal" and len(calls) == 2


def test_shared_source_exclusion_reverses_paired_gap():
    from rebuttal.evaluator.sensitivity import sensitivity

    rows = []
    for forum, reply, difference in (("a", "r1", 1), ("b", "r1", 1), ("c", "r2", -1)):
        rows.append(
            {
                "track": "fixed",
                "condition": "x",
                "split": "dev",
                "corpus": "sample",
                "author_config": "a",
                "protocol_config": "p",
                "forum_id": forum,
                "inclusion_probability": None,
                "source_ids": {"paper": [forum], "review": [reply]},
                "targets": [{"metrics": {"discovery": difference}}],
            }
        )
    report = sensitivity(rows, ["discovery"], (0, 1))[0]["metrics"]["discovery"]
    assert report["min"]["retained_checkpoints"] == 1 and report["min"]["difference"] == -1
    assert report["baseline"] == pytest.approx(1 / 3) and report["minimal_reversal_budgets"] == [
        [0, 1]
    ]
