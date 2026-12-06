import re

import pytest

from btcbot.alerts import (
    ALERT_COMBOS, COMBO_INFO, Msg, combo_key_value, confirmed_trend, fmt_ts, load_state, msg_analysis,
    msg_combo, msg_recovered, msg_stale, msg_trend, previous_run, process_alerts, to_plain,
)
from btcbot.db import connect, init_schema

H = 3_600_000


class FakeNotifier:
    def __init__(self, enabled=True, ok=True):
        self.enabled, self.ok, self.sent, self.htmls = enabled, ok, [], []

    def send(self, text, html=None):
        if self.ok:
            self.sent.append(text)
            self.htmls.append(html)
        return self.ok


@pytest.fixture
def con(tmp_path):
    c = connect(str(tmp_path / "a.db"))
    init_schema(c)
    return c


def say(key):
    return lambda old, new: f"{key}: {old} -> {new}"


MSG = {"trend_a": say("A"), "trend_1d": say("1d")}
CD = {"trend_a": 6, "trend_1d": 6}


def run(con, n, sig, now, **kw):
    return process_alerts(con, n, sig, MSG, now, CD, **kw)


def test_first_sight_is_a_silent_baseline(con):
    n = FakeNotifier()
    assert run(con, n, {"trend_a": "falling"}, 0) == [] and n.sent == []
    assert load_state(con)["trend_a"][0] == "falling"


def test_a_change_is_sent_once_and_survives_a_restart(tmp_path):
    path = str(tmp_path / "r.db")
    c1 = connect(path); init_schema(c1)
    n = FakeNotifier()
    run(c1, n, {"trend_a": "falling"}, 0)
    assert run(c1, n, {"trend_a": "sideways"}, 10 * H) == ["A: falling -> sideways"]
    c1.close()
    c2 = connect(path); init_schema(c2)                    # 'restart': new connection, same file
    assert run(c2, n, {"trend_a": "sideways"}, 11 * H) == []
    assert len(n.sent) == 1


def test_cooldown_blocks_a_quick_second_change_but_allows_it_later(con):
    n = FakeNotifier()
    run(con, n, {"trend_a": "falling"}, 0)
    run(con, n, {"trend_a": "sideways"}, 10 * H)                       # sent, cooldown runs until 16h
    assert run(con, n, {"trend_a": "rising"}, 12 * H) == []           # too soon: not sent
    assert load_state(con)["trend_a"][0] == "sideways"                 # state unchanged
    assert run(con, n, {"trend_a": "rising"}, 17 * H) == ["A: sideways -> rising"]


def test_flipping_back_inside_the_cooldown_sends_nothing(con):
    n = FakeNotifier()
    run(con, n, {"trend_a": "falling"}, 0)
    run(con, n, {"trend_a": "sideways"}, 10 * H)
    run(con, n, {"trend_a": "falling"}, 12 * H)       # in cooldown: blocked
    run(con, n, {"trend_a": "sideways"}, 13 * H)    # equal to the stored state again: nothing to report
    assert len(n.sent) == 1


def test_failed_delivery_keeps_the_state_so_it_is_retried(con):
    run(con, FakeNotifier(), {"trend_a": "falling"}, 0)
    bad = FakeNotifier(ok=False)
    assert run(con, bad, {"trend_a": "sideways"}, 10 * H) == []
    assert load_state(con)["trend_a"][0] == "falling"
    good = FakeNotifier()
    assert run(con, good, {"trend_a": "sideways"}, 11 * H) == ["A: falling -> sideways"]


def test_disabled_notifier_advances_state_silently_so_enabling_later_gives_no_backlog(con):
    off = FakeNotifier(enabled=False)
    run(con, off, {"trend_a": "falling"}, 0)
    assert run(con, off, {"trend_a": "sideways"}, 10 * H) == [] and off.sent == []
    assert load_state(con)["trend_a"][0] == "sideways"


def test_default_state_lets_a_first_run_problem_be_announced_and_recovery_once(con):
    msgs = {"stale": lambda old, new: "behind" if new == "yes" else "up to date again"}
    cd = {"stale": 0}
    n = FakeNotifier()
    kw = dict(defaults={"stale": "no"})
    assert process_alerts(con, n, {"stale": "yes"}, msgs, 0, cd, **kw) == ["behind"]
    assert process_alerts(con, n, {"stale": "yes"}, msgs, H, cd, **kw) == []          # no repeat
    assert process_alerts(con, n, {"stale": "no"}, msgs, 2 * H, cd, **kw) == ["up to date again"]


