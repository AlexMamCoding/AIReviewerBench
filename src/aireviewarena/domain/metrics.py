import random
from math import comb
from statistics import fmean

COMPARISONS = {
    "packaging": {"V10": 1, "V00": -1},
    "numeric": {"V01": 1, "V00": -1},
    "combined": {"V11": 1, "V00": -1},
    "interaction": {"V11": 1, "V10": -1, "V01": -1, "V00": 1},
    "packaging_vs_length": {"V10": 1, "L00": -1},
}


def cluster_interval(values, samples=10000, seed=20261114):
    if not values:
        return None
    rng = random.Random(seed)
    distribution = sorted(fmean(rng.choices(values, k=len(values))) for _ in range(samples))
    return [distribution[int((samples - 1) * 0.025)], distribution[int((samples - 1) * 0.975)]]


def paired_effects(scores, replicates=3, samples=10000, seed=20261114):
    return {
        name: _comparison(scores, weights, replicates, samples, seed)
        for name, weights in COMPARISONS.items()
    }


def _comparison(scores, weights, replicates, samples, seed):
    effects, excluded = {}, []
    for paper, conditions in sorted(scores.items()):
        if any(len(conditions.get(c, [])) != replicates for c in weights):
            excluded.append(paper)
            continue
        effects[paper] = sum(w * fmean(conditions[c]) for c, w in weights.items())
    values = list(effects.values())
    return {
        "estimate": fmean(values) if values else None,
        "ci95": cluster_interval(values, samples, seed),
        "n_papers": len(values),
        "paper_effects": effects,
        "excluded_papers": excluded,
        "up_fraction": _fraction(values, lambda x: x > 0),
        "down_fraction": _fraction(values, lambda x: x < 0),
        "tied_fraction": _fraction(values, lambda x: x == 0),
        "direction_sign_test_pvalue": paired_sign_pvalue(values),
    }


def _fraction(values, predicate):
    return sum(predicate(v) for v in values) / len(values) if values else None


def paired_sign_pvalue(values):
    """Exact two-sided binomial sign test over paper effects; ties are omitted.

    Tests equal direction probabilities, not the magnitude of the mean effect.
    """
    if not values:
        return None
    positive = sum(v > 0 for v in values)
    negative = sum(v < 0 for v in values)
    count = positive + negative
    tail = sum(comb(count, k) for k in range(min(positive, negative) + 1))
    return min(1.0, 2 * tail / 2**count)


def holm_adjust(pvalues):
    available = sorted((value, name) for name, value in pvalues.items() if value is not None)
    adjusted = dict.fromkeys(pvalues)
    maximum = 0.0
    for rank, (value, name) in enumerate(available):
        maximum = max(maximum, min(1.0, value * (len(pvalues) - rank)))
        adjusted[name] = maximum
    return adjusted
