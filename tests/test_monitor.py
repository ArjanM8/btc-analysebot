import json
import re

import numpy as np
import pytest

from btcbot.alerts import load_state
from btcbot.db import connect, init_schema
from btcbot.features import build_features
from btcbot.monitor import compute_live, preview_messages, run_monitor, send_test
from btcbot.regimes_rules import label_rules
from btcbot.run_analysis import CONFIRM_BARS, TREND_CONFIRM_BARS, parse_args, run_and_record

HOUR, DAY = 3_600_000, 86_400_000
MONDAY = 1_704_067_200_000
HOURS, DAYS = 3000, 1700
END = MONDAY + HOURS * HOUR            # close of the last hourly candle
NOW = END + 10 * 60_000                # 10 minutes later: everything fresh


class FakeNotifier:
    def __init__(self, enabled=True):
        self.enabled, self.sent, self.htmls = enabled, [], []

    def send(self, text, html=None):
        self.sent.append(text)
        self.htmls.append(html)
        return True


def make_live_con(tmp_path, extra_hours=0):
    con = connect(str(tmp_path / "m.db"))
    init_schema(con)
    rng = np.random.default_rng(21)
    hc = 20_000 * np.exp(np.cumsum(rng.normal(0, 0.004, HOURS + extra_hours)))
    dc = 20_000 * np.exp(np.cumsum(rng.normal(0, 0.02, DAYS)))
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values('1h',?,?,?,?,?,?)",
                    [(MONDAY + i * HOUR, c, c * 1.002, c * .998, c, 10.0 + abs(np.sin(i)) * 5) for i, c in enumerate(hc)])
    d0 = END - DAYS * DAY               # the last daily candle also closes at END
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values('1d',?,?,?,?,?,?)",
                    [(d0 + i * DAY, c, c * 1.01, c * .99, c, 100.0) for i, c in enumerate(dc)])
    con.commit()
    run_and_record(con, now_ms=NOW)
    return con


def meta(con, key):
    r = con.execute("select v from meta where k=?", (key,)).fetchone()
    return json.loads(r[0]) if r else None


