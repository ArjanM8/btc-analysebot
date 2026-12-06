import json

from btcbot.botmsgs import (
    msg_conditions, msg_health, msg_compass, msg_status, render, tf_duration,
)
from btcbot.alerts import Msg

NOW = 1_795_110_000_000   # 2026-11-19, roughly 19:20 UTC


def ts(day_hour_offset=0):
    return NOW - day_hour_offset * 3_600_000


STATE = {
    "regime_rules": "falling/normal", "regime_hmm": "B1", "as_of": 1_795_107_600_000, "hmm_as_of": 1_795_107_600_000,
    "why": {"atr_percentile": 0.64},
    "agreement": {"all": 0.58, "d30": 0.53, "d365": 0.59, "now": False, "n_states": 3},
    "hmm_profile": {"B1": {"share": 0.66}, "B2": {"share": 0.1}, "B3": {"share": 0.24}},
    "transitions": {
        "rules": {"current": {"label": "falling/normal", "days": 4},
                  "stats": {"falling/normal": {"n": 263, "mean": 1.8, "median": 1.0, "small": False}}},
        "rules_trend": {"current": {"label": "falling", "days": 15},
                        "stats": {"falling": {"n": 229, "mean": 6.7, "median": 5.0, "small": False}}},
        "hmm": {"current": {"label": "B1", "days": 1},
                "stats": {"B1": {"n": 368, "mean": 6.8, "median": 3.0, "small": False}}},
    },
    "compass": {
        "tfs": {"4h": {"label": "falling/normal", "trend": "falling", "duration_hours": 348},
                "1d": {"label": "falling/normal", "trend": "falling", "duration_hours": 216},
                "1w": {"label": "sideways/normal", "trend": "sideways", "duration_hours": 168}},
        "summary": "Timeframes are not aligned: short and medium term falling within a sideways weekly trend."},
    "combos_now": {"as_of": 1_795_107_600_000, "active": [], "triggers": {},
                   "key_values": {"funding": 0.000018, "fund_pct": 0.20, "ret24": -0.013, "volratio": 1.3}},
    "patterns": [{"kind": "combo", "label": "Short squeeze setup", "horizon": "1d", "holds": False}],
}


def with_(**over):
    s = json.loads(json.dumps(STATE))
    s.update(over)
    return s


# ---------- helpers ----------
def test_tf_duration_units_per_timeframe():
    assert tf_duration("4h", 30) == "30 hours" and tf_duration("4h", 348) == "14 days"
    assert tf_duration("1d", 24) == "1 day" and tf_duration("1d", 216) == "9 days"
    assert tf_duration("1w", 168) == "1 week" and tf_duration("1w", 336) == "2 weeks"


# ---------- Live status ----------
def test_status_shows_price_regime_duration_versus_average_model_and_agreement():
    m = msg_status(STATE, 62786.0, NOW)
    h = m.html
    assert isinstance(m, Msg) and h.startswith("📊 <b>BTC Market Monitor — Live status</b>\n\n")
    assert "• <b>Current BTC price:</b> $62,786" in h
    assert "<b>Regime A:</b> Falling / Normal" in h
    assert "• <b>Main trend:</b> for 15 days <i>(avg. 6.7 d)</i>" in h
    assert "• <b>Full regime:</b> 4 days <i>(avg. 1.8 d)</i>" in h
    assert "• <b>Volatility:</b> Normal (64th percentile)" in h
    assert "<b>Model B:</b> B1 · calmest state" in h and "• <b>Duration:</b> 1 day <i>(avg. 6.8 d)</i>" in h
    assert "<b>Agreement A↔B:</b> 58% overall · 53% last 30 days · disagree now" in h
    assert h.rstrip().endswith("Descriptive, not trading advice.</i>")
    assert "<" not in m.plain and "$62,786" in m.plain


def test_status_leaves_out_what_it_does_not_know():
    s = with_(agreement=None, why=None, transitions=None, regime_hmm=None)
    h = msg_status(s, None, NOW).html
    assert "Agreement" not in h and "Model B" not in h and "percentile" not in h and "avg." not in h
    assert "• <b>Current BTC price:</b> not available" in h and "<b>Regime A:</b> Falling / Normal" in h


