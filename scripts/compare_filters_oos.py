"""A/B comparison of the trend filter (TREND_CONFIRM_BARS 1 versus 12) on the out-of-sample check.

Decision rule (fixed in advance): the filter only stays if it lets strictly MORE patterns
hold up than without a filter. On a tie the filter is worthless and goes back to 1.

Per variant the full family is tested with exactly the same check as the dashboard:
  - 27 regime patterns (9 regime labels x 1h/1d/7d)
  - 20 composite patterns (10 x 1d/7d)
Extras: a null calibration (time shift of the returns) that shows how many patterns
would hold up by pure chance, and a 'decluster' check on independent observations.

Usage: BTCBOT_DB=/path/to/btc.db python scripts/compare_filters_oos.py [K]
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from btcbot.collector import TF_MS  # noqa: E402
from btcbot.combos import combo_masks_from_db  # noqa: E402
from btcbot.db import connect  # noqa: E402
from btcbot.features import build_features, load_candles  # noqa: E402
from btcbot.regimes_rules import label_rules  # noqa: E402
from btcbot.run_analysis import CONFIRM_BARS, HORIZONS, MIN_N, TRAIN_FRACTION  # noqa: E402
from btcbot.transitions import trend_labels  # noqa: E402
from btcbot.validate import evaluate_pattern, forward_returns  # noqa: E402

VARIANTS = {"trend 1 (off)": 1, "trend 12": 12}
COMBO_HORIZONS = ("1d", "7d")


def family(con, rules):
    """All (family, name, horizon, mask) combinations to test for a regime series."""
    items = []
    for label in sorted(rules.dropna().unique()):
        for h in HORIZONS:
            items.append(("regime", label, h, rules == label))
    trend = trend_labels(rules)
    for t in sorted(trend.dropna().unique()):
        for h in HORIZONS:
            items.append(("trend", t, h, trend == t))
    for name, mask in combo_masks_from_db(con, rules).items():
        for h in COMBO_HORIZONS:
            items.append(("combo", name, h, mask))
    return items


def evaluate_all(items, fwd, split_ts, embargo_ms):
    out = []
    for fam, name, h, mask in items:
        r = evaluate_pattern(fwd[h], mask, split_ts, MIN_N, embargo_ms, HORIZONS[h])
        out.append({"fam": fam, "name": name, "h": h, **r})
    return out


def holds_in(results, fams):
    return [r for r in results if r["fam"] in fams and r["holds"] is True]


def null_distribution(items, fwd, split_ts, embargo_ms, K, rng, fams=("regime", "combo")):
    """Number of 'holds up' results on pure noise: circularly shift the returns relative to the masks."""
    items = [it for it in items if it[0] in fams]
    n = len(fwd)
    counts = []
    for _ in range(K):
        shift = int(rng.integers(24 * 30, n - 24 * 30))
        shifted = pd.DataFrame({h: np.roll(fwd[h].to_numpy(), shift) for h in fwd.columns}, index=fwd.index)
        c = 0
        for fam, name, h, mask in items:
            if evaluate_pattern(shifted[h], mask, split_ts, MIN_N, embargo_ms, HORIZONS[h])["holds"] is True:
                c += 1
        counts.append(c)
    return np.array(counts)


def declustered_t(fwd_h, mask, lo, hi, spacing):
    """t value on independent observations: at most 1 per `spacing` bars within [lo, hi)."""
    ok = (mask.reindex(fwd_h.index).fillna(False).astype(bool) & fwd_h.notna()).to_numpy()
    pos = np.flatnonzero(ok & (fwd_h.index.to_numpy() >= lo) & (fwd_h.index.to_numpy() < hi))
    picked, last = [], -10**9
    for p in pos:
        if p - last >= spacing:
            picked.append(p)
            last = p
    v = fwd_h.to_numpy()[picked]
    if len(v) < 2 or v.std(ddof=1) == 0:
        return len(v), None
    return len(v), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v))))


def trend_spread(rules, fwd, split_ts):
    """Test period: mean forward return per main trend and the difference rising minus falling."""
    trend = trend_labels(rules)
    out = {}
    for h in ("1d", "7d"):
        f = fwd[h]
        test = f.index >= split_ts
        grp = {t: f[(trend == t) & test & f.notna()] for t in ("rising", "falling", "sideways")}
        a, b = grp["rising"], grp["falling"]
        se = np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b)) * np.sqrt(HORIZONS[h])
        out[h] = {"up": a.mean(), "down": b.mean(), "side": grp["sideways"].mean(),
                  "spread": a.mean() - b.mean(), "t": (a.mean() - b.mean()) / se}
    return out


def main():
    K = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    df = build_features(con, "1h")
    close = load_candles(con, "1h")["c"]
    fwd = forward_returns(close, HORIZONS).loc[df.index]
    split_ts = int(df.index[int(len(df) * TRAIN_FRACTION)])
    embargo = max(HORIZONS.values()) * TF_MS["1h"]
    print(f"{len(df)} hourly bars; split at index {split_ts}; train/test = {TRAIN_FRACTION:.0%}/{1 - TRAIN_FRACTION:.0%}; "
          f"min_n={MIN_N}; volatility filter={CONFIRM_BARS} h; null-runs K={K}\n")

    results, nulls, spreads = {}, {}, {}
    rng = np.random.default_rng(2026)
    for name, tc in VARIANTS.items():
        rules = label_rules(df, confirm=CONFIRM_BARS, trend_confirm=tc)
        items = family(con, rules)
        res = evaluate_all(items, fwd, split_ts, embargo)
        results[name] = (items, res)
        nulls[name] = null_distribution(items, fwd, split_ts, embargo, K, rng)
        spreads[name] = trend_spread(rules, fwd, split_ts)

    print("== Result per variant ==")
    for name, (items, res) in results.items():
        for fam, label in (("regime", "regime patterns (27)"), ("combo", "composite (20)"), ("trend", "main trend only (9)")):
            sub = [r for r in res if r["fam"] == fam]
            testable = [r for r in sub if r["holds"] is not None]
            h = [r for r in sub if r["holds"] is True]
            sig_test = [r for r in testable if r["t_test"] is not None and abs(r["t_test"]) >= 2]
            mean_t = np.mean([abs(r["t_test"]) for r in testable]) if testable else float("nan")
            print(f"{name:14} {label:24} tested {len(testable):>2}/{len(sub):<2}  holds up {len(h):>2}  "
                  f"|t_test|>=2: {len(sig_test):>2}  mean |t_test| {mean_t:.2f}")
    print("\n== Null calibration (production family: 27 regime + 20 composite) ==")
    for name, (items, res) in results.items():
        obs = len(holds_in(res, ("regime", "combo")))
        null = nulls[name]
        p = (np.sum(null >= obs) + 1) / (len(null) + 1)
        print(f"{name:14} observed {obs}  | on noise: mean {null.mean():.2f}, 95th percentile {np.percentile(null, 95):.0f}, "
              f"max {null.max()}  | chance of >= observed by luck: {p:.3f}")
    print("\n== Return cost of the delay (test period, rising minus falling) ==")
    for name, sp in spreads.items():
        for h in ("1d", "7d"):
            s = sp[h]
            print(f"{name:14} {h}: rising {s['up']:+.3%}  falling {s['down']:+.3%}  sideways {s['side']:+.3%}  "
                  f"difference {s['spread']:+.3%} (t={s['t']:+.2f})")
    print("\n== Patterns that hold up, with a check on independent observations ==")
    for name, (items, res) in results.items():
        hold = holds_in(res, ("regime", "combo", "trend"))
        print(f"-- {name}: {len(hold)} pattern(s)")
        mask_of = {(f, n, h): m for f, n, h, m in items}
        for r in hold:
            m = mask_of[(r["fam"], r["name"], r["h"])]
            lo = int(df.index[0])
            ntr, ttr = declustered_t(fwd[r["h"]], m, lo, split_ts - embargo, HORIZONS[r["h"]])
            nte, tte = declustered_t(fwd[r["h"]], m, split_ts, int(df.index[-1]) + 1, HORIZONS[r["h"]])
            f = lambda x: "-" if x is None else f"{x:+.2f}"
            print(f"   [{r['fam']}] {r['name']} {r['h']}: n={r['n_train']}/{r['n_test']}, mean test {r['mean_test']:+.3%}, "
                  f"t_train {r['t_train']:+.2f}, t_test {r['t_test']:+.2f} | independent: train n={ntr} t={f(ttr)}, test n={nte} t={f(tte)}")
    print("\n== All composite patterns, variant 12 and 1 side by side ==")
    for name, (items, res) in results.items():
        print(f"-- {name}")
        for r in [x for x in res if x["fam"] == "combo"]:
            ts = "-" if r["t_test"] is None else f"{r['t_test']:+.2f}"
            tr = "-" if r["t_train"] is None else f"{r['t_train']:+.2f}"
            mt = "-" if r["mean_test"] is None else f"{r['mean_test']:+.2%}"
            print(f"   {r['name']:30} {r['h']:>3}  n={r['n_train']:>5}/{r['n_test']:<5} mean_test {mt:>8}  "
                  f"t_train {tr:>6}  t_test {ts:>6}  {'HOLDS UP' if r['holds'] else ('too little data' if r['holds'] is None else 'does not hold up')}")


if __name__ == "__main__":
    main()
