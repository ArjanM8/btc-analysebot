import numpy as np
import pandas as pd
import pytest

from btcbot.regimes_hmm import fit_hmm, predict_states


def three_regime_frame(n_blocks=9, block=200, seed=0):
    """Calm / normal / wild in blocks; clearly distinguishable."""
    rng = np.random.default_rng(seed)
    vols = [0.002, 0.01, 0.03]
    rows = []
    for b in range(n_blocks):
        v = vols[b % 3]
        for _ in range(block):
            rows.append({"ret": rng.normal(0, v), "atr_pct": v * 1.5 + rng.normal(0, v * 0.05),
                         "vol_z": rng.normal(0, 1), "funding": 0.0})
    return pd.DataFrame(rows, index=pd.Index(np.arange(len(rows)) * 3_600_000, name="ts"))


def test_rejects_states_outside_3_to_4():
    df = three_regime_frame(3)
    for bad in (2, 5):
        with pytest.raises(ValueError):
            fit_hmm(df, bad)


def test_state_labels_stable_across_seeds():
    df = three_regime_frame()
    a = predict_states(fit_hmm(df, 3, seed=0), df)
    b = predict_states(fit_hmm(df, 3, seed=7), df)
    assert (a.to_numpy() == b.to_numpy()).mean() > 0.95


def test_b1_is_calmest_and_highest_is_wildest():
    df = three_regime_frame()
    states = predict_states(fit_hmm(df, 3, seed=0), df)
    means = df["atr_pct"].groupby(states).mean()
    assert means.index.tolist() == ["B1", "B2", "B3"]
    assert means["B1"] < means["B2"] < means["B3"]


def test_prediction_is_causal():
    df = three_regime_frame()
    model = fit_hmm(df, 3, seed=0)
    full = predict_states(model, df)
    part = predict_states(model, df.iloc[:900])
    assert (full.iloc[:900].to_numpy() == part.to_numpy()).all()
