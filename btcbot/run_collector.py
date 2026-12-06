import logging
import os
import time

import requests

from btcbot.collector import (
    TF_MS, backfill_candles, backfill_funding, fetch_fng, fetch_oi, safe,
    store_fng, store_oi,
)
from btcbot.db import connect, init_schema

log = logging.getLogger("btcbot.collector")

CANDLES_START_MS = 1_502_928_000_000   # 2017-08-17, first Binance BTCUSDT candle
FUNDING_START_MS = 1_567_900_800_000   # 2019-09-08, first perp funding
RECENT_MS = 3 * 86_400_000             # in the loop only check the last few days for gaps
LOOP_S = 60


def now_ms() -> int:
    return int(time.time() * 1000)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    init_schema(con)
    session = requests.Session()

    safe("funding backfill", lambda: backfill_funding(con, session, FUNDING_START_MS))  # fast, so first
    safe("fng", lambda: store_fng(con, fetch_fng(session)))
    for tf in ("1d", "1h", "5m", "1m"):  # largest first: the dashboard and analysis become usable sooner
        safe(f"backfill {tf}", lambda tf=tf: backfill_candles(con, session, tf, CANDLES_START_MS, now_ms()))

    last_hourly = time.time()
    while True:
        t = now_ms()
        for tf in TF_MS:
            safe(f"candles {tf}", lambda tf=tf: backfill_candles(con, session, tf, t - RECENT_MS, t))

        def oi():
            row = fetch_oi(session)
            close = con.execute("select c from candles where tf='1m' order by ts desc limit 1").fetchone()
            row["oi_usd"] = row["oi_btc"] * close[0] if close else None
            return store_oi(con, [row])

        safe("oi", oi)
        if time.time() - last_hourly > 3600:
            safe("funding", lambda: backfill_funding(con, session, FUNDING_START_MS))
            safe("fng", lambda: store_fng(con, fetch_fng(session)))
            last_hourly = time.time()
        time.sleep(LOOP_S)


if __name__ == "__main__":
    main()
