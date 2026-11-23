"""Offline CLI. Run from the repository root with python -m rebuttal."""

import argparse
import json
import sys
from pathlib import Path

from rebuttal.contracts import Config, digest, dump
from rebuttal.environment.world import World
from rebuttal.evaluator.scoring import aggregate, evaluate, paired
from rebuttal.policies.runner import finish
from rebuttal.scenarios.history import atomic_text, import_history, local, prefill, read, write

FIXTURES = Path(__file__).parent / "fixtures"


def export(world, run, dest, rubric=None):
    with world.transaction():
        m, state, events, logs = (
            world.manifest(run),
            world.state(run),
            world.events(run),
            world.logs(run),
        )
    state_replay = world.replay(run)
    if state != state_replay:
        raise ValueError("run advanced during export; retry at a stable checkpoint")
    write(
        dest / "manifest.json",
        {
            **m,
            "run_id": run,
            "phase": state["phase"],
            "event_digest": digest(events),
            "audit_digest": digest(logs),
        },
    )
    by_id = {a["version_id"]: a for a in m["scenario"]["materials"]}
    changes = {}
    for v in state["public"]:
        a = by_id[v]
        if a["kind"] == "revision":
            base = by_id[a["parent_version_id"]]["segments"]
            changes[v] = {
                k: {"before": base.get(k), "after": a["segments"].get(k)}
                for k in a["allowed_changes"]
                if base.get(k) != a["segments"].get(k)
            }
    write(dest / "state.json", {**state, "revision_diffs": changes})
    for name, rows in (("events", events), ("audit", logs)):
        atomic_text(dest / (name + ".jsonl"), "".join(dump(r) + "\n" for r in rows))
    if rubric:
        report = evaluate(m, events, logs, read(rubric))
        write(dest / "scores.json", report)
        return report
    return {"run": run, "phase": state["phase"], "events": len(events)}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "conditions", "resume", "snapshot", "fork", "replay", "export", "batch"):
        q = sub.add_parser(name)
        q.add_argument("--db", type=Path, required=True)
        if name != "fork":
            if name != "batch":
                q.add_argument("--run", required=True)
        else:
            q.add_argument("--run", required=True)
            q.add_argument("--snapshot", required=True)
        if name in ("run", "conditions", "batch"):
            q.add_argument("--config", type=Path, default=FIXTURES / "baseline.json")
        if name in ("run", "conditions"):
            group = q.add_mutually_exclusive_group(required=True)
            group.add_argument("--scenario", type=Path)
            if name == "run":
                group.add_argument("--checkpoint", type=Path)
            q.add_argument("--library", default="none")
        if name == "run":
            q.add_argument("--track", choices=["initial", "interactive"], default="interactive")
            q.add_argument("--stop-after-initial", action="store_true")
        if name == "conditions":
            q.add_argument("--libraries", nargs="+", default=["sufficient", "insufficient", "none"])
        if name in ("export", "conditions", "batch"):
            q.add_argument("--out", type=Path, required=True)
        if name in ("export", "conditions"):
            q.add_argument("--rubric", type=Path)
        if name == "batch":
            q.add_argument("--index", type=Path, required=True)
        if name == "fork":
            q.add_argument("--library")
    q = sub.add_parser("import-history")
    for name in ("qualified", "index", "out"):
        q.add_argument("--" + name, required=True, type=Path)
    q.add_argument("--include-fixtures", action="store_true")
    q.add_argument("--cap", type=int, default=2)
    for name in ("aggregate", "compare"):
        q = sub.add_parser(name)
        for opt in ("scores",) if name == "aggregate" else ("left", "right"):
            q.add_argument("--" + opt, type=Path, required=True, nargs="+")
        q.add_argument("--out", type=Path, required=True)
        q.add_argument("--seed", type=int, default=17)
        q.add_argument("--draws", type=int, default=1000)
        if name == "compare":
            q.add_argument("--risk-budgets", type=int, nargs=2, metavar=("PAPER", "REVIEW"))
    return p


def reset_checkpoint(world, cp, config, run):
    return world.reset(
        cp["scenario"], config, library=cp["library"], track="fixed", run_id=run, checkpoint=cp
    )


def resume(world, run, **kwargs):
    m = world.manifest(run)
    if m["track"] == "fixed":
        prefill(world, run, m["archive"]["prefix"])
    return finish(world, run, **kwargs)


def dispatch(args):
    if args.cmd == "import-history":
        return import_history(
            args.qualified,
            args.index,
            args.out,
            include_fixtures=args.include_fixtures,
            cap=args.cap,
        )
    if args.cmd in ("compare", "aggregate"):
        opts = {"seed": args.seed, "draws": args.draws}
        result = (
            paired(
                list(map(read, args.left)),
                list(map(read, args.right)),
                risk_budgets=args.risk_budgets,
                **opts,
            )
            if args.cmd == "compare"
            else aggregate(list(map(read, args.scores)), **opts)
        )
        write(args.out, result)
        return {"output": str(args.out)}
    args.db.parent.mkdir(parents=True, exist_ok=True)
    world = World(args.db)
    try:
        return execute(world, args)
    finally:
        world.db.close()


def execute(world, args):
    if args.cmd == "snapshot":
        return {"snapshot": world.snapshot(args.run)}
    if args.cmd == "fork":
        return {"run": world.fork(args.snapshot, library=args.library, run_id=args.run)}
    if args.cmd == "replay":
        return world.replay(args.run)
    if args.cmd == "export":
        return export(world, args.run, args.out, args.rubric)
    if args.cmd == "resume":
        return resume(world, args.run)
    config = Config.model_validate(read(args.config)).model_dump()
    if args.cmd == "batch":
        records = []
        for entry in read(args.index):
            cp = read(local(args.index.parent, entry["checkpoint"]))
            run = "batch-" + digest([cp, config])[:24]
            try:
                if not world.db.execute("SELECT 1 FROM runs WHERE id=?", (run,)).fetchone():
                    reset_checkpoint(world, cp, config, run)
                resume(world, run)
                err = None
            except Exception as exc:
                err = str(exc)
            if world.db.execute("SELECT 1 FROM runs WHERE id=?", (run,)).fetchone():
                export(world, run, args.out / run, local(args.index.parent, entry["rubric"]))
            records.append({"run": run, "error": err})
        write(args.out / "batch.json", records)
        return {"runs": len(records), "failures": sum(r["error"] is not None for r in records)}
    if args.cmd == "run" and args.checkpoint:
        cp = read(args.checkpoint)
        reset_checkpoint(world, cp, config, args.run)
        return resume(world, args.run)
    s = read(args.scenario)
    track = args.track if args.cmd == "run" else "interactive"
    run = world.reset(s, config, library=args.library, track=track, run_id=args.run)
    if args.cmd == "run":
        return finish(world, run, stop_after_initial=args.stop_after_initial)
    finish(world, run, stop_after_initial=True)
    snap = world.snapshot(run)
    result = {}
    for library in args.libraries:
        branch = world.fork(snap, library=library, run_id=run + "-" + library)
        finish(world, branch)
        export(world, branch, args.out / digest(library)[:12], args.rubric)
        result[library] = {"run": branch, "output": str(args.out / digest(library)[:12])}
    return {"snapshot": snap, "branches": result}


def main():
    try:
        args = parser().parse_args()
        result = dispatch(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.cmd == "batch" and result["failures"]:
            return 1
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
