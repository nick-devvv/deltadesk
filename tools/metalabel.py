#!/usr/bin/env python3
"""tools/metalabel.py - M1 meta-labeling pipeline (research only, 2026-12-04). Paper only: no orders, no network.

A rule already decided to take a trade. A model sees only what was known at entry and outputs P(win). P is used ONLY to
skip (or, as info, to size) trades the rule took; it never changes the rule. Pre-registration:
TradingVault/Research/2026-12-04-m1-metalabel-prereg.md (features, model settings, skip rule, pass checks, all fixed
before any scoring).

  python3 tools/metalabel.py etf10 [--out DIR]     # etf10_rsi2 = T6 R2, research 1997-2021 + sealed 2022-2025
  python3 tools/metalabel.py t91   [--out DIR]     # Kalshi favorites as maker (T91, a rule that FAILED)
  python3 tools/metalabel.py review --labels journal/review_labels.csv --ledger L --prereg Research/NOTE.md
                                                   # Review tab labels (only with a pre-registration note)

Needs numpy + pandas (+ pyarrow for the parquet adapters) and scikit-learn for the default model. scikit-learn is NOT in
requirements.txt (the desk server never runs this); it is imported lazily here and in a research venv only.

Walk-forward: for each calendar month M, train ONLY on trades whose outcome was known before M began (known_time < first
day of M), then predict the trades entered in M. Months with too few training trades (or one class) are not scored.
Skip rule: skip a trade if P(win) < the training set's win rate at that retrain.

Checks (computed on scored out-of-sample trades only):
  1. expectancy improvement = mean(kept) - mean(all scored) > 0 with the 95% paired CLUSTER bootstrap CI excluding 0;
  2. the kept mean beats the 95th percentile of random skip sets of the same size;
  3. no look-ahead: changing data after a prediction month must not change that month's predictions (tests).
PASS = checks 1 and 2. Everything else (2x cost, size-by-P, split by window) is info.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 7
HGB_PARAMS = dict(max_depth=2, max_iter=100, learning_rate=0.05, l2_regularization=1.0, min_samples_leaf=20, random_state=SEED)


def default_model():
    from sklearn.ensemble import HistGradientBoostingClassifier       # lazy: research venv only
    return HistGradientBoostingClassifier(**HGB_PARAMS)


def _month_start(ts):
    return pd.Timestamp(ts).to_period("M").to_timestamp()


def walk_forward(df, entry_col, known_col, feature_cols, label_col, min_train, model_factory=None):
    """Monthly walk-forward predictions. Returns a frame indexed like df's scored rows with columns p, base, train_n.
    Rows of df that could not be scored are absent (counted by the caller as unscored)."""
    model_factory = model_factory or default_model
    if (df[known_col] < df[entry_col]).any():
        raise ValueError(f"{known_col} before {entry_col}: a trade cannot resolve before it was decided")
    d = df.sort_values(entry_col)
    months = sorted({_month_start(t) for t in d[entry_col]})
    out = []
    for m in months:
        test = d[(d[entry_col] >= m) & (d[entry_col] < m + pd.offsets.MonthBegin(1))]
        train = d[d[known_col] < m]                                   # outcome known BEFORE the month began
        if len(test) == 0 or len(train) < min_train or train[label_col].nunique() < 2:
            continue
        mdl = model_factory()
        mdl.fit(train[feature_cols].to_numpy(float), train[label_col].to_numpy(int))
        p = mdl.predict_proba(test[feature_cols].to_numpy(float))[:, 1]
        out.append(pd.DataFrame({"p": p, "base": float(train[label_col].mean()), "train_n": len(train)}, index=test.index))
    return pd.concat(out) if out else pd.DataFrame(columns=["p", "base", "train_n"])


def _cluster_bootstrap_diff(ret, kept, cluster, n_boot, rng):
    """Paired: resample clusters, difference of (kept mean) - (all mean) in each draw."""
    ids, inv = np.unique(cluster, return_inverse=True)
    c = len(ids)
    s_all = np.bincount(inv, weights=ret, minlength=c)
    n_all = np.bincount(inv, minlength=c).astype(float)
    s_k = np.bincount(inv, weights=ret * kept, minlength=c)
    n_k = np.bincount(inv, weights=kept.astype(float), minlength=c)
    w = rng.multinomial(c, np.full(c, 1.0 / c), size=n_boot).astype(float)
    na, nk = w @ n_all, w @ n_k
    ok = nk > 0
    diff = (w @ s_k)[ok] / nk[ok] - (w @ s_all)[ok] / na[ok]
    return float(np.percentile(diff, 2.5)), float(np.percentile(diff, 97.5))


def evaluate(df, wf, ret_col, cluster_col, ret2_col=None, n_boot=2000, n_rand=2000, seed=SEED):
    """Score the skip filter on the scored OOS trades. Pure numpy; deterministic for a given seed."""
    rng = np.random.default_rng(seed)
    s = df.loc[wf.index]
    ret = s[ret_col].to_numpy(float)
    kept = (wf["p"].to_numpy() >= wf["base"].to_numpy())
    n, nk = len(s), int(kept.sum())
    res = {"label": "BACKTEST (walk-forward out of sample); meta-label only skips, never changes the rule",
           "n_total_trades": int(len(df)), "n_scored": int(n), "n_unscored": int(len(df) - n), "n_kept": nk,
           "skip_fraction": round(1 - nk / n, 4) if n else None}
    if n == 0 or nk == 0:
        return dict(res, passed=False, why="nothing scored or everything skipped")
    mean_all, mean_kept = float(ret.mean()), float(ret[kept].mean())
    lo, hi = _cluster_bootstrap_diff(ret, kept, s[cluster_col].to_numpy(), n_boot, rng)
    order = np.argsort(rng.random((n_rand, n)), axis=1)[:, :nk]       # random skip sets of the same size
    rand_means = ret[order].mean(axis=1)
    p95 = float(np.percentile(rand_means, 95))
    w = np.clip(wf["p"].to_numpy() / wf["base"].to_numpy(), 0.5, 1.5)   # size-by-P: info only
    res.update(mean_all=mean_all, mean_kept=mean_kept, mean_skipped=float(ret[~kept].mean()) if nk < n else None,
               improvement=mean_kept - mean_all, improvement_ci95=[lo, hi], random_skip_p95=p95,
               random_skip_p_value=float((rand_means >= mean_kept).mean()), total_all=float(ret.sum()),
               total_kept=float(ret[kept].sum()), size_by_p_mean=float((w * ret).sum() / w.sum()),
               win_rate_all=float((ret > 0).mean()), win_rate_kept=float((ret[kept] > 0).mean()))
    if ret2_col:
        r2 = s[ret2_col].to_numpy(float)
        res.update(mean_all_2x=float(r2.mean()), mean_kept_2x=float(r2[kept].mean()))
    c1, c2 = lo > 0, mean_kept > p95
    res.update(check1_improvement_ci_excludes_0=bool(c1), check2_beats_random_p95=bool(c2), passed=bool(c1 and c2))
    return res


def run(df, entry_col, known_col, feature_cols, label_col, ret_col, cluster_col, min_train, ret2_col=None, model_factory=None,
        split_col=None, split_at=None):
    wf = walk_forward(df, entry_col, known_col, feature_cols, label_col, min_train, model_factory)
    out = evaluate(df, wf, ret_col, cluster_col, ret2_col)
    if split_col is not None and len(wf):                              # info: before / after a date (research vs sealed)
        parts = {}
        for name, mask in (("before", df.loc[wf.index, split_col] < split_at), ("from", df.loc[wf.index, split_col] >= split_at)):
            idx = wf.index[mask.to_numpy()]
            parts[name] = evaluate(df, wf.loc[idx], ret_col, cluster_col, ret2_col, n_boot=1000, n_rand=1000) if len(idx) else None
        out["split"] = {"at": str(split_at), **{k: ({kk: v[kk] for kk in ("n_scored", "n_kept", "mean_all", "mean_kept", "improvement",
                                                                           "improvement_ci95") if kk in v} if v else None)
                                               for k, v in parts.items()}}
    return out


# ------------------------------------------------------------------------------------------------ adapters
def _rsi2(close):
    d = close.diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    au, ad = up.ewm(alpha=0.5, adjust=False).mean(), dn.ewm(alpha=0.5, adjust=False).mean()
    return 100 - 100 / (1 + au / ad.replace(0, np.nan))


SPY_PERMNO = 84398
PRICE_FEATURES = ["rsi2", "ret1", "ret5", "ret20", "d_sma200", "d_sma5", "vol20", "ldv20"]


def etf_features(dsf):
    """Point-in-time features per (permno, date) from CRSP daily rows (permno, date, prc, ret, vol).

    Every value dated t uses rows dated <= t only. Prices are a total-return index chained from CRSP `ret` (a missing
    `ret` falls back to the raw price change that day). We do NOT use prc / cfacpr: CRSP sets cfacpr relative to the
    END of the extract, so it moves with splits that happen later (look-ahead in any level feature), and the sealed
    extract has a glitch (permno 86454: cfacpr 2.0 from 2025-01-02 to 2025-12-04, 1.0 before) that fakes a -49% day.
    Dollar volume is the raw |prc| x vol of that day (fixed 2026-12-04 by the M1 owner; see the M1 audit note)."""
    feats = []
    for pno, g in dsf.sort_values(["permno", "date"]).groupby("permno", sort=True):
        g = g.set_index("date")
        px = g["prc"].astype(float).abs()
        r = g["ret"].astype(float)
        r = r.fillna(px.pct_change())
        c = (1 + r.fillna(0.0)).cumprod()                                   # ratios of c never depend on its base
        f = pd.DataFrame({"rsi2": _rsi2(c), "ret1": c.pct_change(1), "ret5": c.pct_change(5), "ret20": c.pct_change(20),
                          "d_sma200": c / c.rolling(200).mean() - 1, "d_sma5": c / c.rolling(5).mean() - 1,
                          "vol20": r.rolling(20).std(),
                          "ldv20": np.log((px * g["vol"].astype(float)).rolling(20).mean().clip(lower=1))})
        f["permno"] = pno
        feats.append(f.reset_index())
    return pd.concat(feats, ignore_index=True)


def build_etf10(tr, dsf, spy=SPY_PERMNO):
    """Join trade list `tr` (permno, signal, exit, r1, ...) with features at the SIGNAL-day close. SPY's own trades keep
    their own features (the first version removed SPY from the feature table, which silently dropped all 226 SPY trades)."""
    f = etf_features(dsf[dsf.permno.isin(set(tr.permno) | {spy})])
    mk = f[f.permno == spy][["date", "d_sma200", "vol20"]].rename(columns={"d_sma200": "spy_d_sma200", "vol20": "spy_vol20"})
    d = tr.merge(f, left_on=["permno", "signal"], right_on=["permno", "date"], how="left")
    d = d.drop(columns="date").merge(mk, left_on="signal", right_on="date", how="left").drop(columns="date")
    d["dow"], d["month"] = d.signal.dt.dayofweek, d.signal.dt.month
    d["etf"] = d.permno.astype("category").cat.codes
    d["win"] = (d.r1 > 0).astype(int)
    cols = PRICE_FEATURES + ["spy_d_sma200", "spy_vol20", "dow", "month", "etf"]
    d = d.dropna(subset=cols).reset_index(drop=True)
    return d, cols


def load_etf10(t56="~/trading/data/t56", sealed="~/trading/data/t6_sealed"):
    """T6 R2 trade lists (research + sealed) with features computed at the SIGNAL-day close from CRSP daily."""
    t56, sealed = Path(t56).expanduser(), Path(sealed).expanduser()
    tr = pd.concat([pd.read_parquet(t56 / "results/t6_R2.parquet").assign(window="research"),
                    pd.read_parquet(sealed / "results/t6_R2.parquet").assign(window="sealed")], ignore_index=True)
    cols = ["permno", "date", "prc", "ret", "vol"]                                  # research prices end 2021; sealed has 2021+
    dsf = pd.concat([pd.read_parquet(t56 / "dsf.parquet", columns=cols), pd.read_parquet(sealed / "dsf.parquet", columns=cols)])
    dsf = dsf.drop_duplicates(["permno", "date"], keep="last")
    return build_etf10(tr, dsf)


def load_t91(path="~/trading/data/t91/t91_research_bets.parquet"):
    """T91 bet list. LIMIT (found in the 2026-12-04 audit): the list has no fill time, so the entry time used is the
    market's close_time. A bet filled weeks before close is predicted by a model that may have trained on bets that
    resolved after that fill. That can only make the filter look better than it is; M1b still failed."""
    d = pd.read_parquet(Path(path).expanduser())
    d["close_time"] = pd.to_datetime(d.close_time).dt.tz_localize(None)
    d["price_bucket"] = (d.price / 0.05).round().astype(int)
    d["cat"] = d.category.astype("category").cat.codes
    d["ser"] = d.series.str.replace(r"[^A-Za-z]", "", regex=True).astype("category").cat.codes
    d["dow"], d["month"], d["fee"] = d.close_time.dt.dayofweek, d.close_time.dt.month, d.fee_on.astype(int)
    d["win"] = (d.r > 0).astype(int)
    return d.reset_index(drop=True), ["price", "price_bucket", "cat", "ser", "fee", "dow", "month"]


# ------------------------------------------------------------------------------------------------ Review tab labels
# Schema: TradingVault/Ops/2026-12-04-review-tab-spec.md, table `review_labels` (one append-only row per closed trade).
# Only the `features` JSON (frozen at decision time) may become model inputs. Outcome, execution and review columns are
# never features; Nick's override and note are never read at all.
REVIEW_OUTCOME_COLS = {"trade_id", "label_version", "supersedes", "outcome", "win", "ret", "ret_2x", "realized_usd",
                       "r_mult", "fees_usd", "slippage_bp", "exec_flags", "loss_class", "range_flags", "exit_t", "entry_t",
                       "override_class", "note", "reviewed_at"}
REVIEW_NEVER_READ = ("override_class", "note", "reviewed_at")


def _as_list(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return []
    if isinstance(v, str):
        v = v.strip()
        if not v:
            return []
        return list(json.loads(v)) if v.startswith("[") else [x for x in v.replace(";", ",").split(",") if x.strip()]
    return list(v)


def _as_dict(v):
    if isinstance(v, dict):
        return v
    if v is None or (isinstance(v, float) and np.isnan(v)) or (isinstance(v, str) and not v.strip()):
        return {}
    return json.loads(v)


def review_frame(labels, ledger=None, feature_keys=None, feature_set_version=None):
    """Turn `review_labels` rows (a DataFrame, or a path to the CSV export) into a frame ready for run().

    Returns (frame, feature_cols, counts). Rules, all from the spec:
      - append-only: the LATEST row per trade_id wins (file order); a row whose `supersedes` names another row's id
        (column `row_id` if present) also retires that row;
      - training/scoring rows: outcome WIN or LOSS, exec_flags empty (an execution bug says nothing about the rule),
        exit_t present (still-open trades are never used); FLAT and VOID are dropped;
      - entry = signal_t, known = exit_t, label = win, ret = ret, cluster = date of signal_t;
      - features = keys of the `features` JSON for ONE feature_set_version, prefixed `f_`; a key that names an outcome
        column is refused (leak guard); non-numeric values are refused.
    """
    d = pd.read_csv(Path(labels).expanduser()) if isinstance(labels, (str, Path)) else labels.copy()
    d = d.drop(columns=[c for c in REVIEW_NEVER_READ if c in d.columns])
    n_rows = len(d)
    if "row_id" in d.columns and "supersedes" in d.columns:
        retired = set(d["supersedes"].dropna().astype(str))
        d = d[~d["row_id"].astype(str).isin(retired)]
    d = d.groupby("trade_id", sort=False).tail(1)                     # latest row per trade
    if ledger is not None:
        d = d[d["ledger"] == ledger]
    counts = {"rows": int(n_rows), "trades": int(len(d))}
    d = d[d["outcome"].isin(["WIN", "LOSS"])]
    counts["win_or_loss"] = int(len(d))
    d = d[d["exec_flags"].map(lambda v: len(_as_list(v)) == 0)]
    counts["clean_execution"] = int(len(d))
    for c in ("signal_t", "exit_t"):
        d[c] = pd.to_datetime(d[c], utc=True).dt.tz_localize(None)
    d = d[d["exit_t"].notna()]
    feats = d["features"].map(_as_dict)
    versions = feats.map(lambda f: f.get("feature_set_version"))
    if feature_set_version is None:
        vs = sorted({v for v in versions if v is not None}, key=str)
        if len(vs) > 1:
            raise ValueError(f"mixed feature_set_version {vs}: pass one")
        feature_set_version = vs[0] if vs else None
    keep = versions.map(lambda v: v == feature_set_version).astype(bool)
    d, feats = d[keep], feats[keep]
    keys = list(feature_keys) if feature_keys is not None else sorted({k for f in feats for k in f if k != "feature_set_version"})
    leak = [k for k in keys if k in REVIEW_OUTCOME_COLS]
    if leak:
        raise ValueError(f"feature keys {leak} name outcome or review columns: refused (look-ahead)")
    fx = pd.DataFrame([{f"f_{k}": f.get(k, np.nan) for k in keys} for f in feats], index=d.index)
    try:
        fx = fx.astype(float)
    except (TypeError, ValueError) as e:
        raise ValueError(f"non-numeric feature value: {e}") from None
    d = pd.concat([d, fx], axis=1)
    cols = list(fx.columns)
    d["win"] = (d["ret"].astype(float) > 0).astype(int)                # recomputed from ret, the spec's definition
    d["ret"] = d["ret"].astype(float)
    d["cluster"] = d["signal_t"].dt.strftime("%Y-%m-%d")
    before = len(d)
    d = d.dropna(subset=cols + ["ret"]).reset_index(drop=True)
    counts.update(feature_set_version=feature_set_version, missing_feature_rows=int(before - len(d)), usable=int(len(d)))
    return d, cols, counts


def add_review_features(df, review, key_col="trade_id", feature_keys=None, feature_set_version=None):
    """Optional: add the Review tab's frozen entry features to an existing trade list (matched on `key_col`) as extra
    `f_` columns. Trades with no label row get NaN (HistGradientBoosting handles NaN; a stricter caller can drop them).
    Returns (df, added_cols)."""
    r, cols, _ = review_frame(review, feature_keys=feature_keys, feature_set_version=feature_set_version)
    out = df.merge(r[["trade_id"] + cols].rename(columns={"trade_id": key_col}), on=key_col, how="left")
    return out, cols


def run_review(labels, ledger, min_train=100, model_factory=None, **kw):
    """M1 on Review tab labels. Research only: any scored run must be pre-registered in Research/ first."""
    d, cols, counts = review_frame(labels, ledger=ledger, **kw)
    res = run(d, "signal_t", "exit_t", cols, "win", "ret", "cluster", min_train, model_factory=model_factory)
    res["review_counts"] = counts
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("which", choices=["etf10", "t91", "review"])
    ap.add_argument("--out", default="~/trading/data/m1")
    ap.add_argument("--labels", help="review: path to journal/review_labels.csv")
    ap.add_argument("--ledger", help="review: which ledger's trades")
    ap.add_argument("--prereg", help="review: path to the Research/ pre-registration note (required)")
    a = ap.parse_args(argv)
    if a.which == "review":
        if not (a.labels and a.ledger and a.prereg and Path(a.prereg).expanduser().is_file()):
            ap.error("review needs --labels, --ledger and --prereg pointing to an existing pre-registration note")
        res = run_review(a.labels, a.ledger)
        res["prereg"] = str(a.prereg)
    elif a.which == "etf10":
        d, cols = load_etf10()
        res = run(d, "signal", "exit", cols, "win", "r1", "signal", 100, "r2", split_col="signal", split_at=pd.Timestamp("2022-01-01"))
    else:
        d, cols = load_t91()
        res = run(d, "close_time", "close_time", cols, "win", "r", "event_ticker", 300, "r2")
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    (out / f"m1_{a.which}.json").write_text(json.dumps(res, indent=1, default=float))
    print(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    sys.exit(main())
