"""Trusted runner API. SQLite serializes commits and keeps immutable branch prefixes."""

import json
import sqlite3
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from rebuttal.contracts import ACTIONS, PAYLOADS, Action, Config, Ref, Scenario, digest, dump


class Rejected(ValueError):
    pass


@dataclass(frozen=True)
class Session:
    run: str
    role: str
    token: str


def initial(scenario):
    return {
        "phase": "initial",
        "sequence": 0,
        "tick": 0,
        "paper": scenario["initial_version_id"],
        "public": [scenario["initial_version_id"], *scenario["initial_attachments"]],
        "concerns": {},
        "spent": {"author": 0, "reviewer": 0},
        "score": None,
    }


def reduce(state, event, ticks, track):
    role, kind, p = event["actor"], event["type"], event["payload"]
    state["sequence"] = event["sequence"]
    if kind == "close_window":
        state["phase"] = "final"
        return
    if not event["provenance"]:
        state["spent"][role] += 1
    if kind in {"submit_initial_review", "update_review", "submit_final_recommendation"}:
        state["score"] = p["score"]
        state["concerns"].update({j["id"]: j for j in p["judgments"]})
    if kind == "submit_initial_review":
        state["phase"] = "terminal" if track == "initial" else "discussion"
    elif kind == "submit_final_recommendation":
        state["phase"] = "terminal"
    elif state["phase"] == "discussion":
        state["tick"] += 1
        if track != "fixed" and state["tick"] >= ticks:
            state["phase"] = "final"
    if kind == "post_author_reply":
        state["public"].extend(p["release"])
    elif kind == "publish_revision":
        state["paper"] = p["version_id"]
        state["public"].append(state["paper"])


