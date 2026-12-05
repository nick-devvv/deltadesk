"""T94: stop-loss, time and information exits on T93's Kalshi weather fills (variants A1-A5), vs hold to settlement.

Pre-registration: TradingVault/Research/2026-12-04-t94-prereg.md (+ numbering correction + addendum A5), all written
before T93 or any T94 variant was scored. Trials: A1 125, A2 126, A3 127, A4 128, A5 129, A5b 130; Bonferroni uses 130.
Bets: T93's filled bets, rebuilt here with T93's exact rules (evening and morning entries pooled, clustered by event);
the research count must equal T93's saved research bets. The held side's trade prices after our fill drive the exits.
  A1  exit at the first later trade with the held side's price <= P - 0.15
  A2  ... <= P - 0.30            A3  ... <= 0.5 x P
  A4  exit at the last trade after our fill at or before close - 2h (none: hold)
  A5  information stop: E(t) = max(highest hourly ASOS reading so far on the event date [local standard time, known
      10 min after the reading], daytime max of the latest GFS MOS run for that date [known 5 h after the run]),
      rounded to a whole degree. At the first new reading or run after our fill at which E says our side loses: rest a
      sell at the held side's last trade price; filled if a trade prints above it within 30 min (maker fee only on
      fee-bearing series), else sell at the next trade (taker). No station or no data: hold (counted).
  A5b amendment (written after A1-A4 were scored, before any A5 result): same as A5, station taken from the series,
      because pre-2026-10 rules name the city, not the CLI code.
Exit costs: taker = trade price - 1 cent spread - taker fee ceil_cent(0.07 x C x p x (1-p)) / C; 2x = 2 cents, 2x fee.
Random exits: each bet sold at a uniformly random later trade before close, taker exit costs, 1,000 draws.
Usage: python3 wrds_lab/backtest_t94_weather.py          research
       T94_WINDOW=sealed python3 ...                      ONCE, only variants that passed research
"""
import json
import math
import os
import re
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t93_kalshi as t93  # noqa: E402  (event_date, price band, NY entry clock)
import kalshi_data as kd  # noqa: E402
import pull_t94_iem as iem  # noqa: E402

WIN = os.environ.get("T94_WINDOW", "research")
OUT = os.path.expanduser("~/trading/data/t94")
TAKER, SPREAD, N_RAND, SEED, TRIALS = 0.07, 0.01, 1000, 94, 130
H, MIN = 3_600_000_000_000, 60_000_000_000
REST, MOS_LAG, OBS_LAG = 30 * MIN, 5 * H, 10 * MIN
VARIANTS = {"A1_minus_15c": 125, "A2_minus_30c": 126, "A3_half_of_entry": 127, "A4_close_minus_2h": 128,
            "A5_information_stop": 129, "A5b_info_stop_series_station": 130}
# Amendment A5b: each series names one fixed location in its rules; its station = the CLI code its newer rules use
SERIES_STATION = {"KXHIGHAUS": "AUS", "KXHIGHCHI": "MDW", "KXHIGHDEN": "DEN", "KXHIGHLAX": "LAX", "KXHIGHMIA": "MIA",
                  "KXHIGHNY": "NYC", "KXHIGHPHIL": "PHL", "KXHIGHTATL": "ATL", "KXHIGHTBOS": "BOS", "KXHIGHTDAL": "DFW",
                  "KXHIGHTDC": "DCA", "KXHIGHTEWR": "EWR", "KXHIGHTHOU": "HOU", "KXHIGHHOU": "HOU", "KXHIGHTLV": "LAS",
                  "KXHIGHTMIN": "MSP", "KXHIGHTNOLA": "MSY", "KXHIGHTOKC": "OKC", "KXHIGHTPHX": "PHX", "KXHIGHTSAN": "SAN",
                  "KXHIGHTSATX": "SAT", "KXHIGHTSDF": "SDF", "KXHIGHTSEA": "SEA", "KXHIGHTSFO": "SFO", "KXHIGHTTTN": "TTN"}
LST = {"AUS": -6, "MDW": -6, "DEN": -7, "LAX": -8, "MIA": -5, "NYC": -5, "PHL": -5, "ATL": -5, "BOS": -5, "DFW": -6,
       "DCA": -5, "EWR": -5, "HOU": -6, "LAS": -8, "MSP": -6, "MSY": -6, "OKC": -6, "PHX": -7, "SAN": -8, "SAT": -6,
       "SDF": -5, "SEA": -8, "SFO": -8, "TTN": -5}


def contracts(P):
    return max(1, math.floor(kd.STAKE / P))