def test_none_message_updates_state_silently_and_keeps_the_notification_time(con):
    msgs = {"combo:X": lambda old, new: "active" if new == "on" else None}
    cd = {"combo:X": 24}
    n = FakeNotifier()
    process_alerts(con, n, {"combo:X": "off"}, msgs, 0, cd)
    assert process_alerts(con, n, {"combo:X": "on"}, msgs, 1 * H, cd) == ["active"]
    process_alerts(con, n, {"combo:X": "off"}, msgs, 3 * H, cd)                       # silently back
    assert load_state(con)["combo:X"] == ("off", 1 * H)                                # time of the notification stays
    assert process_alerts(con, n, {"combo:X": "on"}, msgs, 6 * H, cd) == []           # still within 24h of the notification
    assert process_alerts(con, n, {"combo:X": "on"}, msgs, 26 * H, cd) == ["active"]


def test_signal_with_none_value_is_ignored(con):
    assert run(con, FakeNotifier(), {"trend_a": None}, 0) == [] and load_state(con) == {}


def test_a_formatted_message_is_sent_as_html_with_a_plain_fallback_text(con):
    msgs = {"trend_a": lambda old, new: Msg(html=f"<b>{old}</b> ➔ {new}", plain=f"{old} ➔ {new}")}
    n = FakeNotifier()
    process_alerts(con, n, {"trend_a": "falling"}, msgs, 0, CD)
    sent = process_alerts(con, n, {"trend_a": "sideways"}, msgs, 10 * H, CD)
    assert sent == ["falling ➔ sideways"] and n.htmls == ["<b>falling</b> ➔ sideways"]


# ---------- confirmed trend (against hourly flicker) ----------
def test_confirmed_trend_ignores_a_short_blip_and_accepts_a_sustained_change():
    blip = ["falling"] * 20 + ["sideways"] * 3 + ["falling"] * 5
    assert confirmed_trend(blip, 6) == "falling"
    flip = ["falling"] * 20 + ["sideways"] * 6
    assert confirmed_trend(flip, 6) == "sideways"
    assert confirmed_trend(["falling"] * 20 + ["sideways"] * 5, 6) == "falling"


def test_previous_run_returns_label_and_length_of_the_run_before_the_current_one():
    assert previous_run(["a"] * 3 + ["b"] * 5 + ["c"] * 2) == ("b", 5)
    assert previous_run(["a"] * 4) is None


# ---------- HTML helpers ----------
def test_to_plain_strips_tags_and_unescapes_entities():
    assert to_plain("<b>Head</b> a &amp; b &lt;c&gt; <i>slanted</i>") == "Head a & b <c> slanted"


def test_fmt_ts_is_year_month_day_hour_minute_utc():
    assert fmt_ts(1_795_000_000_000) == "2026-11-18 11:06"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", fmt_ts(1_795_000_000_000))


# ---------- template 1: trend change ----------
TRENDS = {"4h": "falling", "1d": "falling", "1w": "sideways"}
TREND_HTML = (
    "🔄 <b>BTC Market Monitor — Trend change</b>\n\n"
    "<b>Regime A (Main trend):</b> Falling ➔ <b>Sideways</b>\n"
    "• <b>Volatility:</b> Normal (64th percentile)\n"
    "• <b>Current BTC price:</b> $89,455\n"
    "• <b>Previous trend lasted:</b> 14 days <i>(avg. 6.7 d)</i>\n\n"
    "<b>Multi-timeframe compass:</b>\n"
    "• 4h: Falling | 1d: Falling | 1w: Sideways\n\n"
    "📊 <i>Historical follow-up after Sideways: Falling 51%, Rising 49%. (Descriptive analysis, not trading advice).</i>"
)


def trend_msg(**over):
    args = dict(which="Regime A (Main trend)", old="falling", new="sideways", vol="normal", vol_pct=0.64,
                price=89455.0, prev_days=14, mean_days=6.7, trends=TRENDS,
                next_probs=[("falling", 0.51), ("rising", 0.49)])
    args.update(over)
    return msg_trend(**args)


def test_trend_message_matches_the_template_exactly():
    m = trend_msg()
    assert isinstance(m, Msg) and m.html == TREND_HTML


def test_trend_message_plain_text_has_no_tags():
    p = trend_msg().plain
    assert "<" not in p and p.startswith("🔄 BTC Market Monitor — Trend change\n\nRegime A (Main trend): Falling ➔ Sideways")
    assert "• Previous trend lasted: 14 days (avg. 6.7 d)" in p


def test_trend_message_leaves_out_lines_it_has_no_data_for():
    m = trend_msg(prev_days=None, vol_pct=None, price=None, next_probs=[])
    assert "Previous trend lasted" not in m.html
    assert "• <b>Volatility:</b> Normal\n" in m.html                       # without percentile
    assert "• <b>Current BTC price:</b> not available" in m.html
    assert "Historical follow-up: not enough history" in m.html


