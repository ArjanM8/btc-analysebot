import numpy as np
import pandas as pd
import pytest

from btcbot.combos import (
    COMBO_NAMES, build_combo_masks, closed_tf_trend_on_hourly, funding_percentile_hourly,
    return_24h, run_exhaustion, volume_ratio,
)
from btcbot.patterns import combo_table

HOUR = 3_600_000


def hidx(n, start=0):
    return pd.Index(start + np.arange(n) * HOUR, name="ts")


# ---------- funding-percentiel ----------
def funding_records(values):
    return pd.Series(values, index=pd.Index(np.arange(len(values)) * 8 * HOUR, name="ts"), dtype=float)


def test_funding_percentile_needs_a_full_window_and_ranks_the_latest_value():
    fund = funding_records(np.arange(300))                     # always higher: the last one is always the highest
    idx = hidx(300 * 8)
    p = funding_percentile_hourly(fund, idx, window=270)
    assert p.iloc[:269 * 8].isna().all()                       # no 270 records of history yet
    assert p.iloc[-1] == 1.0
    low = funding_records(list(np.arange(1, 300)) + [-5.0])    # the last record is the lowest
    assert funding_percentile_hourly(low, hidx(300 * 8), window=270).iloc[-1] == pytest.approx(1 / 270)


def test_funding_percentile_uses_the_latest_known_record_only():
    fund = funding_records(np.arange(300))
    idx = hidx(300 * 8)
    p = funding_percentile_hourly(fund, idx, window=270)
    k = 280
    # hours between record 280 and 281 use record 280, never the still unknown record 281
    assert (p.loc[k * 8 * HOUR:(k * 8 + 7) * HOUR] == p.loc[k * 8 * HOUR]).all()


def test_funding_percentile_is_causal():
    rng = np.random.default_rng(1)
    vals = rng.normal(size=320)
    full = funding_percentile_hourly(funding_records(vals), hidx(320 * 8), window=270)
    part = funding_percentile_hourly(funding_records(vals[:300]), hidx(300 * 8), window=270)
    pd.testing.assert_series_equal(full.iloc[:300 * 8], part, check_names=False)


# ---------- volume en rendement ----------
def test_volume_ratio_compares_last_24h_to_the_20_day_mean_before_it():
    vol = pd.Series([10.0] * 600 + [30.0] * 24, index=hidx(624))
    r = volume_ratio(vol)
    assert r.iloc[-1] == pytest.approx(3.0)
    assert r.iloc[:503].isna().all()                            # needs 480 + 24 hours of history


def test_volume_ratio_excludes_the_current_day_from_its_own_baseline():
    vol = pd.Series([10.0] * 600 + [1000.0] * 24, index=hidx(624))
    assert volume_ratio(vol).iloc[-1] == pytest.approx(100.0)   # baseline stays 10, not inflated by the spike


def test_return_24h_is_a_trailing_return():
    close = pd.Series(np.linspace(100, 200, 100), index=hidx(100))
    r = return_24h(close)
    assert r.iloc[:24].isna().all() and r.iloc[30] == pytest.approx(close.iloc[30] / close.iloc[6] - 1)


# ---------- higher timeframe without look-ahead ----------
def test_higher_timeframe_trend_is_only_visible_after_its_bar_has_closed():
    tf = pd.Series(["falling", "rising"], index=pd.Index([0, 4 * HOUR], name="ts"))
    out = closed_tf_trend_on_hourly(tf, 4 * HOUR, hidx(10))
    assert out.iloc[:3].isna().all()                  # hours 0,1,2 close at 3h at the latest: 4h block still open
    assert out.iloc[3] == "falling"                    # hour 3 closes at 4h, together with the block
    assert out.iloc[6] == "falling"                    # second block (4-8h) is only complete at hour 7
    assert out.iloc[7] == "rising"


# ---------- duur-uitputting ----------
def runs_series(spec):
    labels = [l for l, n in spec for _ in range(n)]
    return pd.Series(labels, index=hidx(len(labels)))


def test_exhaustion_flags_bars_beyond_twice_the_median_of_earlier_runs_only():
    s = runs_series([("rising", 10), ("falling", 5)] * 4 + [("rising", 50)])
    up, down = run_exhaustion(s, factor=2.0, min_runs=3)
    last_start = 60
    assert up.iloc[:last_start + 20].sum() == 0                 # eerdere runs: te weinig historie of te kort
    assert up.iloc[last_start + 20:].all() and up.iloc[last_start + 20:].sum() == 30   # bars 21 through 50
    assert not down.any()


def test_exhaustion_needs_minimum_number_of_completed_runs():
    s = runs_series([("rising", 10), ("falling", 5)] * 2 + [("rising", 50)])
    up, _ = run_exhaustion(s, factor=2.0, min_runs=3)
    assert not up.any()


