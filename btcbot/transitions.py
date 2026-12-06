import pandas as pd

DAY_MS = 86_400_000
SMALL_N = 5   # fewer completed periods than this: the numbers are too uncertain to lean on


def daily_labels(labels: pd.Series) -> pd.Series:
    """Last label of each UTC day; index = start of day in ms."""
    day = labels.index.to_numpy() // DAY_MS * DAY_MS
    return labels.groupby(day).last()


def trend_labels(labels: pd.Series) -> pd.Series:
    """Main trend only ("falling/calm" -> "falling"), regardless of volatility."""
    return labels.str.split("/").str[0]


def _runs(daily: pd.Series) -> list[tuple[str, int]]:
    """Consecutive runs of equal labels as (label, number of days)."""
    runs: list[tuple[str, int]] = []
    for label in daily:
        if runs and runs[-1][0] == label:
            runs[-1] = (label, runs[-1][1] + 1)
        else:
            runs.append((label, 1))
    return runs


def regime_stats(labels: pd.Series) -> dict:
    """Duration and transition probabilities per regime, on a daily basis.

    - stats: mean, median, min and max duration (days) of COMPLETED periods per regime.
    - next: when a period ends, which other regime followed? (count and probability)
    - current: the regime that is running now and for how many days.
    The running period does not count towards durations or transitions: its final length is still
    unknown, and counting it would make durations systematically too short.
    """
    daily = daily_labels(labels)
    if daily.empty:
        return {"stats": {}, "next": {}, "current": None}
    runs = _runs(daily)
    current = {"label": runs[-1][0], "days": runs[-1][1]}

    lengths: dict[str, list[int]] = {}
    counts: dict[str, dict[str, int]] = {}
    for i, (label, days) in enumerate(runs[:-1]):
        lengths.setdefault(label, []).append(days)
        nxt = runs[i + 1][0]
        counts.setdefault(label, {}).setdefault(nxt, 0)
        counts[label][nxt] += 1

    stats = {}
    for label, ds in lengths.items():
        s = pd.Series(ds)
        stats[label] = {"n": len(ds), "mean": float(s.mean()), "median": float(s.median()),
                        "min": int(s.min()), "max": int(s.max()), "small": len(ds) < SMALL_N}
    nxt = {}
    for label, to in counts.items():
        total = sum(to.values())
        nxt[label] = {"total": total, "small": total < SMALL_N,
                      "to": {t: {"count": c, "p": c / total}
                             for t, c in sorted(to.items(), key=lambda kv: (-kv[1], kv[0]))}}
    return {"stats": stats, "next": nxt, "current": current}
