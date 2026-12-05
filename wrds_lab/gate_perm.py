#!/usr/bin/env python3
"""wrds_lab/gate_perm.py - the standard research GATE for any rule with tuned parameters (2026-12-05, Nick's order).
Research only, paper only: no orders, no network, numpy only.

A tuned rule looks good partly because we picked its best setting. This gate asks two questions, both on the
IN-SAMPLE (research) data the parameters were tuned on, before any sealed or forward test:

1. PERMUTATION TEST WITH RE-OPTIMIZATION (data-mining bias).
   Shuffle the history N_PERM = 1,000 times. For EACH shuffle, re-run the FULL parameter search the rule used (every
   point of its grid) and keep the best in-sample statistic. That gives the distribution of "best result found by the
   same search when there is no real pattern". The real best must beat it:
       p = (1 + #{shuffles whose best >= real best}) / (1 + N_PERM)
   PASS if p < ALPHA = 0.01. With 1,000 shuffles the smallest possible p is 1/1001.
   Default shuffle: permute the time order of the rows of a returns array (one permutation shared by all columns, so
   cross-sectional correlation is kept; serial patterns, which a timing rule lives on, are destroyed). `block` > 1
   shuffles whole blocks of that many rows instead (keeps short-range volatility clustering). Any other data shape
   (OHLC bars, events, panels) passes its own `permute(data, rng)`.

2. PLATEAU CHECK (one lucky setting is not an edge).
   Neighborhood: grid points one step away from the best point on the grid, along any mix of the ORDERED parameters
   (each index moves by -1, 0 or +1; up to 3^k - 1 neighbors). Categorical parameters (named in `categorical`) are
   held at the best point's value.
   PASS if all three hold:
     a. at least MIN_NEIGHBORS = 2 neighbors exist (a grid too small to judge FAILS the check);
     b. at least PLATEAU_SHARE = 75% of neighbors score above `null_level` (default 0.0 = no edge);
     c. the MEDIAN neighbor scores at least PLATEAU_RATIO = 50% of the best point's edge
        (median - null_level >= 0.5 x (best - null_level)).
   The score must be oriented so that higher is better and `null_level` means no edge (mean excess return per trade,
   t-stat, Sharpe all qualify with null_level = 0).

GATE PASS = permutation PASS and plateau PASS and n_perm >= 1,000. A run with fewer shuffles (for a quick look or a
caller who subsamples) is reported with standard = False and can never pass the gate.

All of these constants are fixed here, before any rule is run through the gate. Changing them is a new version of the
gate, recorded in this docstring and in wrds_lab/README.md; it is never done for one rule after seeing its result.

Determinism and restart: shuffle i uses np.random.default_rng([seed, i]), so it is the same shuffle in any order or
chunking. With `checkpoint=path` the per-shuffle bests are saved as they are computed; a restarted run reloads them and
finishes with exactly the same answer as an uninterrupted run.

Speed: the cost is (N_PERM + 1) x (grid size) score evaluations, reported as `runtime_s` and `evals`. Pass a
vectorized `score_grid(data, points) -> array` to score a whole grid in one call; or subsample the data yourself.

Use (every FUTURE rule with tuned parameters; old trials are not re-scored):
    from wrds_lab.gate_perm import gate
    res = gate(research_returns, {"lookback": [2, 3, 5, 10, 20], "z": [0.5, 1.0, 1.5]}, score=my_score)
    res["passed"], res["p_value"], res["plateau"]
`score(data, **params) -> float` must compute the rule's in-sample statistic using only data the rule could see at
each decision (no look-ahead); the gate only reorders the data it is given.
"""
import hashlib
import itertools
import json
import time
from pathlib import Path

import numpy as np

N_PERM = 1000
ALPHA = 0.01
MIN_NEIGHBORS = 2
PLATEAU_SHARE = 0.75
PLATEAU_RATIO = 0.50
SEED = 7
GATE_VERSION = 1


def grid_points(grid):
    """{name: [values]} -> (names, list of dicts, list of index tuples), in a fixed order (Cartesian product)."""
    names = list(grid)
    if not names or any(len(grid[n]) == 0 for n in names):
        raise ValueError("grid needs at least one parameter with at least one value")
    idx = list(itertools.product(*[range(len(grid[n])) for n in names]))
    pts = [{n: grid[n][i] for n, i in zip(names, ix)} for ix in idx]
    return names, pts, idx


