"""Statistics for comparing agent variants, in plain Python.

Everything here works on *tasks*. Repeated trials of one task are not
independent observations, so callers average them within the task first.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from itertools import groupby
from statistics import NormalDist, fmean, stdev

EXACT_LIMIT = 16
"""Up to this many non-zero differences, all 2**n sign patterns are counted."""


def wilson_interval(successes: float, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Interval for a proportion (Wilson 1927). ``successes`` may be fractional
    when each of the ``n`` tasks contributes an average over trials."""
    if n <= 0 or not 0 <= successes <= n:
        raise ValueError("need n > 0 and 0 <= successes <= n")
    z = NormalDist().inv_cdf(0.5 + confidence / 2)
    p, z2 = successes / n, z * z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def percentile(values: Sequence[float], q: float) -> float:
    """``q`` in [0, 100], linear interpolation between closest ranks."""
    if not values or not 0 <= q <= 100:
        raise ValueError("need values and 0 <= q <= 100")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def bootstrap_ci[T](
    tasks: Sequence[T],
    statistic: Callable[[Sequence[T]], float],
    *,
    confidence: float = 0.95,
    resamples: int = 2000,
    seed: int = 0,
) -> tuple[float, float] | None:
    """Percentile bootstrap (Efron 1979), resampling whole tasks.

    None with fewer than two tasks. With few tasks the interval is too narrow.
    """
    if len(tasks) < 2:
        return None
    rng = random.Random(seed)  # noqa: S311
    stats = [statistic(rng.choices(tasks, k=len(tasks))) for _ in range(resamples)]
    tail = (1 - confidence) * 50
    return percentile(stats, tail), percentile(stats, 100 - tail)


def paired_bootstrap_ci(
    differences: Sequence[float], *, confidence: float = 0.95, resamples: int = 2000, seed: int = 0
) -> tuple[float, float] | None:
    """Interval for the mean of per-task differences (candidate minus baseline)."""
    return bootstrap_ci(differences, fmean, confidence=confidence, resamples=resamples, seed=seed)


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar test on the two discordant counts."""
    if b < 0 or c < 0:
        raise ValueError("counts must not be negative")
    n = b + c
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(min(b, c) + 1)) / 2**n)


def sign_flip_test(differences: Sequence[float], *, permutations: int = 10_000, seed: int = 0) -> float:
    """Two-sided paired permutation test of the mean difference.

    Exact for up to ``EXACT_LIMIT`` non-zero differences, otherwise a seeded
    Monte Carlo estimate that counts the observed arrangement, so it is never 0.
    """
    d = [x for x in differences if x]
    if not d:
        return 1.0
    observed = abs(sum(d))
    threshold = observed - 1e-9 * sum(map(abs, d))  # sums may round differently
    if len(d) <= EXACT_LIMIT:
        # Flipping every sign mirrors the sum, so half of the patterns suffice.
        sums = [d[0]]
        for x in d[1:]:
            sums = [s + x for s in sums] + [s - x for s in sums]
        return sum(abs(s) >= threshold for s in sums) / len(sums)
    rng = random.Random(seed)  # noqa: S311
    signs = (-1.0, 1.0)
    hits = sum(abs(math.sumprod(rng.choices(signs, k=len(d)), d)) >= threshold for _ in range(permutations))
    return (hits + 1) / (permutations + 1)


def cohens_dz(differences: Sequence[float]) -> float | None:
    """Mean difference in units of the standard deviation of the differences.
    None when it is undefined (one pair, or no variation)."""
    if len(differences) < 2:
        return None
    sd = stdev(differences)
    return fmean(differences) / sd if sd > 0 else None


def rank_biserial(differences: Sequence[float]) -> float:
    """Matched-pairs rank-biserial correlation, from -1 to 1 (Kerby 2014).

    Suited to skewed measures such as cost and latency. Zeros are dropped.
    """
    d = sorted((x for x in differences if x), key=abs)
    if not d:
        return 0.0
    positive, rank = 0.0, 1
    for _, group in groupby(d, key=abs):
        tied = list(group)
        average = rank + (len(tied) - 1) / 2
        positive += average * sum(x > 0 for x in tied)
        rank += len(tied)
    total = len(d) * (len(d) + 1) / 2
    return (2 * positive - total) / total


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm-Bonferroni adjusted p-values, in the original order."""
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    adjusted = [0.0] * len(p_values)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(p_values) - rank) * p_values[i]))
        adjusted[i] = running
    return adjusted


def smallest_p(informative_pairs: int) -> float:
    """The lowest two-sided p-value that McNemar or a sign-flip test can reach
    when this many pairs differ. Five pairs cannot get below 0.0625."""
    return float(min(1.0, 2.0 ** (1 - informative_pairs)))


#: Fewest differing pairs with which a two-sided test can reach p <= 0.05.
MIN_PAIRS = next(n for n in range(1, 64) if smallest_p(n) <= 0.05)
