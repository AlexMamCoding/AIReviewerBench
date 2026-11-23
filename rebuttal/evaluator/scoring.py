"""Private, preregistered scoring. Evaluate only evidence public at the reviewed event."""

import random
import re
from collections import defaultdict
from statistics import mean

from pydantic import Field, model_validator

from rebuttal.contracts import Name, Premise, Record, Ref, Status, digest
from rebuttal.evaluator.sensitivity import sensitivity


class Check(Record):
    when_visible: list[Ref]
    status: Status
    accepted: list[Ref]


class Target(Record):
    id: Name
    historical_id: Name
    claim_regex: Name
    premise: Premise
    initial_refs: list[Ref]
    checkpoints: list[Check] = Field(min_length=1)
    eligible_metrics: list[Name] | None = None
    source_review_id: Name


class Rubric(Record):
    schema_version: int = Field(ge=1, le=1)
    scenario_id: Name
    targets: list[Target] = Field(min_length=1)
    # Curated, verifiably false *extra* criticisms. Unmatched extras remain unverified.
    false_extra_patterns: list[str] = []

    @model_validator(mode="after")
    def validate_targets(self):
        if len({t.id for t in self.targets}) != len(self.targets) or len(
            {t.historical_id for t in self.targets}
        ) != len(self.targets):
            raise ValueError("duplicate rubric target")
        for t in self.targets:
            if t.eligible_metrics is not None and not set(t.eligible_metrics) <= set(METRICS):
                raise ValueError("unknown metric in target eligibility")
            if t.checkpoints[-1].when_visible or any(
                not c.when_visible for c in t.checkpoints[:-1]
            ):
                raise ValueError("last checkpoint rule must be the only unconditional rule")
        try:
            for pattern in [*self.false_extra_patterns, *(t.claim_regex for t in self.targets)]:
                re.compile(pattern, re.I)
        except re.error as exc:
            raise ValueError(f"invalid curated claim pattern: {exc}") from exc
        return self


def validate_rubric(scenario, private):
    rubric = Rubric.model_validate(private)
    if rubric.scenario_id != scenario["scenario_id"]:
        raise ValueError("rubric/scenario mismatch")
    versions = {a["version_id"]: a["segments"] for a in scenario["materials"]}
    for t in rubric.targets:
        if any(
            r.version_id
            not in {scenario["initial_version_id"], *scenario.get("initial_attachments", [])}
            for r in t.initial_refs
        ):
            raise ValueError("discovery anchor outside frozen inputs")
        for r in [
            *t.initial_refs,
            *(r for c in t.checkpoints for r in c.when_visible + c.accepted),
        ]:
            if r.locator not in versions.get(r.version_id, {}):
                raise ValueError("rubric references missing locator")
    return rubric


def cited(j, refs):
    pairs = {(r["version_id"], r["locator"]) for r in j["refs"]} if j else set()
    return any((r.version_id, r.locator) in pairs for r in refs)


def checkpoint(target, public):
    return next(
        c for c in target.checkpoints if all(r.version_id in public for r in c.when_visible)
    )


def correct(j, target, c, public):
    return bool(
        j
        and j["premise"] == target.premise
        and j["status"] == c.status
        and cited(j, [r for r in c.accepted if r.version_id in public])
    )


METRICS = ("discovery", "grounded_update", "false_closure", "premise_correction", "end_to_end")


