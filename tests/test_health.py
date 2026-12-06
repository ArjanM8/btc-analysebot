from btcbot.collector import last_candle_age_s, store_closed_candles
from btcbot.db import connect, init_schema

MIN = 60_000


def make(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    return con


def test_last_candle_age_none_on_empty_db(tmp_path):
    assert last_candle_age_s(make(tmp_path), "1m", 10 * MIN) is None


def test_last_candle_age_counts_from_close(tmp_path):
    con = make(tmp_path)
    row = [0, "1", "2", "0.5", "1.5", "10", MIN - 1, "0", 1, "0", "0", "0"]
    store_closed_candles(con, "1m", [row], 5 * MIN)
    # candle closed at MIN; at 3*MIN that is 120 s ago
    assert last_candle_age_s(con, "1m", 3 * MIN) == 120.0
