import numpy as np
import pandas as pd

MIN_HISTORY = 100  # bars of history before the volatility percentile counts as reliable
CALM_BELOW, WILD_ABOVE = 0.33, 0.66


def atr_percentile(df: pd.DataFrame) -> pd.Series:
    """Expanding percentile of atr_pct (past data up to and including t only); NaN until there is enough history."""
    return df["atr_pct"].expanding(min_periods=MIN_HISTORY).rank(pct=True)


def confirm_states(raw: list[str], bars: int = 2) -> list[str]:
    """Hysteresis: a state only changes once the new state has occurred `bars` bars in a row.

    Causal: the result at position t depends only on raw[:t+1]. The switch lands on the bar that
    completes the confirmation, not retroactively on the first bar of the new state.
    """
    out: list[str] = []
    cur = None
    for i, r in enumerate(raw):
        if cur is None:
            cur = r
        elif r != cur and i + 1 >= bars and all(x == r for x in raw[i - bars + 1:i + 1]):
            cur = r
        out.append(cur)
    return out


def label_rules(df: pd.DataFrame, confirm: int = 1, trend_confirm: int = 1) -> pd.Series:
    """Route A: trend x volatility, e.g. "rising/calm". Row t only uses data up to and including t.

    confirm > 1 stabilises the volatility label (see confirm_states).
    trend_confirm > 1 does the same for the trend, at the price that a trend break only becomes
    visible after trend_confirm closed bars. Off by default.
    """
    up = (df["ema200_dist"] > 0) & (df["ema200_slope"] > 0)
    down = (df["ema200_dist"] < 0) & (df["ema200_slope"] < 0)
    trend = confirm_states(list(np.select([up, down], ["rising", "falling"], default="sideways")),
                           trend_confirm)

    rank = atr_percentile(df)
    raw_vol = np.select([rank < CALM_BELOW, rank > WILD_ABOVE], ["calm", "wild"], default="normal")
    vol = confirm_states(list(raw_vol), confirm)
    return pd.Series([f"{t}/{v}" for t, v in zip(trend, vol)], index=df.index, name="rules")
