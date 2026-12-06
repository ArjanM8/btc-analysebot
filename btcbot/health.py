import json

from btcbot.collector import last_candle_age_s

STALE_1H_MIN = 180            # 1h data older than 3 hours: warning
STALE_1D_MIN = 24 * 60 + 180  # a daily candle is up to 24 hours 'old' without anything being wrong, plus a 3-hour margin
ANALYSIS_MAX_H = 36           # nightly analysis has not run within 36 hours: warning


def _meta(con, key):
    row = con.execute("select v from meta where k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _minutes(seconds):
    return None if seconds is None else round(seconds / 60, 1)


def health_report(con, now_ms: int) -> tuple[int, dict]:
    """Health of the data and the analysis. HTTP 200 for 'ok', 503 for 'warning'."""
    ages = {tf: last_candle_age_s(con, tf, now_ms) for tf in ("1h", "1d", "1m")}
    data_w: list[str] = []
    if ages["1h"] is None:
        data_w.append("no 1h candles in the database")
    elif ages["1h"] / 60 > STALE_1H_MIN:
        data_w.append(f"1h data is {ages['1h'] / 3600:.1f} hours behind (limit 3 hours)")
    if ages["1d"] is None:
        data_w.append("no 1d candles in the database")
    elif ages["1d"] / 60 > STALE_1D_MIN:
        data_w.append(f"1d data is {ages['1d'] / 3600:.1f} hours behind (limit {STALE_1D_MIN // 60} hours)")

    st = _meta(con, "analysis_status")
    analysis_w: list[str] = []
    analysis = {"last_run_ts": None, "age_hours": None, "ok": None, "error": None}
    if st is None:
        analysis_w.append("no analysis run has been recorded yet")
    else:
        age_h = (now_ms - st["ts"]) / 3_600_000
        analysis.update(last_run_ts=st["ts"], age_hours=round(age_h, 1), ok=bool(st["ok"]), error=st.get("error"))
        if not st["ok"]:
            analysis_w.append(f"last analysis run failed: {st.get('error')}")
        elif age_h > ANALYSIS_MAX_H:
            analysis_w.append(f"analysis last ran {age_h:.0f} hours ago (limit {ANALYSIS_MAX_H} hours)")

    mon = _meta(con, "monitor_status")
    monitor = {"last_run_ts": mon["ts"] if mon else None,
               "age_min": round((now_ms - mon["ts"]) / 60_000, 1) if mon else None}

    warnings = data_w + analysis_w
    ok = not warnings
    body = {
        "status": "ok" if ok else "warning", "ok": ok, "warnings": warnings, "checked_at": now_ms,
        "candles": {"1h_age_min": _minutes(ages["1h"]), "1d_age_min": _minutes(ages["1d"]),
                    "1m_age_min": _minutes(ages["1m"])},
        "analysis": analysis, "monitor": monitor,
        "data_warnings": data_w, "analysis_warnings": analysis_w,
    }
    return (200 if ok else 503), body
