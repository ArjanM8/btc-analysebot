"""Measures the effect of the confirmation filter on Regime A (same code as the nightly analysis).

Usage: BTCBOT_DB=/path/to/btc.db python scripts/compare_confirmation.py
"""
import os
import statistics as st
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from btcbot.db import connect  # noqa: E402
from btcbot.features import build_features  # noqa: E402
from btcbot.regimes_rules import label_rules  # noqa: E402
from btcbot.transitions import _runs, daily_labels, regime_stats, trend_labels  # noqa: E402


def vol_of(s):
    return s.str.split("/").str[1]


def summarize(df, confirm):
    labels = label_rules(df, confirm=confirm)
    hourly_vol_flips = int((vol_of(labels) != vol_of(labels).shift()).sum() - 1)
    daily = daily_labels(labels)
    runs = _runs(daily)
    done = runs[:-1]
    lengths = [d for _, d in done]
    trans_vol_only = trans_trend = 0
    for (a, _), (b, _) in zip(runs, runs[1:]):
        if a.split("/")[0] == b.split("/")[0]:
            trans_vol_only += 1
        else:
            trans_trend += 1
    stats = regime_stats(labels)
    trend = regime_stats(trend_labels(labels))
    return {
        "hourly_vol_flips": hourly_vol_flips, "runs": len(done),
        "mean": st.mean(lengths), "median": st.median(lengths),
        "one_day": sum(1 for x in lengths if x == 1) / len(lengths),
        "vol_only": trans_vol_only, "trend_flips": trans_trend,
        "per_label": {k: (v["n"], v["mean"], v["median"]) for k, v in stats["stats"].items()},
        "trend": {k: (v["n"], v["mean"], v["median"]) for k, v in trend["stats"].items()},
        "current": stats["current"],
    }


def main():
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    df = build_features(con, "1h")
    a, b = summarize(df, 1), summarize(df, 2)
    print(f"{len(df)} hourly bars, {df.index[0]} .. {df.index[-1]}\n")
    print(f"{'':34}{'no filter':>16}{'2-hour filter':>20}")
    rows = [("hourly volatility flips", "hourly_vol_flips", "{:.0f}"),
            ("completed periods (daily basis)", "runs", "{:.0f}"),
            ("mean duration (days)", "mean", "{:.2f}"),
            ("median duration (days)", "median", "{:.1f}"),
            ("share of 1-day periods", "one_day", "{:.0%}"),
            ("transitions volatility only", "vol_only", "{:.0f}"),
            ("transitions with trend flip", "trend_flips", "{:.0f}")]
    for name, key, fmt in rows:
        print(f"{name:34}{fmt.format(a[key]):>16}{fmt.format(b[key]):>20}")
    print("\nper regime  (n / mean / median, days)")
    for k in sorted(set(a["per_label"]) | set(b["per_label"])):
        f = lambda d: "{:>4} / {:>5.2f} / {:>4.1f}".format(*d[k]) if k in d else "-"
        print(f"{k:20}{f(a['per_label']):>26}{f(b['per_label']):>26}")
    print("\nmain trend (unfiltered, same in both)")
    for k, v in b["trend"].items():
        print(f"{k:20}{v[0]:>4} periods, mean {v[1]:.2f}, median {v[2]:.1f} days")
    print("\ncurrent regime:", a["current"], "->", b["current"])


if __name__ == "__main__":
    main()
