from btcbot.summary import market_summary

TRANS = {
    "rules_trend": {"current": {"label": "falling", "days": 14},
                    "stats": {"falling": {"n": 229, "mean": 6.7, "median": 5.0, "small": False}}},
}
COMPASS = {"tfs": {"4h": {"trend": "falling"}, "1d": {"trend": "falling"}, "1w": {"trend": "sideways"}},
           "summary": "Timeframes are not aligned: short and medium term falling within a sideways weekly trend."}
NONE_ACTIVE = {"as_of": 1, "active": []}


def text(**kw):
    args = dict(regime_rules="falling/normal", transitions=TRANS, compass=COMPASS, combos_now=NONE_ACTIVE, patterns=[])
    args.update(kw)
    return market_summary(**args)


def test_summary_describes_regime_a_duration_and_volatility():
    t = text()
    assert "for 14 days" in t and "a falling main trend" in t and "normal volatility (Regime A)" in t
    assert "longer than usual (median 5 days)" in t


def test_summary_mentions_the_weekly_trend_and_the_alignment():
    t = text()
    assert "1w: sideways" in t and "1d: falling" in t and "4h: falling" in t
    assert "not aligned" in t


def test_summary_without_special_conditions_says_so():
    assert "no special composite market conditions" in text()


def test_summary_with_active_conditions_names_them_with_caveats():
    t = text(combos_now={"as_of": 1, "active": ["Short squeeze setup", "Panic bottom"]},
             patterns=[{"kind": "combo", "label": "Short squeeze setup", "horizon": "1d", "holds": False}])
    assert "Short squeeze setup" in t and "Panic bottom" in t
    assert "rare" in t and "not a buy or sell recommendation" in t


def test_summary_is_two_or_three_sentences():
    for t in (text(), text(combos_now={"as_of": 1, "active": ["Panic bottom"]})):
        assert 2 <= t.count(". ") + 1 <= 3


def test_summary_for_a_young_trend_says_since_today():
    trans = {"rules_trend": {"current": {"label": "rising", "days": 1}, "stats": {}}}
    t = text(regime_rules="rising/calm", transitions=trans)
    assert "since today" in t and "a rising main trend" in t and "calm volatility" in t


def test_summary_skips_the_median_clause_when_the_trend_has_no_history():
    trans = {"rules_trend": {"current": {"label": "falling", "days": 3}, "stats": {}}}
    assert "median" not in text(transitions=trans)


def test_summary_without_compass_or_combo_info_still_works():
    t = text(compass=None, combos_now=None)
    assert t and "Regime A" in t and "(1w" not in t and "composite" not in t


def test_summary_without_regime_is_none():
    assert text(regime_rules=None) is None


def test_summary_makes_no_predictions_or_advice():
    t = text(combos_now={"as_of": 1, "active": ["Panic bottom"]}).lower()
    for word in ("expect", "predict", "forecast", "chance of", "bear market", "bull market"):
        assert word not in t
    # 'buy' and 'sell' only occur inside the disclaimer "not a buy or sell recommendation"
    t = t.replace("not a buy or sell recommendation", "")
    assert "buy" not in t and "sell" not in t