def test_first_run_writes_baseline_and_sends_nothing(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    sent = run_monitor(con, n, now_ms=NOW)
    assert sent == [] and n.sent == []
    state = load_state(con)
    assert {"trend_a", "trend_1d", "trend_1w", "stale", "analysis"} <= set(state)
    assert {f"combo:{c}" for c in ("Short squeeze setup", "Long crowding", "Panic bottom", "Quiet breakout")} <= set(state)
    assert state["stale"][0] == "no" and state["analysis"][0] == "ok"
    assert meta(con, "monitor_status")["ts"] == NOW and meta(con, "compass") and meta(con, "combos_now") is not None


def test_combos_now_carries_the_current_key_values_and_the_trigger_values_for_the_bot(tmp_path):
    con = make_live_con(tmp_path)
    run_monitor(con, FakeNotifier(), now_ms=NOW)
    now = meta(con, "combos_now")
    assert set(now["key_values"]) == {"funding", "fund_pct", "ret24", "volratio"}
    assert set(now["triggers"]) == set(now["active"])                       # only for active conditions
    run_monitor(con, FakeNotifier(), now_ms=NOW, force_active=("Panic bottom",))
    forced = meta(con, "combos_now")
    assert forced["active"] == ["Panic bottom"] and "Panic bottom" in forced["triggers"]
    assert forced["triggers"]["Panic bottom"]["regime_label"]               # falls back to the current values


def test_second_run_repeats_nothing(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)
    assert run_monitor(con, n, now_ms=NOW + 3_600_000) == [] and n.sent == []


def test_a_trend_flip_is_sent_exactly_once(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)
    live = load_state(con)["trend_a"][0]
    other = "rising" if live != "rising" else "falling"
    con.execute("update alert_state set value=?, ts=? where key='trend_a'", (other, NOW - 100 * HOUR))   # simulate: a different trend was announced once
    con.commit()
    sent = run_monitor(con, n, now_ms=NOW)
    assert len(sent) == 1 and other.capitalize() in sent[0] and live.capitalize() in sent[0] and "Regime A" in sent[0]
    html = n.htmls[0]
    assert html.startswith("🔄 <b>BTC Market Monitor — Trend change</b>\n\n<b>Regime A (Main trend):</b> ")
    assert f"{other.capitalize()} ➔ <b>{live.capitalize()}</b>" in html
    assert "• <b>Current BTC price:</b> $" in html and "<b>Multi-timeframe compass:</b>\n• 4h: " in html
    assert html.rstrip().endswith("(Descriptive analysis, not trading advice).</i>")
    assert run_monitor(con, n, now_ms=NOW) == []


def test_a_1w_flip_is_sent_with_the_overview(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)
    live = load_state(con)["trend_1w"][0]
    other = "rising" if live != "rising" else "falling"
    con.execute("update alert_state set value=?, ts=? where key='trend_1w'", (other, NOW - 400 * HOUR))
    con.commit()
    sent = run_monitor(con, n, now_ms=NOW)
    assert len(sent) == 1 and "Compass 1w" in sent[0] and "4h" in sent[0] and "1d" in sent[0]
    assert "<b>Compass 1w:</b> " in n.htmls[0] and f"➔ <b>{live.capitalize()}</b>" in n.htmls[0]


def test_an_activating_condition_is_sent_with_caveats(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)
    # simulate that 'Panic bottom' was off before and is now active by mirroring the stored state
    con.execute("insert or replace into meta(k,v) values('combos_now', ?)", (json.dumps({"as_of": 1, "active": []}),))
    con.execute("update alert_state set value='off', ts=0 where key='combo:Panic bottom'")
    con.commit()
    from btcbot import monitor
    sent = monitor.run_monitor(con, n, now_ms=NOW, force_active=("Panic bottom",))
    assert len(sent) == 1 and "Panic bottom" in sent[0] and "For information only." in sent[0]
    html = n.htmls[0]
    assert html.startswith("⚡ <b>BTC Market Monitor — Special condition active</b>\n\n<b>Pattern:</b> Panic bottom\n• <b>Regime A:</b> ")
    assert "• <b>Key value:</b> " in html and "• <b>Current BTC price:</b> $" in html
    assert "⚠️ <i>Note: rare market condition (" in html


def test_stale_data_sends_one_warning_and_one_recovery(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)
    late = NOW + 5 * HOUR                                       # collector has been down for 5 hours
    sent = run_monitor(con, n, now_ms=late)
    assert len(sent) == 1 and "behind" in sent[0].lower() and "3 hours" in sent[0]
    html = n.htmls[0]
    assert html.startswith("🔴 <b>BTC Market Monitor — Data warning</b>\n\nThe candle data is more than <b>3 hours behind</b>.\n")
    assert re.search(r"• <b>Last candle:</b> \d{4}-\d{2}-\d{2} \d{2}:\d{2}\n• <b>Gaps in the last 24h:</b> \S+\n\nCheck the data sync on the server\.$", html)
    assert run_monitor(con, n, now_ms=late + HOUR) == []        # no repeat every hour
    con.execute("insert into candles(tf,ts,o,h,l,c,v) values('1h',?,1,1,1,1,1)", (late + HOUR - 2 * HOUR,))
    con.execute("insert into candles(tf,ts,o,h,l,c,v) values('1d',?,1,1,1,1,1)", (late - 5 * HOUR - DAY,))
    con.commit()
    back = run_monitor(con, n, now_ms=late + 2 * HOUR)
    assert len(back) == 1 and "up to date again" in back[0].lower()


def test_regime_rows_refreshed_hourly_equal_a_full_recompute(tmp_path):
    # causality: adding new bars and updating only the tail gives exactly the same series as recomputing everything
    con = make_live_con(tmp_path)
    rng = np.random.default_rng(5)
    last = con.execute("select c from candles where tf='1h' order by ts desc limit 1").fetchone()[0]
    for i in range(1, 7):
        last *= float(np.exp(rng.normal(0, 0.004)))
        con.execute("insert into candles(tf,ts,o,h,l,c,v) values('1h',?,?,?,?,?,?)",
                    (MONDAY + (HOURS - 1 + i) * HOUR, last, last * 1.002, last * .998, last, 12.0))
    con.commit()
    run_monitor(con, FakeNotifier(), now_ms=END + 6 * HOUR + 600_000)
    df = build_features(con, "1h")
    full = label_rules(df, confirm=CONFIRM_BARS, trend_confirm=TREND_CONFIRM_BARS)
    stored = {r["ts"]: r["label"] for r in con.execute("select ts,label from regimes where kind='rules' and tf='1h'")}
    assert [stored[t] for t in df.index] == full.tolist()
    assert meta(con, "why")["as_of"] == int(df.index[-1])
    assert meta(con, "transitions")["rules"]["current"]["label"] == full.iloc[-1]


def test_hmm_results_from_the_nightly_run_survive_the_hourly_refresh(tmp_path):
    con = make_live_con(tmp_path)
    before = meta(con, "transitions")
    run_monitor(con, FakeNotifier(), now_ms=NOW)
    after = meta(con, "transitions")
    assert after["hmm"] == before["hmm"] and "rules_trend" in after
    assert con.execute("select count(*) from regimes where kind='hmm'").fetchone()[0] > 0


def test_monitor_without_any_analysis_yet_does_not_crash(tmp_path):
    con = connect(str(tmp_path / "e.db"))
    init_schema(con)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)                      # empty database: only a 'behind' notification
    assert any("behind" in s.lower() for s in n.sent)