def test_exhaustion_is_causal():
    s = runs_series([("rising", 10), ("falling", 5), ("rising", 12), ("falling", 6)] * 3 + [("rising", 80)])
    full_up, full_down = run_exhaustion(s, factor=2.0, min_runs=3)
    cut = 100
    part_up, part_down = run_exhaustion(s.iloc[:cut], factor=2.0, min_runs=3)
    assert (full_up.iloc[:cut].to_numpy() == part_up.to_numpy()).all()
    assert (full_down.iloc[:cut].to_numpy() == part_down.to_numpy()).all()


# ---------- the composite masks ----------
def signals(**cols):
    n = len(next(iter(cols.values())))
    base = {"rules": ["sideways/normal"] * n, "fund_pct": [0.5] * n, "ret24": [0.0] * n,
            "volratio": [1.0] * n, "trend4h": ["sideways"] * n, "trend1w": ["sideways"] * n,
            "exh_up": [False] * n, "exh_down": [False] * n}
    base.update(cols)
    idx = hidx(n)
    return {k: pd.Series(v, index=idx) for k, v in base.items()}


def masks_for(**cols):
    s = signals(**cols)
    return build_combo_masks(s["rules"], s["fund_pct"], s["ret24"], s["volratio"],
                             s["trend4h"], s["trend1w"], s["exh_up"], s["exh_down"])


def test_all_ten_patterns_exist():
    assert len(COMBO_NAMES) == 10 and set(masks_for(rules=["falling/calm"])) == set(COMBO_NAMES)


def test_short_squeeze_needs_falling_trend_and_bottom_decile_funding():
    m = masks_for(rules=["falling/calm", "falling/calm", "rising/calm"], fund_pct=[0.10, 0.11, 0.05])
    assert m["Short squeeze setup"].tolist() == [True, False, False]


def test_long_crowding_needs_rising_trend_and_top_decile_funding():
    m = masks_for(rules=["rising/normal", "rising/normal", "falling/normal"], fund_pct=[0.90, 0.89, 0.95])
    assert m["Long crowding"].tolist() == [True, False, False]


def test_missing_funding_history_never_triggers_a_funding_pattern():
    m = masks_for(rules=["falling/calm"], fund_pct=[np.nan])
    assert not m["Short squeeze setup"].any()


def test_panic_bottom_needs_all_three_conditions():
    m = masks_for(rules=["falling/wild"] * 4, ret24=[-0.04, -0.02, -0.04, -0.04], volratio=[2.0, 2.5, 1.9, 2.0])
    m2 = masks_for(rules=["falling/wild", "falling/normal"], ret24=[-0.04, -0.04], volratio=[2.0, 2.0])
    assert m["Panic bottom"].tolist() == [True, False, False, True]
    assert m2["Panic bottom"].tolist() == [True, False]


def test_quiet_breakout_fires_only_on_the_transition_bar_with_volume():
    rules = ["sideways/calm", "rising/calm", "rising/calm", "sideways/calm", "rising/normal"]
    m = masks_for(rules=rules, volratio=[1.0, 1.6, 2.0, 1.0, 1.4])
    assert m["Quiet breakout"].tolist() == [False, True, False, False, False]   # last one: volume too low


def test_quiet_breakout_requires_the_previous_regime_to_be_sideways_quiet():
    m = masks_for(rules=["sideways/normal", "rising/calm"], volratio=[1.0, 2.0])
    assert not m["Quiet breakout"].any()


def test_multi_timeframe_tension_patterns():
    m = masks_for(rules=["falling/calm", "rising/calm", "falling/calm", "rising/calm"],
                  trend1w=["rising", "falling", "rising", "falling"],
                  trend4h=["falling", "rising", "rising", "falling"])
    assert m["Dip in bull market (4h)"].tolist() == [True, False, False, False]
    assert m["Dip in bull market (Regime A)"].tolist() == [True, False, True, False]
    assert m["Rally in bear market (4h)"].tolist() == [False, True, False, False]
    assert m["Rally in bear market (Regime A)"].tolist() == [False, True, False, True]


def test_overextended_trend_patterns_pass_through_the_exhaustion_flags():
    m = masks_for(rules=["rising/calm"] * 3, exh_up=[False, True, True], exh_down=[True, False, False])
    assert m["Overextended rise"].tolist() == [False, True, True]
    assert m["Overextended fall"].tolist() == [True, False, False]


# ---------- check table for the composite patterns ----------
def test_combo_table_tests_only_the_1d_and_7d_horizons_with_kind_combo():
    idx = hidx(400)
    fwd = pd.DataFrame({"1u": 0.0, "1d": 0.01, "7d": 0.02}, index=idx)
    masks = {"A": pd.Series(True, index=idx), "B": pd.Series(False, index=idx)}
    t = combo_table(masks, fwd, split_ts=int(idx[200]), min_n=30, embargo_ms=0,
                    horizon_bars={"1u": 1, "1d": 24, "7d": 168})
    assert set(t["kind"]) == {"combo"} and set(t["horizon"]) == {"1d", "7d"} and len(t) == 4
    a = t[t["label"] == "A"]
    assert (a["n_train"] > 0).all()
    assert t[t["label"] == "B"]["holds"].isna().all()           # nooit voorgekomen: te weinig data