def test_status_without_any_analysis_says_so():
    h = msg_status(with_(regime_rules=None, regime_hmm=None), 1.0, NOW).html
    assert "No analysis available yet" in h


def test_status_only_claims_a_duration_when_the_current_label_matches():
    s = with_()
    s["transitions"]["rules_trend"]["current"]["label"] = "rising"          # different label than the current regime
    assert "Main trend" not in msg_status(s, 1.0, NOW).html


def test_model_rank_note_for_the_wildest_and_middle_state():
    assert "wildest state" in msg_status(with_(regime_hmm="B3"), 1.0, NOW).html
    assert "middle state" in msg_status(with_(regime_hmm="B2"), 1.0, NOW).html


# ---------- Compass ----------
def test_compass_lists_the_three_timeframes_and_the_summary_sentence():
    h = msg_compass(STATE, NOW).html
    assert h.startswith("🧭 <b>BTC Market Monitor — Compass</b>\n\n")
    assert "• <b>Short term (4h):</b> Falling / Normal · for 14 days" in h
    assert "• <b>Medium term (1d):</b> Falling / Normal · for 9 days" in h
    assert "• <b>Long term (1w):</b> Sideways / Normal · for 1 week" in h
    assert STATE["compass"]["summary"] in h


def test_compass_without_data_says_so():
    assert "Compass not available yet" in msg_compass(with_(compass=None), NOW).html


def test_compass_with_a_missing_timeframe_marks_it():
    s = with_()
    s["compass"]["tfs"]["1w"] = None
    h = msg_compass(s, NOW).html
    assert "• <b>Long term (1w):</b> not enough history" in h


# ---------- Special conditions ----------
def test_conditions_none_active_still_shows_the_current_values():
    h = msg_conditions(STATE, NOW).html
    assert h.startswith("⚡ <b>BTC Market Monitor — Special conditions</b>\n\nNo special conditions active.")
    assert "• <b>Funding rate:</b> +0.0018% per 8 hours (20th percentile of 90 days)" in h
    assert "• <b>Relative volume:</b> 1.3x the 20-day average" in h
    assert "• <b>24h return:</b> -1.3%" in h
    assert "not trading advice" in h


def test_conditions_active_shows_trigger_values_and_the_honest_validation_note():
    s = with_()
    s["combos_now"]["active"] = ["Short squeeze setup"]
    s["combos_now"]["triggers"] = {"Short squeeze setup": {
        "regime_label": "falling/normal",
        "key_values": {"funding": -0.00015, "fund_pct": 0.04, "ret24": -0.01, "volratio": 1.1}}}
    h = msg_conditions(s, NOW).html
    assert "<b>Active:</b> Short squeeze setup" in h
    assert "• <b>Regime A:</b> Falling / Normal" in h
    assert "• <b>Key value:</b> Funding rate -0.0150% per 8 hours (4th percentile of 90 days)" in h
    assert ("⚠️ <i>Note: rare market condition (does not hold up significantly in the out-of-sample check). "
            "For information only.</i>") in h
    assert "No special conditions active" not in h


def test_conditions_with_several_active_names_each_validation_result():
    s = with_()
    s["combos_now"]["active"] = ["Short squeeze setup", "Panic bottom"]
    s["combos_now"]["triggers"] = {
        "Short squeeze setup": {"regime_label": "falling/normal", "key_values": {"funding": -0.0002, "fund_pct": 0.05}},
        "Panic bottom": {"regime_label": "falling/wild", "key_values": {"ret24": -0.05, "volratio": 2.5}}}
    h = msg_conditions(s, NOW).html
    assert h.count("<b>Active:</b>") == 2 and "rare market conditions" in h
    assert "Short squeeze setup: does not hold up significantly in the out-of-sample check" in h
    assert "Panic bottom: not yet tested in the out-of-sample check" in h


def test_conditions_without_monitor_data():
    assert "monitor has not run yet" in msg_conditions(with_(combos_now=None), NOW).html


def test_conditions_old_state_without_key_values_does_not_crash():
    s = with_()
    s["combos_now"] = {"as_of": 1_795_107_600_000, "active": []}
    h = msg_conditions(s, NOW).html
    assert "No special conditions active" in h and "not available" in h


