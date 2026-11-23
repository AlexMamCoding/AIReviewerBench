"""Draw ICLR 2026 papers without replacement and collect human provenance judgements."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path

from paperpipe.common import canonical, digest, file_hash, jsonl, locked, now, read, write
from sampling_design import BATCH, CAP, FLOOR, STRATA, forecast, initial_capacity, posterior, quota
from sampling_pool import make_pool, rank

INDEX = Path(__file__).resolve().parent / "ICLR/2026/papers.jsonl"
LABELS = ("human_led", "not_human_led", "unknown")


def init(args):
    index = args.index.resolve()
    config = {
        "year": args.year,
        "index": str(index),
        "index_sha256": file_hash(index),
        "ratings_sha256": file_hash(args.initial_ratings) if args.initial_ratings else None,
        "seed": args.seed,
        "rounds": args.rounds,
        "prior_strength": args.prior_strength,
        "mid_cutoff": args.mid_cutoff,
        "high_cutoff": args.high_cutoff,
        "min_qualified": {"M": args.min_qualified_mid, "L": args.min_qualified_low},
    }
    if (
        not math.isfinite(args.prior_strength)
        or args.prior_strength <= 0
        or min(config["min_qualified"].values()) <= 0
    ):
        raise ValueError("Expected positive minima and positive finite prior strength")
    path = args.root / "sampling.json"
    if path.exists():
        state = read(path)
        if state["config"] != config:
            raise ValueError("Frozen inputs or settings differ; choose a new --root")
        return summary(state)
    pool, excluded, counts = make_pool(
        index, args.initial_ratings, args.seed, args.mid_cutoff, args.high_cutoff
    )
    exclusions = dict(Counter(item["reason"] for item in excluded.values()))
    try:
        initial_capacity(counts, args.rounds)
    except ValueError as exc:
        write(args.root / "pool-diagnostics.json", {"counts": counts, "excluded": excluded})
        raise ValueError(f"{exc} Exclusions: {exclusions}; see pool-diagnostics.json") from exc
    shares = {h: counts[h] / len(pool) for h in STRATA}
    k = args.prior_strength
    state = {
        "schema": 1,
        "config": config,
        "pool": pool,
        "excluded": excluded,
        "counts": counts,
        "shares": shares,
        "prior": {h: [k * shares[h], k * (1 - shares[h])] for h in STRATA},
        "history": [],
        "created_at": now(),
    }
    write(path, state)
    return summary(state)


def summary(state):
    history = state["history"]
    stats = posterior(state)
    closed = sum("audits" in rnd for rnd in history)
    current = history[-1] if len(history) > closed else None
    cfg = state["config"]
    result = {
        "indexed": len(state["pool"]) + len(state["excluded"]),
        "eligible": len(state["pool"]),
        "excluded": dict(Counter(x["reason"] for x in state["excluded"].values())),
        "pool_counts": state["counts"],
        "pool_shares": state["shares"],
        "prior": state["prior"],
        "posterior": stats,
        "rounds_completed": closed,
        "rounds_planned": cfg["rounds"],
        "pending_round": current["number"] if current else None,
        "qualified_shortfall": {
            h: max(0, n - stats[h]["qualified"]) for h, n in cfg["min_qualified"].items()
        },
        "round_counts": [r["counts"] for r in history if "audits" in r],
    }
    if closed < cfg["rounds"]:
        allocation = current["quota"] if current else quota(state, stats, closed)
        result.update(
            next_quota=allocation,
            forecast=forecast(state["shares"], stats, allocation, cfg["seed"] + closed),
        )
    else:
        # A comparison for the final report, without opening another round.
        remaining = {h: state["counts"][h] - stats[h]["checked"] for h in STRATA}
        if (
            min(remaining.values()) >= FLOOR
            and sum(min(CAP, n) for n in remaining.values()) >= BATCH
        ):
            allocation = quota(state, stats, closed, future=0)
            result["hypothetical_next_batch"] = forecast(
                state["shares"], stats, allocation, cfg["seed"] + closed
            )
    return result


def check_pdf(state, paper):
    path = Path(state["config"]["index"]).parent / paper["pdf"]
    if not path.is_file() or file_hash(path) != paper["pdf_sha256"]:
        raise ValueError(f"{paper['forum_id']}: PDF missing or changed: {path}")
    return str(path)


def template(state, rnd):
    pairs = []
    for forum in rnd["forums"]:
        p = state["pool"][forum]
        tasks = [
            {
                "role": "paper",
                "id": forum,
                "version": p["pdf_sha256"],
                "content": check_pdf(state, p),
            }
        ]
        tasks.extend(
            {
                "role": "review",
                "id": r["id"],
                "version": digest(canonical(r)),
                "content": r["content"],
                "source_url": r["source_url"],
            }
            for r in p["reviews"]
        )
        pairs.append(
            {
                "forum_id": forum,
                "title": p["title"],
                "source_url": p["source_url"],
                "stratum": p["stratum"],
                "items": [{**item, "verdict": "", "evidence": ""} for item in tasks],
                "checked_by": "",
            }
        )
    return {"round": rnd["number"], "pairs": pairs}


def draw(root, state):
    history = state["history"]
    new_round = not history or "audits" in history[-1]
    if new_round:
        if len(history) == state["config"]["rounds"]:
            raise ValueError("All planned rounds completed")
        report = summary(state)
        number = len(history) + 1
        used = {f for r in history for f in r["forums"]}
        forums = []
        for h, n in report["next_quota"].items():
            available = [f for f, p in state["pool"].items() if p["stratum"] == h and f not in used]
            available.sort(key=lambda f: rank(state["config"]["seed"], "draw", number, f))
            if len(available) < n:
                raise ValueError(f"Round {number}: {h} needs {n}, only {len(available)} available")
            forums.extend(available[:n])
        rnd = {
            "number": number,
            "forums": forums,
            "quota": report["next_quota"],
            "forecast": report["forecast"],
            "drawn_at": now(),
        }
    else:
        rnd = history[-1]
    path = root / f"round-{rnd['number']:02}.json"
    form = template(state, rnd)
    if new_round:
        if path.exists():
            raise ValueError(f"Unexpected existing form: {path}")
        history.append(rnd)
        write(root / "sampling.json", state)
    if not path.exists():
        write(path, form)
    return {"round": rnd["number"], "quota": rnd["quota"], "fill_form": str(path)}


def audit_form(form, expected):
    audits = {}
    for pair in form["pairs"]:
        reviewer = pair["checked_by"]
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ValueError("Each pair requires checked_by")
        pair["checked_by"] = ""
        decisions = []
        for item in pair["items"]:
            verdict, evidence = item["verdict"], item["evidence"]
            if verdict not in LABELS or not isinstance(evidence, str) or not evidence.strip():
                raise ValueError(
                    f"{pair['forum_id']}: verdict and evidence required for every item"
                )
            decisions.append({k: item[k] for k in ("role", "id", "version", "verdict", "evidence")})
            item.update(verdict="", evidence="")
        labels = {d["verdict"] for d in decisions}
        outcome = (
            "unqualified"
            if "not_human_led" in labels
            else "qualified"
            if labels == {"human_led"}
            else "unknown"
        )
        audits[pair["forum_id"]] = {"outcome": outcome, "checked_by": reviewer, "items": decisions}
    if form != expected:
        raise ValueError(
            "Round, pair membership, order or frozen review/manuscript information changed"
        )
    return audits


def submit(root, state, number):
    if not state["history"] or number is not None and not 1 <= number <= len(state["history"]):
        raise ValueError("Draw the round before submitting it")
    rnd = state["history"][-1] if number is None else state["history"][number - 1]
    audits = audit_form(read(root / f"round-{rnd['number']:02}.json"), template(state, rnd))
    if "audits" in rnd:
        if rnd["audits"] != audits:
            raise ValueError("Submitted round is already frozen")
    else:
        counts = {h: dict.fromkeys(("qualified", "unqualified", "unknown"), 0) for h in STRATA}
        for forum, audit in audits.items():
            counts[state["pool"][forum]["stratum"]][audit["outcome"]] += 1
        rnd.update(audits=audits, counts=counts, submitted_at=now())
        rnd["posterior_after"] = posterior(state)
        write(root / "sampling.json", state)
    return summary(state)


def export(root, state):
    report = summary(state)
    if report["rounds_completed"] != report["rounds_planned"] or any(
        report["qualified_shortfall"].values()
    ):
        raise ValueError(
            "Formal export requires completed rounds and qualified minima: "
            f"completed={report['rounds_completed']}, shortfall={report['qualified_shortfall']}"
        )
    rows = []
    for rnd in state["history"]:
        for forum, audit in rnd["audits"].items():
            if audit["outcome"] == "qualified":
                p = state["pool"][forum]
                rows.append(
                    {**p, "pdf_path": check_pdf(state, p), "audit": audit, "round": rnd["number"]}
                )
    jsonl(root / "qualified.jsonl", rows)
    write(root / "report.json", report)
    return {
        "qualified": len(rows),
        "output": str(root / "qualified.jsonl"),
        "report": str(root / "report.json"),
    }


def main(argv):
    parser = argparse.ArgumentParser(prog="datasets/process.py sample", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "draw", "submit", "status", "export"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--root", required=True, type=Path)
        if action == "submit":
            cmd.add_argument("--round", type=int)
        if action == "init":
            cmd.add_argument("--year", type=int, choices=[2026], default=2026)
            cmd.add_argument("--index", type=Path, default=INDEX)
            cmd.add_argument("--initial-ratings", type=Path)
            cmd.add_argument("--seed", type=int, default=2026)
            cmd.add_argument("--rounds", type=int, choices=range(5, 11), default=6)
            cmd.add_argument("--prior-strength", type=float, default=5.0)
            cmd.add_argument("--mid-cutoff", type=float, default=5)
            cmd.add_argument("--high-cutoff", type=float, default=7)
            cmd.add_argument("--min-qualified-mid", type=int, default=4)
            cmd.add_argument("--min-qualified-low", type=int, default=4)
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve()
        with locked(root / ".sampling.lock"):
            if args.action == "init":
                result = init(args)
            else:
                state = read(root / "sampling.json")
                if args.action == "submit":
                    result = submit(root, state, args.round)
                elif args.action == "draw":
                    result = draw(root, state)
                elif args.action == "export":
                    result = export(root, state)
                else:
                    result = summary(state)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"Sampling stopped: {exc}\n")
    return 0
