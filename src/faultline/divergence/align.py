"""Layer 2: sequence alignment of two operation lists.

Cost for lists of n and m operations:

* common prefix and suffix are removed in O(n + m);
* the rest is cut at operations that occur exactly once on both sides (patience
  anchors), O(n log n);
* each remaining block of size p x q is solved exactly by Needleman-Wunsch in
  O(p*q) time and memory while p*q fits ``budget``, and otherwise inside a band
  around the diagonal in O(budget), which may be suboptimal and is reported.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache

from .operations import Op

Pair = tuple[int | None, int | None]
GAP = -1.0
IMPOSSIBLE = float("-inf")
DEFAULT_BUDGET = 1_000_000


@dataclass
class Alignment:
    pairs: list[Pair]
    strategy: str
    cells: int
    approximate: bool


def similarity(a: Op, b: Op) -> float:
    """Score for treating two operations as the same step."""
    if a.key == b.key:
        base = 5.0 if a.result == b.result else 4.0
    elif a.kind is not b.kind or a.name != b.name:
        return IMPOSSIBLE
    else:
        base = 2.0 + 1.5 * _overlap(a, b)
    return base if a.scope == b.scope else base - 0.5


def _overlap(a: Op, b: Op) -> float:
    x, y = a.shape, b.shape
    return len(x & y) / len(x | y) if x or y else 0.5


def align(a: Sequence[Op], b: Sequence[Op], budget: int = DEFAULT_BUDGET) -> Alignment:
    lo, n = 0, min(len(a), len(b))
    while lo < n and a[lo].key == b[lo].key and a[lo].result == b[lo].result:
        lo += 1
    hi = 0
    while hi < n - lo and a[-1 - hi].key == b[-1 - hi].key and a[-1 - hi].result == b[-1 - hi].result:
        hi += 1
    pairs: list[Pair] = [(i, i) for i in range(lo)]
    end_a, end_b = len(a) - hi, len(b) - hi
    cells, approximate, strategy = 0, False, "exact-match"
    score = lru_cache(maxsize=200_000)(lambda i, j: similarity(a[i], b[j]))

    if lo < end_a or lo < end_b:
        blocks = [(lo, end_a, lo, end_b)]
        strategy = "needleman-wunsch"
        if (end_a - lo) * (end_b - lo) > budget:
            blocks = _split(a, b, lo, end_a, lo, end_b)
            strategy = "anchored needleman-wunsch"
        for a0, a1, b0, b1 in blocks:
            p, q = a1 - a0, b1 - b0
            if p * q <= budget:
                width = None
            else:
                width, approximate = max(8, budget // max(1, p) // 2), True
            block, used = _global(a0, a1, b0, b1, score, width)
            pairs.extend(block)
            cells += used
    pairs.extend((end_a + k, end_b + k) for k in range(hi))
    return Alignment(pairs, strategy + (" (banded)" if approximate else ""), cells, approximate)


def _split(
    a: Sequence[Op], b: Sequence[Op], a0: int, a1: int, b0: int, b1: int
) -> list[tuple[int, int, int, int]]:
    ca, cb = Counter(o.key for o in a[a0:a1]), Counter(o.key for o in b[b0:b1])
    where = {b[j].key: j for j in range(b0, b1) if cb[b[j].key] == 1}
    common = [(i, where[a[i].key]) for i in range(a0, a1) if ca[a[i].key] == 1 and a[i].key in where]
    blocks = []
    pa, pb = a0, b0
    for i, j in _increasing(common):
        blocks.append((pa, i, pb, j))
        blocks.append((i, i + 1, j, j + 1))
        pa, pb = i + 1, j + 1
    blocks.append((pa, a1, pb, b1))
    return [x for x in blocks if x[0] < x[1] or x[2] < x[3]]


def _increasing(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Longest subsequence increasing in both coordinates."""
    tails: list[int] = []
    tail_at: list[int] = []
    back: list[int] = []
    for k, (_, j) in enumerate(pairs):
        pos = bisect_left(tails, j)
        back.append(tail_at[pos - 1] if pos else -1)
        if pos == len(tails):
            tails.append(j)
            tail_at.append(k)
        else:
            tails[pos], tail_at[pos] = j, k
    out = []
    k = tail_at[-1] if tail_at else -1
    while k >= 0:
        out.append(pairs[k])
        k = back[k]
    return out[::-1]


def _global(
    a0: int, a1: int, b0: int, b1: int, score: Callable[[int, int], float], width: int | None
) -> tuple[list[Pair], int]:
    p, q = a1 - a0, b1 - b0
    if p == 0 or q == 0:
        return [(i, None) for i in range(a0, a1)] + [(None, j) for j in range(b0, b1)], 0

    def bounds(i: int) -> tuple[int, int]:
        if width is None:
            return 0, q
        mid = i * q // p
        half = width + q // p + 1
        return max(0, mid - half), min(q, mid + half)

    # move: 0 diagonal, 1 skip baseline op, 2 skip candidate op
    moves: list[bytearray] = []
    starts: list[int] = []
    prev = {j: GAP * j for j in range(bounds(0)[0], bounds(0)[1] + 1)}
    cells = 0
    for i in range(1, p + 1):
        left, right = bounds(i)
        row: dict[int, float] = {}
        move = bytearray(right - left + 1)
        for j in range(left, right + 1):
            best = prev.get(j, IMPOSSIBLE) + GAP
            how = 1
            if j:
                s = prev.get(j - 1, IMPOSSIBLE)
                if s != IMPOSSIBLE:
                    s += score(a0 + i - 1, b0 + j - 1)
                    if s >= best:
                        best, how = s, 0
                s = row.get(j - 1, IMPOSSIBLE) + GAP
                if s > best:
                    best, how = s, 2
            row[j] = best
            move[j - left] = how
        cells += right - left + 1
        moves.append(move)
        starts.append(left)
        prev = row
    out: list[Pair] = []
    i, j = p, q
    while i > 0:
        how = moves[i - 1][j - starts[i - 1]]
        if how == 0:
            out.append((a0 + i - 1, b0 + j - 1))
            i, j = i - 1, j - 1
        elif how == 1:
            out.append((a0 + i - 1, None))
            i -= 1
        else:
            out.append((None, b0 + j - 1))
            j -= 1
    out.extend((None, b0 + k) for k in range(j - 1, -1, -1))
    return out[::-1], cells