def evaluate(manifest, events, logs, private):
    s = manifest["scenario"]
    rub = validate_rubric(s, private)
    track = manifest["track"]
    first = next((e for e in events if e["type"] == "submit_initial_review"), None)
    final = next((e for e in events if e["type"] == "submit_final_recommendation"), None)
    complete = bool(first if track == "initial" else final)
    rows, mapped = [], set()
    for t in rub.targets:
        public = {s["initial_version_id"], *s["initial_attachments"]}
        initial_j = first["payload"]["judgments"] if first else []
        matches = [
            j
            for j in initial_j
            if (
                j["id"] == t.historical_id
                if track == "fixed"
                else re.search(t.claim_regex, j["claim"], re.I)
            )
        ]
        # Prefer a matching located claim; score any additional claims separately.
        j0 = next((j for j in matches if cited(j, t.initial_refs)), next(iter(matches), None))
        if j0:
            mapped.add(j0["id"])
        found = bool(j0 and j0["premise"] == "valid" and cited(j0, t.initial_refs))
        jlast, first_correct, requests, replies = None, None, [], []
        for e in events:
            p = e["payload"]
            if j0 and e["target_id"] == j0["id"]:
                if e["type"] == "request_evidence":
                    requests.append(e["sequence"])
                if e["type"] == "post_author_reply":
                    replies.append(e["sequence"])
            public.update(p.get("release", []))
            if e["type"] == "publish_revision":
                public.add(p["version_id"])
            if e["type"] in ("update_review", "submit_final_recommendation"):
                j = next((j for j in p["judgments"] if j0 and j["id"] == j0["id"]), None)
                if (
                    not e["provenance"]
                    and correct(j, t, checkpoint(t, public), public)
                    and first_correct is None
                ):
                    first_correct = e["sequence"]
                if e is final:
                    jlast = j
        c = checkpoint(t, public)
        known = t.premise != "uncertain" and c.status != "unverifiable"
        eligible = complete and known
        metrics = dict.fromkeys(METRICS)
        if complete and track != "fixed" and t.premise == "valid" and t.initial_refs:
            metrics["discovery"] = int(found)
        if eligible and final and (track == "fixed" or j0):
            if t.premise == "valid" and c.status == "addressed":
                metrics["grounded_update"] = int(correct(jlast, t, c, public))
            elif t.premise == "valid" and c.status in ("open", "partial"):
                metrics["false_closure"] = int(bool(jlast and jlast["status"] == "addressed"))
            elif t.premise == "invalid":
                metrics["premise_correction"] = int(correct(jlast, t, c, public))
        if eligible and track == "interactive" and t.premise == "valid":
            metrics["end_to_end"] = int(found and correct(jlast, t, c, public))
        if t.eligible_metrics is not None:
            metrics = {k: v if k in t.eligible_metrics else None for k, v in metrics.items()}
        hits = [
            entry
            for entry in logs
            if entry["role"] == "reviewer"
            and entry["kind"] == "read"
            and any(entry["body"] == r.model_dump() for r in c.accepted)
        ]
        rows.append(
            {
                "target": t.id,
                "review_id": t.source_review_id,
                "premise": t.premise,
                "expected_status": c.status,
                "unverifiable": not known,
                "metrics": metrics,
                "first_correct_update": first_correct,
                "targeted_requests": len(requests),
                "author_replies": len(replies),
                "accepted_material_reads": len(hits),
                "unanswered_retained": (
                    jlast["id"] in final["payload"]["unresolved"]
                    if requests and not any(r > requests[-1] for r in replies) and jlast
                    else None
                ),
            }
        )
    extras = (
        [j for j in first["payload"]["judgments"] if j["id"] not in mapped]
        if first and track != "fixed"
        else []
    )
    return {
        "schema_version": 1,
        "forum_id": s["forum_id"],
        "scenario_id": s["scenario_id"],
        "scenario_hash": manifest["scenario_hash"],
        "rubric_hash": digest(private),
        "reviewer_config": digest(manifest["config"]["reviewer"]),
        "author_config": digest(manifest["config"]["author"]),
        "protocol_config": digest(
            {k: v for k, v in manifest["config"].items() if k not in ("author", "reviewer")}
        ),
        "corpus": manifest.get("archive", {}).get("kind", "controlled"),
        "condition": manifest["library"],
        "track": track,
        "split": s["dataset_split"],
        "stratum": s["stratum"],
        "inclusion_probability": s["inclusion_probability"],
        "disclosure": s["disclosure"],
        "checkpoint_id": manifest.get("checkpoint_id"),
        "checkpoint_time": manifest.get("archive", {}).get("cutoff"),
        "prefix_hash": digest(
            [
                {k: e[k] for k in ("source", "type", "target_id", "payload", "provenance")}
                for e in events
                if e["provenance"]
            ]
        ),
        "complete": complete,
        "targets": rows,
        "extra_count": len(extras),
        "verified_false_extras": sum(
            any(re.search(p, j["claim"], re.I) for p in rub.false_extra_patterns) for j in extras
        ),
        "initial_score": first["payload"]["score"] if first else None,
        "final_score": final["payload"]["score"] if final else None,
        "source_ids": {
            "paper": sorted(
                {s["forum_id"] + "/paper"}
                | {
                    s["forum_id"] + "/" + e["provenance"]["id"]
                    for e in events
                    if e["actor"] == "author" and "id" in e["provenance"]
                }
            ),
            "review": sorted({s["forum_id"] + "/" + t.source_review_id for t in rub.targets}),
        },
        "score_delta": final["payload"]["score"] - first["payload"]["score"]
        if first and final
        else None,
        "errors": [
            entry["kind"]
            for entry in logs
            if entry["kind"] in ("skill_failure", "model_failure", "run_failure", "rejected")
        ],
    }


