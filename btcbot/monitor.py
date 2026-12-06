"""Hourly monitor: refreshes regime A, the compass and composite conditions, and sends notifications.

Runs every hour (btcbot-monitor.timer). Closed candles only; all labels are causal, so updating just the
tail gives exactly the same series as the nightly full analysis.
The HMM model (regime B), the tests and the patterns are only updated overnight.
"""
import argparse
import json
import logging
import os
import sys
import time

import pandas as pd

from btcbot.alerts import (
    ALERT_COMBOS, COMBO_COOLDOWN_H, TREND_COOLDOWN_H, Msg, _make, combo_key_value, confirmed_trend, fmt_ts,
    fmt_usd, msg_analysis, msg_combo, msg_recovered, msg_stale, msg_trend, previous_run, process_alerts,
)
from btcbot.combos import combo_signals_from_db, masks_from_signals
from btcbot.livedata import gaps_24h as _gaps_24h
from btcbot.livedata import last_close_ts as _last_close_ts
from btcbot.livedata import latest_price as _latest_price
from btcbot.livedata import meta as _meta
from btcbot.compass import run_compass
from btcbot.db import connect, init_schema
from btcbot.features import build_features
from btcbot.health import STALE_1H_MIN, health_report
from btcbot.notify import Notifier, load_env_file
from btcbot.regimes_rules import atr_percentile, confirm_states, label_rules
from btcbot.run_analysis import (
    CONFIRM_BARS, MIN_ROWS, TREND_CONFIRM_BARS, _put_meta, _why, rules_transition_meta,
)
from btcbot.transitions import trend_labels

log = logging.getLogger("btcbot.monitor")
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
ACTIVE_WINDOW = 3              # a condition counts as active if it occurred in the last 3 hourly bars
TREND_NOTIFY_CONFIRM_H = 6     # trend notification only once the new trend holds for 6 hours (notifications only)
REFRESH_BARS = 96              # when refreshing regime A, rewrite at least the last 96 hours
# Example messages: per pattern a regime and key values that genuinely satisfy that pattern's definition.
# Deliberately fictional (only the price is real): real current values could contradict the pattern.
SAMPLES = {
    "Short squeeze setup": ("falling/normal", {"funding": -0.00015, "fund_pct": 0.04}),
    "Long crowding": ("rising/normal", {"funding": 0.0003, "fund_pct": 0.93}),
    "Panic bottom": ("falling/wild", {"ret24": -0.042, "volratio": 2.3}),
    "Quiet breakout": ("rising/normal", {"volratio": 1.8}),
}


def _patterns(con) -> list[dict]:
    return [{**dict(r), "holds": None if r["holds"] is None else bool(r["holds"])}
            for r in con.execute("select kind,label,horizon,holds from patterns")]


def _last(series: pd.Series):
    v = series.iloc[-1]
    return None if pd.isna(v) else float(v)


KEY_VALUE_NAMES = ("funding", "fund_pct", "ret24", "volratio")


def trigger_values(mask: pd.Series, rules: pd.Series, signals: dict, window: int = ACTIVE_WINDOW) -> dict | None:
    """Regime and key values on the LAST bar within the window on which the condition was true.

    A condition counts as active if it occurred in the last `window` bars, but may already be false on the very
    last bar. The message must show what caused the condition, not the values of right now.
    """
    tail = mask.iloc[-window:]
    if not tail.any():
        return None
    pos = tail[tail].index[-1]
    return {"regime_label": rules.loc[pos],
            "key_values": {k: (None if pd.isna(signals[k].loc[pos]) else float(signals[k].loc[pos]))
                           for k in KEY_VALUE_NAMES}}


