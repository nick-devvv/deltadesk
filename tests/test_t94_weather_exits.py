"""T94 weather exits: cost math, bracket rule, and no look-ahead in the information stop (synthetic data only)."""
import os
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wrds_lab"))
t94 = pytest.importorskip("backtest_t94_weather")

H = t94.H
D = pd.Timestamp("2025-07-10")
START = pd.Timestamp(D).tz_localize("UTC").value + 6 * H       # Chicago Midway local standard midnight = 06:00 UTC


def market(strike_type="between", floor=80, cap=81):
    return SimpleNamespace(rules_primary="max temperature at Chicago (CLIMDW) for Jul 10", strike_type=strike_type,
                           floor_strike=floor, cap_strike=cap)


def weather(obs, mos):
    """obs: [(hours after local midnight, tmpf)]; mos: [(run hours after local midnight, n_x)] for this date."""
    target = pd.Timestamp(D + pd.Timedelta(days=1)).tz_localize("UTC").value
    return {"MDW": {"ov": np.array([START + int(h * H) for h, _ in obs], dtype=np.int64),
                    "ot": np.array([v for _, v in obs], dtype=float),
                    "mf": np.array([target] * len(mos), dtype=np.int64),
                    "mr": np.array([START + int(h * H) for h, _ in mos], dtype=np.int64),
                    "mx": np.array([v for _, v in mos], dtype=float)}}


def test_taker_exit_costs_spread_and_fee():
    P, p = 0.80, 0.60
    c = t94.contracts(P)
    fee = np.ceil(round(0.07 * c * p * (1 - p) * 100, 6)) / 100 / c
    assert t94.taker_exit(P, p, False, 1.0) == pytest.approx((p - 0.01 - fee - P) / P)
    assert t94.taker_exit(P, p, False, 2.0) == pytest.approx((p - 0.02 - 2 * fee - P) / P)
    assert t94.taker_exit(P, 0.005, False, 1.0) == pytest.approx(-1.0)        # proceeds floored at zero


def test_bracket_rule():
    assert t94.side_wins(80, "between", 80, 81) and t94.side_wins(81, "between", 80, 81)
    assert not t94.side_wins(82, "between", 80, 81)
    assert t94.side_wins(72, "greater", 71, None) and not t94.side_wins(71, "greater", 71, None)
    assert t94.side_wins(70, "less", None, 71) and not t94.side_wins(71, "less", None, 71)


def test_obs_trigger_known_only_after_lag():
    w = weather(obs=[(9, 80.0), (14, 83.0)], mos=[])   # 80 is inside 80-81: no trigger until 83
    fill = START + 8 * H
    u, why = t94.info_trigger(market(), D, "yes", fill, START + 30 * H, w)
    assert why == "observation" and u == START + 14 * H + t94.OBS_LAG


def test_mos_run_known_five_hours_after_run():
    w = weather(obs=[], mos=[(0, 85.0)])
    u, why = t94.info_trigger(market(), D, "yes", START - 1 * H, START + 30 * H, w)
    assert why == "mos_run" and u == START + t94.MOS_LAG


def test_no_look_ahead_future_data_does_not_change_earlier_trigger():
    base = weather(obs=[(10, 83.0)], mos=[])
    more = weather(obs=[(10, 83.0), (20, 99.0)], mos=[(15, 60.0)])
    fill, close = START + 2 * H, START + 30 * H
    assert t94.info_trigger(market(), D, "yes", fill, close, base) == \
        t94.info_trigger(market(), D, "yes", fill, close, more)


def test_held_no_triggers_when_expected_high_enters_bracket():
    w = weather(obs=[(10, 80.4)], mos=[])
    u, why = t94.info_trigger(market(), D, "no", START, START + 30 * H, w)
    assert why == "observation"


def test_updates_after_close_are_ignored_and_missing_station_holds():
    w = weather(obs=[(20, 90.0)], mos=[])
    assert t94.info_trigger(market(), D, "yes", START, START + 10 * H, w) == (None, "no_trigger")
    m = market()
    m.rules_primary = float("nan")
    assert t94.info_trigger(m, D, "yes", START, START + 30 * H, w)[1] == "no_station_or_bracket"
