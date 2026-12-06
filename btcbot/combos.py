"""Composite patterns (several conditions at once) for the out-of-sample check.

Everything is causal: every value on hourly bar t only uses closed candles up to and including t,
rolling windows ending at t, and median durations of already completed periods.
"""
import numpy as np
import pandas as pd

from btcbot.features import build_features, load_candles
from btcbot.regimes_rules import label_rules
from btcbot.transitions import trend_labels

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
FUNDING_WINDOW = 270         # 90 days x 3 funding records per day
EXHAUST_FACTOR = 2.0         # trend counts as 'overextended' beyond 2x the median duration
EXHAUST_MIN_RUNS = 20        # minimum number of completed periods before a median counts

COMBO_NAMES = [
    "Short squeeze setup", "Long crowding", "Panic bottom", "Quiet breakout",
    "Dip in bull market (4h)", "Dip in bull market (Regime A)",
    "Rally in bear market (4h)", "Rally in bear market (Regime A)",
    "Overextended rise", "Overextended fall",
]


def funding_percentile_hourly(fund: pd.Series, hourly_index: pd.Index, window: int = FUNDING_WINDOW) -> pd.Series:
    """Percentile of the latest known funding record relative to the preceding `window` records (incl. itself).

    NaN until there is a full window of history. An hourly bar only sees the latest record
    that existed at or before its open time.
    """
    pct = fund.rolling(window, min_periods=window).rank(pct=True)
    left = pd.DataFrame({"ts": hourly_index.to_numpy()})
    right = pd.DataFrame({"ts": pct.index.to_numpy(), "p": pct.to_numpy()}).sort_values("ts")
    merged = pd.merge_asof(left, right, on="ts", direction="backward")
    return pd.Series(merged["p"].to_numpy(), index=hourly_index)


def volume_ratio(vol: pd.Series) -> pd.Series:
    """Volume of the last 24 hours divided by the average 24-hour volume of the 20 days before that.

    The baseline ends 24 hours before now, so a volume spike does not inflate its own comparison base.
    """
    base = vol.rolling(480).mean().shift(24) * 24
    return vol.rolling(24).sum() / base


def return_24h(close: pd.Series) -> pd.Series:
    return close / close.shift(24) - 1


def closed_tf_trend_on_hourly(tf_trend: pd.Series, bucket_ms: int, hourly_index: pd.Index) -> pd.Series:
    """Trend of a higher timeframe (index = open time of the bar), as an hourly bar knows it.

    A bar is only known at its close (open + bucket). The decision moment of an hourly bar is
    its own close (open + 1 hour), so a still-running 4h or weekly block is never used.
    """
    left = pd.DataFrame({"t": hourly_index.to_numpy() + HOUR_MS})
    right = pd.DataFrame({"t": tf_trend.index.to_numpy() + bucket_ms, "v": tf_trend.to_numpy()}).sort_values("t")
    merged = pd.merge_asof(left, right, on="t", direction="backward")
    return pd.Series(merged["v"].to_numpy(), index=hourly_index)


def run_exhaustion(trend: pd.Series, factor: float = EXHAUST_FACTOR,
                   min_runs: int = EXHAUST_MIN_RUNS) -> tuple[pd.Series, pd.Series]:
    """Masks (rising, falling) for bars on which the running trend lasts longer than factor x the median.

    The median only comes from COMPLETED earlier periods of the same trend, in hourly bars.
    A median only counts from `min_runs` completed periods.
    """
    vals = trend.to_numpy()
    n = len(vals)
    up, down = np.zeros(n, bool), np.zeros(n, bool)
    done: dict[str, list[int]] = {}
    i = 0
    while i < n:
        j = i
        while j < n and vals[j] == vals[i]:
            j += 1
        label = vals[i]
        if isinstance(label, str):
            prior = done.get(label, [])
            if label in ("rising", "falling") and len(prior) >= min_runs:
                first_bar = int(np.floor(factor * np.median(prior))) + 1   # first bar with k > factor x median
                if first_bar <= j - i:
                    (up if label == "rising" else down)[i + first_bar - 1:j] = True
            done.setdefault(label, []).append(j - i)
        i = j
    return pd.Series(up, index=trend.index), pd.Series(down, index=trend.index)


