"""Trusted registrations only. A child process can propose actions or call mediated tools."""

import hashlib
import inspect
import json
import multiprocessing as mp
import time
from copy import deepcopy
from pathlib import Path
from typing import Literal

from jsonschema import Draft202012Validator
from pydantic import Field

from rebuttal.contracts import PAYLOADS, Name, Phase, Positive, Proposal, Record, Ref, Role
from rebuttal.environment.world import Rejected


class Limits(Record):
    max_tool_calls: int = Field(ge=0)
    timeout_ms: Positive


class Manifest(Record):
    schema_version: Literal[1]
    skill_id: Name
    version: Name
    roles: list[Role] = Field(min_length=1)
    phases: list[Phase] = Field(min_length=1)
    input_schema: dict
    output_schema: dict
    requested_tools: list[Literal["read_material"]]
    proposable_actions: list[Name]
    budget: Limits


class Draft(Record):
    base_version_id: Name
    content_type: Literal["text/plain", "text/markdown"]
    text: str = Field(min_length=1)
    refs: list[Ref]


class Result(Record):
    action_proposals: list[Proposal]
    artifact_proposals: list[Draft] = []
    evidence_refs: list[Ref] = []
    status: Literal["ok", "abstain"]
    usage: dict = {}


REGISTRY = {}


def register(manifest, handler):
    m = Manifest.model_validate(manifest)
    for schema in (m.input_schema, m.output_schema):
        Draft202012Validator.check_schema(schema)
    if not set(m.proposable_actions) <= PAYLOADS.keys():
        raise ValueError("unknown skill action")
    key = (m.skill_id, m.version)
    if key in REGISTRY:
        raise ValueError("duplicate skill version")
    REGISTRY[key] = (m, handler)


def validate_pins(config):
    packages = {}
    for role in ("author", "reviewer"):
        for pin in getattr(config, role).skills:
            key = (pin.skill_id, pin.version)
            if key not in REGISTRY:
                raise ValueError(f"unregistered skill version {key}")
            m, handler = REGISTRY[key]
            if role not in m.roles:
                raise ValueError(f"skill not declared for {role}")
            Draft202012Validator(m.input_schema).validate(pin.params)
            path = Path(inspect.getfile(handler))
            packages["@".join(key)] = {
                "manifest": m.model_dump(),
                "module_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
    return packages


def _worker(pipe, handler, observation, params, tools):
    def read(ref):
        pipe.send(("read_material", ref))
        ok, response = pipe.recv()
        if not ok:
            raise Rejected(response)
        return response

    try:
        value = handler(
            observation, params, {"read_material": read} if "read_material" in tools else {}
        )
        pipe.send(("result", value))
    except Exception as exc:
        pipe.send(("failure", str(exc)))
    finally:
        pipe.close()


def invoke(world, run, session, pin):
    role = world._role(run, session)
    key = (pin["skill_id"], pin["version"])
    info = {"skill_id": key[0], "version": key[1]}
    process = pipe = child = None
    calls = 0
    try:
        conf = world.manifest(run)["config"][role]
        if pin not in conf["skills"] or not pin["enabled"]:
            raise Rejected("skill not enabled in role configuration")
        m, handler = REGISTRY[key]
        obs = world.observe(run, session)
        if role not in m.roles or obs["phase"] not in m.phases:
            raise Rejected("skill unavailable in role or phase")
        world.reserve(run, session, "skill", info, expected_sequence=obs["sequence"])
        allowed = set(m.requested_tools) & set(conf["tools"])
        allowed_actions = set(m.proposable_actions) & set(obs["actions"])
        budget = min(m.budget.max_tool_calls, obs["remaining"]["tool_calls"])
        obs["skill_budget"] = {"max_tool_calls": budget, "timeout_ms": m.budget.timeout_ms}
        obs["actions"] = [a for a in obs["actions"] if a in allowed_actions]
        ctx = mp.get_context("spawn")
        pipe, child = ctx.Pipe()
        process = ctx.Process(
            target=_worker, args=(child, handler, deepcopy(obs), pin["params"], allowed)
        )
        process.start()
        child.close()
        deadline = time.monotonic() + m.budget.timeout_ms / 1000
        while True:
            if not pipe.poll(max(0, deadline - time.monotonic())) or time.monotonic() > deadline:
                raise Rejected("skill timeout")
            tag, value = pipe.recv()
            if tag == "read_material":
                if tag not in allowed or calls >= budget:
                    raise Rejected("skill tool budget or capability exceeded")
                calls += 1
                pipe.send((True, world.read_material(run, session, value)))
            elif tag == "result":
                break
            else:
                raise Rejected(str(value))
        Draft202012Validator(m.output_schema).validate(value)
        result = Result.model_validate(value)
        if result.status == "abstain" and (result.action_proposals or result.artifact_proposals):
            raise Rejected("abstaining skill returned proposals")
        for action in result.action_proposals:
            if action.type not in allowed_actions:
                raise Rejected("skill proposed an unauthorized action")
            PAYLOADS[action.type].model_validate(action.payload)
        if result.artifact_proposals and (role != "author" or obs["phase"] != "discussion"):
            raise Rejected("draft proposals require the author window")
        visible = {a["version_id"]: a["locators"] for a in obs["materials"]}
        for ref in [*result.evidence_refs, *(r for d in result.artifact_proposals for r in d.refs)]:
            if ref.locator not in visible.get(ref.version_id, []):
                raise Rejected("invalid proposed evidence")
        for draft in result.artifact_proposals:
            if draft.base_version_id != obs["paper"]:
                raise Rejected("draft base mismatch")
        output = result.model_dump()
        output["usage"] = {"tool_calls": calls}
        output["pending_drafts"] = [
            hashlib.sha256(d.model_dump_json().encode()).hexdigest()
            for d in result.artifact_proposals
        ]
        world.log(run, role, "skill_result", {**info, **output})
        return output
    except Exception as exc:
        world.log(run, role, "skill_failure", {**info, "error": str(exc), "tool_calls": calls})
        return {"status": "failed", "error": str(exc), "action_proposals": []}
    finally:
        if process and process.pid:
            if process.is_alive():
                process.terminate()
            process.join()
        if pipe:
            pipe.close()
        if child:
            child.close()


def _load():
    from rebuttal.skills.catalog import PACKAGES

    for filename, handler in PACKAGES:
        register(json.loads(Path(__file__).with_name(filename).read_text()), handler)


_load()
