import numpy as np
import pandas as pd

from btcbot.compass import build_compass, compass_summary, run_compass, trend_run_stats, trend_streak
from btcbot.db import connect, init_schema

HOUR, DAY = 3_600_000, 86_400_000
MONDAY = 1_704_067_200_000  # 2024-01-01 00:00 UTC


def test_trend_streak_counts_trailing_bars_with_same_trend_ignoring_volatility():
    labels = pd.Series(["rising/calm", "falling/wild", "falling/calm", "falling/normal"])
    assert trend_streak(labels) == 3
    assert trend_streak(pd.Series(["falling/wild"] * 4)) == 4
    assert trend_streak(pd.Series(["falling/wild", "rising/wild"])) == 1


def test_trend_run_stats_gives_previous_run_mean_durations_and_what_followed():
    # rising(3) falling(2) rising(5) sideways(1) falling(4)  <- running
    seq = ["rising"] * 3 + ["falling"] * 2 + ["rising"] * 5 + ["sideways"] + ["falling"] * 4
    s = trend_run_stats(seq)
    assert s["prev_trend"] == "sideways" and s["prev_bars"] == 1
    assert s["mean_bars"] == {"rising": 4.0, "falling": 2.0, "sideways": 1.0}   # the running falling run (4) does not count
    assert s["next"] == {"rising": 1.0}                                         # after an earlier 'falling' came rising once


def test_trend_run_stats_next_covers_all_completed_runs_of_the_current_trend():
    seq = ["falling"] * 2 + ["sideways"] + ["falling"] * 2 + ["rising"] + ["falling"] * 3 + ["sideways"] + ["falling"]
    s = trend_run_stats(seq)
    assert s["next"] == {"sideways": 2 / 3, "rising": 1 / 3}


def test_trend_run_stats_with_a_single_run_has_no_history():
    s = trend_run_stats(["falling"] * 5)
    assert s == {"prev_trend": None, "prev_bars": None, "mean_bars": {}, "next": {}}


def test_summary_all_aligned():
    assert compass_summary({"4h": "falling", "1d": "falling", "1w": "falling"}) == \
        "All timeframes point in the same direction: falling."


def test_summary_short_and_mid_against_weekly_trend():
    s = compass_summary({"4h": "falling", "1d": "falling", "1w": "rising"})
    assert s == ("Timeframes contradict each other: short and medium term falling "
                 "within a rising weekly trend.")


def test_summary_sideways_is_not_called_a_contradiction():
    s = compass_summary({"4h": "sideways", "1d": "sideways", "1w": "rising"})
    assert s == ("Timeframes are not aligned: short and medium term sideways "
                 "within a rising weekly trend.")


def test_summary_short_term_deviates():
    s = compass_summary({"4h": "falling", "1d": "rising", "1w": "rising"})
    assert s == ("Timeframes contradict each other: the short term is falling, "
                 "while the medium and long term are rising.")


def test_summary_middle_between_two_equal():
    s = compass_summary({"4h": "rising", "1d": "sideways", "1w": "rising"})
    assert s == "Timeframes are not aligned: medium term sideways between a rising short and long term."


def test_summary_all_different():
    s = compass_summary({"4h": "rising", "1d": "sideways", "1w": "falling"})
    assert s == ("Timeframes contradict each other: short term rising, "
                 "medium term sideways, long term falling.")


def make_con(tmp_path, hours=3000, days=1700):
    con = connect(str(tmp_path / "c.db"))
    init_schema(con)
    rng = np.random.default_rng(11)
    h_close = 20_000 * np.exp(np.cumsum(rng.normal(0, 0.004, hours)))
    d_close = 20_000 * np.exp(np.cumsum(rng.normal(0, 0.02, days)))
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values('1h',?,?,?,?,?,?)",
                    [(MONDAY + i * HOUR, c, c * 1.002, c * .998, c, 10.0) for i, c in enumerate(h_close)])
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values('1d',?,?,?,?,?,?)",
                    [(MONDAY + i * DAY, c, c * 1.01, c * .99, c, 100.0) for i, c in enumerate(d_close)])
    con.commit()
    return con


def test_build_compass_has_three_timeframes_with_consistent_durations(tmp_path):
    out = build_compass(make_con(tmp_path))
    assert set(out["tfs"]) == {"4h", "1d", "1w"}
    for tf, hours in (("4h", 4), ("1d", 24), ("1w", 168)):
        e = out["tfs"][tf]
        assert e["duration_hours"] == e["bars"] * hours and e["bars"] >= 1
        assert e["label"].split("/")[0] == e["trend"]
        assert {"prev_trend", "prev_bars", "mean_bars", "next", "atr_percentile"} <= set(e)
        assert e["atr_percentile"] is None or 0 <= e["atr_percentile"] <= 1
    assert out["summary"] and isinstance(out["summary"], str)


def test_compass_uses_only_closed_bars(tmp_path):
    con = make_con(tmp_path, hours=3000 + 2)          # 2 hours into the next 4h block: not closed yet
    last_bar_open = build_compass(con)["tfs"]["4h"]["as_of"]
    assert last_bar_open == MONDAY + (3000 // 4 - 1) * 4 * HOUR


def test_build_compass_without_data_is_none(tmp_path):
    con = connect(str(tmp_path / "e.db"))
    init_schema(con)
    assert build_compass(con) is None


def test_build_compass_with_too_little_weekly_history_has_no_summary(tmp_path):
    out = build_compass(make_con(tmp_path, days=400))   # ~57 weeks: too little for EMA200 on 1w
    assert out["tfs"]["1w"] is None and out["summary"] is None
    assert out["tfs"]["4h"] is not None


def test_run_compass_stores_meta(tmp_path):
    import json
    con = make_con(tmp_path)
    run_compass(con)
    stored = json.loads(con.execute("select v from meta where k='compass'").fetchone()[0])
    assert set(stored["tfs"]) == {"4h", "1d", "1w"}
