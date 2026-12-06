import sqlite3

SCHEMA = """
create table if not exists candles(
    tf text not null, ts integer not null,
    o real, h real, l real, c real, v real,
    primary key(tf, ts));
create table if not exists funding(ts integer primary key, rate real);
create table if not exists fng(day text primary key, value integer, label text);
create table if not exists oi(ts integer primary key, oi_btc real, oi_usd real);
create table if not exists regimes(
    kind text not null, tf text not null, ts integer not null, label text,
    primary key(kind, tf, ts));
create table if not exists patterns(
    kind text not null, label text not null, horizon text not null,
    n_train integer, n_test integer, mean_train real, mean_test real,
    median_test real, hit_test real, holds integer, run_ts integer,
    primary key(kind, label, horizon));
create table if not exists meta(k text primary key, v text);
create table if not exists alert_state(key text primary key, value text, ts integer);
"""


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=wal")
    return con


def init_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    con.commit()