def default_permute(data, rng, block=1):
    """Shuffle the time order of the rows of a 1-D or 2-D returns array (same order for every column)."""
    a = np.asarray(data)
    n = a.shape[0]
    if block <= 1:
        return a[rng.permutation(n)]
    starts = np.arange(0, n, block)
    order = np.concatenate([np.arange(s, min(s + block, n)) for s in rng.permutation(starts)])
    return a[order]


def _scores(data, pts, score, score_grid):
    if score_grid is not None:
        out = np.asarray(score_grid(data, pts), dtype=float)
        if out.shape != (len(pts),):
            raise ValueError("score_grid must return one score per grid point")
        return out
    return np.array([float(score(data, **p)) for p in pts], dtype=float)


def _best(s):
    s = np.where(np.isfinite(s), s, -np.inf)                    # an undefined score (no trades) never wins
    return int(np.argmax(s)), float(np.max(s))


def plateau(grid, scores, categorical=(), null_level=0.0, best=None):
    """Plateau check around the best grid point (see module docstring for the fixed rule)."""
    names, pts, idx = grid_points(grid)
    s = np.asarray(scores, dtype=float)
    b = _best(s)[0] if best is None else best
    bi = idx[b]
    pos = {ix: k for k, ix in enumerate(idx)}
    ordered = [j for j, n in enumerate(names) if n not in set(categorical)]
    neigh = []
    for steps in itertools.product((-1, 0, 1), repeat=len(ordered)):
        if not any(steps):
            continue
        ix = list(bi)
        for j, st in zip(ordered, steps):
            ix[j] += st
        ix = tuple(ix)
        if ix in pos:
            neigh.append(pos[ix])
    ns = s[neigh] if neigh else np.array([])
    ns = np.where(np.isfinite(ns), ns, -np.inf)
    edge = s[b] - null_level
    out = {"best_point": pts[b], "best_score": float(s[b]), "n_neighbors": len(neigh),
           "neighbor_points": [pts[k] for k in neigh], "neighbor_scores": [float(x) for x in ns]}
    if len(neigh) < MIN_NEIGHBORS:
        return dict(out, passed=False, why=f"only {len(neigh)} neighbors (need {MIN_NEIGHBORS})")
    share = float((ns > null_level).mean())
    med = float(np.median(ns))
    ok_share, ok_ratio = share >= PLATEAU_SHARE, edge > 0 and (med - null_level) >= PLATEAU_RATIO * edge
    why = [] if ok_share else [f"only {share:.0%} of neighbors above {null_level} (need {PLATEAU_SHARE:.0%})"]
    if not ok_ratio:
        why.append(f"median neighbor {med:.4g} below {PLATEAU_RATIO:.0%} of the best edge")
    return dict(out, share_above_null=share, median_neighbor=med, passed=bool(ok_share and ok_ratio),
                why="; ".join(why) or "holds across neighbors")


def _load_ckpt(path, key):
    p = Path(path)
    if not p.exists():
        return {}
    d = json.loads(p.read_text())
    if d.get("key") != key:
        raise ValueError(f"checkpoint {p} belongs to a different run (data, grid, seed or settings changed)")
    return {int(k): float(v) for k, v in d["best"].items()}


def _save_ckpt(path, key, done):
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps({"key": key, "best": {str(k): v for k, v in sorted(done.items())}}))
    tmp.replace(p)                                              # atomic: a crash never leaves a half-written file


def _run_key(data, grid, seed, block, n_perm, real_scores):
    """Fingerprint of a run, so a checkpoint is never reused for different data, grid or settings."""
    h = hashlib.sha256()
    h.update(json.dumps({"grid": {k: [str(v) for v in vs] for k, vs in grid.items()}, "seed": seed, "block": block,
                         "n_perm": n_perm, "real": [repr(float(x)) for x in real_scores], "v": GATE_VERSION},
                        sort_keys=True).encode())
    try:
        h.update(np.ascontiguousarray(np.asarray(data, dtype=float)).tobytes())
    except (TypeError, ValueError):
        pass                                                    # non-numeric data: the real grid scores fingerprint it
    return h.hexdigest()


