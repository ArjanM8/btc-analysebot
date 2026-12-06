import json

import numpy as np
import pytest

from btcbot.db import connect, init_schema
from btcbot.run_analysis import run_analysis

HOUR = 3_600_000


def make_con(tmp_path, n):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    rng = np.random.default_rng(5)
    # alternate two volatility regimes so there is something to find
    rets = np.concatenate([rng.normal(0, 0.003 if (i // 300) % 2 == 0 else 0.015, 300)
                           for i in range(n // 300 + 1)])[:n]
    closes = 20_000 * np.exp(np.cumsum(rets))
    rows = [("1h", i * HOUR, c, c * 1.003, c * 0.997, c, 10.0 + 5 * abs(r) * 100)
            for i, (c, r) in enumerate(zip(closes, rets))]
    con.executemany("insert into candles(tf,ts,o,h,l,c,v) values(?,?,?,?,?,?,?)", rows)
    con.commit()
    return con


def test_run_analysis_writes_regimes_patterns_and_neighbours(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    kinds = {r[0] for r in con.execute("select distinct kind from regimes")}
    assert kinds == {"rules", "hmm"}
    assert con.execute("select count(*) from patterns").fetchone()[0] > 0
    nb = json.loads(con.execute("select v from meta where k='neighbours'").fetchone()[0])
    assert set(nb) == {"1h", "1d", "7d"}


def test_run_analysis_stores_why_agreement_and_hmm_profile(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    meta = {r["k"]: json.loads(r["v"]) for r in con.execute("select k,v from meta")}
    last_ts = con.execute("select max(ts) from regimes where kind='rules'").fetchone()[0]
    why = meta["why"]
    assert why["as_of"] == last_ts
    assert {"ema200_dist", "ema200_slope", "adx", "atr_pct", "vol_z", "funding"} <= set(why)
    assert 0 <= why["atr_percentile"] <= 1
    assert set(meta["agreement"]) == {"now", "d30", "d365", "all", "n_states"}
    assert 0 <= meta["agreement"]["all"] <= 1
    prof = meta["hmm_profile"]
    assert set(prof) == {"B1", "B2", "B3"}
    assert sum(p["share"] for p in prof.values()) == pytest.approx(1.0)
    assert prof["B1"]["atr_pct"] < prof["B3"]["atr_pct"]


def test_run_analysis_stores_transitions_for_both_kinds(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    tr = json.loads(con.execute("select v from meta where k='transitions'").fetchone()[0])
    assert set(tr) == {"rules", "hmm", "rules_trend"}
    for kind in tr.values():
        assert {"stats", "next", "current"} <= set(kind) and kind["current"]["days"] >= 1
    assert tr["rules"]["confirm_bars"] == 2 and tr["rules"]["trend_confirm_bars"] == 1
    assert "confirm_bars" not in tr["hmm"] and "trend_confirm_bars" not in tr["hmm"]
    assert set(tr["rules_trend"]["stats"]) <= {"rising", "falling", "sideways"}   # main trend only
    # probabilities per regime add up to 1
    for label, nxt in tr["rules"]["next"].items():
        assert sum(v["p"] for v in nxt["to"].values()) == pytest.approx(1.0)


def test_stored_rules_regimes_use_the_two_bar_confirmation(tmp_path):
    from btcbot.features import build_features
    from btcbot.regimes_rules import label_rules
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    stored = {r["ts"]: r["label"] for r in con.execute(
        "select ts,label from regimes where kind='rules' and tf='1h' order by ts")}
    df = build_features(con, "1h")
    # Decision of 19 Nov after the A/B check: volatility confirmed for 2 hours, trend NOT (12 hours gave 0 extra patterns)
    filtered, raw = label_rules(df, confirm=2, trend_confirm=1), label_rules(df, confirm=1)
    assert [stored[t] for t in df.index] == filtered.tolist()
    changes = lambda s, i: int((s.str.split("/").str[i] != s.str.split("/").str[i].shift()).sum())
    assert changes(filtered, 1) <= changes(raw, 1)      # volatility: 2-hour confirmation
    assert changes(filtered, 0) == changes(raw, 0)      # trend: unfiltered


def test_run_analysis_stores_the_ten_combined_patterns_on_1d_and_7d(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    rows = con.execute("select label, horizon from patterns where kind='combo'").fetchall()
    assert len(rows) == 20 and {r["horizon"] for r in rows} == {"1d", "7d"}
    assert len({r["label"] for r in rows}) == 10
    # without funding and weekly data these patterns cannot be tested: they are still there, honestly marked 'too little data'
    untestable = ("Short squeeze setup", "Long crowding", "Dip in bull market (4h)", "Dip in bull market (Regime A)",
                  "Rally in bear market (4h)", "Rally in bear market (Regime A)")
    held = {r["label"]: r["holds"] for r in con.execute("select label, holds from patterns where kind='combo'")}
    assert all(held[name] is None for name in untestable)


def test_run_and_record_stores_a_successful_status(tmp_path):
    from btcbot.run_analysis import run_and_record
    con = make_con(tmp_path, 1800)
    run_and_record(con, now_ms=123_000)
    st = json.loads(con.execute("select v from meta where k='analysis_status'").fetchone()[0])
    assert st == {"ts": 123_000, "ok": True, "error": None}


def test_run_and_record_stores_the_error_and_reraises(tmp_path, monkeypatch):
    from btcbot import run_analysis as ra
    con = make_con(tmp_path, 1800)

    def boom(*a, **k):
        raise ValueError("broken data")

    monkeypatch.setattr(ra, "run_analysis", boom)
    with pytest.raises(ValueError):
        ra.run_and_record(con, now_ms=7)
    st = json.loads(con.execute("select v from meta where k='analysis_status'").fetchone()[0])
    assert st["ok"] is False and st["ts"] == 7 and "ValueError" in st["error"] and "broken data" in st["error"]


def test_a_later_success_overwrites_an_earlier_failure(tmp_path, monkeypatch):
    from btcbot import run_analysis as ra
    con = make_con(tmp_path, 1800)
    real = ra.run_analysis
    monkeypatch.setattr(ra, "run_analysis", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        ra.run_and_record(con, now_ms=1)
    monkeypatch.setattr(ra, "run_analysis", real)
    ra.run_and_record(con, now_ms=2)
    assert json.loads(con.execute("select v from meta where k='analysis_status'").fetchone()[0])["ok"] is True


def test_run_analysis_is_repeatable(tmp_path):
    con = make_con(tmp_path, 1800)
    run_analysis(con)
    first = con.execute("select count(*) from regimes").fetchone()[0]
    run_analysis(con)
    assert con.execute("select count(*) from regimes").fetchone()[0] == first


def test_run_analysis_with_too_little_data_does_nothing(tmp_path):
    con = make_con(tmp_path, 250)  # only 50 rows left after warm-up
    run_analysis(con)
    assert con.execute("select count(*) from regimes").fetchone()[0] == 0
    assert con.execute("select count(*) from patterns").fetchone()[0] == 0


def test_run_analysis_on_empty_db_does_nothing(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    init_schema(con)
    run_analysis(con)
