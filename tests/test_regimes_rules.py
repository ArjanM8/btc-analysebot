import numpy as np
import pandas as pd

from btcbot.regimes_rules import atr_percentile, confirm_states, label_rules


def frame(n=300, dist=0.05, slope=0.01, atr=None):
    atr = np.linspace(0.01, 0.04, n) if atr is None else atr
    return pd.DataFrame({"atr_pct": atr, "ema200_dist": dist, "ema200_slope": slope},
                        index=pd.Index(np.arange(n) * 3_600_000, name="ts"))


def test_label_values_rising_calm():
    atr = np.linspace(0.01, 0.04, 300)
    atr[-1] = 0.005  # the last bar is calmer than everything before it
    assert label_rules(frame(atr=atr)).iloc[-1] == "rising/calm"


def test_label_values_falling_wild():
    atr = np.linspace(0.01, 0.04, 300)
    atr[-1] = 0.09
    assert label_rules(frame(dist=-0.05, slope=-0.01, atr=atr)).iloc[-1] == "falling/wild"


def test_zijwaarts_on_mixed_signs():
    assert label_rules(frame(dist=0.05, slope=-0.01)).iloc[-1].startswith("sideways/")


def test_label_stable_when_future_added():
    rng = np.random.default_rng(3)
    atr = rng.uniform(0.005, 0.05, 400)
    full = label_rules(frame(400, atr=atr))
    part = label_rules(frame(300, atr=atr[:300]))
    assert (full.iloc[:300].to_numpy() == part.to_numpy()).all()


def test_confirm_states_ignores_a_single_bar_spike():
    assert confirm_states(list("NNNWNN"), 2) == list("NNNNNN")


def test_confirm_states_switches_on_the_second_consecutive_bar():
    assert confirm_states(list("NNWWW"), 2) == list("NNNWW")   # switches on the confirming bar, not earlier


def test_confirm_states_alternating_noise_never_switches():
    assert confirm_states(list("NWNWNW"), 2) == list("NNNNNN")


def test_confirm_states_with_one_bar_is_the_identity():
    raw = list("NWWNWN")
    assert confirm_states(raw, 1) == raw


def test_confirm_states_is_causal():
    raw = list("NNWNWWNNWWWN")
    full = confirm_states(raw, 2)
    for cut in range(1, len(raw)):
        assert confirm_states(raw[:cut], 2) == full[:cut]


def noisy_vol_frame(n=600, seed=4):
    rng = np.random.default_rng(seed)
    atr = 0.02 + rng.normal(0, 0.003, n)   # percentile hovers around the thresholds: lots of noise
    return frame(n, atr=atr)


def test_confirmation_removes_volatility_flicker_but_not_trend_breaks():
    df = noisy_vol_frame()
    df["ema200_dist"] = np.where(np.arange(len(df)) % 150 < 75, 0.05, -0.05)   # real trend breaks
    df["ema200_slope"] = df["ema200_dist"] / 5
    raw, calm = label_rules(df, confirm=1), label_rules(df, confirm=2)
    changes = lambda s: int((s.str.split("/").str[1] != s.str.split("/").str[1].shift()).sum())
    assert changes(calm) < changes(raw)
    assert (raw.str.split("/").str[0] == calm.str.split("/").str[0]).all()   # trend ongewijzigd, direct zichtbaar


def mixed_signal_frame(n=400):
    """Price above the EMA200 with a slope that flips sign every few hours: lots of 'sideways' noise."""
    f = frame(n, atr=np.linspace(0.01, 0.04, n))
    f["ema200_dist"] = 0.03
    f["ema200_slope"] = np.where(np.arange(n) % 6 < 3, 0.01, -0.01)
    return f


def test_trend_confirmation_removes_trend_flicker_but_leaves_volatility_alone():
    df = mixed_signal_frame()
    raw = label_rules(df)
    calm = label_rules(df, trend_confirm=6)
    trend = lambda s: s.str.split("/").str[0]
    flips = lambda s: int((s != s.shift()).sum())
    assert flips(trend(calm)) < flips(trend(raw))
    assert (raw.str.split("/").str[1] == calm.str.split("/").str[1]).all()   # volatiliteit onaangeraakt


def test_trend_confirmation_delays_a_real_break_by_exactly_the_confirmation_window():
    df = frame(300, dist=0.05, slope=0.01, atr=np.linspace(0.01, 0.04, 300))
    df.loc[df.index[200:], ["ema200_dist", "ema200_slope"]] = [-0.05, -0.01]   # real trend break at bar 200
    calm = label_rules(df, trend_confirm=4).str.split("/").str[0].tolist()
    assert calm[199] == "rising" and calm[202] == "rising"   # confirmation in progress
    assert calm[203] == "falling"                                 # 4th bar of the new trend: switched


def test_trend_confirmation_is_causal():
    df = mixed_signal_frame(500)
    full = label_rules(df, confirm=2, trend_confirm=6)
    part = label_rules(df.iloc[:333], confirm=2, trend_confirm=6)
    assert (full.iloc[:333].to_numpy() == part.to_numpy()).all()


def test_trend_confirm_defaults_to_off():
    df = mixed_signal_frame()
    assert (label_rules(df) == label_rules(df, trend_confirm=1)).all()


def test_confirmation_label_is_stable_when_future_added():
    df = noisy_vol_frame(500)
    full = label_rules(df, confirm=2)
    part = label_rules(df.iloc[:420], confirm=2)
    assert (full.iloc[:420].to_numpy() == part.to_numpy()).all()


def test_default_stays_unfiltered_so_other_timeframes_keep_their_meaning():
    df = noisy_vol_frame()
    assert (label_rules(df) == label_rules(df, confirm=1)).all()


def test_atr_percentile_is_expanding_and_matches_label():
    atr = np.linspace(0.01, 0.04, 300)
    atr[-1] = 0.005
    df = frame(atr=atr)
    p = atr_percentile(df)
    assert p.iloc[:99].isna().all()                       # te weinig historie
    assert p.iloc[-1] == 1 / 300                          # lowest of everything before it
    assert label_rules(df).iloc[-1].endswith("/calm")   # the same percentile drives the label


def test_early_rows_are_normaal_not_extreme():
    # too little history for a reliable percentile
    assert label_rules(frame()).iloc[0].endswith("/normal")
