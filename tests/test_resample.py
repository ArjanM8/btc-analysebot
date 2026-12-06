import pandas as pd

from btcbot.resample import resample_closed

HOUR, DAY, WEEK = 3_600_000, 86_400_000, 7 * 86_400_000
MONDAY_2024_01_01 = 1_704_067_200_000


def candles(start, n, step):
    rows = [{"ts": start + i * step, "o": 100 + i, "h": 110 + i, "l": 90 + i, "c": 105 + i, "v": 1.0}
            for i in range(n)]
    return pd.DataFrame(rows).set_index("ts")


def test_four_hour_buckets_aggregate_correctly():
    out = resample_closed(candles(0, 8, HOUR), HOUR, 4 * HOUR)
    assert list(out.index) == [0, 4 * HOUR]
    first = out.iloc[0]
    assert (first["o"], first["h"], first["l"], first["c"], first["v"]) == (100, 113, 90, 108, 4.0)


def test_incomplete_last_bucket_is_dropped():
    out = resample_closed(candles(0, 6, HOUR), HOUR, 4 * HOUR)
    assert list(out.index) == [0]


def test_incomplete_first_bucket_is_dropped():
    out = resample_closed(candles(2 * HOUR, 8, HOUR), HOUR, 4 * HOUR)  # starts halfway through a block
    assert list(out.index) == [4 * HOUR]    # block 0-4h and block 8-12h are incomplete


def test_weeks_start_on_monday_utc():
    out = resample_closed(candles(MONDAY_2024_01_01, 14, DAY), DAY, WEEK, offset_ms=4 * DAY)
    assert list(out.index) == [MONDAY_2024_01_01, MONDAY_2024_01_01 + WEEK]


def test_week_starting_midweek_drops_the_partial_week():
    wednesday = MONDAY_2024_01_01 + 2 * DAY
    out = resample_closed(candles(wednesday, 12, DAY), DAY, WEEK, offset_ms=4 * DAY)
    assert list(out.index) == [MONDAY_2024_01_01 + WEEK]


def test_empty_input_gives_empty_output():
    empty = pd.DataFrame(columns=["o", "h", "l", "c", "v"], index=pd.Index([], name="ts", dtype="int64"))
    assert resample_closed(empty, HOUR, 4 * HOUR).empty
