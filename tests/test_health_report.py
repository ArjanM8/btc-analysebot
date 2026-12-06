import json

from btcbot.db import connect, init_schema
from btcbot.health import health_report

H, DAY, MIN = 3_600_000, 86_400_000, 60_000


def make(tmp_path):
    con = connect(str(tmp_path / "h.db"))
    init_schema(con)
    return con


def add_candle(con, tf, open_ts):
    con.execute("insert or replace into candles(tf,ts,o,h,l,c,v) values(?,?,1,1,1,1,1)", (tf, open_ts))
    con.commit()


def put(con, key, value):
    con.execute("insert or replace into meta(k,v) values(?,?)", (key, json.dumps(value)))
    con.commit()


NOW = 1_800_000_000_000          # arbitrary fixed moment
H_CLOSE_OK = NOW - 10 * MIN      # 1h candle that closed 10 minutes ago
D_CLOSE_OK = NOW - 5 * H


def healthy(con):
    add_candle(con, "1h", H_CLOSE_OK - H)
    add_candle(con, "1d", D_CLOSE_OK - DAY)
    put(con, "analysis_status", {"ts": NOW - 2 * H, "ok": True, "error": None})


def test_empty_database_is_a_warning_with_503(tmp_path):
    code, body = health_report(make(tmp_path), NOW)
    assert code == 503 and body["status"] == "warning" and body["ok"] is False
    assert body["candles"]["1h_age_min"] is None and body["candles"]["1d_age_min"] is None
    assert any("1h" in w for w in body["warnings"])


def test_all_fresh_is_ok_and_reports_ages_in_minutes(tmp_path):
    con = make(tmp_path)
    healthy(con)
    code, body = health_report(con, NOW)
    assert code == 200 and body["status"] == "ok" and body["ok"] is True and body["warnings"] == []
    assert body["candles"]["1h_age_min"] == 10.0
    assert body["candles"]["1d_age_min"] == 300.0
    assert body["analysis"]["ok"] is True and body["analysis"]["error"] is None
    assert body["analysis"]["age_hours"] == 2.0


def test_hourly_data_older_than_three_hours_is_a_warning(tmp_path):
    con = make(tmp_path)
    healthy(con)
    add_candle(con, "1h", NOW - 4 * H - H)             # closed 4 hours ago
    con.execute("delete from candles where tf='1h' and ts=?", (H_CLOSE_OK - H,))
    con.commit()
    code, body = health_report(con, NOW)
    assert code == 503 and body["status"] == "warning"
    assert body["candles"]["1h_age_min"] == 240.0 and any("behind" in w and "1h" in w for w in body["warnings"])


def test_exactly_at_the_three_hour_limit_is_still_ok(tmp_path):
    con = make(tmp_path)
    healthy(con)
    con.execute("delete from candles where tf='1h'")
    add_candle(con, "1h", NOW - 3 * H - H)             # closed exactly 180 minutes ago
    assert health_report(con, NOW)[0] == 200


def test_daily_candle_has_its_own_limit_of_a_day_plus_three_hours(tmp_path):
    con = make(tmp_path)
    healthy(con)
    con.execute("delete from candles where tf='1d'")
    add_candle(con, "1d", NOW - 26 * H - DAY)          # closed 26 hours ago: normal between two daily candles
    assert health_report(con, NOW)[0] == 200
    add_candle(con, "1d", NOW - 28 * H - DAY)
    con.execute("delete from candles where tf='1d' and ts=?", (NOW - 26 * H - DAY,))
    con.commit()
    code, body = health_report(con, NOW)
    assert code == 503 and any("1d" in w for w in body["warnings"])


def test_failed_analysis_run_is_a_warning_and_shows_the_error(tmp_path):
    con = make(tmp_path)
    healthy(con)
    put(con, "analysis_status", {"ts": NOW - H, "ok": False, "error": "ValueError: broken"})
    code, body = health_report(con, NOW)
    assert code == 503 and body["analysis"]["ok"] is False and body["analysis"]["error"] == "ValueError: broken"
    assert any("failed" in w and "broken" in w for w in body["warnings"])


def test_analysis_older_than_36_hours_is_a_warning(tmp_path):
    con = make(tmp_path)
    healthy(con)
    put(con, "analysis_status", {"ts": NOW - 40 * H, "ok": True, "error": None})
    code, body = health_report(con, NOW)
    assert code == 503 and any("36" in w for w in body["warnings"])


def test_no_analysis_run_yet_is_a_warning(tmp_path):
    con = make(tmp_path)
    add_candle(con, "1h", H_CLOSE_OK - H)
    add_candle(con, "1d", D_CLOSE_OK - DAY)
    code, body = health_report(con, NOW)
    assert code == 503 and body["analysis"]["last_run_ts"] is None
    assert any("analysis" in w for w in body["warnings"])


def test_monitor_status_is_reported_but_does_not_decide_the_status(tmp_path):
    con = make(tmp_path)
    healthy(con)
    put(con, "monitor_status", {"ts": NOW - 25 * MIN})
    code, body = health_report(con, NOW)
    assert code == 200 and body["monitor"]["age_min"] == 25.0
