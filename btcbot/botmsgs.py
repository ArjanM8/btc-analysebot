"""The four messages of the Telegram menu, in the same HTML style as the notifications.

Everything comes from the most recently computed data in the database (the same source as the dashboard);
nothing is recomputed. Each message has an HTML version for Telegram and a plain-text version as a fallback.
"""
from btcbot.alerts import (
    Msg, _e, _make, _validation_phrase, cap, combo_key_value, fmt_num, fmt_pct, fmt_ts, fmt_usd, ordinal,
)
from btcbot.health import health_report
from btcbot.livedata import gaps_24h, latest_price
from btcbot.web.app import build_state

KINDS = ("status", "compass", "conditions", "health")
TF_NAMES = {"4h": "Short term (4h)", "1d": "Medium term (1d)", "1w": "Long term (1w)"}


def tf_duration(tf: str, hours: int) -> str:
    if tf == "4h":
        return f"{hours} hours" if hours < 48 else f"{hours // 24} days"
    if tf == "1d":
        d = hours // 24
        return "1 day" if d == 1 else f"{d} days"
    w = hours // 168
    return "1 week" if w == 1 else f"{w} weeks"


def _days(n: int) -> str:
    return "1 day" if n == 1 else f"{n} days"


def _hhmm(now_ms: int) -> str:
    return fmt_ts(now_ms)[-5:] + " UTC"


def _regime(label: str) -> str:
    trend, _, vol = label.partition("/")
    return f"{_e(cap(trend))} / {_e(cap(vol))}"


def _dur(transitions, kind: str, label: str):
    """(days, mean) of the running period, only if it belongs to `label`."""
    tr = (transitions or {}).get(kind) or {}
    cur = tr.get("current")
    if not cur or cur.get("label") != label:
        return None
    return cur["days"], ((tr.get("stats") or {}).get(label) or {}).get("mean")


def _mean(mean) -> str:
    return f" <i>(avg. {fmt_num(mean, 1)} d)</i>" if mean is not None else ""


def _age(minutes) -> str:
    if minutes is None:
        return "no data"
    return f"{minutes:.0f} min ago" if minutes < 120 else f"{fmt_num(minutes / 60, 1)} hours ago"


# ---------- 📊 Live status ----------
def msg_status(st: dict, price: float | None, now_ms: int) -> Msg:
    foot = (f"<i>Analysis as of {fmt_ts(st['as_of'])} UTC · requested {_hhmm(now_ms)}. " if st.get("as_of")
            else f"<i>Requested {_hhmm(now_ms)}. ") + "Descriptive, not trading advice.</i>"
    lines = ["📊 <b>BTC Market Monitor — Live status</b>", "",
             f"• <b>Current BTC price:</b> {fmt_usd(price) if price else 'not available'}", ""]
    label = st.get("regime_rules")
    if not label:
        return _make("\n".join(lines + ["No analysis available yet.", "", foot]))
    trend, _, vol = label.partition("/")
    tr = st.get("transitions")
    lines.append(f"<b>Regime A:</b> {_regime(label)}")
    d = _dur(tr, "rules_trend", trend)
    if d:
        lines.append(f"• <b>Main trend:</b> {'since today' if d[0] <= 1 else f'for {_days(d[0])}'}{_mean(d[1])}")
    d = _dur(tr, "rules", label)
    if d:
        lines.append(f"• <b>Full regime:</b> {_days(d[0])}{_mean(d[1])}")
    pct = (st.get("why") or {}).get("atr_percentile")
    lines.append(f"• <b>Volatility:</b> {_e(cap(vol))}" + (f" ({ordinal(round(pct * 100))} percentile)" if pct is not None else ""))
    b = st.get("regime_hmm")
    if b:
        keys = sorted(st.get("hmm_profile") or {})
        rank = ("" if not keys else " · calmest state" if b == keys[0]
                else " · wildest state" if b == keys[-1] else " · middle state")
        lines += ["", f"<b>Model B:</b> {_e(b)}{rank}"]
        d = _dur(tr, "hmm", b)
        if d:
            lines.append(f"• <b>Duration:</b> {_days(d[0])}{_mean(d[1])}")
    a = st.get("agreement")
    if a:
        parts = [f"{round(a['all'] * 100)}% overall"]
        if a.get("d30") is not None:
            parts.append(f"{round(a['d30'] * 100)}% last 30 days")
        parts.append("agree now" if a.get("now") else "disagree now")
        lines += ["", f"<b>Agreement A↔B:</b> {' · '.join(parts)}"]
    return _make("\n".join(lines + ["", foot]))