# ---------- System & data ----------
HEALTH_OK = {
    "status": "ok", "warnings": [],
    "candles": {"1h_age_min": 27.0, "1d_age_min": 1106.0, "1m_age_min": 1.7},
    "analysis": {"last_run_ts": NOW - int(9.1 * 3_600_000), "age_hours": 9.1, "ok": True, "error": None},
    "monitor": {"last_run_ts": NOW - 14 * 60_000, "age_min": 14.0},
}


def test_health_ok_shows_ages_gaps_analysis_and_monitor():
    h = msg_health(HEALTH_OK, 2, NOW).html
    assert h.startswith("🩺 <b>BTC Market Monitor — System &amp; Data</b>\n\n<b>Status:</b> ✅ OK")
    assert "• <b>Last 1h candle:</b> 27 min ago" in h
    assert "• <b>Last 1d candle:</b> 18.4 hours ago" in h
    assert "• <b>Gaps in the last 24h:</b> 2" in h
    assert "• <b>Last nightly analysis:</b> " in h and "(9.1 hours ago)" in h
    assert "• <b>Monitor:</b> last run 14 min ago" in h
    assert "System & Data" in msg_health(HEALTH_OK, 2, NOW).plain          # entity restored in plain text


def test_health_warning_lists_the_warnings_and_the_analysis_error():
    body = json.loads(json.dumps(HEALTH_OK))
    body.update(status="warning", warnings=["1h data is 4.0 hours behind (limit 3 hours)", "last analysis run failed: boom"])
    body["candles"]["1h_age_min"] = 240.0
    body["analysis"].update(ok=False, error="ValueError: boom")
    h = msg_health(body, None, NOW).html
    assert "<b>Status:</b> ⚠️ Warning" in h
    assert "• <b>Last 1h candle:</b> 4.0 hours ago" in h
    assert "• <b>Gaps in the last 24h:</b> unknown" in h
    assert "failed" in h and "ValueError: boom" in h
    assert "1h data is 4.0 hours behind" in h


def test_health_without_any_data_or_analysis():
    body = {"status": "warning", "warnings": ["no 1h candles in the database"],
            "candles": {"1h_age_min": None, "1d_age_min": None, "1m_age_min": None},
            "analysis": {"last_run_ts": None, "age_hours": None, "ok": None, "error": None},
            "monitor": {"last_run_ts": None, "age_min": None}}
    h = msg_health(body, None, NOW).html
    assert "• <b>Last 1h candle:</b> no data" in h and "• <b>Last nightly analysis:</b> not run yet" in h


def test_every_message_is_html_safe():
    s = with_(summary="x", compass=None)
    s["compass"] = {"tfs": {"4h": {"label": "falling/<b>", "trend": "falling", "duration_hours": 4},
                            "1d": None, "1w": None}, "summary": "a < b & c"}
    m = msg_compass(s, NOW)
    assert "&lt;b&gt;" in m.html and "a &lt; b &amp; c" in m.html and "a < b & c" in m.plain


# ---------- render with a real database ----------
def test_render_builds_all_four_messages_from_a_real_database(tmp_path):
    from tests.test_monitor import FakeNotifier, NOW as MNOW, make_live_con
    from btcbot.monitor import run_monitor
    con = make_live_con(tmp_path)
    run_monitor(con, FakeNotifier(), now_ms=MNOW)
    titles = {"status": "📊 <b>BTC Market Monitor — Live status</b>", "compass": "🧭 <b>BTC Market Monitor — Compass</b>",
              "conditions": "⚡ <b>BTC Market Monitor — Special conditions</b>",
              "health": "🩺 <b>BTC Market Monitor — System &amp; Data</b>"}
    for kind, title in titles.items():
        m = render(kind, con, MNOW)
        assert m.html.startswith(title), kind
        assert "<" not in m.plain, kind
    assert "• <b>Current BTC price:</b> $" in render("status", con, MNOW).html
    assert "Key value" in render("conditions", con, MNOW).html or "No special conditions active" in render("conditions", con, MNOW).html
    assert "Status:</b> ✅ OK" in render("health", con, MNOW).html


def test_render_rejects_an_unknown_kind(tmp_path):
    import pytest
    from btcbot.db import connect, init_schema
    con = connect(str(tmp_path / "x.db"))
    init_schema(con)
    with pytest.raises(ValueError):
        render("nonsense", con, NOW)
