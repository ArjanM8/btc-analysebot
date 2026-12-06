import json
import logging
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from btcbot.collector import TF_MS, last_candle_age_s, missing_ranges
from btcbot.db import connect, init_schema
from btcbot.health import health_report
from btcbot.summary import market_summary

log = logging.getLogger("btcbot.web")
BEHIND_S = 3600    # dashboard: older than this counts as 'behind' (backfill or a longer outage)
DAY_MS = 86_400_000
INDEX = Path(__file__).parent / "static" / "index.html"


def health(con, now_ms: int) -> tuple[int, dict]:
    """/health: status ok|warning with candle ages, analysis status and warnings (503 on warning)."""
    return health_report(con, now_ms)


def _last_label(con, kind: str):
    row = con.execute("select label from regimes where kind=? and tf='1h' order by ts desc limit 1",
                      (kind,)).fetchone()
    return row[0] if row else None


def _timeline(con) -> list[dict]:
    per_day: dict[int, dict] = {}
    for kind in ("rules", "hmm"):
        for r in con.execute("select ts,label from regimes where kind=? and tf='1h' order by ts", (kind,)):
            day = r["ts"] // DAY_MS * DAY_MS
            per_day.setdefault(day, {"ts": day, "rules": None, "hmm": None})[kind] = r["label"]
    return [per_day[d] for d in sorted(per_day)]


def _data_health(con, now_ms: int) -> dict:
    """Data status in three states: empty, behind (backfill/outage) or ok.

    A 1m series that is filled from old to new has a newest candle from years ago.
    That is not 'last candle X seconds ago' and the empty last 24 hours are not 'gaps':
    with status 'behind' we therefore report the progress and leave the gap counter empty.
    """
    first, last = con.execute("select min(ts), max(ts) from candles where tf='1m'").fetchone()
    funding = con.execute("select max(ts) from funding").fetchone()[0]
    out = {"status": "empty", "last_candle_ts": None, "last_candle_s": None,
           "last_funding_ts": funding, "gaps_24h": None, "backfill_pct": None}
    if last is None:
        return out
    age = last_candle_age_s(con, "1m", now_ms)
    out.update(last_candle_ts=last, last_candle_s=age)
    if age > BEHIND_S:
        out["status"] = "behind"
        span = max(now_ms - first, 1)
        out["backfill_pct"] = round(min(100.0, (last - first) / span * 100), 1)
    else:
        step = TF_MS["1m"]
        out["status"] = "ok"
        out["gaps_24h"] = sum((b - a) // step + 1
                              for a, b in missing_ranges(con, "1m", now_ms - DAY_MS, now_ms))
    return out


def _meta(con, key: str):
    row = con.execute("select v from meta where k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _price(con) -> list[dict]:
    return [{"ts": r["ts"], "c": r["c"]}
            for r in con.execute("select ts,c from candles where tf='1d' order by ts")]


def _live(con):
    """Latest 1h price and the price 24 hours before it (the 1d series only contains closed days)."""
    row = con.execute("select ts,c from candles where tf='1h' order by ts desc limit 1").fetchone()
    if not row:
        return None
    old = con.execute("select c from candles where tf='1h' and ts<=? order by ts desc limit 1",
                      (row["ts"] - DAY_MS,)).fetchone()
    return row["c"], (old["c"] if old else None)


def _price_with_today(con, timeline: list[dict]) -> list[dict]:
    """Daily prices (closed days only) plus the running day with the latest hourly price."""
    price = _price(con)
    live = _live(con)
    if live and price and timeline and timeline[-1]["ts"] > price[-1]["ts"]:
        price.append({"ts": timeline[-1]["ts"], "c": live[0]})
    return price


def build_state(con, now_ms: int) -> dict:
    patterns = [{**dict(r), "holds": None if r["holds"] is None else bool(r["holds"])}
                for r in con.execute("select kind,label,horizon,n_train,n_test,mean_train,mean_test,"
                                     "median_test,hit_test,holds from patterns "
                                     "order by kind,label,horizon")]
    as_of = con.execute("select max(ts) from regimes where kind='rules' and tf='1h'").fetchone()[0]
    hmm_as_of = con.execute("select max(ts) from regimes where kind='hmm' and tf='1h'").fetchone()[0]
    regime_rules = _last_label(con, "rules")
    timeline = _timeline(con)
    transitions, compass, combos_now = _meta(con, "transitions"), _meta(con, "compass"), _meta(con, "combos_now")
    _, hbody = health_report(con, now_ms)
    return {
        "regime_rules": regime_rules,
        "regime_hmm": _last_label(con, "hmm"),
        "as_of": as_of,
        "hmm_as_of": hmm_as_of,
        "summary": market_summary(regime_rules, transitions, compass, combos_now, patterns),
        "health": {"status": hbody["status"], "warnings": hbody["warnings"]},
        "combos_now": combos_now,
        "timeline": timeline,
        "price": _price_with_today(con, timeline),
        "patterns": patterns,
        "neighbours": _meta(con, "neighbours"),
        "why": _meta(con, "why"),
        "agreement": _meta(con, "agreement"),
        "hmm_profile": _meta(con, "hmm_profile"),
        "transitions": transitions,
        "compass": compass,
        "data": _data_health(con, now_ms),
    }


def make_server(db_path: str, host: str = "0.0.0.0", port: int = 8080) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: dict) -> None:
            self._send(status, json.dumps(obj).encode(), "application/json")

        def do_GET(self):  # noqa: N802 - http.server convention
            now_ms = int(time.time() * 1000)
            path = self.path.split("?")[0]
            if path == "/":
                self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
                return
            if path not in ("/health", "/api/state"):
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            con = connect(db_path)
            try:
                init_schema(con)
                if path == "/health":
                    status, body = health(con, now_ms)
                    self._json(status, body)
                else:
                    self._json(200, build_state(con, now_ms))
            finally:
                con.close()

        def log_message(self, fmt, *args):  # no access log per request
            pass

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = int(os.environ.get("BTCBOT_PORT", "8080"))
    srv = make_server(os.environ.get("BTCBOT_DB", "data/btc.db"), port=port)
    log.info("dashboard on port %d", port)
    srv.serve_forever()


if __name__ == "__main__":
    main()
