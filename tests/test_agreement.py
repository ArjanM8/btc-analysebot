import numpy as np
import pandas as pd

from btcbot.agreement import agreement, expected_state

DAY = 86_400_000


def idx(n):
    return pd.Index(np.arange(n) * DAY, name="ts")


def test_expected_state_maps_volatility_to_model_state():
    assert [expected_state(f"rising/{v}", 3) for v in ("calm", "normal", "wild")] == ["B1", "B2", "B3"]
    assert [expected_state(f"falling/{v}", 4) for v in ("calm", "normal", "wild")] == ["B1", "B2", "B4"]


def test_full_agreement():
    rules = pd.Series(["rising/calm"] * 50, index=idx(50))
    hmm = pd.Series(["B1"] * 50, index=idx(50))
    r = agreement(rules, hmm, 3)
    assert r["now"] is True and r["all"] == 1.0 and r["d30"] == 1.0 and r["n_states"] == 3


def test_no_agreement():
    rules = pd.Series(["rising/calm"] * 50, index=idx(50))
    hmm = pd.Series(["B3"] * 50, index=idx(50))
    r = agreement(rules, hmm, 3)
    assert r["now"] is False and r["all"] == 0.0


def test_windows_look_only_at_the_recent_period():
    rules = pd.Series(["sideways/normal"] * 400, index=idx(400))
    hmm = pd.Series(["B2"] * 300 + ["B1"] * 100, index=idx(400))  # the last 100 days differ
    r = agreement(rules, hmm, 3)
    assert r["d30"] == 0.0
    assert r["all"] == 0.75
    assert 0.5 < r["d365"] < r["all"]


def test_window_is_none_when_history_is_shorter_than_the_window():
    rules = pd.Series(["sideways/normal"] * 20, index=idx(20))
    hmm = pd.Series(["B2"] * 20, index=idx(20))
    r = agreement(rules, hmm, 3)
    assert r["d30"] is None and r["d365"] is None and r["all"] == 1.0
