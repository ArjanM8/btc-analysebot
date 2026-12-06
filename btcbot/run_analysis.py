import argparse
import json
import logging
import os
import sys
import time

import numpy as np
import pandas as pd

from btcbot.agreement import agreement
from btcbot.collector import TF_MS
from btcbot.db import connect, init_schema
from btcbot.features import build_features
from btcbot.combos import combo_masks_from_db
from btcbot.patterns import combo_table, neighbour_outcomes, pattern_table, save_patterns
from btcbot.regimes_hmm import FEATS, fit_hmm, predict_states
from btcbot.regimes_rules import atr_percentile, label_rules
from btcbot.transitions import regime_stats, trend_labels
from btcbot.validate import forward_returns

log = logging.getLogger("btcbot.analysis")

HORIZONS = {"1h": 1, "1d": 24, "7d": 168}   # in 1h bars
CONFIRM_BARS = 2          # the volatility label of regime A only changes after 2 consecutive closed hourly candles
# Trend filter OFF (1). A/B check (scripts/compare_filters_oos.py): with 12 hours 0 of 47
# patterns held up, without a filter also 0 (chance of a fluke on noise ~0.07 per run). A filter that adds nothing
# only costs 11 hours of delay on trend breaks, so back to 1.
TREND_CONFIRM_BARS = 1
MIN_ROWS = 300           # fewer feature rows: nothing sensible to say yet
MIN_TRAIN_FOR_HMM = 500
TRAIN_FRACTION = 0.7
MIN_N = 30
NEIGHBOUR_K = 30
NEIGHBOUR_COLS = ["ret", "atr_pct", "adx", "ema200_dist", "vol_z"]


def _save_regimes(con, tf: str, kind: str, labels: pd.Series) -> None:
    con.execute("delete from regimes where kind=? and tf=?", (kind, tf))
    con.executemany("insert into regimes(kind,tf,ts,label) values(?,?,?,?)",
                    [(kind, tf, int(ts), lab) for ts, lab in labels.items()])


WHY_COLS = ["ret", "atr_pct", "adx", "ema200_dist", "ema200_slope", "vol_z", "funding"]


def _put_meta(con, key: str, value) -> None:
    con.execute("insert or replace into meta(k,v) values(?,?)", (key, json.dumps(value)))


def rules_transition_meta(rules: pd.Series) -> dict:
    """Duration and transitions of regime A (full and main trend only); also used by the hourly monitor."""
    full = regime_stats(rules)
    full["confirm_bars"] = CONFIRM_BARS
    full["trend_confirm_bars"] = TREND_CONFIRM_BARS
    return {"rules": full, "rules_trend": regime_stats(trend_labels(rules))}


def _why(df: pd.DataFrame) -> dict:
    """The values of the latest bar on which the current regime rests."""
    pct = atr_percentile(df).iloc[-1]
    out = {c: float(df[c].iloc[-1]) for c in WHY_COLS}
    out["atr_percentile"] = None if np.isnan(pct) else float(pct)
    out["as_of"] = int(df.index[-1])
    return out


def _hmm_profile(df: pd.DataFrame, states: pd.Series) -> dict:
    """What a model state means: share of time and average characteristics."""
    means = df[FEATS].groupby(states).mean()
    share = states.value_counts(normalize=True)
    return {s: {"share": float(share[s]), **{c: float(means.loc[s, c]) for c in FEATS}}
            for s in means.index}


def run_analysis(con, tf: str = "1h", split_ts: int | None = None, n_states: int = 3) -> None:
    df = build_features(con, tf)
    if len(df) < MIN_ROWS:
        log.info("not enough data for analysis (%d rows)", len(df))
        return
    if split_ts is None:
        split_ts = int(df.index[int(len(df) * TRAIN_FRACTION)])
    train = df[df.index < split_ts]
    embargo_ms = max(HORIZONS.values()) * TF_MS[tf]

    close = pd.read_sql_query("select ts,c from candles where tf=? order by ts", con,
                              params=(tf,), index_col="ts")["c"]
    fwd = forward_returns(close, HORIZONS).loc[df.index]

    labelled = {"rules": label_rules(df, confirm=CONFIRM_BARS, trend_confirm=TREND_CONFIRM_BARS)}
    if len(train) >= MIN_TRAIN_FOR_HMM:
        labelled["hmm"] = predict_states(fit_hmm(train, n_states), df)

    tables = []
    for kind, labels in labelled.items():
        _save_regimes(con, tf, kind, labels)
        tables.append(pattern_table(labels, fwd, split_ts, MIN_N, kind, embargo_ms, HORIZONS))
    if tf == "1h":   # the composite patterns are defined on hourly bars
        tables.append(combo_table(combo_masks_from_db(con, labelled["rules"]), fwd, split_ts, MIN_N,
                                  embargo_ms, HORIZONS))
    save_patterns(con, pd.concat(tables, ignore_index=True), run_ts=int(time.time() * 1000))

    # similar situations: normalise on the training period, so the future does not weigh in
    mean, std = train[NEIGHBOUR_COLS].mean(), train[NEIGHBOUR_COLS].std().replace(0, 1.0)
    X = ((df[NEIGHBOUR_COLS] - mean) / std).to_numpy()
    now = {name: neighbour_outcomes(X, fwd[name].to_numpy(), len(df) - 1, NEIGHBOUR_K, bars)
           for name, bars in HORIZONS.items()}
    _put_meta(con, "neighbours", now)
    transitions = {kind: regime_stats(labels) for kind, labels in labelled.items() if kind != "rules"}
    transitions.update(rules_transition_meta(labelled["rules"]))
    _put_meta(con, "transitions", transitions)
    _put_meta(con, "why", _why(df))
    if "hmm" in labelled:
        _put_meta(con, "agreement", agreement(labelled["rules"], labelled["hmm"], n_states))
        _put_meta(con, "hmm_profile", _hmm_profile(df, labelled["hmm"]))
    else:  # do not leave a stale explanation behind when the model is not running
        con.execute("delete from meta where k in ('agreement','hmm_profile')")
    con.commit()
    log.info("analysis done: %d rows, split_ts=%d", len(df), split_ts)


def run_and_record(con, now_ms: int | None = None, **kwargs) -> None:
    """Runs the analysis and records the result (for /health); an error is stored and re-raised."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    try:
        run_analysis(con, **kwargs)
    except Exception as e:
        _put_meta(con, "analysis_status", {"ts": now_ms, "ok": False, "error": f"{type(e).__name__}: {e}"[:300]})
        con.commit()
        raise
    _put_meta(con, "analysis_status", {"ts": now_ms, "ok": True, "error": None})
    con.commit()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Full BTC analysis (runs nightly)")
    parser.add_argument("--test-telegram", nargs="?", const="test", default=None,
                        choices=["test", "trend", "condition", "data", "all"],
                        help="send a single test message to Telegram (or an example of a template) and exit; "
                             "checks formatting and .env without running the analysis")
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.test_telegram:
        from btcbot.monitor import test_telegram_cli   # import here only: monitor imports this module
        sys.exit(test_telegram_cli(args.test_telegram))
    con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
    init_schema(con)
    run_and_record(con)


if __name__ == "__main__":
    main()
