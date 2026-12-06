from dataclasses import dataclass

import numpy as np
import pandas as pd
from hmmlearn.hmm import GaussianHMM
from scipy.special import logsumexp

FEATS = ["ret", "atr_pct", "vol_z", "funding"]
N_INIT = 8


@dataclass
class HmmModel:
    hmm: GaussianHMM
    mean: np.ndarray
    std: np.ndarray
    rank: dict  # raw state -> 0 (calmest) .. n-1 (wildest)


def fit_hmm(df: pd.DataFrame, n_states: int, seed: int = 0) -> HmmModel:
    if n_states not in (3, 4):
        raise ValueError("n_states must be 3 or 4")
    raw = df[FEATS].to_numpy(float)
    mean, std = raw.mean(axis=0), raw.std(axis=0)
    std[std == 0] = 1.0
    x = (raw - mean) / std
    best, best_score = None, -np.inf
    for s in range(N_INIT):  # EM gets stuck in local optima: keep the best of several starts
        cand = GaussianHMM(n_components=n_states, covariance_type="diag", n_iter=200,
                           random_state=seed + s).fit(x)
        score = cand.score(x)
        if score > best_score:
            best, best_score = cand, score
    hmm = best
    a = FEATS.index("atr_pct")
    atr_per_state = hmm.means_[:, a] * std[a] + mean[a]
    rank = {int(state): r for r, state in enumerate(np.argsort(atr_per_state))}
    return HmmModel(hmm, mean, std, rank)


def predict_states(model: HmmModel, df: pd.DataFrame) -> pd.Series:
    """Causal labels "B1".."Bn" (B1 = calmest): forward filtering only, so row t does not know the future."""
    x = (df[FEATS].to_numpy(float) - model.mean) / model.std
    log_b = _log_emission(model.hmm, x)
    log_a = np.log(np.clip(model.hmm.transmat_, 1e-300, None))
    alpha = np.log(np.clip(model.hmm.startprob_, 1e-300, None)) + log_b[0]
    raw = np.empty(len(x), dtype=int)
    raw[0] = alpha.argmax()
    for t in range(1, len(x)):
        alpha = log_b[t] + logsumexp(alpha[:, None] + log_a, axis=0)
        alpha -= alpha.max()  # scaling only; the argmax does not change
        raw[t] = alpha.argmax()
    return pd.Series([f"B{model.rank[int(s)] + 1}" for s in raw], index=df.index, name="hmm")


def _log_emission(hmm: GaussianHMM, x: np.ndarray) -> np.ndarray:
    """log P(x_t | state) for diagonal Gaussians, using only public attributes of the model."""
    out = np.empty((len(x), hmm.n_components))
    for s in range(hmm.n_components):
        var = np.diagonal(hmm.covars_[s]) if hmm.covars_[s].ndim == 2 else hmm.covars_[s]
        out[:, s] = -0.5 * (np.log(2 * np.pi * var) + (x - hmm.means_[s]) ** 2 / var).sum(axis=1)
    return out