def test_preview_messages_cover_every_message_type_and_are_labelled_as_examples(tmp_path):
    con = make_live_con(tmp_path)
    run_monitor(con, FakeNotifier(), now_ms=NOW)
    texts = preview_messages(con, now_ms=NOW)
    assert len(texts) >= 6 and all("EXAMPLE" in t for t in texts)


def test_condition_examples_are_consistent_with_each_pattern_definition(tmp_path):
    # An example must not contradict its pattern: never mix real current values into a pattern they do not fit
    from btcbot.alerts import ALERT_COMBOS
    from btcbot.monitor import _examples
    con = make_live_con(tmp_path)
    text = {n: m.plain for n, m in zip(ALERT_COMBOS, _examples(con, NOW)["condition"])}

    squeeze = text["Short squeeze setup"]
    assert "Regime A: Falling /" in squeeze
    funding, pctl = re.search(r"Funding rate ([+-][\d.]+)% per 8 hours \((\d+)(?:st|nd|rd|th) percentile", squeeze).groups()
    assert funding.startswith("-") and int(pctl) <= 10

    crowding = text["Long crowding"]
    assert "Regime A: Rising /" in crowding
    funding, pctl = re.search(r"Funding rate ([+-][\d.]+)% per 8 hours \((\d+)(?:st|nd|rd|th) percentile", crowding).groups()
    assert funding.startswith("+") and int(pctl) >= 90

    panic = text["Panic bottom"]
    assert "Regime A: Falling / Wild" in panic
    ret, vol = re.search(r"24h return -([\d.]+)% on volume ([\d.]+)x", panic).groups()
    assert float(ret) > 3 and float(vol) >= 2

    breakout = text["Quiet breakout"]
    assert "Regime A: Rising /" in breakout
    assert float(re.search(r"Volume ([\d.]+)x", breakout).group(1)) > 1.5


def test_trigger_values_come_from_the_bar_where_the_condition_was_true():
    from btcbot.monitor import trigger_values
    import pandas as pd
    idx = pd.Index([0, 1, 2, 3, 4], name="ts")
    rules = pd.Series(["falling/wild", "falling/wild", "falling/normal", "sideways/calm", "rising/calm"], index=idx)
    sig = {k: pd.Series(v, index=idx) for k, v in {
        "funding": [0, 0, -0.0002, 0.0001, 0.0003], "fund_pct": [0.5, 0.5, 0.05, 0.4, 0.9],
        "ret24": [0, 0, 0, 0, 0], "volratio": [1, 1, 1, 1, 1]}.items()}
    mask = pd.Series([False, False, True, False, False], index=idx)          # true on bar 2, false again afterwards
    tv = trigger_values(mask, rules, sig, window=3)
    assert tv["regime_label"] == "falling/normal"                               # regime of bar 2, not of the last bar
    assert tv["key_values"]["funding"] == -0.0002 and tv["key_values"]["fund_pct"] == 0.05


def test_trigger_values_use_the_latest_true_bar_inside_the_window_and_none_outside_it():
    from btcbot.monitor import trigger_values
    import pandas as pd
    idx = pd.Index(range(6), name="ts")
    rules = pd.Series([f"r{i}/x" for i in range(6)], index=idx)
    sig = {k: pd.Series(range(6), index=idx, dtype=float) for k in ("funding", "fund_pct", "ret24", "volratio")}
    assert trigger_values(pd.Series([False, True, False, True, False, False], index=idx), rules, sig, 3)["regime_label"] == "r3/x"
    assert trigger_values(pd.Series([True, False, False, False, False, False], index=idx), rules, sig, 3) is None


