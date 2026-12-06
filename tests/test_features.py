import numpy as np
import pandas as pd
import pytest

from btcbot.db import connect, init_schema
from btcbot.features import FEATURE_COLUMNS, build_features

HOUR = 3_600_000


def make_con(tmp_path, closes, vol=None, funding=()):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    rows = []
    for i, c in enumerate(closes):
        v = 10.0 if vol is None else vol[i]
        rows.append(("1h", i * HOUR, c, c * 1.002, c * 0.998, c, v))
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values(?,?,?,?,?,?,?)", rows)
    con.executemany("insert into funding(ts,rate) values(?,?)", funding)
    con.commit()
    return con


def walk(n, seed=1):
    rng = np.random.default_rng(seed)
    return list(20_000 * np.exp(np.cumsum(rng.normal(0, 0.01, n))))


def test_features_warmup_dropped(tmp_path):
    df = build_features(make_con(tmp_path, walk(300)), "1h")
    assert len(df) == 100
    assert df.index[0] == 200 * HOUR
    assert list(df.columns) == FEATURE_COLUMNS


def test_features_for_4h_are_built_from_closed_hourly_bars(tmp_path):
    con = make_con(tmp_path, walk(2002))       # 500 complete 4h blocks + 2 hours of a new block
    df = build_features(con, "4h")
    assert len(df) == 500 - 200
    assert df.index[0] == 200 * 4 * HOUR and df.index[-1] == 499 * 4 * HOUR
    assert (np.diff(df.index) == 4 * HOUR).all()


def test_features_for_1w_are_built_from_daily_candles(tmp_path):
    monday = 1_704_067_200_000
    day = 24 * HOUR
    con = connect(str(tmp_path / "w.db"))
    init_schema(con)
    closes = walk(1500)
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values('1d',?,?,?,?,?,?)",
                    [(monday + i * day, c, c * 1.01, c * .99, c, 100.0) for i, c in enumerate(closes)])
    con.commit()
    df = build_features(con, "1w")
    assert len(df) == 1500 // 7 - 200 and df.index[0] == monday + 200 * 7 * day


def test_slope_lookback_scales_with_timeframe(tmp_path):
    # 4h: slope over 6 bars (24 hours), not over 24 bars (4 days)
    closes = walk(1400)
    con = make_con(tmp_path, closes)
    df = build_features(con, "4h")
    four = pd.Series(closes[3::4])              # closing price of each 4h block
    ema = four.ewm(span=200, adjust=False).mean()
    expected = (ema / ema.shift(6) - 1).to_numpy()[200:]
    np.testing.assert_allclose(df["ema200_slope"].to_numpy(), expected, rtol=1e-9)


def test_flat_series_is_neutral(tmp_path):
    con = make_con(tmp_path, [20_000.0] * 300)
    df = build_features(con, "1h")
    assert df["ema200_dist"].abs().max() < 1e-9
    assert df["adx"].max() < 5
    assert not df.isna().any().any()


def test_no_lookahead(tmp_path):
    closes = walk(400)
    first, other = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    other.mkdir()
    short = build_features(make_con(first, closes[:300]), "1h")
    long_ = build_features(make_con(other, closes), "1h")
    common = short.index
    np.testing.assert_allclose(long_.loc[common].to_numpy(), short.to_numpy(), rtol=1e-9, atol=1e-12)


def test_funding_is_last_known_value(tmp_path):
    con = make_con(tmp_path, walk(300), funding=[(0, 0.0001), (250 * HOUR, 0.0005)])
    df = build_features(con, "1h")
    assert df.loc[249 * HOUR, "funding"] == pytest.approx(0.0001)
    assert df.loc[250 * HOUR, "funding"] == pytest.approx(0.0005)


def test_funding_before_first_record_is_zero(tmp_path):
    con = make_con(tmp_path, walk(300), funding=[(280 * HOUR, 0.0003)])
    df = build_features(con, "1h")
    assert df.loc[210 * HOUR, "funding"] == 0.0
