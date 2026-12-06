import pandas as pd


def resample_closed(cand: pd.DataFrame, src_ms: int, bucket_ms: int, offset_ms: int = 0) -> pd.DataFrame:
    """Merges candles (index = open time in ms, columns o,h,l,c,v) into larger blocks.

    Only complete blocks remain: a block only counts once all its source bars are present, so a
    still-running (or half-started) block is never treated as a closed candle.
    offset_ms shifts the block boundary; for weeks starting Monday 00:00 UTC that is 4 days
    (1 January 1970 was a Thursday, the first Monday fell on day 4).
    """
    cols = ["o", "h", "l", "c", "v"]
    if cand.empty:
        return pd.DataFrame(columns=cols, index=pd.Index([], name="ts", dtype="int64"))
    key = (cand.index.to_numpy() - offset_ms) // bucket_ms * bucket_ms + offset_ms
    g = cand.groupby(key)
    out = g.agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"),
                v=("v", "sum"), n=("c", "size"))
    out = out[out["n"] == bucket_ms // src_ms].drop(columns="n")
    out.index = out.index.astype("int64")
    out.index.name = "ts"
    return out[cols]
