import logging
import time
from datetime import datetime, timezone

log = logging.getLogger("btcbot.collector")

BASE = "https://api.binance.com"
FAPI = "https://fapi.binance.com"
FNG_URL = "https://api.alternative.me/fng/"
SYMBOL = "BTCUSDT"
TF_MS = {"1m": 60_000, "5m": 300_000, "1h": 3_600_000, "1d": 86_400_000}
LIMIT = 1000
PAUSE_S = 0.3
MAX_RETRIES = 8


def fetch_klines(session, tf: str, start_ms: int, end_ms: int) -> list[list]:
    params = {"symbol": SYMBOL, "interval": tf, "startTime": start_ms,
              "endTime": end_ms, "limit": LIMIT}
    for _ in range(MAX_RETRIES):
        r = session.get(f"{BASE}/api/v3/klines", params=params, timeout=20)
        if r.status_code in (429, 418):
            wait = float(r.headers.get("Retry-After", 5))
            log.warning("rate limit (%s), waiting %ss", r.status_code, wait)
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Binance keeps rate limiting")


def store_closed_candles(con, tf: str, rows: list[list], now_ms: int) -> int:
    """Stores closed candles only (close time <= now_ms); returns the number of new ones."""
    closed = [(tf, int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
              for r in rows if int(r[6]) <= now_ms]
    before = con.total_changes
    con.executemany("insert or ignore into candles(tf,ts,o,h,l,c,v) values(?,?,?,?,?,?,?)", closed)
    con.commit()
    return con.total_changes - before


def missing_ranges(con, tf: str, start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    """Missing bar timestamps in [start_ms, end_ms), as contiguous (first, last) pairs."""
    step = TF_MS[tf]
    first = -(-start_ms // step) * step  # round up to a bar boundary
    if first >= end_ms:
        return []
    out: list[tuple[int, int]] = []
    expected = first
    cur = con.execute("select ts from candles where tf=? and ts>=? and ts<? order by ts",
                      (tf, first, end_ms))
    for (ts,) in cur:
        if ts > expected:
            out.append((expected, ts - step))
        expected = ts + step
    if expected < end_ms:
        out.append((expected, ((end_ms - 1 - first) // step) * step + first))
    return out


def backfill_candles(con, session, tf: str, start_ms: int, now_ms: int) -> int:
    step = TF_MS[tf]
    total = 0
    for a, b in missing_ranges(con, tf, start_ms, now_ms):
        cursor = a
        while cursor <= b:
            rows = fetch_klines(session, tf, cursor, b + step - 1)
            if rows:
                total += store_closed_candles(con, tf, rows, now_ms)
                cursor = int(rows[-1][0]) + step
            else:
                cursor += LIMIT * step  # the source has nothing here: skip ahead, do not loop forever
            time.sleep(PAUSE_S)
    return total


def _get_json(session, url: str, params: dict | None = None):
    r = session.get(url, params=params, timeout=20)
    r.raise_for_status()
    return r.json()


def fetch_funding(session, start_ms: int) -> list[dict]:
    data = _get_json(session, f"{FAPI}/fapi/v1/fundingRate",
                     {"symbol": SYMBOL, "startTime": start_ms, "limit": LIMIT})
    return [{"ts": int(d["fundingTime"]), "rate": float(d["fundingRate"])} for d in data]


def fetch_fng(session) -> list[dict]:
    data = _get_json(session, FNG_URL, {"limit": 0})["data"]
    out = []
    for d in data:
        day = datetime.fromtimestamp(int(d["timestamp"]), tz=timezone.utc).strftime("%Y-%m-%d")
        out.append({"day": day, "value": int(d["value"]), "label": d["value_classification"]})
    return out


def fetch_oi(session) -> dict:
    """Current open interest; the source has no long history, so exactly one request."""
    d = _get_json(session, f"{FAPI}/fapi/v1/openInterest", {"symbol": SYMBOL})
    return {"ts": int(d["time"]), "oi_btc": float(d["openInterest"]), "oi_usd": None}


def _insert(con, sql: str, rows: list[tuple]) -> int:
    before = con.total_changes
    con.executemany(sql, rows)
    con.commit()
    return con.total_changes - before


def store_funding(con, rows: list[dict]) -> int:
    return _insert(con, "insert or ignore into funding(ts,rate) values(?,?)",
                   [(r["ts"], r["rate"]) for r in rows])


def store_fng(con, rows: list[dict]) -> int:
    return _insert(con, "insert or ignore into fng(day,value,label) values(?,?,?)",
                   [(r["day"], r["value"], r["label"]) for r in rows])


def store_oi(con, rows: list[dict]) -> int:
    return _insert(con, "insert or ignore into oi(ts,oi_btc,oi_usd) values(?,?,?)",
                   [(r["ts"], r["oi_btc"], r.get("oi_usd")) for r in rows])


def backfill_funding(con, session, start_ms: int) -> int:
    total, cursor = 0, start_ms
    while True:
        rows = fetch_funding(session, cursor)
        if not rows:
            return total
        total += store_funding(con, rows)
        if len(rows) < LIMIT:
            return total
        cursor = rows[-1]["ts"] + 1
        time.sleep(PAUSE_S)


def last_candle_age_s(con, tf: str, now_ms: int) -> float | None:
    """Seconds since the last stored candle closed; None for an empty database."""
    row = con.execute("select max(ts) from candles where tf=?", (tf,)).fetchone()
    if row[0] is None:
        return None
    return (now_ms - (row[0] + TF_MS[tf])) / 1000


def safe(name: str, fn):
    """Runs a single source; an error is logged (ERROR) and does not stop the other sources."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - deliberately broad, one source must not stall the loop
        log.error("source %s failed: %s", name, e)
        return None
