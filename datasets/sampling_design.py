"""Allocation and inference for finite, disjoint ICLR score strata."""

import random
from collections import Counter

STRATA = ("H", "M", "L")
WARMUP = ((7, 7, 6), (7, 6, 7), (6, 7, 7))
BATCH = 20
FLOOR = 4
CAP = 10


def initial_capacity(counts, rounds):
    future = rounds - len(WARMUP)
    spare = [counts.get(h, 0) - BATCH for h in STRATA]
    if min(spare) < FLOOR * future or sum(min(CAP * future, n) for n in spare) < BATCH * future:
        raise ValueError(
            f"Insufficient candidates for {rounds} rounds: {counts}. Each stratum needs "
            f"at least {BATCH + FLOOR * future} and the adaptive rounds need "
            f"{BATCH * future} total after warmup (max {CAP * future} per stratum)."
        )


def posterior(state):
    results = {h: Counter() for h in STRATA}
    for rnd in state["history"]:
        for forum, audit in rnd.get("audits", {}).items():
            results[state["pool"][forum]["stratum"]][audit["outcome"]] += 1
    report = {}
    for h in STRATA:
        counts = results[h]
        n = counts.total()
        x, u = counts["qualified"], counts["unknown"]
        alpha0, beta0 = state["prior"][h]
        alpha, beta = alpha0 + x, beta0 + n - x
        report[h] = {
            "qualified": x,
            "unqualified": counts["unqualified"],
            "unknown": u,
            "checked": n,
            "alpha": alpha,
            "beta": beta,
            "mean": alpha / (alpha + beta),
            "qualified_fraction_bounds": [x / n, (x + u) / n] if n else None,
        }
    return report


def quota(state, stats, index, future=None):
    if index < len(WARMUP):
        return dict(zip(STRATA, WARMUP[index], strict=True))
    left = {h: state["counts"][h] - stats[h]["checked"] for h in STRATA}
    if future is None:
        future = state["config"]["rounds"] - index - 1
    allocation = dict.fromkeys(STRATA, FLOOR)
    order = sorted(STRATA, key=lambda h: -stats[h]["mean"])
    # Reserve enough capacity in every stratum to complete the advertised later rounds.
    for _ in range(BATCH - sum(allocation.values())):
        for h in order:
            if allocation[h] >= CAP or left[h] - allocation[h] <= FLOOR * future:
                continue
            remaining_capacity = sum(
                min(CAP * future, left[k] - allocation[k] - (k == h)) for k in STRATA
            )
            if remaining_capacity >= BATCH * future:
                allocation[h] += 1
                break
        else:
            raise ValueError(f"Cannot fill all remaining rounds with inventory {left}")
    return allocation


def forecast(shares, stats, allocation, seed):
    q = {h: allocation[h] / BATCH for h in STRATA}
    baseline = sum(shares[h] * stats[h]["mean"] for h in STRATA)
    planned = sum(q[h] * stats[h]["mean"] for h in STRATA)
    rng = random.Random(seed)
    differences = sorted(
        sum(
            (q[h] - shares[h]) * rng.betavariate(stats[h]["alpha"], stats[h]["beta"])
            for h in STRATA
        )
        for _ in range(4000)
    )
    return {
        "planned_shares": q,
        "baseline_confirmation_yield": baseline,
        "planned_confirmation_yield": planned,
        "expected_extra_confirmed_per_20": BATCH * (planned - baseline),
        "yield_difference": planned - baseline,
        "yield_difference_95pct_credible": [differences[99], differences[3899]],
    }
