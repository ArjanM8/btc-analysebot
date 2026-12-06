import json
import logging
import os

import pandas as pd

from btcbot.db import connect, init_schema
from btcbot.features import build_features
from btcbot.regimes_rules import atr_percentile, label_rules

log = logging.getLogger("btcbot.compass")

TIMEFRAMES = {"4h": 4, "1d": 24, "1w": 168}   # timeframe -> hours per bar


def trend_of(label: str) -> str:
    return label.split("/")[0]


def trend_streak(labels: pd.Series) -> int:
    """Number of consecutive bars at the end with the same trend (volatility does not count)."""
    trends = labels.map(trend_of).to_numpy()
    n = 0
    for t in trends[::-1]:
        if t != trends[-1]:
            break
        n += 1
    return n


def trend_run_stats(trends: list[str]) -> dict:
    """History of the trend periods (in bars) of a single timeframe.

    - prev_trend / prev_bars: the period right before the running one.
    - mean_bars: mean duration per trend, completed periods only (the running one does not count).
    - next: what historically followed the CURRENT trend (share per follow-up trend), completed periods only.
    """
    runs: list[list] = []
    for i, t in enumerate(trends):
        if i and t == trends[i - 1]:
            runs[-1][1] += 1
        else:
            runs.append([t, 1])
    done = runs[:-1]
    if not done:
        return {"prev_trend": None, "prev_bars": None, "mean_bars": {}, "next": {}}
    lengths: dict[str, list[int]] = {}
    for label, n in done:
        lengths.setdefault(label, []).append(n)
    current = runs[-1][0]
    counts: dict[str, int] = {}
    for i, (label, _) in enumerate(done):
        if label == current:
            nxt = runs[i + 1][0]
            counts[nxt] = counts.get(nxt, 0) + 1
    total = sum(counts.values())
    return {"prev_trend": done[-1][0], "prev_bars": done[-1][1],
            "mean_bars": {t: sum(v) / len(v) for t, v in lengths.items()},
            "next": {t: c / total for t, c in counts.items()}}


def compass_summary(trends: dict[str, str]) -> str:
    s, m, l = trends["4h"], trends["1d"], trends["1w"]
    if s == m == l:
        return f"All timeframes point in the same direction: {s}."
    head = ("Timeframes contradict each other" if {"rising", "falling"} <= {s, m, l}
            else "Timeframes are not aligned")
    if s == m:
        return f"{head}: short and medium term {s} within a {l} weekly trend."
    if m == l:
        return f"{head}: the short term is {s}, while the medium and long term are {m}."
    if s == l:
        return f"{head}: medium term {m} between a {s} short and long term."
    return f"{head}: short term {s}, medium term {m}, long term {l}."


def build_compass(con) -> dict | None:
    """Rules classification (trend x volatility) on separate 4h, 1d and 1w candles.

    Each timeframe is classified on its own candles (EMA200 per timeframe), closed bars only.
    A timeframe with too little history gets None; without all three there is no summary.
    """
    tfs: dict[str, dict | None] = {}
    for tf, hours in TIMEFRAMES.items():
        df = build_features(con, tf)
        if len(df) < 2:
            tfs[tf] = None
            continue
        labels = label_rules(df)
        bars = trend_streak(labels)
        pct = atr_percentile(df).iloc[-1]
        tfs[tf] = {"label": labels.iloc[-1], "trend": trend_of(labels.iloc[-1]), "bars": bars,
                   "duration_hours": bars * hours, "as_of": int(df.index[-1]),
                   "atr_percentile": None if pd.isna(pct) else float(pct),
                   **trend_run_stats(labels.map(trend_of).tolist())}
    if all(v is None for v in tfs.values()):
        return None
    full = all(v is not None for v in tfs.values())
    return {"tfs": tfs,
            "summary": compass_summary({tf: v["trend"] for tf, v in tfs.items()}) if full else None}


def run_compass(con) -> dict | None:
    compass = build_compass(con)
    if compass is None:
        con.execute("delete from meta where k='compass'")
    else:
        con.execute("insert or replace into meta(k,v) values('compass', ?)", (json.dumps(compass),))
    con.commit()
    return compass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    init_schema(con)
    run_compass(con)
    log.info("compass updated")


if __name__ == "__main__":
    main()