def gate(data, grid, score=None, *, score_grid=None, permute=None, n_perm=N_PERM, seed=SEED, block=1, categorical=(),
         null_level=0.0, checkpoint=None, checkpoint_every=50):
    """Run the standard gate on a rule's IN-SAMPLE data. See the module docstring for every fixed rule.

    data        whatever `score` takes; for the default shuffle, a 1-D or 2-D returns array (rows = time)
    grid        {param: [values]}, the FULL search the rule used (ordered values for numeric params)
    score       score(data, **params) -> float, higher = better; or give score_grid(data, points) -> array instead
    permute     permute(data, rng) -> shuffled copy; default shuffles row order (block rows at a time if block > 1)
    """
    if (score is None) == (score_grid is None):
        raise ValueError("give exactly one of score or score_grid")
    t0 = time.perf_counter()
    names, pts, _ = grid_points(grid)
    shuffle = permute or (lambda d, rng: default_permute(d, rng, block))
    real = _scores(data, pts, score, score_grid)
    b, real_best = _best(real)
    key = _run_key(data, grid, seed, block, n_perm, real)
    done = _load_ckpt(checkpoint, key) if checkpoint else {}
    resumed = len(done)
    for i in range(n_perm):
        if i in done:
            continue
        rng = np.random.default_rng([seed, i])
        done[i] = _best(_scores(shuffle(data, rng), pts, score, score_grid))[1]
        if checkpoint and len(done) % checkpoint_every == 0:
            _save_ckpt(checkpoint, key, done)
    if checkpoint:
        _save_ckpt(checkpoint, key, done)
    null = np.array([done[i] for i in range(n_perm)])
    p = float((1 + (null >= real_best).sum()) / (1 + n_perm))
    pl = plateau(grid, real, categorical=categorical, null_level=null_level, best=b)
    standard = n_perm >= N_PERM
    perm_ok = p < ALPHA
    return {"label": "IN-SAMPLE gate (permutation with re-optimization + plateau); research only",
            "gate_version": GATE_VERSION, "params": names, "grid_size": len(pts), "n_perm": int(n_perm),
            "standard": bool(standard), "seed": seed, "block": block,
            "best_point": pts[b], "real_best": real_best,
            "null_best_p50": float(np.median(null)), "null_best_p99": float(np.percentile(null, 99)),
            "p_value": p, "alpha": ALPHA, "permutation_passed": bool(perm_ok), "plateau": pl,
            "passed": bool(perm_ok and pl["passed"] and standard),
            "evals": int((n_perm + 1 - resumed) * len(pts)), "resumed_shuffles": int(resumed),
            "runtime_s": round(time.perf_counter() - t0, 3), "grid_scores": [float(x) for x in real]}


# ------------------------------------------------------------------------------------------------ reference rule
def momentum_score_grid(returns, points):
    """Reference timing rule used in the tests and the README: hold +1 (long) or -1 (short) for bar t+1 according to the
    sign of the sum of the last `lookback` returns up to and including bar t (known at t's close). Score = mean return
    per bar held, scaled by 1e4 (basis points). Vectorized: one cumulative sum serves the whole grid. No look-ahead:
    the position for bar t+1 uses returns 0..t only."""
    r = np.asarray(returns, dtype=float)
    cs = np.concatenate([[0.0], np.cumsum(r)])
    out = np.empty(len(points))
    for k, pt in enumerate(points):
        L = int(pt["lookback"])
        pos = momentum_positions(r, L, cs)
        held = pos[:-1] != 0
        out[k] = 1e4 * float((pos[:-1] * r[1:])[held].mean()) if held.any() else np.nan
    return out


def momentum_positions(returns, lookback, cs=None):
    """Position decided at the close of bar t (from returns[t-lookback+1 .. t]); 0 until enough history."""
    r = np.asarray(returns, dtype=float)
    cs = np.concatenate([[0.0], np.cumsum(r)]) if cs is None else cs
    n, L = len(r), int(lookback)
    pos = np.zeros(n)
    if L <= n:
        trail = cs[L:] - cs[:-L]                                # trail[j] = sum r[j .. j+L-1], known at bar j+L-1
        pos[L - 1:] = np.sign(trail)
    return pos
