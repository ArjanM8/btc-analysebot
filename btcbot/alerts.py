"""Decision logic and message templates for notifications.

What counts as a change, when we send, and never the same thing twice: the last notified state per signal
is stored in the alert_state table, so a restart or a second run never sends anything twice. The first time
a signal is seen is a silent baseline.

Messages are a `Msg` with an HTML version (Telegram, parse_mode HTML) and a plain-text version
(webhooks and logs). All dynamic values are escaped, so an odd character cannot break the formatting.
"""
import html as _html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from btcbot.regimes_rules import confirm_states

log = logging.getLogger("btcbot.alerts")
H_MS = 3_600_000

TREND_COOLDOWN_H = 6      # minimum time between two trend notifications for the same signal
COMBO_COOLDOWN_H = 24     # same for a composite condition (prevents on/off flicker)

# Only the rare, event-like conditions are notified. The other composite patterns
# (dip/rally tension, overextended trend) are common states and stay on the dashboard.
ALERT_COMBOS = ("Short squeeze setup", "Long crowding", "Panic bottom", "Quiet breakout")
COMBO_INFO = {
    "Short squeeze setup": "trend falling, but the funding rate is extremely low (bottom 10% of the past 90 days)",
    "Long crowding": "trend rising, but the funding rate is extremely high (top 10% of the past 90 days)",
    "Panic bottom": "falling/wild regime, a drop of more than 3% in 24 hours and at least 2x the usual volume",
    "Quiet breakout": "regime switches from sideways/calm to rising, with more than 1.5x the usual volume",
}


def confirmed_trend(trends: list[str], bars: int) -> str:
    """The trend as confirmed after `bars` consecutive bars (filters hourly flicker for notifications)."""
    return confirm_states(list(trends), bars)[-1]


def previous_run(series: list[str]) -> tuple[str, int] | None:
    """(label, length in bars) of the period right before the running one; None if there is none."""
    runs: list[list] = []
    for i, v in enumerate(series):
        if i and v == series[i - 1]:
            runs[-1][1] += 1
        else:
            runs.append([v, 1])
    return (runs[-2][0], runs[-2][1]) if len(runs) >= 2 else None


# ---------- formatting helpers ----------
@dataclass
class Msg:
    html: str    # for Telegram (parse_mode HTML)
    plain: str   # for webhooks, logs and as a fallback