def compute_live(con) -> dict | None:
    """Regime A and composite conditions on the latest closed hourly bar; None without enough data."""
    df = build_features(con, "1h")
    if len(df) < MIN_ROWS:
        return None
    rules = label_rules(df, confirm=CONFIRM_BARS, trend_confirm=TREND_CONFIRM_BARS)
    trend = trend_labels(rules).tolist()
    conf_series = confirm_states(trend, TREND_NOTIFY_CONFIRM_H)
    prev = previous_run(conf_series)
    signals = combo_signals_from_db(con, rules)
    masks = masks_from_signals(rules, signals)
    triggers = {n: trigger_values(masks[n], rules, signals) for n in ALERT_COMBOS}
    active = [n for n in ALERT_COMBOS if triggers[n]]
    pct = atr_percentile(df).iloc[-1]
    regime_label = rules.iloc[-1]
    return {
        "df": df, "rules": rules, "as_of": int(df.index[-1]), "regime_label": regime_label,
        "trend": regime_label.split("/")[0], "vol": regime_label.split("/")[1],
        "vol_pct": None if pd.isna(pct) else float(pct),
        "trend_confirmed": confirmed_trend(trend, TREND_NOTIFY_CONFIRM_H),
        "prev_label": prev[0] if prev else None,
        "prev_days": round(prev[1] / 24) if prev else None,
        "active": active, "triggers": triggers, "price": _latest_price(con),
        "key_values": {k: _last(signals[k]) for k in KEY_VALUE_NAMES},
    }


def refresh_rules(con, live: dict) -> bool:
    """Updates the stored regime A series and its figures up to the latest hourly bar.

    Does nothing as long as the full analysis has never run (then there is no series to extend).
    """
    last = con.execute("select max(ts) from regimes where kind='rules' and tf='1h'").fetchone()[0]
    if last is None:
        return False
    since = last - REFRESH_BARS * HOUR_MS
    rows = [("rules", "1h", int(ts), lab) for ts, lab in live["rules"].items() if ts >= since]
    con.executemany("insert or replace into regimes(kind,tf,ts,label) values(?,?,?,?)", rows)
    transitions = _meta(con, "transitions") or {}
    transitions.update(rules_transition_meta(live["rules"]))
    _put_meta(con, "transitions", transitions)
    _put_meta(con, "why", _why(live["df"]))
    con.commit()
    return True


# ---------- filling the messages with current figures ----------
def _overview(compass) -> dict:
    tfs = (compass or {}).get("tfs") or {}
    return {tf: tfs[tf]["trend"] for tf in ("4h", "1d", "1w") if tfs.get(tf)}


def _top2(probs: dict) -> list[tuple[str, float]]:
    return sorted(probs.items(), key=lambda kv: -kv[1])[:2]


def _trend_a_message(old: str, new: str, live: dict, transitions: dict, compass, price) -> Msg:
    tr = (transitions or {}).get("rules_trend") or {}
    matches = live["prev_label"] == old                       # only quote a duration if it really was the old trend
    mean = ((tr.get("stats") or {}).get(old) or {}).get("mean") if matches else None
    nxt = ((tr.get("next") or {}).get(new) or {}).get("to") or {}
    return msg_trend("Regime A (Main trend)", old, new, live["vol"], live["vol_pct"], price,
                     live["prev_days"] if matches else None, mean, _overview(compass),
                     _top2({t: v["p"] for t, v in nxt.items()}))


def _compass_message(tf: str, old: str, new: str, compass: dict, price) -> Msg:
    e, mult = compass["tfs"][tf], (1 if tf == "1d" else 7)   # bars -> days
    matches = e.get("prev_trend") == old and e.get("prev_bars")
    mean = e["mean_bars"].get(old) if matches else None
    return msg_trend(f"Compass {tf}", old, new, e["label"].split("/")[1], e.get("atr_percentile"), price,
                     e["prev_bars"] * mult if matches else None, mean * mult if mean is not None else None,
                     _overview(compass), _top2(e.get("next") or {}))


