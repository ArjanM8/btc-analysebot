import numpy as np
import pandas as pd
import pytest

from btcbot.db import connect, init_schema
from btcbot.patterns import neighbour_outcomes, nearest_situations, pattern_table, save_patterns


def series(values, start=0, dtype=None):
    return pd.Series(values, dtype=dtype,
                     index=pd.Index(np.arange(start, start + len(values)) * 1000, name="ts"))


def test_nearest_never_uses_future():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(500, 3))
    idx = nearest_situations(X, i=400, k=20, horizon=24, min_gap=1)
    assert len(idx) == 20 and (idx < 400 - 24).all()


def test_nearest_picks_distinct_episodes():
    X = np.zeros((300, 2))
    X[:, 0] = np.repeat(np.arange(30), 10)  # ten identical bars in a row
    idx = nearest_situations(X, i=290, k=5, horizon=5, min_gap=10)
    assert all(abs(a - b) >= 10 for a in idx for b in idx if a != b)


def test_nearest_returns_fewer_when_history_short():
    X = np.random.default_rng(1).normal(size=(50, 2))
    assert len(nearest_situations(X, i=40, k=100, horizon=10, min_gap=1)) <= 30


def test_neighbour_outcomes_ignores_unknown_forward_returns():
    X = np.zeros((100, 1))
    fwd = np.full(100, 0.01)
    fwd[:5] = np.nan  # the first-chosen neighbours have no known outcome yet
    out = neighbour_outcomes(X, fwd, i=99, k=10, horizon=5, min_gap=1)
    assert out["n"] == 10 and out["mean"] == pytest.approx(0.01) and out["hit"] == 1.0


def test_neighbour_outcomes_reports_worst_and_best_case():
    X = np.zeros((100, 1))
    fwd = np.linspace(-0.05, 0.08, 100)
    out = neighbour_outcomes(X, fwd, i=99, k=100, horizon=5, min_gap=1)
    assert out["min"] == pytest.approx(-0.05) and out["max"] == pytest.approx(fwd[:94].max())


def test_neighbour_outcomes_min_max_none_when_no_neighbours():
    out = neighbour_outcomes(np.zeros((3, 1)), np.zeros(3), i=2, k=5, horizon=10)
    assert out == {"n": 0, "mean": None, "median": None, "hit": None, "min": None, "max": None}


def test_pattern_table_marks_none_for_small_n():
    regimes = series(["a"] * 150 + ["b"] * 10, dtype=object)
    fwd = pd.DataFrame({"h1": [0.01] * 160}, index=regimes.index)
    t = pattern_table(regimes, fwd, split_ts=80_000, min_n=30, kind="rules")
    row_a = t[t["label"] == "a"].iloc[0]
    row_b = t[t["label"] == "b"].iloc[0]
    assert row_a["holds"] == True and row_b["holds"] is None  # noqa: E712
    assert set(t.columns) >= {"kind", "label", "horizon", "n_train", "n_test", "holds"}


def test_pattern_table_passes_horizon_overlap_to_the_toets():
    rng = np.random.default_rng(9)
    z = rng.normal(size=300)
    vals = 0.0025 + (z - z.mean()) / z.std(ddof=1) * 0.01   # t ~ 3 per half
    regimes = series(["a"] * 300, dtype=object)
    fwd = pd.DataFrame({"h1": vals, "h24": vals}, index=regimes.index)
    t = pattern_table(regimes, fwd, split_ts=150_000, min_n=30, kind="rules",
                      horizon_bars={"h1": 1, "h24": 24})
    holds = dict(zip(t["horizon"], t["holds"]))
    assert holds["h1"] == True and holds["h24"] == False  # noqa: E712


def test_save_patterns_roundtrip_with_null_holds(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    regimes = series(["a"] * 150 + ["b"] * 10, dtype=object)
    fwd = pd.DataFrame({"h1": [0.01] * 160}, index=regimes.index)
    save_patterns(con, pattern_table(regimes, fwd, 80_000, 30, "rules"), run_ts=123)
    rows = {r["label"]: r["holds"] for r in con.execute("select label, holds from patterns")}
    assert rows == {"a": 1, "b": None}
    save_patterns(con, pattern_table(regimes, fwd, 80_000, 30, "rules"), run_ts=456)  # again: replaces
    assert con.execute("select count(*) from patterns").fetchone()[0] == 2
