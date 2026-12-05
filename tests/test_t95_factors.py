"""T95 Alpha158-style factors: count, known values, and no look-ahead (synthetic data only)."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wrds_lab"))
t95 = pytest.importorskip("backtest_t95")


def paths(n=3, rows=80, seed=0):
    r = np.random.default_rng(seed)
    C = 50 * np.cumprod(1 + r.normal(0, 0.01, size=(rows, n)), axis=0)
    O = C * (1 + r.normal(0, 0.003, size=C.shape))
    H = np.maximum(O, C) * 1.01
    L = np.minimum(O, C) * 0.99
    V = r.integers(1_000, 5_000, size=C.shape).astype(float)
    return O, H, L, C, V


def test_158_factors():
    assert len(t95.factor_names()) == 158 and len(set(t95.factor_names())) == 158
    O, H, L, C, V = paths()
    F = t95.factors(*(x[-61:] for x in (O, H, L, C, V)))
    assert set(F) == set(t95.factor_names())
    assert all(np.isfinite(F[k]).all() for k in F)


def test_known_values():
    O, H, L, C, V = paths()
    w = [x[-61:] for x in (O, H, L, C, V)]
    F = t95.factors(*w)
    o, h, l, c = w[0][-1], w[1][-1], w[2][-1], w[3][-1]
    np.testing.assert_allclose(F["KMID"], (c - o) / o)
    np.testing.assert_allclose(F["ROC5"], w[3][-6] / c)
    np.testing.assert_allclose(F["MA20"], w[3][-20:].mean(0) / c)
    np.testing.assert_allclose(F["MAX10"], w[1][-10:].max(0) / c)
    np.testing.assert_allclose(F["RSQR60"], np.array([np.corrcoef(np.arange(60), w[3][-60:, j])[0, 1] ** 2 for j in range(3)]))
    up = (np.diff(w[3][-21:], axis=0) > 0).mean(0)
    np.testing.assert_allclose(F["CNTP20"], up)


def test_no_look_ahead_future_rows_do_not_change_factors():
    O, H, L, C, V = paths()
    i = 70
    a = t95.factors(*(x[i - 60:i + 1] for x in (O, H, L, C, V)))
    O2, H2, L2, C2, V2 = (x.copy() for x in (O, H, L, C, V))
    for x in (O2, H2, L2, C2, V2):
        x[i + 1:] *= 3.0
    b = t95.factors(*(x[i - 60:i + 1] for x in (O2, H2, L2, C2, V2)))
    for k in a:
        np.testing.assert_allclose(a[k], b[k])


def test_side_cost_is_t32():
    assert t95.side_cost(np.array([50.0]))[0] == pytest.approx(0.005 / 50 + 0.15e-4)
    assert t95.side_cost(np.array([50.0]), 2.0)[0] == pytest.approx(2 * (0.005 / 50 + 0.15e-4))


def test_hold_return_open_to_open_and_delisted_name_exits_at_last_close():
    nan = np.nan
    C = np.array([[10, 20], [11, 21], [12, 22], [13, nan], [14, nan]], float)
    O = np.array([[10, 20], [10.5, 20.5], [11.5, 21.5], [12.5, nan], [13.5, nan]], float)
    R = np.vstack([np.full(2, nan), C[1:] / C[:-1] - 1])
    P = {"O": O, "C": C, "ret": R, "RO": O, "RC": C}
    g, entry, exit_ = t95.hold_return(P, np.array([0, 1]), 1, 4, 4)
    assert g[0] == pytest.approx(11 / 10.5 * (12 / 11) * (13 / 12) * (13.5 / 13) - 1)
    assert g[1] == pytest.approx(21 / 20.5 * (22 / 21) - 1)          # stopped trading after day 2: last close
    assert entry[0] == 10.5 and exit_[0] == 13.5