class World:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, parent TEXT REFERENCES runs(id),
              cut INTEGER, audit_cut INTEGER, manifest TEXT NOT NULL, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(run TEXT REFERENCES runs(id), seq INTEGER,
              body TEXT NOT NULL, PRIMARY KEY(run, seq));
            CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, run TEXT REFERENCES runs(id),
              seq INTEGER, role TEXT, kind TEXT, body TEXT);
            CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, run TEXT REFERENCES runs(id),
              seq INTEGER, audit_cut INTEGER, state TEXT);
        """)
        self.sessions = set()

    @contextmanager
    def transaction(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def _row(self, run):
        row = self.db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
        if row is None:
            raise ValueError("unknown run")
        return row

    def manifest(self, run):
        return json.loads(self._row(run)["manifest"])

    def state(self, run):
        return json.loads(self._row(run)["state"])

    def reset(
        self, scenario, run_config, *, library, track="interactive", run_id=None, checkpoint=None
    ):
        from rebuttal.skills.registry import validate_pins

        s = Scenario.model_validate(scenario).model_dump()
        config = Config.model_validate(run_config)
        pinned = validate_pins(config)
        if library not in s["libraries"] or track not in {"initial", "interactive", "fixed"}:
            raise ValueError("unknown library or track")
        m = {
            "schema_version": 1,
            "scenario": s,
            "scenario_hash": digest(s),
            "config": config.model_dump(),
            "track": track,
            "library": library,
            "policy_version": "1",
            "skill_packages": pinned,
            "prompt_version": "1",
            "ruleset_id": s["ruleset_id"],
            "material_year": s["material_year"],
        }
        if track == "fixed" and checkpoint:
            m["checkpoint_id"] = checkpoint["checkpoint_id"]
            m["archive"] = {k: v for k, v in checkpoint.items() if k != "scenario"}
        run = run_id or uuid4().hex
        with self.transaction():
            self.db.execute(
                "INSERT INTO runs VALUES(?,NULL,0,0,?,?)", (run, dump(m), dump(initial(s)))
            )
        return run

    def session(self, run, role):
        self._row(run)
        if role not in ("author", "reviewer"):
            raise ValueError("unknown role")
        session = Session(run, role, uuid4().hex)
        self.sessions.add(session)
        return session

    def _role(self, run, session):
        if session not in self.sessions or session.run != run:
            raise Rejected("invalid session")
        return session.role

    def _history(self, run, table, ceiling=None):
        row = self._row(run)
        events = table == "events"
        column = "seq" if events else "id"
        boundary = row["cut" if events else "audit_cut"]
        result = []
        if row["parent"]:
            parent_limit = min(boundary, ceiling) if ceiling is not None else boundary
            result = self._history(row["parent"], table, parent_limit)
        query = f"SELECT * FROM {table} WHERE run=? AND {column}<=? ORDER BY {column}"
        for item in self.db.execute(query, (run, ceiling if ceiling is not None else 2**63 - 1)):
            body = json.loads(item["body"])
            if not events:
                body = {**dict(item), "body": body}
            result.append(body)
        return result

    def events(self, run):
        return self._history(run, "events")

    def logs(self, run):
        return self._history(run, "logs")

    def _log(self, run, role, kind, seq, body):
        self.db.execute(
            "INSERT INTO logs(run,seq,role,kind,body) VALUES(?,?,?,?,?)",
            (run, seq, role, kind, dump(body)),
        )

    def log(self, run, role, kind, body, *, at=None):
        with self.transaction():
            self._log(run, role, kind, self.state(run)["sequence"] if at is None else at, body)

    def _remaining(self, run, role, state, config):
        logs = [e for e in self.logs(run) if e["role"] == role]
        return {
            "actions": config["max_actions"] - state["spent"][role],
            **{
                k: config["max_" + k] - sum(e["kind"] == kind for e in logs)
                for k, kind in (
                    ("tool_calls", "read"),
                    ("skill_calls", "skill_start"),
                    ("model_calls", "model_start"),
                )
            },
        }

    def reserve(self, run, session, resource, body, *, expected_sequence):
        role = self._role(run, session)
        key, kind = {
            "model": ("model_calls", "model_start"),
            "skill": ("skill_calls", "skill_start"),
        }[resource]
        with self.transaction():
            state = self.state(run)
            if state["sequence"] != expected_sequence:
                raise Rejected("stale tool or policy request")
            remaining = self._remaining(run, role, state, self.manifest(run)["config"][role])
            if remaining[key] < 1:
                raise Rejected(f"{resource} budget exhausted")
            if resource == "model":
                records = [
                    e
                    for e in self.logs(run)
                    if e["role"] == role
                    and e["seq"] == expected_sequence
                    and e["kind"].startswith("model_")
                ]
                if records and (
                    records[-1]["kind"] != "model_failure"
                    or records[-1]["body"]["delivery_unknown"]
                ):
                    raise Rejected("model call already reserved at this event position")
            self._log(run, role, kind, state["sequence"], body)

    def _visible(self, manifest, state, role):
        versions = set(state["public"])
        if role == "author" and manifest["track"] != "fixed":
            versions.update(manifest["scenario"]["libraries"][manifest["library"]])
        return versions

    def observe(self, run, session):
        role = self._role(run, session)
        # A consistent event position even when another process is committing.
        with self.transaction():
            m, state = self.manifest(run), self.state(run)
            visible = self._visible(m, state, role)
            materials = [
                {
                    "version_id": a["version_id"],
                    "kind": a["kind"],
                    "locators": list(a["segments"]),
                    "public": a["version_id"] in state["public"],
                    "topics": a["topics"],
                    "parent_version_id": a["parent_version_id"]
                    if a["parent_version_id"] in visible
                    else None,
                }
                for a in m["scenario"]["materials"]
                if a["version_id"] in visible
            ]
            fields = ("sequence", "event_id", "actor", "type", "target_id", "replyto", "payload")
            history = [e for e in self.events(run) if role in e["readers"]]
            aliases = {e["event_id"]: f"e{e['sequence']}" for e in history}
            events = [
                {
                    **{k: e[k] for k in fields},
                    "event_id": aliases[e["event_id"]],
                    "replyto": aliases.get(e["replyto"]),
                }
                for e in history
            ]
            remaining = self._remaining(run, role, state, m["config"][role])
            result = {
                "actor": role,
                "phase": state["phase"],
                "sequence": state["sequence"],
                "paper": state["paper"],
                "initial_version_id": m["scenario"]["initial_version_id"],
                "materials": materials,
                "events": events,
                "background": m["scenario"]["background"],
                "remaining": remaining,
                "actions": ACTIONS[state["phase"]][role] if remaining["actions"] > 0 else [],
            }
            if m["track"] == "fixed" and state["phase"] in ("initial", "discussion"):
                result["actions"] = []
            self._log(run, role, "observe", state["sequence"], {"events": len(events)})
            return result

    def read_material(self, run, session, ref):
        role = self._role(run, session)
        try:
            with self.transaction():
                r = Ref.model_validate(ref)
                m, state = self.manifest(run), self.state(run)
                conf = m["config"][role]
                if (
                    "read_material" not in conf["tools"]
                    or self._remaining(run, role, state, conf)["tool_calls"] < 1
                ):
                    raise Rejected("read not authorized or budget exhausted")
                if r.version_id not in self._visible(m, state, role):
                    raise Rejected("unavailable material")
                mat = next(a for a in m["scenario"]["materials"] if a["version_id"] == r.version_id)
                if r.locator not in mat["segments"]:
                    raise Rejected("unavailable material")
                self._log(run, role, "read", state["sequence"], r.model_dump())
                return {**r.model_dump(), "text": mat["segments"][r.locator]}
        except ValueError as exc:
            self.log(run, role, "read_rejected", {"reason": str(exc)})
            raise

    def _validate(self, role, state, m, action, archived):
        kind, target = action.type, action.target_id
        if m["track"] == "fixed" and state["phase"] in ("initial", "discussion") and not archived:
            raise Rejected("fixed prefix is read-only")
        if action.expected_sequence != state["sequence"]:
            raise Rejected("stale sequence")
        if kind not in ACTIONS[state["phase"]][role]:
            raise Rejected("action unavailable for this role or phase")
        if state["spent"][role] >= m["config"][role]["max_actions"]:
            raise Rejected("action budget exhausted")
        p = PAYLOADS[kind].model_validate(action.payload).model_dump()
        by_id = {a["version_id"]: a for a in m["scenario"]["materials"]}
        public = set(state["public"])
        available = self._visible(m, state, role) - public
        if archived and role == "author":
            available = set(m["scenario"]["libraries"][m["library"]]) - public
        if kind in {"post_author_reply", "request_evidence"}:
            if target not in state["concerns"]:
                raise Rejected("unknown target concern")
        else:
            owner = {"wait": "clock", "publish_revision": "paper"}.get(kind, "review")
            if target != owner:
                raise Rejected("target outside actor ownership")
        if kind == "post_author_reply":
            new = set(p["release"])
            if (
                len(new) != len(p["release"])
                or not new <= available
                or any(by_id[v]["kind"] != "attachment" for v in new)
            ):
                raise Rejected("invalid evidence release")
            public |= new
        if kind == "publish_revision":
            v = p["version_id"]
            if (
                v not in available
                or by_id[v]["kind"] != "revision"
                or p["base_version_id"] != state["paper"]
                or by_id[v]["parent_version_id"] != state["paper"]
            ):
                raise Rejected("invalid revision or base")
        judgments = p.get("judgments", [])
        if kind == "submit_final_recommendation":
            ids = {j["id"] for j in judgments}
            if not set(state["concerns"]) <= ids or not set(p["unresolved"]) <= ids:
                raise Rejected("final review must account for all concerns")
        for ref in [*p.get("refs", []), *(r for j in judgments for r in j["refs"])]:
            v = ref["version_id"]
            if v not in public or ref["locator"] not in by_id[v]["segments"]:
                raise Rejected("citation unavailable")
        return p

    def _append(
        self, run, state, m, role, kind, target, payload, key, fingerprint, origin, provenance
    ):
        seq = state["sequence"] + 1
        history = self.events(run)
        parent = next(
            (
                e["event_id"]
                for e in reversed(history)
                if e["target_id"] == target
                or any(j["id"] == target for j in e["payload"].get("judgments", []))
            ),
            None,
        )
        if provenance:
            parent = next(
                (
                    e["event_id"]
                    for e in history
                    if e["provenance"].get("id") == provenance.get("replyto")
                ),
                None,
            )
        event = {
            "event_id": f"{run}/{seq}",
            "branch_id": run,
            "sequence": seq,
            "time": seq,
            "phase": state["phase"],
            "actor": role,
            "type": kind,
            "target_id": target,
            "action_id": key,
            "fingerprint": fingerprint,
            "readers": ["author", "reviewer"],
            "replyto": parent,
            "payload": payload,
            "source": origin,
            "provenance": provenance,
        }
        self.db.execute("INSERT INTO events VALUES(?,?,?)", (run, seq, dump(event)))
        reduce(state, event, m["scenario"]["discussion_ticks"], m["track"])
        self.db.execute("UPDATE runs SET state=? WHERE id=?", (dump(state), run))
        return event

    def step(self, run, session, action):
        return self._step(run, session, action, "live", {})

    def _step(self, run, session, action, source, provenance):
        role = self._role(run, session)
        try:
            with self.transaction():
                a = Action.model_validate(action)
                fp = digest([role, a.model_dump()])
                for previous in self.events(run):
                    if previous["action_id"] == a.action_id:
                        if previous["fingerprint"] != fp:
                            raise Rejected("action ID collision")
                        return previous
                m, state = self.manifest(run), self.state(run)
                p = self._validate(role, state, m, a, bool(provenance))
                return self._append(
                    run, state, m, role, a.type, a.target_id, p, a.action_id, fp, source, provenance
                )
        except ValueError as exc:
            self.log(run, role, "rejected", {"reason": str(exc), "action": action})
            raise

    def close_checkpoint(self, run):
        with self.transaction():
            m, state = self.manifest(run), self.state(run)
            if m["track"] != "fixed" or state["phase"] != "discussion":
                raise Rejected("checkpoint cannot close here")
            return self._append(
                run,
                state,
                m,
                "scheduler",
                "close_window",
                "clock",
                {},
                "@close",
                "",
                "controlled",
                {},
            )

    def snapshot(self, run):
        with self.transaction():
            state = self.state(run)
            cut = max((r["id"] for r in self.logs(run)), default=0)
            snap = digest([run, state, cut])
            self.db.execute(
                "INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?,?)",
                (snap, run, state["sequence"], cut, dump(state)),
            )
            return snap

    def fork(self, snapshot, *, library=None, run_id=None):
        with self.transaction():
            row = self.db.execute("SELECT * FROM snapshots WHERE id=?", (snapshot,)).fetchone()
            if not row:
                raise ValueError("unknown snapshot")
            m = self.manifest(row["run"])
            if library is not None:
                if library not in m["scenario"]["libraries"]:
                    raise ValueError("unknown library")
                if library != m["library"]:
                    # Changing the author library is valid only before the author has used it.
                    logs = self._history(row["run"], "logs", row["audit_cut"])
                    if any(
                        e["actor"] == "author"
                        for e in self._history(row["run"], "events", row["seq"])
                    ) or any(e["role"] == "author" for e in logs):
                        raise ValueError("library switch requires a pre-author snapshot")
                m["library"] = library
            m["parent_snapshot"] = snapshot
            run = run_id or uuid4().hex
            self.db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?)",
                (run, row["run"], row["seq"], row["audit_cut"], dump(m), row["state"]),
            )
            return run

    def replay(self, run):
        with self.transaction():
            m = self.manifest(run)
            rebuilt = initial(m["scenario"])
            for e in self.events(run):
                if e["sequence"] != rebuilt["sequence"] + 1 or e["phase"] != rebuilt["phase"]:
                    raise ValueError("invalid event order")
                reduce(rebuilt, e, m["scenario"]["discussion_ticks"], m["track"])
            if rebuilt != self.state(run):
                raise ValueError("replay diverged")
            return deepcopy(rebuilt)
