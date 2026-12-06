import json
import threading
import urllib.error
import urllib.request

import pytest

from btcbot.collector import store_closed_candles
from btcbot.db import connect, init_schema
from btcbot.run_analysis import run_analysis
from btcbot.web.app import build_state, health, make_server
from tests.test_analysis import make_con

MIN = 60_000


def empty_con(tmp_path):
    con = connect(str(tmp_path / "e.db"))
    init_schema(con)
    return con


def test_health_503_on_empty_db(tmp_path):
    status, body = health(empty_con(tmp_path), now_ms=10 * MIN)
    assert status == 503 and body["ok"] is False and body["status"] == "warning"


def test_health_endpoint_uses_the_full_health_report(tmp_path):
    from btcbot.health import health_report
    con = empty_con(tmp_path)
    assert health(con, now_ms=10 * MIN) == health_report(con, 10 * MIN)


def test_state_includes_summary_health_and_live_conditions_after_analysis(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    s = build_state(con, now_ms=1800 * 3_600_000)
    assert isinstance(s["summary"], str) and "Regime A" in s["summary"]
    assert s["health"]["status"] in ("ok", "warning") and isinstance(s["health"]["warnings"], list)
    assert s["combos_now"] is None                      # the hourly monitor has not run yet
    last_hmm = con.execute("select max(ts) from regimes where kind='hmm' and tf='1h'").fetchone()[0]
    assert s["hmm_as_of"] == last_hmm


def test_state_on_empty_db_has_no_summary(tmp_path):
    s = build_state(empty_con(tmp_path), now_ms=10 * MIN)
    assert s["summary"] is None and s["combos_now"] is None and s["hmm_as_of"] is None
    assert s["health"]["status"] == "warning"


def test_state_empty_db_returns_nulls_not_error(tmp_path):
    s = build_state(empty_con(tmp_path), now_ms=10 * MIN)
    assert s["regime_rules"] is None and s["regime_hmm"] is None
    assert s["timeline"] == [] and s["patterns"] == [] and s["neighbours"] is None
    assert s["data"] == {"status": "empty", "last_candle_ts": None, "last_candle_s": None,
                         "last_funding_ts": None, "gaps_24h": None, "backfill_pct": None}
    assert s["price"] == [] and s["why"] is None and s["agreement"] is None
    assert s["hmm_profile"] is None and s["as_of"] is None
    assert s["transitions"] is None and s["compass"] is None


def minute_rows(first, last, skip=()):
    return [[i * MIN, "1", "2", "0.5", "1.5", "10", i * MIN + MIN - 1, "0", 1, "0", "0", "0"]
            for i in range(first, last) if i not in skip]


def test_status_ok_when_fresh(tmp_path):
    con = empty_con(tmp_path)
    now = 3_000 * MIN
    store_closed_candles(con, "1m", minute_rows(1560, 2995), now)
    d = build_state(con, now_ms=now)["data"]
    assert d["status"] == "ok" and d["gaps_24h"] == 5 and d["backfill_pct"] is None
    assert d["last_candle_ts"] == 2994 * MIN


def test_status_behind_during_backfill_does_not_report_absurd_gaps(tmp_path):
    # backfill runs from old to new: the newest candle is days old. That is 'behind', not 1440 'gaps'.
    con = empty_con(tmp_path)
    store_closed_candles(con, "1m", minute_rows(0, 1000), now_ms=10**9)
    now = 2_000 * MIN
    d = build_state(con, now_ms=now)["data"]
    assert d["status"] == "behind"
    assert d["gaps_24h"] is None
    assert d["last_candle_s"] == (now - 1000 * MIN) / 1000
    assert 49 <= d["backfill_pct"] <= 50.1


def test_price_series_comes_from_daily_candles(tmp_path):
    con = empty_con(tmp_path)
    day = 86_400_000
    for i, c in enumerate([100.0, 110.0, 105.0]):
        con.execute("insert into candles(tf,ts,o,h,l,c,v) values('1d',?,?,?,?,?,1)", (i * day, c, c, c, c))
    con.commit()
    assert build_state(con, now_ms=5 * day)["price"] == [
        {"ts": 0, "c": 100.0}, {"ts": day, "c": 110.0}, {"ts": 2 * day, "c": 105.0}]


def test_state_exposes_transitions_and_compass(tmp_path):
    from btcbot.compass import run_compass
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    run_compass(con)   # 1h candles are already there; add daily candles for 1d and 1w
    s = build_state(con, now_ms=1800 * 3_600_000)
    assert set(s["transitions"]) == {"rules", "hmm", "rules_trend"}
    assert s["compass"] is None or set(s["compass"]) == {"tfs", "summary"}


def test_state_exposes_explanations_after_analysis(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    s = build_state(con, now_ms=1800 * 3_600_000)
    assert s["why"]["as_of"] == s["as_of"] and s["as_of"] > 0
    assert s["agreement"]["n_states"] == 3
    assert set(s["hmm_profile"]) == {"B1", "B2", "B3"}
    assert {"min", "max"} <= set(s["neighbours"]["1d"])


def test_state_lists_patterns_with_holds_field(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    s = build_state(con, now_ms=1800 * 3_600_000)
    assert s["regime_rules"] and s["regime_hmm"].startswith("B")
    assert s["patterns"] and all("holds" in p for p in s["patterns"])
    assert s["timeline"] and set(s["timeline"][0]) == {"ts", "rules", "hmm"}
    assert s["neighbours"]["1d"]["n"] >= 0


def test_state_counts_gaps_in_last_24h(tmp_path):
    con = empty_con(tmp_path)
    now = 3_000 * MIN
    rows = [[i * MIN, "1", "2", "0.5", "1.5", "10", i * MIN + MIN - 1, "0", 1, "0", "0", "0"]
            for i in range(1560, 2990) if i not in (2500, 2501, 2700)]
    store_closed_candles(con, "1m", rows, now)
    assert build_state(con, now_ms=now)["data"]["gaps_24h"] == 3 + 10  # 3 missing + 10 recently missing


def serve(db_path):
    srv = make_server(db_path, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_http_endpoints_on_empty_db(tmp_path):
    empty_con(tmp_path)
    srv, base = serve(str(tmp_path / "e.db"))
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/health")
        assert e.value.code == 503
        state = json.load(urllib.request.urlopen(base + "/api/state"))
        assert state["regime_rules"] is None
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "BTC" in html
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/does-not-exist")
        assert e.value.code == 404
    finally:
        srv.shutdown()