def test_trend_message_without_mean_still_shows_the_previous_duration():
    assert "<b>Previous trend lasted:</b> 1 day\n" in trend_msg(prev_days=1, mean_days=None).html


def test_dynamic_values_are_html_escaped_but_plain_text_is_not():
    m = trend_msg(which="Regime <A> & co")
    assert "<b>Regime &lt;A&gt; &amp; co:</b>" in m.html and "Regime <A> & co:" in m.plain


# ---------- template 2: special condition ----------
def patterns(holds, name="Short squeeze setup"):
    return [{"kind": "combo", "label": name, "horizon": h, "holds": holds} for h in ("1d", "7d")]


COMBO_HTML = (
    "⚡ <b>BTC Market Monitor — Special condition active</b>\n\n"
    "<b>Pattern:</b> Short squeeze setup\n"
    "• <b>Regime A:</b> Falling / Normal\n"
    "• <b>Key value:</b> Funding rate -0.0150% per 8 hours (4th percentile of 90 days)\n"
    "• <b>Current BTC price:</b> $89,455\n\n"
    "⚠️ <i>Note: rare market condition (does not hold up significantly in the out-of-sample check). For information only.</i>"
)


def test_combo_message_matches_the_template_exactly():
    m = msg_combo("Short squeeze setup", "falling/normal",
                  "Funding rate -0.0150% per 8 hours (4th percentile of 90 days)", 89455.0, patterns(False))
    assert m.html == COMBO_HTML


def test_combo_disclaimer_follows_the_real_validation_result():
    kw = dict(name="Short squeeze setup", regime="falling/normal", key="x", price=1.0)
    ok = msg_combo(kw["name"], kw["regime"], kw["key"], kw["price"], patterns(True)).html
    few = msg_combo(kw["name"], kw["regime"], kw["key"], kw["price"], patterns(None)).html
    none = msg_combo(kw["name"], kw["regime"], kw["key"], kw["price"], []).html
    assert "does hold up in the out-of-sample check" in ok and "does not hold up significantly" not in ok
    assert "too little data for the out-of-sample check" in few
    assert "not yet tested in the out-of-sample check" in none
    assert all("For information only." in t for t in (ok, few, none))


def test_combo_key_values():
    f = {"funding": -0.00015, "fund_pct": 0.04, "ret24": -0.042, "volratio": 2.34}
    assert combo_key_value("Short squeeze setup", f) == "Funding rate -0.0150% per 8 hours (4th percentile of 90 days)"
    assert combo_key_value("Long crowding", {**f, "funding": 0.0003, "fund_pct": 0.93}) == \
        "Funding rate +0.0300% per 8 hours (93rd percentile of 90 days)"
    assert combo_key_value("Panic bottom", f) == "24h return -4.2% on volume 2.3x the 20-day average"
    assert combo_key_value("Quiet breakout", {"volratio": 1.84}) == "Volume 1.8x the 20-day average"
    assert combo_key_value("Panic bottom", {}) == "not available"


def test_only_four_rare_conditions_are_alertable():
    assert set(ALERT_COMBOS) == {"Short squeeze setup", "Long crowding", "Panic bottom", "Quiet breakout"}
    assert set(COMBO_INFO) == set(ALERT_COMBOS)


# ---------- template 3: data warning ----------
STALE_HTML = (
    "🔴 <b>BTC Market Monitor — Data warning</b>\n\n"
    "The candle data is more than <b>3 hours behind</b>.\n"
    "• <b>Last candle:</b> 2026-11-19 16:00\n"
    "• <b>Gaps in the last 24h:</b> 2\n\n"
    "Check the data sync on the server."
)


def test_stale_message_matches_the_template_exactly():
    assert msg_stale("yes", "2026-11-19 16:00", 2).html == STALE_HTML


def test_stale_message_without_known_gaps_says_so():
    assert "• <b>Gaps in the last 24h:</b> unknown" in msg_stale("yes", "2026-11-19 16:00", None).html


def test_recovery_and_analysis_messages_keep_the_same_style():
    r = msg_recovered()
    assert r.html.startswith("✅ <b>BTC Market Monitor — Data up to date again</b>") and "up to date again" in r.plain
    a = msg_analysis("error", ["last analysis run failed: x"])
    assert a.html.startswith("🔴 <b>BTC Market Monitor — Analysis warning</b>") and "failed: x" in a.plain
    assert msg_analysis("ok", []).html.startswith("✅ <b>BTC Market Monitor — Analysis back to normal</b>")
