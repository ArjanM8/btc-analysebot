import logging

import pytest

from btcbot.collector import (
    fetch_fng, fetch_funding, fetch_oi, safe, store_fng, store_funding, store_oi,
)
from btcbot.db import connect, init_schema


@pytest.fixture
def con(tmp_path):
    c = connect(str(tmp_path / "t.db"))
    init_schema(c)
    return c


class Resp:
    status_code = 200
    headers = {}

    def __init__(self, data):
        self._d = data

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


class OneShot:
    def __init__(self, data):
        self.data, self.calls = data, 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        return Resp(self.data)


def test_store_funding_idempotent(con):
    rows = [{"ts": 1_000, "rate": 0.0001}, {"ts": 2_000, "rate": -0.0002}]
    assert store_funding(con, rows) == 2
    assert store_funding(con, rows) == 0


def test_fetch_funding_parses_binance_fields():
    s = OneShot([{"symbol": "BTCUSDT", "fundingTime": 1_700_000_000_000, "fundingRate": "0.00010000"}])
    assert fetch_funding(s, 0) == [{"ts": 1_700_000_000_000, "rate": 0.0001}]


def test_fng_parses_label_and_day(con):
    s = OneShot({"data": [{"value": "25", "value_classification": "Extreme Fear",
                           "timestamp": "1700000000"}]})
    rows = fetch_fng(s)
    assert rows == [{"day": "2023-11-14", "value": 25, "label": "Extreme Fear"}]
    assert store_fng(con, rows) == 1
    assert store_fng(con, rows) == 0


def test_oi_only_forward_single_request(con):
    s = OneShot({"openInterest": "76543.210", "symbol": "BTCUSDT", "time": 1_700_000_000_000})
    row = fetch_oi(s)
    assert s.calls == 1
    assert row["ts"] == 1_700_000_000_000 and row["oi_btc"] == 76543.21
    assert store_oi(con, [row]) == 1


def test_safe_logs_error_and_keeps_going(caplog):
    def boom():
        raise ConnectionError("weg")

    with caplog.at_level(logging.ERROR, logger="btcbot.collector"):
        assert safe("funding", boom) is None
    assert any(r.levelname == "ERROR" and "funding" in r.getMessage() for r in caplog.records)
    assert safe("ok", lambda: 5) == 5
