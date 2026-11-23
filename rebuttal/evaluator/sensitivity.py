"""Exact shared-source exclusions for small paired checkpoint pilots."""

from collections import defaultdict
from itertools import combinations, product
from math import comb
from statistics import mean


def sensitivity(pairs, metrics, budgets):
    paper_budget, review_budget = budgets
    if min(budgets) < 0:
        raise ValueError("source exclusion budgets must be nonnegative")
    fields = ("track", "condition", "split", "corpus", "author_config", "protocol_config")
    groups = defaultdict(list)
    for row in pairs:
        groups[tuple(row[k] for k in fields)].append(row)
    result = []
    for key, rows in groups.items():
        sources = [
            sorted({s for row in rows for s in row["source_ids"][side]})
            for side in ("paper", "review")
        ]
        sizes = [range(min(n, len(ids)) + 1) for n, ids in zip(budgets, sources, strict=True)]
        count = [sum(comb(len(ids), k) for k in ks) for ids, ks in zip(sources, sizes, strict=True)]
        if count[0] * count[1] > 200_000:
            raise ValueError(
                "exact sensitivity exceeds 200,000 exclusions per group; reduce budgets"
            )
        options = [
            [frozenset(c) for k in ks for c in combinations(ids, k)]
            for ids, ks in zip(sources, sizes, strict=True)
        ]
        bounds = {
            m: {"baseline": None, "min": None, "max": None, "reversals": set()} for m in metrics
        }
        use_weights = {
            m: all(
                r["inclusion_probability"] is not None
                for r in rows
                if any(t["metrics"][m] is not None for t in r["targets"])
            )
            for m in metrics
        }
        for pids, rids in product(*options):
            kept = [
                row
                for row in rows
                if pids.isdisjoint(row["source_ids"]["paper"])
                and rids.isdisjoint(row["source_ids"]["review"])
            ]
            for m, b in bounds.items():
                papers, weights = defaultdict(list), {}
                eligible = 0
                for r in kept:
                    vals = [t["metrics"][m] for t in r["targets"] if t["metrics"][m] is not None]
                    if vals:
                        f = r["forum_id"]
                        eligible += 1
                        papers[f].extend(vals)
                        weights[f] = 1 / r["inclusion_probability"] if use_weights[m] else 1
                if not papers:
                    continue
                diff = sum(mean(x) * weights[f] for f, x in papers.items()) / sum(weights.values())
                point = {
                    "difference": diff,
                    "retained_checkpoints": eligible,
                    "papers": len(papers),
                    "excluded_paper_ids": sorted(pids),
                    "excluded_review_ids": sorted(rids),
                }
                if not pids and not rids:
                    b["baseline"] = diff
                if b["min"] is None or diff < b["min"]["difference"]:
                    b["min"] = point
                if b["max"] is None or diff > b["max"]["difference"]:
                    b["max"] = point
                if b["baseline"] is not None and diff * b["baseline"] < 0:
                    b["reversals"].add((len(pids), len(rids)))
        for b in bounds.values():
            flips = b.pop("reversals")
            b["minimal_reversal_budgets"] = [
                list(k)
                for k in sorted(flips)
                if not any(x != k and x[0] <= k[0] and x[1] <= k[1] for x in flips)
            ]
        result.append(
            {
                **dict(zip(fields, key, strict=True)),
                "paper_budget": paper_budget,
                "review_budget": review_budget,
                "metrics": bounds,
            }
        )
    return result