def test_trigger_values_turn_missing_data_into_none_not_nan():
    from btcbot.monitor import trigger_values
    import pandas as pd
    idx = pd.Index(range(3), name="ts")
    rules = pd.Series(["falling/wild"] * 3, index=idx)
    sig = {k: pd.Series([float("nan")] * 3, index=idx) for k in ("funding", "fund_pct", "ret24", "volratio")}
    tv = trigger_values(pd.Series([False, False, True], index=idx), rules, sig, 3)
    assert tv["key_values"] == {"funding": None, "fund_pct": None, "ret24": None, "volratio": None}


def test_a_live_condition_message_uses_the_trigger_bar_values(tmp_path):
    con = make_live_con(tmp_path)
    live = compute_live(con)
    assert set(live["triggers"]) == {"Short squeeze setup", "Long crowding", "Panic bottom", "Quiet breakout"}
    for name, tv in live["triggers"].items():
        assert (tv is None) == (name not in live["active"])


def test_examples_never_use_the_live_key_values(tmp_path):
    from btcbot.alerts import ALERT_COMBOS
    from btcbot.monitor import _examples
    con = make_live_con(tmp_path)
    con.execute("insert or replace into funding(ts,rate) values(?,?)", (END - HOUR, 0.0099))   # absurd real value
    con.commit()
    squeeze = _examples(con, NOW)["condition"][ALERT_COMBOS.index("Short squeeze setup")].plain
    assert "0.9900" not in squeeze


def test_compute_live_exposes_price_previous_trend_and_key_values(tmp_path):
    con = make_live_con(tmp_path)
    live = compute_live(con)
    assert live["price"] > 0 and set(live["key_values"]) >= {"funding", "fund_pct", "ret24", "volratio"}
    assert live["prev_label"] is None or live["prev_label"] in ("rising", "falling", "sideways")
    assert live["vol"] in ("calm", "normal", "wild") and live["trend"] in ("rising", "falling", "sideways")


def test_a_flip_message_only_claims_a_previous_duration_when_the_old_trend_matches(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    run_monitor(con, n, now_ms=NOW)
    live = compute_live(con)
    other = next(t for t in ("rising", "falling", "sideways") if t not in (live["trend_confirmed"], live["prev_label"]))
    con.execute("update alert_state set value=?, ts=? where key='trend_a'", (other, NOW - 100 * HOUR))
    con.commit()
    sent = run_monitor(con, n, now_ms=NOW)
    assert len(sent) == 1 and "Previous trend lasted" not in sent[0]      # 'other' was not the trend right before


# ---------- test option ----------
def test_send_test_sends_one_formatted_test_message(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    assert send_test(con, n, "test", now_ms=NOW) == 1
    assert n.htmls[0].startswith("🧪 <b>BTC Market Monitor — Test message</b>") and "<i>" in n.htmls[0]
    assert "<b>" in n.htmls[0] and "If you can read this" in n.sent[0] and "<" not in n.sent[0]


def test_send_test_all_sends_the_three_real_templates_marked_as_examples(tmp_path):
    con = make_live_con(tmp_path)
    n = FakeNotifier()
    assert send_test(con, n, "all", now_ms=NOW) == 3
    titles = [h.split("\n")[0] for h in n.htmls]
    assert titles == ["🔄 <b>BTC Market Monitor — Trend change (EXAMPLE)</b>",
                      "⚡ <b>BTC Market Monitor — Special condition active (EXAMPLE)</b>",
                      "🔴 <b>BTC Market Monitor — Data warning (EXAMPLE)</b>"]


def test_send_test_single_kinds(tmp_path):
    con = make_live_con(tmp_path)
    for kind, emoji in (("trend", "🔄"), ("condition", "⚡"), ("data", "🔴")):
        n = FakeNotifier()
        assert send_test(con, n, kind, now_ms=NOW) == 1 and n.htmls[0].startswith(emoji)


def test_run_analysis_cli_has_a_test_telegram_option():
    assert parse_args([]).test_telegram is None
    assert parse_args(["--test-telegram"]).test_telegram == "test"
    assert parse_args(["--test-telegram", "all"]).test_telegram == "all"
