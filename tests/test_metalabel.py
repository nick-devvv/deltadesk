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
    assert 0 < bad["skip_fraction"] < 1
    assert bad["random_skip_p_value"] > 0.05 or bad["improvement_ci95"][0] <= 0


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


# ------------------------------------------------------------------ etf10 feature builder (audit fixes, 2026-12-04)
def crsp(permnos=(84398, 86454), n=420, seed=11):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2019-01-02", periods=n)
    rows = []
    for pno in permnos:
        r = rng.normal(0.0004, 0.01, n)
        px = 100 * np.cumprod(1 + r)
        rows.append(pd.DataFrame({"permno": pno, "date": days, "prc": px, "ret": r, "vol": rng.integers(1e6, 5e6, n).astype(float),
                                  "cfacpr": 1.0}))
    return pd.concat(rows, ignore_index=True)


def trades(dsf, k=40, seed=12):
    rng = np.random.default_rng(seed)
    days = sorted(dsf.date.unique())[230:-15]
    rows = []
    for pno in dsf.permno.unique():
        for i in sorted(rng.choice(len(days), k, replace=False)):
            rows.append({"permno": pno, "signal": days[i], "exit": days[i + 5], "r1": rng.normal(0.002, 0.02), "r2": 0.0})
    return pd.DataFrame(rows)


def test_etf_features_no_look_ahead():
    dsf = crsp()
    a = ML.etf_features(dsf)
    cut = pd.Timestamp("2020-01-15")
    d2 = dsf.copy()
    late = d2.date > cut
    d2.loc[late, "prc"] *= 3.0                                     # a later split, crash, anything
    d2.loc[late, "ret"] = -d2.loc[late, "ret"] * 4
    d2.loc[late, "vol"] *= 0.1
    d2.loc[late, "cfacpr"] = 7.0
    b = ML.etf_features(d2)
    ka, kb = a[a.date <= cut].reset_index(drop=True), b[b.date <= cut].reset_index(drop=True)
    assert len(ka) > 400
    pd.testing.assert_frame_equal(ka, kb)


def test_etf_features_ignore_cfacpr_glitch_and_use_raw_dollar_volume():
    dsf = crsp()
    a = ML.etf_features(dsf)
    g = dsf.copy()
    g.loc[(g.permno == 86454) & (g.date >= "2019-09-02"), "cfacpr"] = 2.0  # the sealed-file glitch: factor jumps, price does not
    pd.testing.assert_frame_equal(a, ML.etf_features(g))
    one = dsf[dsf.permno == 84398].set_index("date")
    want = np.log((one.prc.abs() * one.vol).rolling(20).mean())
    got = a[a.permno == 84398].set_index("date").ldv20
    pd.testing.assert_series_equal(got, want, check_names=False)


def test_build_etf10_keeps_spy_trades():
    dsf = crsp()
    tr = trades(dsf)
    d, cols = ML.build_etf10(tr, dsf)
    assert (d.permno == 84398).sum() == (tr.permno == 84398).sum() > 0   # first version dropped every SPY trade
    assert len(d) == len(tr)
    spy = d[d.permno == 84398]
    assert np.allclose(spy.d_sma200, spy.spy_d_sma200)                     # SPY's own feature equals the market feature
    assert not d[cols].isna().any().any()


def test_build_etf10_features_are_from_the_signal_day():
    dsf = crsp()
    tr = trades(dsf)
    d, _ = ML.build_etf10(tr, dsf)
    one = dsf[dsf.permno == 86454].set_index("date")
    row = d[d.permno == 86454].iloc[3]
    assert np.isclose(row.ret1, one.ret.loc[row.signal])


def test_walk_forward_refuses_trades_that_resolve_before_entry():
    d = make()
    d.loc[d.index[5], "known"] = d.loc[d.index[5], "t"] - pd.Timedelta(days=1)
    with pytest.raises(ValueError):
        wf(d)


# ------------------------------------------------------------------ Review tab labels (schema: Ops/2026-12-04-review-tab-spec.md)
def labels(n=300, seed=21):
    import json as _j
    rng = np.random.default_rng(seed)
    t0 = pd.Timestamp("2027-01-04 15:00", tz="UTC")
    rows = []
    for i in range(n):
        sig = t0 + pd.Timedelta(days=int(i * 1.2))
        x = float(rng.normal())
        win = rng.random() < 1 / (1 + np.exp(-1.5 * x))
        ret = (0.01 if win else -0.01) + float(rng.normal(0, 0.001))
        rows.append({"trade_id": f"etf10_rsi2:SPY:{i}", "label_version": 1, "supersedes": None, "ledger": "etf10_rsi2",
                     "rule_version": "v1", "ticker": "SPY", "direction": "long", "signal_t": sig.isoformat(),
                     "entry_t": (sig + pd.Timedelta(hours=18)).isoformat(), "exit_t": (sig + pd.Timedelta(days=4)).isoformat(),
                     "outcome": "WIN" if ret > 0 else "LOSS", "win": int(ret > 0), "ret": ret, "ret_2x": ret - 0.0005,
                     "realized_usd": ret * 1000, "r_mult": ret * 50, "fees_usd": 0.1, "slippage_bp": 1.0, "exec_flags": "[]",
                     "loss_class": None if ret > 0 else "BAD_LUCK", "range_flags": "[]",
                     "features": _j.dumps({"x": x, "rsi2": float(rng.uniform(0, 10)), "feature_set_version": 1}),
                     "override_class": None, "note": None, "reviewed_at": None})
    return pd.DataFrame(rows)


