import pytest

from btcbot import collector
from btcbot.collector import (
    TF_MS, backfill_candles, fetch_klines, missing_ranges, store_closed_candles,
)
from btcbot.db import connect, init_schema

MIN = 60_000


@pytest.fixture
def con(tmp_path):
    c = connect(str(tmp_path / "t.db"))
    init_schema(c)
    return c


def kline(open_ms, step=MIN):
    # Binance format: [open_time, o, h, l, c, v, close_time, ...] with strings
    return [open_ms, "1", "2", "0.5", "1.5", "10", open_ms + step - 1, "0", 1, "0", "0", "0"]


class FakeResp:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code, self._data, self.headers = status, data or [], headers or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


class SeriesSession:
    """Serves 1m bars 0..n-1 from a synthetic series, optionally failing on request k."""

    def __init__(self, n_bars, fail_on_request=None):
        self.n, self.fail_on, self.calls = n_bars, fail_on_request, 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        if self.fail_on == self.calls:
            self.fail_on = None
            raise ConnectionError("network down")
        start, limit = params["startTime"], params.get("limit", 1000)
        first = -(-start // MIN)  # ceil
        rows = [kline(i * MIN) for i in range(first, min(first + limit, self.n))]
        return FakeResp(200, rows)


def test_open_candle_not_stored(con):
    rows = [kline(0), kline(MIN)]
    now_ms = MIN + 30_000  # 2nd candle still open
    assert store_closed_candles(con, "1m", rows, now_ms) == 1
    assert [r["ts"] for r in con.execute("select ts from candles")] == [0]


def test_store_is_idempotent(con):
    rows = [kline(0), kline(MIN)]
    assert store_closed_candles(con, "1m", rows, 10 * MIN) == 2
    assert store_closed_candles(con, "1m", rows, 10 * MIN) == 0
    assert con.execute("select count(*) from candles").fetchone()[0] == 2


def test_missing_ranges_finds_gap(con):
    store_closed_candles(con, "1m", [kline(0), kline(MIN), kline(3 * MIN)], 10 * MIN)
    assert missing_ranges(con, "1m", 0, 4 * MIN) == [(2 * MIN, 2 * MIN)]


def test_missing_ranges_on_empty_db_is_everything(con):
    assert missing_ranges(con, "1m", 0, 3 * MIN) == [(0, 2 * MIN)]


def test_backfill_resumes_after_crash_without_gaps_or_duplicates(con):
    n = 2500
    now_ms = n * MIN + 1
    session = SeriesSession(n, fail_on_request=2)
    with pytest.raises(ConnectionError):
        backfill_candles(con, session, "1m", 0, now_ms)
    partial = con.execute("select count(*) from candles").fetchone()[0]
    assert 0 < partial < n
    backfill_candles(con, session, "1m", 0, now_ms)
    assert con.execute("select count(*) from candles").fetchone()[0] == n
    assert missing_ranges(con, "1m", 0, n * MIN) == []


def test_backfill_terminates_when_source_has_no_data_yet(con):
    # the source has nothing before bar 2000; a backfill of 0..1500 must end, not loop forever
    class Empty:
        calls = 0

        def get(self, url, params=None, timeout=None):
            self.calls += 1
            assert self.calls < 50, "backfill keeps looping"
            return FakeResp(200, [])

    session = Empty()
    assert backfill_candles(con, session, "1m", 0, 1500 * MIN) == 0
    assert con.execute("select count(*) from candles").fetchone()[0] == 0


def test_rate_limit_waits_then_returns_data(monkeypatch):
    sleeps = []
    monkeypatch.setattr(collector.time, "sleep", lambda s: sleeps.append(s))

    class Limited:
        def __init__(self):
            self.answers = [FakeResp(429, headers={"Retry-After": "1"}), FakeResp(200, [kline(0)])]

        def get(self, url, params=None, timeout=None):
            return self.answers.pop(0)

    out = fetch_klines(Limited(), "1m", 0, MIN)
    assert out == [kline(0)]
    assert sleeps == [1]


def test_tf_ms_values():
    assert TF_MS == {"1m": 60_000, "5m": 300_000, "1h": 3_600_000, "1d": 86_400_000}