def fee(rate, p, c):
    return np.ceil(np.round(rate * c * p * (1 - p) * 100, 6)) / 100.0 / c


def entry_cost(P, fee_on, mult):
    return P + (mult * fee(kd.MAKER_RATE, P, contracts(P)) if fee_on else 0.0)


def taker_exit(P, p, fee_on, mult):
    """Return per $ for selling at trade price(s) p as a taker (spread + taker fee). Works on arrays."""
    E = entry_cost(P, fee_on, mult)
    proceeds = np.maximum(0.0, p - mult * SPREAD - mult * fee(TAKER, p, contracts(P)))
    return (proceeds - E) / E


def maker_exit(P, p, fee_on, mult):
    E = entry_cost(P, fee_on, mult)
    proceeds = max(0.0, p - (mult * fee(kd.MAKER_RATE, p, contracts(P)) if fee_on else 0.0))
    return (proceeds - E) / E


def load_weather():
    W = {}
    for st in iem.CLI:
        ob, mo = [], []
        for y in iem.YEARS:
            pa, pm = (os.path.join(iem.OUT, f"{k}_K{st}_{y}.csv") for k in ("asos", "mos"))
            if os.path.exists(pa):
                ob.append(pd.read_csv(pa, na_values="M", usecols=["valid", "tmpf"]))
            if os.path.exists(pm):
                mo.append(pd.read_csv(pm, usecols=["runtime", "ftime", "n_x"]))
        if not ob and not mo:
            continue
        o = pd.concat(ob).dropna() if ob else pd.DataFrame(columns=["valid", "tmpf"])
        m = pd.concat(mo) if mo else pd.DataFrame(columns=["runtime", "ftime", "n_x"])
        m["n_x"] = pd.to_numeric(m["n_x"], errors="coerce")
        m = m.dropna(subset=["n_x"])
        m = m[pd.to_datetime(m["ftime"]).dt.hour == 0]
        ov = pd.to_datetime(o["valid"], utc=True).dt.as_unit("ns").astype("int64").to_numpy()
        oo = np.argsort(ov, kind="stable")
        W[st] = {"ov": ov[oo], "ot": o["tmpf"].astype(float).to_numpy()[oo],
                 "mf": pd.to_datetime(m["ftime"], utc=True).dt.as_unit("ns").astype("int64").to_numpy(),
                 "mr": pd.to_datetime(m["runtime"], utc=True).dt.as_unit("ns").astype("int64").to_numpy(),
                 "mx": m["n_x"].astype(float).to_numpy()}
    return W


def side_wins(e, strike_type, floor, cap):
    if strike_type == "between":
        return floor <= e <= cap
    if strike_type == "greater":
        return e > floor
    if strike_type == "less":
        return e < cap
    return None


def info_trigger(m, d, side, fill_n, close_n, W, station=None):
    """First update after the fill at which E(t) says our side loses: (time ns, source) or a reason it can't apply.
    station=None: A5 as written (CLI code in the market's rules text); A5b passes the series' station."""
    if station is None:
        code = re.findall(r"\((CLI[A-Z]{3})\)", m.rules_primary if isinstance(m.rules_primary, str) else "")
        station = code[0][3:] if code else None
    st = station
    if st not in W or st not in LST or m.strike_type not in ("between", "greater", "less"):
        return None, "no_station_or_bracket"
    w = W[st]
    start = pd.Timestamp(d).tz_localize("UTC").value - LST[st] * H
    sel = (w["ov"] >= start) & (w["ov"] < start + 24 * H)
    ups = [(int(t) + OBS_LAG, 0, float(v)) for t, v in zip(w["ov"][sel], w["ot"][sel])]
    target = pd.Timestamp(d + pd.Timedelta(days=1)).tz_localize("UTC").value
    sm = w["mf"] == target
    ups += [(int(t) + MOS_LAG, 1, float(v)) for t, v in zip(w["mr"][sm], w["mx"][sm])]
    if not ups:
        return None, "no_weather_data"
    ups.sort()
    omax, mos = None, None
    for t, kind, v in ups:
        if t >= close_n:
            break
        if kind == 0:
            omax = v if omax is None else max(omax, v)
        else:
            mos = v
        if t <= fill_n:
            continue
        e = max(x for x in (omax, mos) if x is not None)
        win = side_wins(math.floor(e + 0.5), m.strike_type, m.floor_strike, m.cap_strike)
        if win is None:
            return None, "no_station_or_bracket"
        if (side == "yes" and not win) or (side == "no" and win):
            return t, ("observation" if kind == 0 else "mos_run")
    return None, "no_trigger"


