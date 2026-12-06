import numpy as np
import pandas as pd
import pytest

from btcbot.validate import evaluate_pattern, forward_returns


def series(values, start=0):
    return pd.Series(values, index=pd.Index(np.arange(start, start + len(values)) * 1000, name="ts"))


def test_forward_returns_last_rows_nan():
    close = series([100.0, 110.0, 121.0, 133.1, 146.41])
    out = forward_returns(close, {"h3": 3})
    assert out["h3"].iloc[:2].round(4).tolist() == [0.331, 0.331]
    assert out["h3"].iloc[2:].isna().all()


def test_holds_none_when_too_few():
    fwd = series([0.01] * 20)
    mask = series([True] * 20)
    r = evaluate_pattern(fwd, mask, split_ts=10_000, min_n=30)
    assert r["holds"] is None


def test_holds_true_for_persistent_edge():
    fwd = series([0.01] * 200)
    mask = series([True] * 200)
    r = evaluate_pattern(fwd, mask, split_ts=100_000, min_n=30)
    assert (r["n_train"], r["n_test"]) == (100, 100)
    assert r["holds"] is True
    assert r["mean_test"] == pytest.approx(0.01)
    assert r["hit_test"] == 1.0 and r["median_test"] == pytest.approx(0.01)


def noisy(mean, n, seed, sd=0.01):
    z = np.random.default_rng(seed).normal(size=n)
    return mean + (z - z.mean()) / z.std(ddof=1) * sd  # exact mean and spread


def test_holds_false_when_edge_is_within_noise_even_if_signs_match():
    # both periods slightly positive, but well within the noise (t < 2): chance, not a pattern
    fwd = series(np.concatenate([noisy(0.0004, 150, 1), noisy(0.0003, 150, 2)]))
    mask = series([True] * 300)
    r = evaluate_pattern(fwd, mask, split_ts=150_000, min_n=30)
    assert np.sign(r["mean_train"]) == np.sign(r["mean_test"])  # same sign...
    assert r["holds"] is False                                  # ...but not significant


def test_holds_true_for_edge_clearly_above_noise():
    fwd = series(np.concatenate([noisy(0.01, 150, 3), noisy(0.009, 150, 4)]))
    mask = series([True] * 300)
    assert evaluate_pattern(fwd, mask, split_ts=150_000, min_n=30)["holds"] is True


def test_overlapping_horizons_need_a_bigger_edge():
    # t ~ 3 with independent bars; with 24 overlapping bars the real uncertainty is ~sqrt(24) larger
    fwd = series(np.concatenate([noisy(0.0025, 150, 5), noisy(0.0025, 150, 6)]))
    mask = series([True] * 300)
    assert evaluate_pattern(fwd, mask, 150_000, min_n=30, overlap=1)["holds"] is True
    assert evaluate_pattern(fwd, mask, 150_000, min_n=30, overlap=24)["holds"] is False


def test_result_exposes_overlap_adjusted_t_values():
    fwd = series(np.concatenate([noisy(0.0025, 150, 5), noisy(0.0025, 150, 6)]))
    mask = series([True] * 300)
    r1 = evaluate_pattern(fwd, mask, 150_000, min_n=30, overlap=1)
    r24 = evaluate_pattern(fwd, mask, 150_000, min_n=30, overlap=24)
    assert r1["t_train"] == pytest.approx(0.0025 / (0.01 / np.sqrt(150)), rel=1e-6)
    assert r24["t_test"] == pytest.approx(r1["t_test"] / np.sqrt(24), rel=1e-9)


def test_t_values_are_none_when_a_side_is_empty():
    r = evaluate_pattern(series([0.01] * 20), series([False] * 20), 10_000, min_n=30)
    assert r["t_train"] is None and r["t_test"] is None


def test_holds_false_when_sign_flips():
    fwd = series([0.01] * 100 + [-0.01] * 100)
    mask = series([True] * 200)
    assert evaluate_pattern(fwd, mask, split_ts=100_000, min_n=30)["holds"] is False


def test_split_uses_ts_not_position():
    # index does not start at 0: split_ts 600_000 must separate 100 bars, regardless of row position
    fwd = series([0.02] * 200, start=500)
    mask = series([True] * 200, start=500)
    r = evaluate_pattern(fwd, mask, split_ts=600_000, min_n=30)
    assert (r["n_train"], r["n_test"]) == (100, 100)


def test_embargo_keeps_train_returns_from_overlapping_test():
    fwd = series([0.01] * 200)
    mask = series([True] * 200)
    r = evaluate_pattern(fwd, mask, split_ts=100_000, min_n=30, embargo_ms=24_000)
    assert r["n_train"] == 76 and r["n_test"] == 100


def test_nan_forward_returns_are_ignored():
    fwd = series([0.01] * 190 + [np.nan] * 10)
    mask = series([True] * 200)
    assert evaluate_pattern(fwd, mask, split_ts=100_000, min_n=30)["n_test"] == 90
