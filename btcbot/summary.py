"""Short, factual summary of the current market state. Descriptive: no forecast, no advice."""


def validation_note(names, patterns, plural: bool = False) -> str:
    """What the out-of-sample check says about these composite patterns, as a verb phrase."""
    rows = [p for p in patterns if p.get("kind") == "combo" and p.get("label") in names]
    if not rows:
        return "have not been tested yet" if plural else "has not been tested yet"
    if any(p["holds"] is True for p in rows):
        return "hold up in our check" if plural else "holds up in our check"
    if all(p["holds"] is None for p in rows):
        return "cannot be tested (too little data)"
    return "do not hold up in our check" if plural else "does not hold up in our check"


def _fmt_days(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") if x % 1 else str(int(x))


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def market_summary(regime_rules, transitions, compass, combos_now, patterns) -> str | None:
    """2 to 3 sentences from the live figures; parts without data are left out."""
    if not regime_rules:
        return None
    trend, vol = regime_rules.split("/")
    what = f"a {trend} main trend with {vol} volatility (Regime A)"

    cur = ((transitions or {}).get("rules_trend") or {}).get("current")
    days = cur["days"] if cur and cur["label"] == trend else None
    if days is None:
        first = f"Bitcoin is currently in {what}"
    elif days <= 1:
        first = f"Bitcoin has been in {what} since today"
    else:
        first = f"Bitcoin has been in {what} for {days} days"
    stats = (((transitions or {}).get("rules_trend") or {}).get("stats") or {}).get(trend)
    if days and stats:
        med = stats["median"]
        first += (f", longer than usual (median {_fmt_days(med)} days)" if days > med
                  else f", within the usual range (median {_fmt_days(med)} days)")
    parts = [first + "."]

    if compass and compass.get("summary") and all(compass["tfs"].get(tf) for tf in ("4h", "1d", "1w")):
        t = {tf: compass["tfs"][tf]["trend"] for tf in ("4h", "1d", "1w")}
        parts.append(f"{compass['summary'].rstrip('.')} (1w: {t['1w']}, 1d: {t['1d']}, 4h: {t['4h']}).")

    if combos_now is not None:
        active = combos_now.get("active") or []
        if not active:
            parts.append("There are currently no special composite market conditions active.")
        else:
            many = len(active) > 1
            parts.append(f"Currently active: {_names(active)}: "
                         f"{'rare market conditions' if many else 'a rare market condition'}, "
                         f"not a buy or sell recommendation ({'these patterns' if many else 'this pattern'} "
                         f"{validation_note(active, patterns, plural=many)}).")
    return " ".join(parts)
