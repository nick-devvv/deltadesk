"""tools/metalabel.py: walk-forward meta-labeling. No look-ahead, no leak of unresolved outcomes, random-skip control,
bootstrap CI. A stub model keeps most tests free of scikit-learn; one test uses the real model when it is installed."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import metalabel as ML  # noqa: E402


class Stump:
    """P(win) = logistic of the first feature; deterministic, no sklearn. Records what it was trained on."""
    seen = []

    def fit(self, X, y):
        Stump.seen.append(len(y))
        self.sign = 1.0 if np.corrcoef(X[:, 0], y)[0, 1] >= 0 else -1.0
        return self

    def predict_proba(self, X):
        p = 1 / (1 + np.exp(-self.sign * X[:, 0]))
        return np.c_[1 - p, p]


def make(n=400, seed=3, informative=True):
    rng = np.random.default_rng(seed)
    t = pd.Timestamp("2020-01-02") + pd.to_timedelta(np.sort(rng.integers(0, 700, n)), unit="D")
    x = rng.normal(size=n)
    win = (rng.random(n) < (1 / (1 + np.exp(-1.5 * x)) if informative else 0.5)).astype(int)
    ret = np.where(win == 1, 0.02, -0.02) + rng.normal(0, 0.002, n)
    return pd.DataFrame({"t": t, "known": t + pd.Timedelta(days=3), "x": x, "win": win, "ret": ret, "cl": t.strftime("%Y-%m-%d")})


def wf(df):
    return ML.walk_forward(df, "t", "known", ["x"], "win", 60, Stump)


def test_no_look_ahead_future_changes_do_not_change_past_predictions():
    d = make()
    a = wf(d)
    cut = pd.Timestamp("2021-03-01")
    d2 = d.copy()
    late = d2.t >= cut
    d2.loc[late, "x"] = d2.loc[late, "x"] * -5 + 9            # scramble every feature after the cut
    d2.loc[late, "win"] = 1 - d2.loc[late, "win"]             # and every outcome
    d2.loc[late, "ret"] = -d2.loc[late, "ret"]
    b = wf(d2)
    early = a.index[d.loc[a.index, "t"] < cut]
    assert len(early) > 50
    pd.testing.assert_frame_equal(a.loc[early], b.loc[early])


def test_training_uses_only_trades_resolved_before_the_month():
    d = make()
    Stump.seen = []
    out = wf(d)
    for m, g in out.groupby(d.loc[out.index, "t"].dt.to_period("M")):
        start = m.to_timestamp()
        assert g.train_n.iloc[0] == int((d.known < start).sum())     # exactly the resolved ones, none still open
    assert (out.train_n >= 60).all()


def test_unscored_months_when_too_little_history():
    d = make(n=40)
    assert wf(d).empty or (wf(d).train_n >= 60).all()


def test_informative_features_help_and_random_ones_do_not():
    good = ML.evaluate(make(800, informative=True), wf(make(800, informative=True)), "ret", "cl")
    assert good["improvement"] > 0 and good["improvement_ci95"][0] > 0 and good["passed"] is True
    d = make(800, informative=False, seed=5)
    bad = ML.evaluate(d, wf(d), "ret", "cl")
    assert bad["passed"] is False                                   # noise features must not pass
    assert 0 < bad["skip_fraction"] < 1 and bad["random_skip_p_value"] > 0.05 or bad["improvement_ci95"][0] <= 0


def test_evaluate_is_deterministic_and_random_control_is_fair():
    d = make(600)
    w = wf(d)
    r1, r2 = ML.evaluate(d, w, "ret", "cl"), ML.evaluate(d, w, "ret", "cl")
    assert r1 == r2
    # skipping NOTHING (base = 0) equals the unfiltered mean exactly
    w0 = w.assign(base=0.0)
    r0 = ML.evaluate(d, w0, "ret", "cl")
    assert r0["n_kept"] == r0["n_scored"] and abs(r0["improvement"]) < 1e-12


def test_bootstrap_ci_brackets_a_known_difference():
    rng = np.random.default_rng(1)
    ret = np.r_[rng.normal(0.03, 0.01, 300), rng.normal(-0.01, 0.01, 300)]
    kept = np.r_[np.ones(300, bool), np.zeros(300, bool)]
    cl = np.arange(600)
    lo, hi = ML._cluster_bootstrap_diff(ret, kept, cl, 2000, np.random.default_rng(7))
    true = ret[kept].mean() - ret.mean()
    assert lo < true < hi and lo > 0


def test_real_model_runs_when_sklearn_is_installed():
    pytest.importorskip("sklearn")
    d = make(500)
    out = ML.walk_forward(d, "t", "known", ["x"], "win", 60)
    assert len(out) > 100 and out.p.between(0, 1).all()
    again = ML.walk_forward(d, "t", "known", ["x"], "win", 60)
    pd.testing.assert_frame_equal(out, again)                        # fixed seed: same answer twice


def test_module_has_no_network_or_broker_imports():
    src = (ROOT / "tools" / "metalabel.py").read_text()
    for bad in ("import requests", "urllib", "import broker", "import schwab", "socket"):
        assert bad not in src