def build_combo_masks(rules: pd.Series, fund_pct: pd.Series, ret24: pd.Series, volratio: pd.Series,
                      trend4h: pd.Series, trend1w: pd.Series,
                      exh_up: pd.Series, exh_down: pd.Series) -> dict[str, pd.Series]:
    """The ten composite hypotheses as boolean masks. Missing data (NaN) counts as false."""
    trend_a = rules.str.split("/").str[0]
    prev = rules.shift(1)
    masks = {
        "Short squeeze setup": (trend_a == "falling") & (fund_pct <= 0.10),
        "Long crowding": (trend_a == "rising") & (fund_pct >= 0.90),
        "Panic bottom": (rules == "falling/wild") & (ret24 < -0.03) & (volratio >= 2.0),
        "Quiet breakout": (prev == "sideways/calm") & (trend_a == "rising") & (volratio > 1.5),
        "Dip in bull market (4h)": (trend1w == "rising") & (trend4h == "falling"),
        "Dip in bull market (Regime A)": (trend1w == "rising") & (trend_a == "falling"),
        "Rally in bear market (4h)": (trend1w == "falling") & (trend4h == "rising"),
        "Rally in bear market (Regime A)": (trend1w == "falling") & (trend_a == "rising"),
        "Overextended rise": exh_up,
        "Overextended fall": exh_down,
    }
    return {name: masks[name].fillna(False).astype(bool) for name in COMBO_NAMES}


def _tf_trend_on_hourly(con, tf: str, bucket_ms: int, hourly_index: pd.Index) -> pd.Series:
    df = build_features(con, tf)
    if df.empty:
        return pd.Series(np.nan, index=hourly_index, dtype=object)
    trend = trend_labels(label_rules(df))
    return closed_tf_trend_on_hourly(trend, bucket_ms, hourly_index)


def funding_rate_hourly(fund: pd.Series, hourly_index: pd.Index) -> pd.Series:
    """The latest known funding record per hourly bar (raw value, as funding_percentile_hourly gives the percentile)."""
    left = pd.DataFrame({"ts": hourly_index.to_numpy()})
    right = pd.DataFrame({"ts": fund.index.to_numpy(), "r": fund.to_numpy()}).sort_values("ts")
    merged = pd.merge_asof(left, right, on="ts", direction="backward")
    return pd.Series(merged["r"].to_numpy(), index=hourly_index)


def combo_signals_from_db(con, rules: pd.Series) -> dict[str, pd.Series]:
    """The raw signals behind the composite patterns, aligned to the hourly bars of `rules`."""
    idx = rules.index
    cand = load_candles(con, "1h")
    fund = pd.read_sql_query("select ts, rate from funding order by ts", con, index_col="ts")["rate"]
    nan = pd.Series(np.nan, index=idx)
    exh_up, exh_down = run_exhaustion(trend_labels(rules))
    return {
        "volratio": volume_ratio(cand["v"]).reindex(idx),    # compute on the full history first, then align
        "ret24": return_24h(cand["c"]).reindex(idx),
        "fund_pct": funding_percentile_hourly(fund, idx) if len(fund) else nan,
        "funding": funding_rate_hourly(fund, idx) if len(fund) else nan,
        "trend4h": _tf_trend_on_hourly(con, "4h", 4 * HOUR_MS, idx),
        "trend1w": _tf_trend_on_hourly(con, "1w", 7 * DAY_MS, idx),
        "exh_up": exh_up, "exh_down": exh_down,
    }


def masks_from_signals(rules: pd.Series, s: dict[str, pd.Series]) -> dict[str, pd.Series]:
    return build_combo_masks(rules, s["fund_pct"], s["ret24"], s["volratio"], s["trend4h"], s["trend1w"],
                             s["exh_up"], s["exh_down"])


def combo_masks_from_db(con, rules: pd.Series) -> dict[str, pd.Series]:
    """Builds the masks from the database for the hourly bars on which `rules` (regime A) was computed."""
    return masks_from_signals(rules, combo_signals_from_db(con, rules))