def to_plain(html_text: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", html_text))


def _make(html_text: str) -> Msg:
    return Msg(html=html_text, plain=to_plain(html_text))


def _e(value) -> str:
    return _html.escape(str(value), quote=False)


def cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def fmt_usd(x: float) -> str:
    return f"${x:,.0f}"


def fmt_num(x: float, d: int = 1) -> str:
    return f"{x:.{d}f}"


def fmt_pct(x: float, d: int = 2, sign: bool = False) -> str:
    return f"{x * 100:{'+' if sign else ''}.{d}f}%"


def ordinal(n: int) -> str:
    """1 -> 1st, 2 -> 2nd, 11 -> 11th, 64 -> 64th."""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def fmt_ts(ms: int) -> str:
    """Date and time as 'YYYY-MM-DD HH:MM' in UTC."""
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


# ---------- state ----------
def load_state(con) -> dict[str, tuple[str, int]]:
    return {r["key"]: (r["value"], r["ts"]) for r in con.execute("select key,value,ts from alert_state")}


def _save(con, key: str, value: str, ts: int) -> None:
    """ts = time of the last real notification for this signal; 0 = never notified (no cooldown)."""
    con.execute("insert or replace into alert_state(key,value,ts) values(?,?,?)", (key, value, ts))
    con.commit()


def process_alerts(con, notifier, signals: dict, messages: dict, now_ms: int, cooldown_h: dict,
                   defaults: dict | None = None) -> list[str]:
    """Compares the current signals with the last notified state and sends what is new.

    - First time seen: silent baseline (unless there is a default state that differs, e.g. 'stale').
    - Change within the cooldown: send nothing and keep the old state (look again later).
    - Failed delivery: state unchanged, so the next run tries again.
    - Without a channel the state silently moves along, so enabling it later does not send old notifications.
    - A message function that returns None marks a silent change (e.g. condition off again).
    - A message function may return a `Msg` (html + plain text) or plain text.
    Returns the plain text of the messages that were sent.
    """
    defaults = defaults or {}
    state = load_state(con)
    sent: list[str] = []
    for key, new in signals.items():
        if new is None:
            continue
        if key in state:
            old, last_notified = state[key]
            if old == new:
                continue
        else:
            old, last_notified = defaults.get(key), 0
            if old is None or old == new:
                _save(con, key, new, 0)          # silent baseline: nothing notified yet, so no cooldown either
                continue
        msg = messages[key](old, new)
        if msg is None:
            _save(con, key, new, last_notified)  # silent change (no cooldown): time of the last notification stays
            continue
        if last_notified and now_ms - last_notified < cooldown_h.get(key, 0) * H_MS:
            continue                             # too soon after the previous notification: keep the state, look again later
        plain, html_text = (msg.plain, msg.html) if isinstance(msg, Msg) else (msg, None)
        if notifier.enabled:
            ok = notifier.send(plain, html=html_text) if html_text else notifier.send(plain)
            if not ok:
                log.error("notification %s not sent; next run will retry", key)
                continue
        _save(con, key, new, now_ms)
        if notifier.enabled:
            sent.append(plain)
    return sent


# ---------- template 1: trend change ----------
def msg_trend(which: str, old: str, new: str, vol: str, vol_pct: float | None, price: float | None,
              prev_days: int | None, mean_days: float | None, trends: dict, next_probs: list) -> Msg:
    """`which` e.g. 'Regime A (Main trend)' or 'Compass 1w'. Lines without data are left out."""
    vol_txt = cap(vol) + (f" ({ordinal(round(vol_pct * 100))} percentile)" if vol_pct is not None else "")
    lines = ["🔄 <b>BTC Market Monitor — Trend change</b>", "",
             f"<b>{_e(which)}:</b> {_e(cap(old))} ➔ <b>{_e(cap(new))}</b>",
             f"• <b>Volatility:</b> {_e(vol_txt)}",
             f"• <b>Current BTC price:</b> {fmt_usd(price) if price else 'not available'}"]
    if prev_days is not None:
        line = f"• <b>Previous trend lasted:</b> {prev_days} {'day' if prev_days == 1 else 'days'}"
        if mean_days is not None:
            line += f" <i>(avg. {fmt_num(mean_days, 1)} d)</i>"
        lines.append(line)
    tf = lambda key: _e(cap(trends[key])) if trends.get(key) else "–"
    lines += ["", "<b>Multi-timeframe compass:</b>", f"• 4h: {tf('4h')} | 1d: {tf('1d')} | 1w: {tf('1w')}", ""]
    if next_probs:
        items = ", ".join(f"{cap(t)} {round(p * 100)}%" for t, p in next_probs)
        follow = f"Historical follow-up after {cap(new)}: {items}."
    else:
        follow = "Historical follow-up: not enough history."
    lines.append(f"📊 <i>{_e(follow)} (Descriptive analysis, not trading advice).</i>")
    return _make("\n".join(lines))


# ---------- template 2: special condition ----------
def combo_key_value(name: str, kv: dict) -> str:
    """The key value belonging to a pattern, as short text."""
    def have(*keys):
        return all(kv.get(k) is not None for k in keys)
    if name in ("Short squeeze setup", "Long crowding") and have("funding", "fund_pct"):
        return (f"Funding rate {fmt_pct(kv['funding'], 4, sign=True)} per 8 hours "
                f"({ordinal(round(kv['fund_pct'] * 100))} percentile of 90 days)")
    if name == "Panic bottom" and have("ret24", "volratio"):
        return f"24h return {fmt_pct(kv['ret24'], 1, sign=True)} on volume {fmt_num(kv['volratio'], 1)}x the 20-day average"
    if name == "Quiet breakout" and have("volratio"):
        return f"Volume {fmt_num(kv['volratio'], 1)}x the 20-day average"
    return "not available"


def _validation_phrase(name: str, patterns: list[dict]) -> str:
    """What the out-of-sample check says about this pattern, for the disclaimer (follows the real outcome)."""
    rows = [p for p in patterns if p.get("kind") == "combo" and p.get("label") == name]
    if not rows:
        return "not yet tested in the out-of-sample check"
    if any(p["holds"] is True for p in rows):
        return "does hold up in the out-of-sample check"
    if all(p["holds"] is None for p in rows):
        return "too little data for the out-of-sample check"
    return "does not hold up significantly in the out-of-sample check"


def msg_combo(name: str, regime_label: str, key_value: str, price: float | None, patterns: list[dict]) -> Msg:
    trend, _, vol = regime_label.partition("/")
    lines = ["⚡ <b>BTC Market Monitor — Special condition active</b>", "",
             f"<b>Pattern:</b> {_e(name)}",
             f"• <b>Regime A:</b> {_e(cap(trend))} / {_e(cap(vol))}",
             f"• <b>Key value:</b> {_e(key_value)}",
             f"• <b>Current BTC price:</b> {fmt_usd(price) if price else 'not available'}", "",
             f"⚠️ <i>Note: rare market condition ({_e(_validation_phrase(name, patterns))}). For information only.</i>"]
    return _make("\n".join(lines))


# ---------- template 3: data warning (+ recovery and analysis in the same style) ----------
def msg_stale(new: str, last_candle: str, gaps: int | None) -> Msg:
    if new != "yes":
        return msg_recovered()
    lines = ["🔴 <b>BTC Market Monitor — Data warning</b>", "",
             "The candle data is more than <b>3 hours behind</b>.",
             f"• <b>Last candle:</b> {_e(last_candle)}",
             f"• <b>Gaps in the last 24h:</b> {gaps if gaps is not None else 'unknown'}", "",
             "Check the data sync on the server."]
    return _make("\n".join(lines))


def msg_recovered() -> Msg:
    return _make("✅ <b>BTC Market Monitor — Data up to date again</b>\n\nThe candle data is up to date again.")


def msg_analysis(new: str, warnings: list[str]) -> Msg:
    if new == "error":
        bullets = "\n".join(f"• {_e(w)}" for w in warnings)
        return _make("🔴 <b>BTC Market Monitor — Analysis warning</b>\n\n" + bullets +
                     "\n\nCheck the nightly analysis on the server.")
    return _make("✅ <b>BTC Market Monitor — Analysis back to normal</b>\n\nThe nightly analysis is running as expected again.")
