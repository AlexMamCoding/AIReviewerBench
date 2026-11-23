"""Import a curated archive, preserving public-time and revision evidence for every checkpoint."""

import hashlib
import json
import os
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from rebuttal.contracts import PAYLOADS, Scenario, digest, dump
from rebuttal.environment.world import World
from rebuttal.evaluator.scoring import checkpoint, validate_rubric


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def lines(path):
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write(path, data):
    atomic_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def atomic_text(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as f:
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def local(root, name):
    p = (root / name).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError("archive path escapes root")
    return p


def archived(root, descriptor):
    data = local(root, descriptor["file"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != descriptor["sha256"]:
        raise ValueError("archive file hash mismatch")
    return json.loads(data)


def public_at(item, when):
    return (
        isinstance(item.get("visible_since"), int)
        and item["visible_since"] <= when
        and (
            "everyone" in item.get("readers", [])
            or {"author", "reviewer"} <= set(item.get("readers", []))
        )
    )


def prefill(world, run, prefix):
    if not prefix or world.manifest(run)["track"] != "fixed":
        raise ValueError("fixed replay requires a nonempty prefix")
    for i, e in enumerate(prefix):
        # A repeated prefill verifies the same historical action via normal idempotency checks.
        action = {**e["action"], "expected_sequence": i, "action_id": f"archive/{i + 1}"}
        world._step(run, world.session(run, e["role"]), action, e["source"], e["provenance"])
    if world.state(run)["phase"] == "discussion":
        world.close_checkpoint(run)


def validate_checkpoint(row, entry, root, include_fixtures):
    cp = archived(root, entry["bundle"])
    forum, review = row["forum_id"], entry["review_id"]
    if (
        cp["forum_id"] != forum
        or cp["review_id"] != review
        or cp["checkpoint_id"] != entry["checkpoint_id"]
    ):
        raise ValueError("inconsistent checkpoint identity")
    if review not in {n["id"] for n in row["reviews"]}:
        raise ValueError("review outside the sampled pair")
    if cp["kind"] not in ("synthetic", "historical") or (
        cp["kind"] == "synthetic" and not include_fixtures
    ):
        raise ValueError("fixture excluded from historical cohort")
    origin = "historical" if cp["kind"] == "historical" else "controlled"
    if not cp["timeline_basis"]:
        raise ValueError("missing historical timeline basis")
    late = cp["cutoff"] > cp["freeze_at"]
    if late and not cp.get("visibility_snapshot"):
        raise ValueError("missing post-freeze visibility/version snapshot")
    s = dict(cp["scenario"])
    if s["forum_id"] != forum or s["material_year"] != row["year"] or s["material_year"] != 2026:
        raise ValueError("material year or forum mismatch")
    if s.get("background"):
        raise ValueError("background needs separate public-version attestation")
    if not s["ruleset_id"].startswith("iclr-2026"):
        raise ValueError("historical ruleset required")
    s["stratum"] = row["stratum"]
    s["inclusion_probability"] = row.get("inclusion_probability")
    s["dataset_split"] = "test" if int(digest(forum), 16) % 5 == 0 else "dev"
    mats = {}
    for desc in cp["materials"]:
        item = archived(root, desc)
        a = item["material"]
        if (
            a["version_id"] in mats
            or item["forum"] != forum
            or not item["version_source"]
            or not a["provenance"]
        ):
            raise ValueError("invalid material version record")
        if a["source"] != origin:
            raise ValueError("material provenance mismatch")
        mats[a["version_id"]] = item
    s["materials"] = [m["material"] for m in mats.values()]
    validated = Scenario.model_validate(s).model_dump()
    prefix, parents, linked, last = [], {}, {}, -1
    versions = {}
    verified_notes = set()
    for i, desc in enumerate(cp["notes"]):
        note = archived(root, desc)
        if note["kind"] == "update_review" and note["id"] != review:
            raise ValueError("update not owned by target reviewer")
        when = max(note["published_at"], note["edited_at"])
        key = (note["id"], note["version_source"])
        if not (
            last <= when <= cp["cutoff"]
            and note["created_at"] <= min(note["edited_at"], note["published_at"])
            and when <= note["archived_at"]
            and note["version_source"]
            and note["forum"] == forum
        ):
            raise ValueError("unreconstructable note time or version")
        if not public_at(note, when) or key in verified_notes:
            raise ValueError("note visibility/identity not reconstructable")
        if note["id"] in versions:
            if (
                note["kind"] != "update_review"
                or note["id"] != review
                or note.get("previous_version_source") != versions[note["id"]]
            ):
                raise ValueError("unverified edit ancestry")
        if i == 0:
            if cp["kind"] == "historical" and note.get("is_original_version") is not True:
                raise ValueError("missing original-review version attestation")
            if (note["kind"], note["id"], note["replyto"], note["role"]) != (
                "submit_initial_review",
                review,
                forum,
                "reviewer",
            ):
                raise ValueError("missing original target review")
            for v in (s["initial_version_id"], *s.get("initial_attachments", [])):
                if not public_at(mats[v], when):
                    raise ValueError("initial manuscript version unavailable")
        elif (
            note["replyto"] not in parents
            and not (
                note["kind"] == "update_review"
                and note["id"] == review
                and note["replyto"] == forum
            )
        ) or note["kind"] not in (
            "post_author_reply",
            "request_evidence",
            "update_review",
            "publish_revision",
        ):
            raise ValueError("missing historical parent or unexpected action")
        if note["kind"] in ("request_evidence", "post_author_reply") and note[
            "target_id"
        ] not in linked.get(note["replyto"], set()):
            raise ValueError("reply does not belong to the archived concern")
        payload = {k: f["value"] for k, f in note["fields"].items() if public_at(f, when)}
        payload = PAYLOADS[note["kind"]].model_validate(payload).model_dump()
        for v in payload.get("release", []) + (
            [payload["version_id"]] if note["kind"] == "publish_revision" else []
        ):
            if not public_at(mats[v], when):
                raise ValueError("referenced material not visible at release")
        provenance = {
            k: note[k]
            for k in (
                "id",
                "forum",
                "replyto",
                "created_at",
                "edited_at",
                "published_at",
                "archived_at",
                "version_source",
                "readers",
            )
        }
        provenance.update(
            {
                k: note[k]
                for k in ("is_original_version", "previous_version_source", "actor_id")
                if k in note
            }
        )
        provenance["archive_sha256"] = desc["sha256"]
        provenance["field_visibility"] = {
            k: {f: note["fields"][k][f] for f in ("visible_since", "readers")}
            for k in payload
            if k in note["fields"]
        }
        prefix.append(
            {
                "role": note["role"],
                "action": {
                    "type": note["kind"],
                    "target_id": note["target_id"],
                    "payload": payload,
                },
                "provenance": provenance,
                "source": origin,
            }
        )
        parents[note["id"]] = i
        linked[note["id"]] = {j["id"] for j in payload.get("judgments", [])} | (
            {note["target_id"]} if note["target_id"] != "review" else set()
        )
        verified_notes.add(key)
        versions[note["id"]] = note["version_source"]
        last = when
    if not any(e["action"]["type"] == "post_author_reply" for e in prefix):
        raise ValueError("missing verified author reply")
    private = archived(root, cp["rubric"])
    rubric = validate_rubric(validated, private)
    ids = {j["id"] for j in prefix[0]["action"]["payload"]["judgments"]}
    if any(
        t.historical_id not in ids
        or t.source_review_id != review
        or t.premise == "uncertain"
        or not any(
            e["action"]["type"] == "post_author_reply"
            and e["action"]["target_id"] == t.historical_id
            for e in prefix
        )
        or not t.initial_refs
        for t in rubric.targets
    ):
        raise ValueError("unverifiable target or missing review linkage")
    if len(rubric.targets) > 2:
        raise ValueError("checkpoint exceeds two target concerns")
    product = {
        "scenario": validated,
        "prefix": prefix,
        "library": cp["library"],
        "checkpoint_id": cp["checkpoint_id"],
        "kind": cp["kind"],
        "source_bundle": entry["bundle"],
        "selection": {k: row.get(k) for k in ("pdf_sha256", "source_url", "stratum", "round")},
        "material_versions": [
            {
                **{k: v for k, v in item.items() if k != "material"},
                "version_id": item["material"]["version_id"],
                "archive": desc,
            }
            for item, desc in zip(mats.values(), cp["materials"], strict=True)
        ],
        "timeline_basis": cp["timeline_basis"],
        "cutoff": cp["cutoff"],
        "freeze_at": cp["freeze_at"],
    }
    # Exercise the same action, version and budget checks as a real replay before admitting it.
    test = World(":memory:")
    try:
        run = test.reset(validated, {}, library=product["library"], track="fixed")
        prefill(test, run, prefix)
        state = test.state(run)
        for t in rubric.targets:
            c = checkpoint(t, set(state["public"]))
            if c.status == "unverifiable" or not any(
                r.version_id in state["public"] for r in c.accepted
            ):
                raise ValueError("no verifiable evidence at target checkpoint")
        if late:
            proof = archived(root, cp["visibility_snapshot"])
            if not (
                proof["forum_id"] == forum
                and proof["as_of"] == cp["cutoff"]
                and proof["stage"] in ("frozen", "rolled_back")
                and proof["version_source"]
                and proof["visible_note_versions"] == versions
                and set(proof["public_versions"]) == set(state["public"])
                and proof["review_score"] == state["score"]
                and (proof["stage"] != "frozen" or last <= cp["freeze_at"])
            ):
                raise ValueError("post-freeze snapshot conflicts with reconstructed state")
            product["visibility_snapshot"] = {"archive": cp["visibility_snapshot"], "record": proof}
    finally:
        test.db.close()
    return product, private


def import_history(qualified, index, out, *, include_fixtures=False, cap=2):
    if cap < 1:
        raise ValueError("checkpoint cap must be positive")
    root, out = Path(index).parent, Path(out)
    papers = lines(qualified)
    candidates = defaultdict(list)
    for e in lines(index):
        candidates[e["forum_id"]].append(e)
    records, accepted = [], []
    for row in papers:
        f = row["forum_id"]
        entries = sorted(
            candidates[f], key=lambda e: digest([f, e["review_id"], e["checkpoint_id"]])
        )
        chosen, targets = set(), set()
        if not entries:
            records.append({"forum_id": f, "reason": "no archived checkpoint"})
        for entry in entries:
            key = (entry["review_id"], entry["checkpoint_id"])
            record = {"forum_id": f, "review_id": key[0], "checkpoint_id": key[1]}
            try:
                if len(chosen) >= cap or key in chosen:
                    raise ValueError("checkpoint cap or duplicate")
                product, rubric = validate_checkpoint(row, entry, root, include_fixtures)
                next_targets = {(key[0], t["historical_id"]) for t in rubric["targets"]}
                if len(targets | next_targets) > 2:
                    raise ValueError("paper exceeds two target concerns")
                name = digest([f, *key, product, rubric])[:20]
                write(out / "checkpoints" / (name + ".json"), product)
                write(out / "private" / (name + ".json"), rubric)
                chosen.add(key)
                targets |= next_targets
                accepted.append(
                    {
                        "checkpoint": "checkpoints/" + name + ".json",
                        "rubric": "private/" + name + ".json",
                    }
                )
                record["reason"] = "accepted"
            except (ValueError, KeyError, TypeError, OSError) as exc:
                record["reason"] = str(exc)
            records.append(record)
    out.mkdir(parents=True, exist_ok=True)
    atomic_text(out / "screening.jsonl", "".join(dump(r) + "\n" for r in records))
    write(out / "index.json", accepted)
    return {
        "accepted": len(accepted),
        "papers": len(papers),
        "screening": dict(Counter(r["reason"] for r in records)),
    }