def main():
    if WIN == "sealed" and not any(os.path.exists(os.path.join(OUT, f"research_pass_{v}.flag")) for v in VARIANTS):
        raise SystemExit("sealed runs only after a research pass")
    os.makedirs(OUT, exist_ok=True)
    fees = kd.fee_bearing()
    W = load_weather()
    ms = kd.series_markets(lambda s: s.startswith("KXHIGH"))
    ms = ms[(ms["market_type"] == "binary") & ms["result"].isin(["yes", "no"])]
    ev_close = ms.groupby("event_ticker")["close_time"].max().sort_values()
    cut = int(np.floor(0.7 * len(ev_close)))
    keep = set(ev_close.index[:cut] if WIN == "research" else ev_close.index[cut:])
    ms = ms[ms["event_ticker"].isin(keep)]
    rng = np.random.default_rng(SEED)
    rows, rand_sum = [], np.zeros(N_RAND)
    info = {t: {"no_station_or_bracket": 0, "no_weather_data": 0, "no_trigger": 0} for t in ("a5", "a5b")}
    for m in ms.itertuples():
        d = t93.event_date(m.event_ticker)
        if d is None:
            continue
        tp = kd.tape(m.src_series, m.ticker)
        if tp is None:
            continue
        ts, y, n = tp
        tsn = ts.as_unit("ns").asi8
        close_n = m.close_time.value
        fee_on = fees.get(m.src_series, False)
        entries = {"evening": (d - pd.Timedelta(days=1) + pd.Timedelta(hours=20)).tz_localize(t93.NY),
                   "morning": (d + pd.Timedelta(hours=8)).tz_localize(t93.NY)}
        for name, te in entries.items():
            te_n = te.tz_convert("UTC").value
            before = np.flatnonzero(tsn <= te_n)
            if not len(before):
                continue
            yy = float(y[before[-1]])
            if t93.LO <= yy <= t93.HI:
                side, P, px = "yes", yy, y
            elif t93.LO <= 1 - yy <= t93.HI:
                side, P, px = "no", round(1 - yy, 4), n
            else:
                continue
            later = np.flatnonzero((tsn > te_n) & (tsn < close_n))
            through = later[px[later] < P - 1e-9]
            if not len(through):
                continue
            f = int(through[0])
            after = np.arange(f + 1, len(tsn))
            after = after[tsn[after] < close_n]
            won = m.result == side
            hold1, hold2 = kd.maker_ret(P, won, fee_on), kd.maker_ret(P, won, fee_on, 2.0)
            row = {"ticker": m.ticker, "event_ticker": m.event_ticker, "series": m.src_series, "entry": name,
                   "side": side, "price": P, "won": won, "close_time": m.close_time, "hold": hold1, "hold2": hold2}
            for v, thr in (("A1_minus_15c", P - 0.15), ("A2_minus_30c", P - 0.30), ("A3_half_of_entry", 0.5 * P)):
                hit = after[px[after] <= thr + 1e-9]
                if len(hit):
                    j = int(hit[0])
                    row[v], row[v + "_2x"], row[v + "_hit"] = (float(taker_exit(P, px[j], fee_on, 1.0)),
                                                               float(taker_exit(P, px[j], fee_on, 2.0)), True)
                else:
                    row[v], row[v + "_2x"], row[v + "_hit"] = hold1, hold2, False
            cand = after[tsn[after] <= close_n - 2 * H]
            if len(cand):
                j = int(cand[-1])
                row["A4_close_minus_2h"], row["A4_close_minus_2h_2x"] = (float(taker_exit(P, px[j], fee_on, 1.0)),
                                                                         float(taker_exit(P, px[j], fee_on, 2.0)))
                row["A4_close_minus_2h_hit"] = True
            else:
                row["A4_close_minus_2h"], row["A4_close_minus_2h_2x"], row["A4_close_minus_2h_hit"] = hold1, hold2, False
            for v, stn in (("A5_information_stop", None), ("A5b_info_stop_series_station", SERIES_STATION.get(m.src_series, ""))):
                tag = "a5" if v == "A5_information_stop" else "a5b"
                u, why = info_trigger(m, d, side, int(tsn[f]), close_n, W, stn)
                row[v], row[v + "_2x"], row[v + "_hit"] = hold1, hold2, False
                row[tag + "_source"], row[tag + "_exit"] = why, None
                if u is None:
                    info[tag][why] += 1
                    continue
                k = int(np.searchsorted(tsn, u, side="right") - 1)
                ask = float(px[max(k, f)])
                rest = np.flatnonzero((tsn > u) & (tsn <= min(u + REST, close_n - 1)))
                rest = rest[px[rest] > ask + 1e-9]
                if len(rest):
                    r1, r2, how = maker_exit(P, ask, fee_on, 1.0), maker_exit(P, ask, fee_on, 2.0), "resting"
                else:
                    nxt = np.flatnonzero((tsn > u + REST) & (tsn < close_n))
                    if len(nxt):
                        j = int(nxt[0])
                        r1, r2, how = float(taker_exit(P, px[j], fee_on, 1.0)), float(taker_exit(P, px[j], fee_on, 2.0)), "taker"
                    else:
                        r1, r2, how = hold1, hold2, "no_trade_held"
                row[v], row[v + "_2x"] = float(r1), float(r2)
                row[v + "_hit"], row[tag + "_exit"] = how != "no_trade_held", how
            if len(after):
                k = rng.integers(0, len(after), size=N_RAND)
                rand_sum += taker_exit(P, px[after[k]], fee_on, 1.0)
            else:
                rand_sum += hold1
            rows.append(row)
    b = pd.DataFrame(rows).sort_values("close_time").reset_index(drop=True)
    rnd = rand_sum / len(b)
    res = {"window": WIN, "bets": int(len(b)), "events": int(b["event_ticker"].nunique()),
           "by_entry": b["entry"].value_counts().to_dict(), "hold_mean": float(b["hold"].mean()),
           "random_exit_p50": float(np.quantile(rnd, 0.5)), "random_exit_p90": float(np.quantile(rnd, 0.9)),
           "bonferroni_trials": TRIALS, "variants": {}}
    if WIN == "research":
        t93n = sum(len(pd.read_parquet(os.path.join(t93.OUT, f"t93_research_{e}_bets.parquet"))) for e in ("evening", "morning"))
        res["matches_t93_research_bets"] = bool(t93n == len(b))
        res["t93_research_bets"] = int(t93n)
    for v, trial in VARIANTS.items():
        if WIN == "sealed" and not os.path.exists(os.path.join(OUT, f"research_pass_{v}.flag")):
            continue
        dv = (b[v] - b["hold"]).to_numpy()
        d2 = (b[v + "_2x"] - b["hold2"]).to_numpy()
        lo, hi, sd = kd.cluster_boot(dv, b["event_ticker"].values, 0.95, SEED)
        lo90, hi90, _ = kd.cluster_boot(dv, b["event_ticker"].values, 0.90, SEED)
        mean = float(dv.mean())
        tt = mean / sd if sd > 0 else 0.0
        p = float(2 * (1 - 0.5 * (1 + math.erf(abs(tt) / math.sqrt(2)))))
        thirds = [float(x.mean()) for x in np.array_split(dv, 3)]
        s = {"trial": trial, "exits_taken": int(b[v + "_hit"].sum()), "mean_ret": float(b[v].mean()),
             "improvement_vs_hold": mean, "improvement_2x": float(d2.mean()), "ci95": [lo, hi], "ci90": [lo90, hi90],
             "t": tt, "p": p, "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3), "thirds": thirds,
             "exited_bets_would_have_won": float(b.loc[b[v + "_hit"], "won"].mean()) if b[v + "_hit"].any() else None}
        if WIN == "research":
            chk = {"1_improvement_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_exit_p90": s["mean_ret"] > res["random_exit_p90"],
                   "3_improvement_pos_at_2x": s["improvement_2x"] > 0, "4_two_of_three_thirds": sum(x > 0 for x in thirds) >= 2}
        else:
            chk = {"s1_improvement_pos_1x_2x": mean > 0 and s["improvement_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
                   "s3_beats_random_exit_p90": s["mean_ret"] > res["random_exit_p90"]}
        s["checks"], s["pass"] = chk, all(chk.values())
        res["variants"][v] = s
        if WIN == "research" and s["pass"]:
            open(os.path.join(OUT, f"research_pass_{v}.flag"), "w").write("research passed\n")
    for tag in ("a5", "a5b"):
        fired = b[tag + "_exit"].notna()
        res[tag + "_info"] = {"not_applicable": info[tag], "exits": b[tag + "_exit"].value_counts().to_dict(),
                              "trigger_source": b.loc[fired, tag + "_source"].value_counts().to_dict(),
                              "triggered_bets_hold_won": float(b.loc[fired, "won"].mean()) if fired.any() else None,
                              "series_without_station": b.loc[b[tag + "_source"] == "no_station_or_bracket", "series"].value_counts().to_dict()}
    b.to_parquet(os.path.join(OUT, f"t94_{WIN}_bets.parquet"), index=False)
    json.dump(res, open(os.path.join(OUT, f"t94_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
