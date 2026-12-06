"""Measures the effect of a confirmation filter on the TREND of Regime A (the volatility filter stays at 2 hours).

Usage: BTCBOT_DB=/path/to/btc.db python scripts/compare_trend_confirmation.py
"""
import os
import statistics as st
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from btcbot.db import connect  # noqa: E402
from btcbot.features import build_features  # noqa: E402
from btcbot.regimes_rules import label_rules  # noqa: E402
from btcbot.transitions import _runs, daily_labels, regime_stats, trend_labels  # noqa: E402

VARIANTS = (1, 2, 6, 12, 24, 48)   # confirmation window of the trend, in closed hourly candles


def measure(df, raw_trend, n):
    labels = label_rules(df, confirm=2, trend_confirm=n)
    trend = trend_labels(labels)
    hourly_flips = int((trend != trend.shift()).sum() - 1)
    sideways_share = float((trend == "sideways").mean())
    differs = float((trend != raw_trend).mean())          # how often it deviates from the unfiltered trend
    full_runs = [d for _, d in _runs(daily_labels(labels))[:-1]]
    t_runs = [d for _, d in _runs(daily_labels(trend))[:-1]]
    tstats = regime_stats(trend)["stats"]
    return {
        "hourly_flips": hourly_flips, "sideways": sideways_share, "differs": differs,
        "full_mean": st.mean(full_runs), "full_median": st.median(full_runs),
        "full_one": sum(x == 1 for x in full_runs) / len(full_runs), "full_n": len(full_runs),
        "t_n": len(t_runs), "t_mean": st.mean(t_runs), "t_median": st.median(t_runs),
        "t_one": sum(x == 1 for x in t_runs) / len(t_runs),
        "per": {k: (v["n"], v["mean"], v["median"]) for k, v in tstats.items()},
        "cur": regime_stats(trend)["current"],
    }


def main():
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    df = build_features(con, "1h")
    raw_trend = trend_labels(label_rules(df, confirm=2))
    res = {n: measure(df, raw_trend, n) for n in VARIANTS}
    print(f"{len(df)} hourly bars. Trend filter in hours (1 = off). Volatility filter = 2 hours in all variants.\n")
    head = f"{'':36}" + "".join(f"{('none' if n == 1 else str(n) + ' h'):>9}" for n in VARIANTS)
    print(head)
    rows = [("delay on a trend break (hours)", lambda r, n: n - 1, "{:.0f}"),
            ("hourly trend flips", lambda r, n: r["hourly_flips"], "{:.0f}"),
            ("share of 'sideways' hours", lambda r, n: r["sideways"], "{:.0%}"),
            ("hours deviating from unfiltered", lambda r, n: r["differs"], "{:.1%}"),
            ("MAIN TREND periods (daily)", lambda r, n: r["t_n"], "{:.0f}"),
            ("  mean duration (days)", lambda r, n: r["t_mean"], "{:.2f}"),
            ("  median duration (days)", lambda r, n: r["t_median"], "{:.1f}"),
            ("  share of 1-day periods", lambda r, n: r["t_one"], "{:.0%}"),
            ("FULL regime periods (daily)", lambda r, n: r["full_n"], "{:.0f}"),
            ("  mean duration (days)", lambda r, n: r["full_mean"], "{:.2f}"),
            ("  median duration (days)", lambda r, n: r["full_median"], "{:.1f}"),
            ("  share of 1-day periods", lambda r, n: r["full_one"], "{:.0%}")]
    for name, f, fmt in rows:
        print(f"{name:36}" + "".join(f"{fmt.format(f(res[n], n)):>9}" for n in VARIANTS))
    print("\nper main trend: n / mean / median (days)")
    for t in ("rising", "falling", "sideways"):
        cells = []
        for n in VARIANTS:
            v = res[n]["per"].get(t)
            cells.append("{:>3}/{:.1f}/{:.1f}".format(*v) if v else "-")
        print(f"{t:14}" + "".join(f"{c:>13}" for c in cells))
    print("\ncurrent main trend:", {n: res[n]["cur"] for n in VARIANTS})


if __name__ == "__main__":
    main()
