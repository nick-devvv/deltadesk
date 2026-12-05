"""wrds_lab/gate_perm.py: the standard research gate (permutation test with re-optimization + plateau check).
Synthetic data only, numpy only, no network."""
import numpy as np
import pytest

from wrds_lab import gate_perm as G

GRID = {"lookback": [1, 2, 3, 5, 8, 12, 16, 20, 30, 40]}


def trend(n=2000, s_mu=0.0006, seed=1):
    """Returns with a slowly drifting mean (a real, persistent edge for momentum) or pure noise when s_mu = 0."""
    rng = np.random.default_rng(seed)
    mu, u = np.zeros(n), rng.normal(0, s_mu, n)
    for t in range(1, n):
        mu[t] = 0.97 * mu[t - 1] + u[t]
    return mu + rng.normal(0, 0.01, n)


def strip(res):
    return {k: v for k, v in res.items() if k not in ("runtime_s", "evals", "resumed_shuffles")}


def test_planted_real_edge_passes():
    res = G.gate(trend(seed=1), GRID, score_grid=G.momentum_score_grid)
    assert res["standard"] and res["n_perm"] == 1000
    assert res["p_value"] < 0.01 and res["permutation_passed"]
    assert res["plateau"]["passed"] and res["passed"]
    assert res["real_best"] > res["null_best_p99"]


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_known_null_rule_fails(seed):
    res = G.gate(trend(s_mu=0.0, seed=seed), GRID, score_grid=G.momentum_score_grid)
    assert res["p_value"] >= 0.01 and not res["passed"]


def test_permutation_reoptimizes_the_full_grid_each_shuffle():
    calls = []

    def sg(data, pts):
        calls.append(len(pts))
        return G.momentum_score_grid(data, pts)

    res = G.gate(trend(), GRID, score_grid=sg, n_perm=30)
    assert calls == [len(GRID["lookback"])] * 31                 # real data + every shuffle: the whole grid each time
    assert res["evals"] == 31 * 10


def test_spike_without_plateau_fails_even_with_small_p():
    """A planted edge at exactly one setting (every 7th bar) beats the shuffles but its neighbors have no edge."""
    rng = np.random.default_rng(9)
    n = 2100
    r = rng.normal(0, 0.01, n)
    r[np.arange(n) % 7 == 0] += 0.004

    def periodic(data, every):
        held = np.arange(len(data)) % every == 0                 # schedule known in advance: no look-ahead
        return 1e4 * float(np.asarray(data)[held].mean())

    res = G.gate(r, {"every": [4, 5, 6, 7, 8, 9, 10]}, score=periodic)
    assert res["best_point"] == {"every": 7} and res["permutation_passed"]
    assert not res["plateau"]["passed"] and not res["passed"]


def test_plateau_rule_boundaries():
    grid = {"a": [1, 2, 3], "b": [1, 2, 3]}
    flat = np.array([5, 5, 5, 5, 10, 5, 5, 5, 5], float)              # best in the middle, neighbors at half the edge
    assert G.plateau(grid, flat)["passed"] and G.plateau(grid, flat)["n_neighbors"] == 8
    low = flat.copy()
    low[[0, 1, 2]] = -1.0                                              # 3 of 8 neighbors below 0: share 62.5% < 75%
    assert not G.plateau(grid, low)["passed"]
    weak = np.array([4, 4, 4, 4, 10, 4, 4, 4, 4], float)               # median 4 < 50% of 10
    assert not G.plateau(grid, weak)["passed"]
    assert not G.plateau({"a": [1, 2]}, np.array([1.0, 2.0]))["passed"]  # 1 neighbor: cannot judge, fails
    cat = G.plateau({"side": ["long", "short"], "a": [1, 2, 3]}, np.array([0, 9, 0, 6, 10, 6], float), categorical=("side",))
    assert cat["passed"] and cat["n_neighbors"] == 2                    # categorical held at the best value


def test_no_look_ahead_in_reference_rule():
    r = trend()
    cut = 1200
    r2 = r.copy()
    r2[cut + 1:] = -r2[cut + 1:] * 5                                    # rewrite the future
    for L in GRID["lookback"]:
        a, b = G.momentum_positions(r, L), G.momentum_positions(r2, L)
        assert np.array_equal(a[:cut + 1], b[:cut + 1])                 # position at bar t uses bars <= t only


def test_default_permute_is_a_pure_reordering_keeping_rows_together():
    rng = np.random.default_rng(0)
    x = np.c_[np.arange(100.0), np.arange(100.0) * 10]
    y = G.default_permute(x, np.random.default_rng(1))
    assert sorted(y[:, 0]) == list(range(100)) and np.array_equal(y[:, 1], y[:, 0] * 10)
    z = G.default_permute(x, np.random.default_rng(1), block=10)
    assert sorted(z[:, 0]) == list(range(100))
    assert all(np.all(np.diff(z[i:i + 10, 0]) == 1) for i in range(0, 100, 10))   # blocks stay intact
    data = rng.normal(size=50)
    keep = data.copy()
    G.gate(data, {"lookback": [1, 2, 3]}, score_grid=G.momentum_score_grid, n_perm=20)
    assert np.array_equal(data, keep)                                   # the caller's data is never changed


def test_deterministic_and_restart_safe(tmp_path):
    r = trend(seed=2)
    a = G.gate(r, GRID, score_grid=G.momentum_score_grid)
    b = G.gate(r, GRID, score_grid=G.momentum_score_grid)
    assert strip(a) == strip(b)

    ck = tmp_path / "gate.json"
    n = {"calls": 0}

    def dies(data, pts):                                                # crash part-way through the shuffles
        n["calls"] += 1
        if n["calls"] > 437:
            raise KeyboardInterrupt
        return G.momentum_score_grid(data, pts)

    with pytest.raises(KeyboardInterrupt):
        G.gate(r, GRID, score_grid=dies, checkpoint=ck, checkpoint_every=50)
    assert ck.exists()
    c = G.gate(r, GRID, score_grid=G.momentum_score_grid, checkpoint=ck)
    assert c["resumed_shuffles"] >= 400 and strip(c) == strip(a)        # same answer as the uninterrupted run
    with pytest.raises(ValueError, match="different run"):
        G.gate(trend(seed=3), GRID, score_grid=G.momentum_score_grid, checkpoint=ck)


def test_fewer_shuffles_are_never_the_standard_gate():
    res = G.gate(trend(seed=1), GRID, score_grid=G.momentum_score_grid, n_perm=200)
    assert res["permutation_passed"] and res["plateau"]["passed"]
    assert res["standard"] is False and res["passed"] is False


def test_bad_inputs_are_refused():
    with pytest.raises(ValueError):
        G.gate(trend(), GRID)
    with pytest.raises(ValueError):
        G.gate(trend(), {"lookback": []}, score_grid=G.momentum_score_grid)
    with pytest.raises(ValueError):
        G.gate(trend(), GRID, score_grid=lambda d, p: np.zeros(3))


def test_runtime_is_reported_and_small_for_a_vectorized_rule():
    res = G.gate(trend(), GRID, score_grid=G.momentum_score_grid)
    assert 0 < res["runtime_s"] < 30 and res["evals"] == 1001 * 10


def test_module_is_research_only():
    src = (G.__file__ and open(G.__file__).read())
    for bad in ("import requests", "urllib", "import broker", "import schwab", "socket", "wrds.Connection"):
        assert bad not in src