def _stale_message(con, health: dict, now_ms: int):
    def build(old, new):
        if new != "yes":
            return msg_recovered()
        c = health["candles"]
        tf = "1h" if (c["1h_age_min"] is None or c["1h_age_min"] > STALE_1H_MIN) else "1d"
        ts = _last_close_ts(con, tf)
        return msg_stale("yes", fmt_ts(ts) if ts else "unknown", _gaps_24h(con, now_ms))
    return build


def run_monitor(con, notifier, now_ms: int | None = None, force_active=None) -> list[str]:
    """One hourly round. Returns the messages that were sent. `force_active` is a test/admin hook."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    patterns = _patterns(con)
    signals: dict[str, str] = {}
    messages: dict = {}

    live = compute_live(con)
    compass = run_compass(con)
    if live:
        refresh_rules(con, live)
        active = list(force_active) if force_active is not None else live["active"]
        triggers = {n: (live["triggers"].get(n) or {"regime_label": live["regime_label"], "key_values": live["key_values"]})
                    for n in active}      # the values on which the condition was true (fallback: the current ones)
        _put_meta(con, "combos_now", {"as_of": live["as_of"], "active": active,
                                      "key_values": live["key_values"], "triggers": triggers})
        transitions = _meta(con, "transitions")
        signals["trend_a"] = live["trend_confirmed"]
        messages["trend_a"] = lambda old, new: _trend_a_message(old, new, live, transitions, compass, live["price"])
        def combo_message(name):
            def build(old, new):
                if new != "on":
                    return None
                tv = live["triggers"].get(name) or {"regime_label": live["regime_label"], "key_values": live["key_values"]}
                return msg_combo(name, tv["regime_label"], combo_key_value(name, tv["key_values"]), live["price"], patterns)
            return build

        for name in ALERT_COMBOS:
            signals[f"combo:{name}"] = "on" if name in active else "off"
            messages[f"combo:{name}"] = combo_message(name)
    if compass:
        price = _latest_price(con)
        for tf in ("1d", "1w"):
            entry = compass["tfs"].get(tf)
            if entry:
                signals[f"trend_{tf}"] = entry["trend"]
                messages[f"trend_{tf}"] = lambda old, new, tf=tf: _compass_message(tf, old, new, compass, price)

    _, health = health_report(con, now_ms)
    signals["stale"] = "yes" if health["data_warnings"] else "no"
    messages["stale"] = _stale_message(con, health, now_ms)
    signals["analysis"] = "error" if health["analysis_warnings"] else "ok"
    messages["analysis"] = lambda old, new: msg_analysis(new, health["analysis_warnings"])

    cooldowns = {k: TREND_COOLDOWN_H for k in ("trend_a", "trend_1d", "trend_1w")}
    cooldowns.update({f"combo:{n}": COMBO_COOLDOWN_H for n in ALERT_COMBOS})
    sent = process_alerts(con, notifier, signals, messages, now_ms, cooldowns,
                          defaults={"stale": "no", "analysis": "ok"})
    _put_meta(con, "monitor_status", {"ts": now_ms})
    con.commit()
    return sent


# ---------- examples and test messages ----------
def _example(msg: Msg) -> Msg:
    """Appends '(EXAMPLE)' to the title (the first bold span)."""
    return _make(msg.html.replace("</b>", " (EXAMPLE)</b>", 1))


def _examples(con, now_ms: int) -> dict[str, list[Msg]]:
    """Example messages per kind, filled with the current price, the compass and real statistics where possible."""
    patterns = _patterns(con)
    compass = _meta(con, "compass") or {"tfs": {}}
    price = _latest_price(con)
    trends = _overview(compass) or {"4h": "falling", "1d": "falling", "1w": "sideways"}
    live = compute_live(con)
    vol, vol_pct = (live["vol"], live["vol_pct"]) if live else ("normal", 0.64)
    trend_msgs = [_example(msg_trend("Regime A (Main trend)", "falling", "sideways", vol, vol_pct, price, 14, 6.7,
                                     trends, [("falling", 0.51), ("rising", 0.49)])),
                  _example(msg_trend("Compass 1d", "falling", "sideways", vol, vol_pct, price, 9, 5.1, trends,
                                     [("falling", 0.55), ("rising", 0.45)])),
                  _example(msg_trend("Compass 1w", "sideways", "rising", vol, vol_pct, price, 7, 4.0, trends,
                                     [("falling", 0.50), ("sideways", 0.50)]))]
    cond_msgs = [_example(msg_combo(n, SAMPLES[n][0], combo_key_value(n, SAMPLES[n][1]), price, patterns))
                 for n in ALERT_COMBOS]
    ts = _last_close_ts(con, "1h")
    data_msgs = [_example(msg_stale("yes", fmt_ts(ts) if ts else "unknown", _gaps_24h(con, now_ms))),
                 _example(msg_recovered()),
                 _example(msg_analysis("error", ["last analysis run failed: example error"]))]
    return {"trend": trend_msgs, "condition": cond_msgs, "data": data_msgs}


def preview_messages(con, now_ms: int | None = None) -> list[str]:
    """Plain text of all example messages, to review the wording without sending anything."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    ex = _examples(con, now_ms)
    return [m.plain for kind in ("trend", "condition", "data") for m in ex[kind]]


