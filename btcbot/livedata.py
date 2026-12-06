"""Light read helpers on the database, shared by the monitor and the Telegram bot (no heavy imports)."""
import json

from btcbot.collector import TF_MS, missing_ranges

DAY_MS = 86_400_000


def meta(con, key: str):
    row = con.execute("select v from meta where k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def latest_price(con) -> float | None:
    """Latest price: the newest 1m candle, otherwise the newest hourly candle."""
    for tf in ("1m", "1h"):
        row = con.execute("select c from candles where tf=? order by ts desc limit 1", (tf,)).fetchone()
        if row:
            return float(row[0])
    return None


def gaps_24h(con, now_ms: int) -> int | None:
    """Missing 1m candles in the last 24 hours; None without 1m data."""
    if con.execute("select 1 from candles where tf='1m' limit 1").fetchone() is None:
        return None
    step = TF_MS["1m"]
    return sum((b - a) // step + 1 for a, b in missing_ranges(con, "1m", now_ms - DAY_MS, now_ms))


def last_close_ts(con, tf: str) -> int | None:
    row = con.execute("select max(ts) from candles where tf=?", (tf,)).fetchone()
    return None if row[0] is None else int(row[0]) + TF_MS[tf]
