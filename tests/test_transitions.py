import pandas as pd
import pytest

from btcbot.transitions import daily_labels, regime_stats, trend_labels

DAY = 86_400_000


def daily(seq):
    return pd.Series(seq, index=pd.Index([i * DAY for i in range(len(seq))], name="ts"), dtype=object)


def test_daily_labels_takes_last_label_of_each_utc_day():
    hours = pd.Series(["a", "a", "b", "c", "c"],
                      index=pd.Index([0, 3_600_000, 23 * 3_600_000, DAY, DAY + 3_600_000], name="ts"))
    d = daily_labels(hours)
    assert d.tolist() == ["b", "c"] and d.index.tolist() == [0, DAY]


def test_durations_exclude_the_ongoing_run():
    s = regime_stats(daily(["A", "A", "B", "B", "B", "A", "C"]))
    assert s["stats"]["A"]["n"] == 2 and s["stats"]["A"]["mean"] == 1.5 and s["stats"]["A"]["median"] == 1.5
    assert s["stats"]["B"] == {"n": 1, "mean": 3.0, "median": 3.0, "min": 3, "max": 3, "small": True}
    assert "C" not in s["stats"]                                  # still running: unknown final duration
    assert s["current"] == {"label": "C", "days": 1}


def test_transition_probabilities():
    s = regime_stats(daily(["A", "A", "B", "B", "B", "A", "C"]))
    assert s["next"]["A"]["total"] == 2
    assert s["next"]["A"]["to"] == {"B": {"count": 1, "p": 0.5}, "C": {"count": 1, "p": 0.5}}
    assert s["next"]["B"]["to"] == {"A": {"count": 1, "p": 1.0}}


def test_probabilities_sum_to_one_per_regime():
    s = regime_stats(daily(list("AABABCAABCBBAC") * 3))
    for label, nxt in s["next"].items():
        assert sum(v["p"] for v in nxt["to"].values()) == pytest.approx(1.0)
        assert label not in nxt["to"]                              # a run always ends with a different label


def test_median_differs_from_mean_with_outlier():
    seq = ["A"] * 1 + ["B"] + ["A"] * 1 + ["B"] + ["A"] * 10 + ["B"] + ["A"]
    st = regime_stats(daily(seq))["stats"]["A"]
    assert st["n"] == 3 and st["median"] == 1.0 and st["mean"] == pytest.approx(4.0)


def test_small_flag_needs_five_completed_runs():
    seq = []
    for _ in range(5):
        seq += ["A", "B"]
    seq += ["C"]
    assert regime_stats(daily(seq))["stats"]["A"]["small"] is False


def test_trend_labels_drop_the_volatility_part():
    s = daily(["falling/calm", "falling/wild", "sideways/normal"])
    assert trend_labels(s).tolist() == ["falling", "falling", "sideways"]


def test_trend_view_merges_volatility_flips_into_one_longer_period():
    s = daily(["falling/calm", "falling/wild", "falling/normal", "sideways/normal", "rising/calm"])
    full = regime_stats(s)["stats"]
    trend = regime_stats(trend_labels(s))
    assert full["falling/calm"]["mean"] == 1.0                     # full regime: 1 day per switch
    assert trend["stats"]["falling"]["mean"] == 3.0                  # main trend: a single period of 3 days
    assert trend["next"]["falling"]["to"] == {"sideways": {"count": 1, "p": 1.0}}


def test_next_entry_is_flagged_small_below_five_observations():
    seq = []
    for _ in range(5):
        seq += ["A", "B"]
    seq += ["C", "A", "C", "B"]
    nxt = regime_stats(daily(seq))["next"]
    assert nxt["A"]["total"] == 6 and nxt["A"]["small"] is False
    assert nxt["B"]["total"] == 5 and nxt["B"]["small"] is False
    assert nxt["C"]["total"] == 2 and nxt["C"]["small"] is True


def test_empty_series():
    assert regime_stats(daily([])) == {"stats": {}, "next": {}, "current": None}


def test_single_run_has_no_stats_but_a_current_regime():
    s = regime_stats(daily(["A", "A", "A"]))
    assert s["stats"] == {} and s["next"] == {} and s["current"] == {"label": "A", "days": 3}
