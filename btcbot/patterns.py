import math

import numpy as np
import pandas as pd

from btcbot.validate import evaluate_pattern

TABLE_COLUMNS = ["kind", "label", "horizon", "n_train", "n_test", "mean_train",
                 "mean_test", "median_test", "hit_test", "holds"]


def nearest_situations(X: np.ndarray, i: int, k: int, horizon: int,
                       min_gap: int | None = None, valid: np.ndarray | None = None) -> np.ndarray:
    """Indices of the k most similar earlier situations; never from the future.

    Candidates are strictly < i - horizon, so their forward return is closed before moment i.
    min_gap (default horizon) enforces distinct episodes instead of consecutive bars.
    """
    gap = horizon if min_gap is None else min_gap
    cands = np.arange(0, max(0, i - horizon))
    if valid is not None:
        cands = cands[valid[cands]]
    if len(cands) == 0:
        return np.array([], dtype=int)
    order = cands[np.argsort(((X[cands] - X[i]) ** 2).sum(axis=1), kind="stable")]
    picked: list[int] = []
    for j in order:
        if all(abs(int(j) - p) >= gap for p in picked):
            picked.append(int(j))
            if len(picked) == k:
                break
    return np.array(picked, dtype=int)


def neighbour_outcomes(X: np.ndarray, fwd: np.ndarray, i: int, k: int, horizon: int,
                       min_gap: int | None = None) -> dict:
    idx = nearest_situations(X, i, k, horizon, min_gap, valid=~np.isnan(fwd))
    vals = fwd[idx]
    if len(vals) == 0:
        return {"n": 0, "mean": None, "median": None, "hit": None, "min": None, "max": None}
    return {"n": len(vals), "mean": float(vals.mean()), "median": float(np.median(vals)),
            "hit": float((vals > 0).mean()), "min": float(vals.min()), "max": float(vals.max())}


def pattern_table(regimes: pd.Series, fwd: pd.DataFrame, split_ts: int, min_n: int,
                  kind: str, embargo_ms: int = 0,
                  horizon_bars: dict[str, int] | None = None) -> pd.DataFrame:
    rows = []
    for label in sorted(regimes.dropna().unique()):
        mask = regimes == label
        for horizon in fwd.columns:
            overlap = (horizon_bars or {}).get(horizon, 1)
            r = evaluate_pattern(fwd[horizon], mask, split_ts, min_n, embargo_ms, overlap)
            rows.append({"kind": kind, "label": label, "horizon": horizon, **r})
    return pd.DataFrame(rows, columns=TABLE_COLUMNS, dtype=object)


def combo_table(masks: dict[str, pd.Series], fwd: pd.DataFrame, split_ts: int, min_n: int,
                embargo_ms: int = 0, horizon_bars: dict[str, int] | None = None,
                horizons: tuple[str, ...] = ("1d", "7d")) -> pd.DataFrame:
    """The same train/test check as pattern_table, for composite hypotheses (one mask per pattern)."""
    rows = []
    for name, mask in masks.items():
        for h in horizons:
            overlap = (horizon_bars or {}).get(h, 1)
            r = evaluate_pattern(fwd[h], mask, split_ts, min_n, embargo_ms, overlap)
            rows.append({"kind": "combo", "label": name, "horizon": h, **r})
    return pd.DataFrame(rows, columns=TABLE_COLUMNS, dtype=object)


def _clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return v


def save_patterns(con, table: pd.DataFrame, run_ts: int) -> None:
    """Replaces all rows of the kinds in `table` with the new run."""
    kinds = sorted(table["kind"].unique())
    con.executemany("delete from patterns where kind=?", [(k,) for k in kinds])
    con.executemany(
        "insert into patterns(kind,label,horizon,n_train,n_test,mean_train,mean_test,"
        "median_test,hit_test,holds,run_ts) values(?,?,?,?,?,?,?,?,?,?,?)",
        [(r.kind, r.label, r.horizon, int(r.n_train), int(r.n_test), _clean(r.mean_train),
          _clean(r.mean_test), _clean(r.median_test), _clean(r.hit_test),
          None if r.holds is None else int(bool(r.holds)), run_ts)
         for r in table.itertuples()])
    con.commit()