# ---------- 🧭 Compass ----------
def msg_compass(st: dict, now_ms: int) -> Msg:
    foot = f"<i>Descriptive, not trading advice. Requested {_hhmm(now_ms)}.</i>"
    lines = ["🧭 <b>BTC Market Monitor — Compass</b>", ""]
    c = st.get("compass")
    if not c:
        return _make("\n".join(lines + ["Compass not available yet.", "", foot]))
    for tf in ("4h", "1d", "1w"):
        e = (c.get("tfs") or {}).get(tf)
        lines.append(f"• <b>{TF_NAMES[tf]}:</b> " + (f"{_regime(e['label'])} · for {tf_duration(tf, e['duration_hours'])}"
                                                    if e else "not enough history"))
    if c.get("summary"):
        lines += ["", _e(c["summary"])]
    return _make("\n".join(lines + ["", foot]))


# ---------- ⚡ Special conditions ----------
def _current_values(kv: dict | None) -> list[str]:
    kv = kv or {}
    funding = (f"{fmt_pct(kv['funding'], 4, sign=True)} per 8 hours ({ordinal(round(kv['fund_pct'] * 100))} percentile of 90 days)"
               if kv.get("funding") is not None and kv.get("fund_pct") is not None else "not available")
    volume = f"{fmt_num(kv['volratio'], 1)}x the 20-day average" if kv.get("volratio") is not None else "not available"
    ret = fmt_pct(kv["ret24"], 1, sign=True) if kv.get("ret24") is not None else "not available"
    return ["<b>Current values:</b>", f"• <b>Funding rate:</b> {funding}", f"• <b>Relative volume:</b> {volume}",
            f"• <b>24h return:</b> {ret}"]


def msg_conditions(st: dict, now_ms: int) -> Msg:
    lines = ["⚡ <b>BTC Market Monitor — Special conditions</b>", ""]
    now = st.get("combos_now")
    if now is None:
        return _make("\n".join(lines + ["No live data available yet: the monitor has not run yet."]))
    bar = f"Last hourly bar: {fmt_ts(now['as_of'])} UTC · requested {_hhmm(now_ms)}."
    active = now.get("active") or []
    patterns = st.get("patterns") or []
    if not active:
        lines += ["No special conditions active.", ""] + _current_values(now.get("key_values")) + [
            "", f"<i>These are rare market conditions; for information only, not trading advice. {bar}</i>"]
        return _make("\n".join(lines))
    for name in active:
        tv = (now.get("triggers") or {}).get(name) or {"regime_label": st.get("regime_rules") or "/",
                                                       "key_values": now.get("key_values") or {}}
        lines += [f"<b>Active:</b> {_e(name)}", f"• <b>Regime A:</b> {_regime(tv['regime_label'])}",
                  f"• <b>Key value:</b> {_e(combo_key_value(name, tv['key_values']))}", ""]
    lines += _current_values(now.get("key_values")) + [""]
    if len(active) == 1:
        lines.append(f"⚠️ <i>Note: rare market condition ({_e(_validation_phrase(active[0], patterns))}). For information only.</i>")
    else:
        each = "; ".join(f"{n}: {_validation_phrase(n, patterns)}" for n in active)
        lines.append(f"⚠️ <i>Note: rare market conditions ({_e(each)}). For information only.</i>")
    lines.append(f"<i>{bar}</i>")
    return _make("\n".join(lines))


# ---------- 🩺 System & data ----------
def msg_health(body: dict, gaps: int | None, now_ms: int) -> Msg:
    ok = body.get("status") == "ok"
    c, an, mon = body["candles"], body["analysis"], body["monitor"]
    if an["last_run_ts"] is None:
        analysis = "not run yet"
    elif an["ok"]:
        analysis = f"{fmt_ts(an['last_run_ts'])} UTC ({fmt_num(an['age_hours'], 1)} hours ago)"
    else:
        analysis = f"failed at {fmt_ts(an['last_run_ts'])} UTC: {an['error']}"
    lines = ["🩺 <b>BTC Market Monitor — System &amp; Data</b>", "",
             f"<b>Status:</b> {'✅ OK' if ok else '⚠️ Warning'}",
             f"• <b>Last 1h candle:</b> {_age(c['1h_age_min'])}",
             f"• <b>Last 1d candle:</b> {_age(c['1d_age_min'])}",
             f"• <b>Gaps in the last 24h:</b> {gaps if gaps is not None else 'unknown'}",
             f"• <b>Last nightly analysis:</b> {_e(analysis)}",
             f"• <b>Monitor:</b> " + (f"last run {_age(mon['age_min'])}" if mon["last_run_ts"] else "not run yet")]
    if body.get("warnings"):
        lines += [""] + [f"⚠️ <i>{_e(w)}</i>" for w in body["warnings"]]
    lines += ["", f"<i>Requested {_hhmm(now_ms)}.</i>"]
    return _make("\n".join(lines))


def render(kind: str, con, now_ms: int) -> Msg:
    """Builds the answer for a menu button from the database."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    if kind == "health":
        return msg_health(health_report(con, now_ms)[1], gaps_24h(con, now_ms), now_ms)
    st = build_state(con, now_ms)
    if kind == "status":
        return msg_status(st, latest_price(con), now_ms)
    return msg_compass(st, now_ms) if kind == "compass" else msg_conditions(st, now_ms)