def send_test(con, notifier, kind: str = "test", now_ms: int | None = None) -> int:
    """Sends test messages and returns the number of delivered messages.

    test    = a single short message to check formatting and .env
    trend / condition / data = one example of that template
    all     = the three templates, each as an example
    """
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    price = _latest_price(con)
    if kind == "test":
        msgs = [_make("\n".join([
            "🧪 <b>BTC Market Monitor — Test message</b>", "",
            "<b>Formatting:</b> bold, <i>italic</i> and bullet lists",
            "• <b>Notifications:</b> working",
            f"• <b>Current BTC price:</b> {fmt_usd(price) if price else 'not available'}", "",
            "<i>If you can read this, notifications and formatting work. Descriptive, not advice.</i>"]))]
    else:
        ex = _examples(con, now_ms)
        picks = {"trend": ex["trend"][:1], "condition": ex["condition"][:1], "data": ex["data"][:1],
                 "all": ex["trend"][:1] + ex["condition"][:1] + ex["data"][:1]}
        if kind not in picks:
            raise ValueError(f"unknown kind {kind!r}")
        msgs = picks[kind]
    return sum(1 for m in msgs if notifier.send(m.plain, html=m.html))


def test_telegram_cli(kind: str = "test") -> int:
    """Shared CLI for --test-telegram: reads .env, sends test message(s), returns an exit code."""
    load_env_file(os.environ.get("BTCBOT_ENV_FILE", "/opt/btcbot/.env"))
    notifier = Notifier()
    if not notifier.enabled:
        print("No channel configured: set BTCBOT_TELEGRAM_TOKEN + BTCBOT_TELEGRAM_CHAT_ID (and/or BTCBOT_WEBHOOK_URL) in .env")
        return 1
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    init_schema(con)
    n = send_test(con, notifier, kind)
    print(f"Sent: {n} message(s)." if n else "Sending failed (see the log line above).")
    return 0 if n else 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Hourly BTC monitor")
    parser.add_argument("--preview", action="store_true", help="show example messages and exit (sends nothing)")
    parser.add_argument("--test-telegram", nargs="?", const="test", choices=["test", "trend", "condition", "data", "all"],
                        help="send a single test message (or an example of a template) and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.test_telegram:
        sys.exit(test_telegram_cli(args.test_telegram))
    load_env_file(os.environ.get("BTCBOT_ENV_FILE", "/opt/btcbot/.env"))
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    init_schema(con)
    if args.preview:
        for text in preview_messages(con):
            print(text + "\n")
        return
    notifier = Notifier()
    if not notifier.enabled:
        log.info("notifications are off (no channel configured); state is still tracked")
    sent = run_monitor(con, notifier)
    log.info("monitor done, %d notification(s) sent", len(sent))


if __name__ == "__main__":
    main()
