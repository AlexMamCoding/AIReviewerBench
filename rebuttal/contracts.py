"""Version-one wire contracts. Payloads are closed to actor-supplied authority fields."""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Role = Literal["author", "reviewer"]
Phase = Literal["initial", "discussion", "final", "terminal"]
Premise = Literal["valid", "invalid", "uncertain"]
Status = Literal["open", "partial", "addressed", "unverifiable", "not_applicable"]
Source = Literal["historical", "controlled", "live"]
Name = Annotated[str, Field(min_length=1, max_length=256)]
Text = Annotated[str, Field(min_length=1)]
Positive = Annotated[int, Field(gt=0)]


def dump(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Ref(Record):
    version_id: Name
    locator: Name


class Material(Record):
    artifact_id: Name
    version_id: Name
    kind: Literal["paper", "attachment", "revision"]
    parent_version_id: Name | None = None
    segments: dict[Name, Text] = Field(min_length=1)
    sha256: str
    source: Source
    provenance: Text
    allowed_changes: list[Name] = []
    # Optional public descriptors for a responder to match a question to its library.
    topics: list[Name] = []

    @model_validator(mode="after")
    def integrity(self):
        if self.sha256 != digest(self.segments):
            raise ValueError(f"material content hash mismatch: {self.version_id}")
        return self


class Scenario(Record):
    schema_version: Literal[1]
    scenario_id: Name
    forum_id: Name
    dataset_split: Literal["dev", "test"]
    ruleset_id: Name
    material_year: int
    initial_version_id: Name
    initial_attachments: list[Name] = []
    materials: list[Material]
    libraries: dict[Name, list[Name]] = Field(min_length=1)
    discussion_ticks: Positive
    stratum: str = "unknown"
    inclusion_probability: Annotated[float, Field(gt=0, le=1)] | None = None
    disclosure: dict[str, str] = {}
    background: list[Text] = []

    @model_validator(mode="after")
    def links(self):
        by_id = {m.version_id: m for m in self.materials}
        if len(by_id) != len(self.materials) or self.initial_version_id not in by_id:
            raise ValueError("duplicate/missing paper version")
        if by_id[self.initial_version_id].kind != "paper":
            raise ValueError("frozen version must be a paper")
        if any(
            by_id.get(v) is None or by_id[v].kind != "attachment" for v in self.initial_attachments
        ):
            raise ValueError("invalid initial attachment")
        for versions in self.libraries.values():
            if not set(versions) <= by_id.keys():
                raise ValueError("missing library material")
        for m in self.materials:
            if m.kind == "revision":
                base = by_id.get(m.parent_version_id)
                if not base or base.kind == "attachment" or base.artifact_id != m.artifact_id:
                    raise ValueError("invalid revision ancestry")
                changed = {
                    k
                    for k in base.segments.keys() | m.segments.keys()
                    if base.segments.get(k) != m.segments.get(k)
                }
                if not changed or not changed <= set(m.allowed_changes):
                    raise ValueError("revision outside registered scope")
                seen = {m.version_id}
                while base and base.kind == "revision":
                    if base.version_id in seen:
                        raise ValueError("cyclic revision ancestry")
                    seen.add(base.version_id)
                    base = by_id.get(base.parent_version_id)
        return self


class Judgment(Record):
    id: Name
    claim: Text
    premise: Premise
    status: Status
    refs: list[Ref]


class Review(Record):
    score: Annotated[int, Field(ge=1, le=10)]
    reason: Text
    judgments: list[Judgment]

    @model_validator(mode="after")
    def distinct(self):
        if len({x.id for x in self.judgments}) != len(self.judgments):
            raise ValueError("duplicate concern ID")
        return self


class FinalReview(Review):
    unresolved: list[Name]


class Reply(Record):
    text: Text
    refs: list[Ref] = []
    release: list[Name] = []


class Question(Record):
    text: Text


class Revision(Record):
    base_version_id: Name
    version_id: Name


class Empty(Record):
    pass


PAYLOADS = {
    "submit_initial_review": Review,
    "post_author_reply": Reply,
    "publish_revision": Revision,
    "request_evidence": Question,
    "update_review": Review,
    "submit_final_recommendation": FinalReview,
    "wait": Empty,
}
ACTIONS = {
    "initial": {"reviewer": ["submit_initial_review"], "author": []},
    "discussion": {
        "author": ["post_author_reply", "publish_revision", "wait"],
        "reviewer": ["request_evidence", "update_review", "wait"],
    },
    "final": {"author": [], "reviewer": ["submit_final_recommendation"]},
    "terminal": {"author": [], "reviewer": []},
}


class Proposal(Record):
    type: Name
    target_id: Name
    payload: dict


class Action(Proposal):
    action_id: Name
    expected_sequence: Annotated[int, Field(ge=0)]


class SkillPin(Record):
    skill_id: Name
    version: Name
    enabled: bool = True
    params: dict = {}


class AgentConfig(Record):
    policy: Literal["baseline", "deepseek"] = "baseline"
    skills: list[SkillPin] = []
    tools: list[Literal["read_material"]] = ["read_material"]
    max_actions: Positive = 30
    max_tool_calls: Annotated[int, Field(ge=0)] = 150
    max_model_calls: Annotated[int, Field(ge=0)] = 12
    max_skill_calls: Annotated[int, Field(ge=0)] = 20
    model: str | None = None
    max_output_tokens: Positive = 2400
    timeout_seconds: Positive = 90

    @model_validator(mode="after")
    def validate_policy(self):
        if self.policy == "deepseek" and not self.model:
            raise ValueError("pin a model for the deepseek policy")
        if len({p.skill_id for p in self.skills}) != len(self.skills):
            raise ValueError("pin one version per skill")
        return self


class Config(Record):
    schema_version: Literal[1] = 1
    seed: int = 17
    author: AgentConfig = Field(default_factory=AgentConfig)
    reviewer: AgentConfig = Field(default_factory=AgentConfig)
    schedule_mode: Literal["cycle", "seeded"] = "cycle"
    schedule: list[Role] = Field(default_factory=lambda: ["author", "reviewer"], min_length=1)