def test_review_frame_filters_and_maps_columns():
    lb = labels(50)
    lb.loc[0, "outcome"] = "VOID"
    lb.loc[1, "outcome"] = "FLAT"
    lb.loc[2, "exec_flags"] = '["LATE_FILL"]'
    lb.loc[3, "exit_t"] = None
    lb.loc[4, "ledger"] = "core_sso"
    d, cols, counts = ML.review_frame(lb, ledger="etf10_rsi2")
    assert cols == ["f_rsi2", "f_x"]
    assert len(d) == 45 and counts["usable"] == 45
    assert not d.trade_id.isin(lb.trade_id[:5]).any()
    assert (d.win == (d.ret > 0)).all() and d.cluster.iloc[0] == d.signal_t.iloc[0].strftime("%Y-%m-%d")
    assert "note" not in d.columns and "override_class" not in d.columns     # never read


def test_review_frame_latest_row_wins_and_supersede():
    lb = labels(10)
    fix = lb.iloc[[3]].copy()
    fix["ret"], fix["outcome"], fix["label_version"] = -0.05, "LOSS", 2
    d, _, _ = ML.review_frame(pd.concat([lb, fix], ignore_index=True))
    assert len(d) == 10 and d.loc[d.trade_id == lb.trade_id[3], "ret"].item() == -0.05
    lb2 = lb.assign(row_id=[f"r{i}" for i in range(10)])
    corr = lb2.iloc[[6]].assign(row_id="r99", supersedes="r6", trade_id="etf10_rsi2:SPY:6b")
    d2, _, _ = ML.review_frame(pd.concat([lb2, corr], ignore_index=True))
    assert "etf10_rsi2:SPY:6" not in set(d2.trade_id) and "etf10_rsi2:SPY:6b" in set(d2.trade_id)


def test_review_frame_refuses_leaky_or_mixed_features():
    import json as _j
    lb = labels(10)
    lb.loc[0, "features"] = _j.dumps({"x": 1.0, "ret": 0.02, "feature_set_version": 1})
    with pytest.raises(ValueError, match="outcome"):
        ML.review_frame(lb)
    lb = labels(10)
    lb.loc[0, "features"] = _j.dumps({"x": 1.0, "feature_set_version": 2})
    with pytest.raises(ValueError, match="mixed"):
        ML.review_frame(lb)
    d, _, c = ML.review_frame(lb, feature_set_version=1)
    assert len(d) == 9 and c["feature_set_version"] == 1
    lb = labels(10)
    lb.loc[0, "features"] = _j.dumps({"x": "high", "feature_set_version": 1})
    with pytest.raises(ValueError, match="non-numeric"):
        ML.review_frame(lb)


def test_review_labels_round_trip_into_run_without_look_ahead(tmp_path):
    lb = labels(300)
    path = tmp_path / "review_labels.csv"
    lb.to_csv(path, index=False)
    res = ML.run_review(path, "etf10_rsi2", min_train=60, model_factory=Stump)
    assert res["n_scored"] > 100 and res["review_counts"]["usable"] == 300
    d, cols, _ = ML.review_frame(path)
    a = ML.walk_forward(d, "signal_t", "exit_t", cols, "win", 60, Stump)
    cut = pd.Timestamp("2027-06-01")
    d2 = d.copy()
    late = d2.signal_t >= cut
    d2.loc[late, "f_x"] = -d2.loc[late, "f_x"] * 3
    d2.loc[late, "win"] = 1 - d2.loc[late, "win"]
    b = ML.walk_forward(d2, "signal_t", "exit_t", cols, "win", 60, Stump)
    early = a.index[d.loc[a.index, "signal_t"] < cut]
    assert len(early) > 20
    pd.testing.assert_frame_equal(a.loc[early], b.loc[early])


def test_add_review_features_is_optional_and_left_joined():
    lb = labels(20)
    tl = pd.DataFrame({"trade_id": list(lb.trade_id[:15]) + ["no-label-1", "no-label-2"], "r1": 0.01})
    out, cols = ML.add_review_features(tl, lb)
    assert cols == ["f_rsi2", "f_x"] and len(out) == 17
    assert out.loc[out.trade_id == "no-label-1", "f_x"].isna().all() and out.f_x.notna().sum() == 15


def test_review_cli_needs_a_prereg_note(tmp_path):
    with pytest.raises(SystemExit):
        ML.main(["review", "--labels", str(tmp_path / "x.csv"), "--ledger", "etf10_rsi2", "--prereg", str(tmp_path / "nope.md")])
