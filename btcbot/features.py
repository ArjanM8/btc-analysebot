import numpy as np
import pandas as pd

from btcbot.collector import TF_MS
from btcbot.resample import resample_closed

FEATURE_COLUMNS = ["ret", "atr_pct", "adx", "ema200_dist", "ema200_slope", "vol_z", "funding"]
WARMUP = 200
DAY_MS = 86_400_000
# Slope of the EMA200 over roughly a day/week/month, depending on the timeframe.
SLOPE_BARS = {"1h": 24, "4h": 6, "1d": 7, "1w": 4}
# Timeframes we build ourselves from closed candles of a smaller timeframe:
# (source, block size in ms, offset in ms). Weeks start on Monday 00:00 UTC.
DERIVED = {"4h": ("1h", 4 * TF_MS["1h"], 0), "1w": ("1d", 7 * DAY_MS, 4 * DAY_MS)}


def _wilder(s: pd.Series, n: int = 14) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def _adx(h: pd.Series, l: pd.Series, c: pd.Series, n: int = 14) -> tuple[pd.Series, pd.Series]:
    """Returns (ATR, ADX) according to Wilder."""
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    up, down = h.diff(), -l.diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    atr = _wilder(tr, n)
    plus_di = 100 * _wilder(pd.Series(plus_dm, index=c.index), n) / atr
    minus_di = 100 * _wilder(pd.Series(minus_dm, index=c.index), n) / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    return atr, _wilder(dx.fillna(0.0), n)


def load_candles(con, tf: str) -> pd.DataFrame:
    """Closed candles for a timeframe; 4h and 1w are built from 1h and 1d respectively."""
    base = DERIVED[tf][0] if tf in DERIVED else tf
    cand = pd.read_sql_query("select ts,o,h,l,c,v from candles where tf=? order by ts", con,
                             params=(base,), index_col="ts")
    if tf in DERIVED:
        _, bucket, offset = DERIVED[tf]
        cand = resample_closed(cand, TF_MS[base], bucket, offset)
    return cand


def build_features(con, tf: str = "1h") -> pd.DataFrame:
    """Feature table per closed candle. Everything is causal: row t only uses data up to and including t."""
    cand = load_candles(con, tf)
    if cand.empty:
        return pd.DataFrame(columns=FEATURE_COLUMNS, index=pd.Index([], name="ts"))
    c, h, l, v = cand["c"], cand["h"], cand["l"], cand["v"]
    atr, adx = _adx(h, l, c)
    ema = c.ewm(span=200, adjust=False).mean()
    vol_std = v.rolling(100).std()
    df = pd.DataFrame({
        "ret": np.log(c / c.shift(1)),
        "atr_pct": atr / c,
        "adx": adx,
        "ema200_dist": c / ema - 1,
        "ema200_slope": ema / ema.shift(SLOPE_BARS[tf]) - 1,
        "vol_z": (v - v.rolling(100).mean()) / vol_std.where(vol_std > 0),
    }, index=cand.index)

    fund = pd.read_sql_query("select ts, rate as funding from funding order by ts", con)
    if fund.empty:
        df["funding"] = 0.0
    else:
        left = df.reset_index()
        merged = pd.merge_asof(left, fund, on="ts", direction="backward")
        df["funding"] = merged["funding"].to_numpy()

    df = df.iloc[WARMUP:].fillna(0.0)  # drop warm-up; unknown funding before the first record = 0
    return df[FEATURE_COLUMNS]
