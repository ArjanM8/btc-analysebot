import numpy as np
import pandas as pd


def forward_returns(close: pd.Series, horizons: dict[str, int]) -> pd.DataFrame:
    """Return over n bars ahead per horizon; the last n rows are NaN (not yet known)."""
    return pd.DataFrame({name: close.shift(-n) / close - 1 for name, n in horizons.items()},
                        index=close.index)


def evaluate_pattern(fwd: pd.Series, mask: pd.Series, split_ts: int,
                     min_n: int = 30, embargo_ms: int = 0, overlap: int = 1) -> dict:
    """Test one pattern: learn on ts < split_ts - embargo, judge on ts >= split_ts.

    The embargo keeps forward returns of the last train bars out of the test period.
    holds is None when there are too few occurrences; otherwise True if the sign of the
    mean is the same in train and test.
    """
    ok = mask.reindex(fwd.index).fillna(False).astype(bool) & fwd.notna()
    train = fwd[ok & (fwd.index < split_ts - embargo_ms)]
    test = fwd[ok & (fwd.index >= split_ts)]
    out = {
        "n_train": len(train), "n_test": len(test),
        "mean_train": float(train.mean()) if len(train) else None,
        "mean_test": float(test.mean()) if len(test) else None,
        "median_test": float(test.median()) if len(test) else None,
        "hit_test": float((test > 0).mean()) if len(test) else None,
        "t_train": _t_or_none(train, overlap), "t_test": _t_or_none(test, overlap),
        "holds": None,
    }
    if len(train) >= min_n and len(test) >= min_n:
        same_sign = np.sign(out["mean_train"]) == np.sign(out["mean_test"]) != 0
        out["holds"] = bool(same_sign and abs(_t_stat(train, overlap)) >= MIN_T
                            and abs(_t_stat(test, overlap)) >= MIN_T)
    return out


MIN_T = 2.0  # a mean only counts if it is at least ~2 standard errors from 0, in both train and test


def _t_or_none(x: pd.Series, overlap: int) -> float | None:
    return _t_stat(x, overlap) if len(x) >= 2 else None


def _t_stat(x: pd.Series, overlap: int = 1) -> float:
    """t-statistic of the mean. With `overlap` overlapping bars the number of independent
    observations is ~n/overlap, so the t-statistic is divided by sqrt(overlap)."""
    sd = x.std(ddof=1)
    if sd == 0 or np.isnan(sd):
        return float("inf") if x.mean() != 0 else 0.0
    return float(x.mean() / (sd / np.sqrt(len(x))) / np.sqrt(max(overlap, 1)))