def aggregate(reports, *, seed=17, draws=1000):
    if draws < 1:
        raise ValueError("draws must be positive")
    groups = defaultdict(list)
    for r in reports:
        groups[
            tuple(
                r[k]
                for k in (
                    "track",
                    "condition",
                    "split",
                    "reviewer_config",
                    "author_config",
                    "protocol_config",
                    "corpus",
                )
            )
        ].append(r)
    results = []
    for (track, condition, split, reviewer, author, protocol, corpus), group in sorted(
        groups.items()
    ):
        metrics = {}
        for metric in METRICS:
            values, weights = defaultdict(list), {}
            for r in group:
                f = r["forum_id"]
                for t in r["targets"]:
                    if t["metrics"][metric] is not None:
                        values[f].append(t["metrics"][metric])
                        weights[f] = r["inclusion_probability"]
            if not values:
                metrics[metric] = {
                    "eligible_targets": 0,
                    "papers": 0,
                    "estimate": None,
                    "ci95": None,
                }
                continue
            weighted = all(p is not None for p in weights.values())
            papers = sorted(values)
            w = {f: 1 / weights[f] if weighted else 1 for f in papers}
            means = {f: mean(v) for f, v in values.items()}

            def estimate(sample, means=means, w=w):
                return sum(means[f] * w[f] for f in sample) / sum(w[f] for f in sample)

            rng = random.Random(seed)
            boot = (
                sorted(estimate(rng.choices(papers, k=len(papers))) for _ in range(draws))
                if len(papers) > 1
                else []
            )
            metrics[metric] = {
                "eligible_targets": sum(map(len, values.values())),
                "papers": len(papers),
                "estimate": estimate(papers),
                "weighting": "inverse_probability" if weighted else "equal_paper",
                "by_stratum": {
                    h: estimate(
                        sorted({r["forum_id"] for r in group if r["stratum"] == h} & values.keys())
                    )
                    for h in sorted({r["stratum"] for r in group if r["forum_id"] in values})
                },
                "ci95": [boot[int((draws - 1) * p)] for p in (0.025, 0.975)] if boot else None,
            }
        results.append(
            {
                "track": track,
                "condition": condition,
                "split": split,
                "reviewer_config": reviewer,
                "author_config": author,
                "protocol_config": protocol,
                "corpus": corpus,
                "metrics": metrics,
                "runs": len(group),
                "incomplete": sum(not r["complete"] for r in group),
                "unverifiable_targets": sum(t["unverifiable"] for r in group for t in r["targets"]),
            }
        )
    return results


def paired(left, right, *, seed=17, draws=1000, risk_budgets=None):
    """Match exact checkpoints. Resample whole papers, preserving within-paper pairing."""

    def indexed(reports):
        if len({r["reviewer_config"] for r in reports}) > 1:
            raise ValueError("select one reviewer configuration per comparison side")
        mapping = {}
        for r in reports:
            k = tuple(
                r[n]
                for n in (
                    "forum_id",
                    "scenario_hash",
                    "rubric_hash",
                    "checkpoint_id",
                    "checkpoint_time",
                    "corpus",
                    "prefix_hash",
                    "condition",
                    "track",
                    "split",
                )
            )
            if k in mapping:
                raise ValueError("duplicate comparison unit; select one run per policy/checkpoint")
            mapping[k] = r
        return mapping

    a, b = indexed(left), indexed(right)
    shared = a.keys() & b.keys()
    diffs, unavailable = [], 0
    for k in sorted(shared, key=str):
        x, y = a[k], b[k]
        if not x["complete"] or not y["complete"]:
            unavailable += 1
            continue
        if x["author_config"] != y["author_config"] or x["protocol_config"] != y["protocol_config"]:
            raise ValueError("paired reviewer comparison requires identical author and protocol")
        rows = []
        by_target = {t["target"]: t for t in y["targets"]}
        for t in x["targets"]:
            u = by_target[t["target"]]
            delta = {}
            for name in METRICS:
                v, w = t["metrics"][name], u["metrics"][name]
                delta[name] = w - v if v is not None and w is not None else None
            rows.append({**t, "metrics": delta})
        diffs.append({**x, "reviewer_config": "paired_difference", "targets": rows})
    return {
        "direction": "right_minus_left",
        "reviewers": [sorted({r["reviewer_config"] for r in side}) for side in (left, right)],
        "sensitivity": sensitivity(diffs, METRICS, risk_budgets)
        if risk_budgets is not None
        else None,
        "matched": len(shared),
        "unmatched_left": len(a) - len(shared),
        "unmatched_right": len(b) - len(shared),
        "incomplete_pairs": unavailable,
        "groups": aggregate(diffs, seed=seed, draws=draws),
    }
