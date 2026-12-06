from btcbot.db import connect, init_schema


def test_schema_creates_all_tables(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    names = {r["name"] for r in con.execute("select name from sqlite_master where type='table'")}
    assert {"candles", "funding", "fng", "oi", "regimes", "patterns", "meta", "alert_state"} <= names


def test_connect_uses_wal(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    assert con.execute("pragma journal_mode").fetchone()[0] == "wal"


def test_init_schema_is_repeatable(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    init_schema(con)
