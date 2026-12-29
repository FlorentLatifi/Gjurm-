"""Fit the pair weights on hand-labelled news (``gjurme stories-eval --fit``; ADR-047).

A plain logistic regression: over every labelled pair of articles that shares some wording, find
the weights that best tell "same event" from "different events". Pairs of *related* parts of one
event teach nothing (the labels say they may go either way), nor do pairs that name different
towns or ages, which never reach the weights. Pure Python (Newton's method on seven numbers), so
the pipeline needs no numerical library for a step that runs once in a while on a laptop.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

from gjurme.stories.clustering import ClusterParams
from gjurme.stories.evaluation import Sample, Scores, predict, relation, sample_rows, score
from gjurme.stories.pairs import PairScorer, Signals, Weights

RIDGE = 1.0  # keeps weights moderate when signals say nearly the same (words and letters)
STEPS = 25


def _training_pairs(
    sample: Sample, idf_power: float, seen: set[tuple[str, ...]]
) -> Iterable[tuple[Signals, bool]]:
    """Labelled pairs of ``sample``. A pair of articles in ``seen`` (another sample of the same
    day has it, too) is left out, so that it counts once."""
    rows = sample_rows(sample)
    labels = {a.id: a for a in sample.articles}
    scorer = PairScorer([r.doc for r in rows], [r.published_at for r in rows], idf_power=idf_power)
    for i, j in scorer.candidates(range(len(rows))):
        a, b = labels[rows[i].id], labels[rows[j].id]
        rel = relation(a, b)
        pair = (a.outlet, a.title, b.outlet, b.title)
        if pair in seen:
            continue
        seen.add(pair)
        if rel != "related" and not scorer.different(i, j):
            yield scorer.signals(i, j), rel == "same"


def _solve(matrix: list[list[float]], right: list[float]) -> list[float]:
    """Solve a small system of linear equations (Gaussian elimination with pivoting)."""
    n = len(right)
    m = [[*row, r] for row, r in zip(matrix, right, strict=True)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in reversed(range(n)):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


def fit_weights(samples: Sequence[Sample], *, idf_power: float) -> Weights:
    seen: set[tuple[str, ...]] = set()
    data = [((1.0, *x), y) for s in samples for x, y in _training_pairs(s, idf_power, seen)]
    n = 1 + len(Signals._fields)
    w = [0.0] * n
    for _ in range(STEPS):
        gradient = [0.0 if k == 0 else -RIDGE * w[k] for k in range(n)]
        curvature = [[RIDGE if r == c and r else 0.0 for c in range(n)] for r in range(n)]
        for x, same in data:
            z = sum(a * b for a, b in zip(w, x, strict=True))
            p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
            v = p * (1.0 - p)
            for r in range(n):
                if x[r]:
                    gradient[r] += (same - p) * x[r]
                    for c in range(r, n):
                        curvature[r][c] += v * x[r] * x[c]
        for r in range(n):
            for c in range(r):
                curvature[r][c] = curvature[c][r]
        step = _solve(curvature, gradient)
        w = [a + b for a, b in zip(w, step, strict=True)]
        if max(map(abs, step)) < 1e-6:
            break
    return Weights(w[0], Signals(*w[1:]))


def _day(sample: Sample) -> str:
    return sample.name[: len("live-2026-11-17")]


def leave_one_day_out(samples: Sequence[Sample], params: ClusterParams) -> list[tuple[str, Scores]]:
    """Each day scored with weights fitted on the *other* days: what the method does on news it
    was not fitted on. (Two samples of one day share most articles, so they go out together.)"""
    out: list[tuple[str, Scores]] = []
    for day in sorted({_day(s) for s in samples}):
        others = [s for s in samples if _day(s) != day]
        if not others:
            continue
        fitted = params.with_weights(fit_weights(others, idf_power=params.idf_power))
        for s in samples:
            if _day(s) == day:
                out.append((s.name, score(s.articles, predict(s, fitted))))
    return out
