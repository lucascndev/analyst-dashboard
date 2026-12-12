from datetime import datetime, timezone

import pandas as pd
import pytest

from analyst_dashboard.consensus import consensus_table


def test_latest_firm_event_controls_rating_and_median_target():
    events = pd.DataFrame([
        {"ticker": "MSFT", "firm": "A", "grade_at": "2026-04-01T00:00:00+00:00", "to_grade": "Neutral", "price_target": 90},
        {"ticker": "MSFT", "firm": "A", "grade_at": "2026-09-01T00:00:00+00:00", "to_grade": "Overweight", "price_target": 140},
        {"ticker": "MSFT", "firm": "B", "grade_at": "2026-08-01T00:00:00+00:00", "to_grade": "Buy", "price_target": 120},
        {"ticker": "MSFT", "firm": "C", "grade_at": "2026-07-01T00:00:00+00:00", "to_grade": "Hold", "price_target": 80},
        {"ticker": "MSFT", "firm": "Old", "grade_at": "2026-02-01T00:00:00+00:00", "to_grade": "Buy", "price_target": 200},
    ])
    prices = pd.DataFrame([{"ticker": "MSFT", "current_price": 100, "observed_at": "2026-09-24T00:00:00Z"}])
    result = consensus_table(events, prices, as_of=datetime(2026, 9, 24, tzinfo=timezone.utc), min_firms=3, split_checks=checks("MSFT"))
    row = result.iloc[0]
    assert row["firm_count"] == 3
    assert row["positive_firms"] == 2
    assert row["positive_share"] == 2 / 3
    assert row["median_target"] == 120
    assert row["target_above_price_pct"] == pytest.approx(20)
    assert row["qualifies"]


def test_minimum_coverage_and_target_gate():
    events = pd.DataFrame([
        {"ticker": "JPM", "firm": "A", "grade_at": "2026-09-01T00:00:00+00:00", "to_grade": "Buy", "price_target": 90},
    ])
    prices = pd.DataFrame([{"ticker": "JPM", "current_price": 100, "observed_at": "2026-09-24T00:00:00Z"}])
    result = consensus_table(events, prices, as_of=datetime(2026, 9, 24, tzinfo=timezone.utc), min_firms=1, split_checks=checks("JPM"))
    assert not result.iloc[0]["qualifies"]


def checks(ticker, last_split=None):
    return pd.DataFrame([dict(ticker=ticker, checked_at="2026-09-24T00:00:00Z", last_split=last_split)])


def test_sentiment_is_not_a_gate_and_missing_latest_target_is_not_backfilled():
    events = pd.DataFrame([
        dict(ticker="NEW", firm="A", grade_at="2026-08-01", to_grade="Buy", price_target=999),
        dict(ticker="NEW", firm=" a ", grade_at="2026-09-01", to_grade="Sell", price_target=None),
        dict(ticker="NEW", firm="B", grade_at="2026-09-01", to_grade="Sell", price_target=110),
        dict(ticker="NEW", firm="C", grade_at="2026-09-01", to_grade="Neutral", price_target=120),
    ])
    prices = pd.DataFrame([dict(ticker="NEW", current_price=100, observed_at="2026-09-24T00:00:00Z")])
    row = consensus_table(events, prices, as_of=datetime(2026,9,24,tzinfo=timezone.utc), min_firms=2, split_checks=checks("NEW")).iloc[0]
    assert row.firm_count == 3
    assert row.upside_share == 1
    assert row.support_low == 2/3
    assert row.support_high == 1
    assert row.positive_firms == 0
    assert row.qualifies


@pytest.mark.parametrize("split", ["2026-09-01", "2026-09-02"])
def test_split_excludes_ambiguous_targets(split):
    events = pd.DataFrame([dict(ticker="NEW", firm="A", grade_at="2026-09-01", to_grade="Buy", price_target=1000)])
    prices = pd.DataFrame([dict(ticker="NEW", current_price=100, observed_at="2026-09-24T00:00:00Z")])
    row = consensus_table(events, prices, as_of=datetime(2026,9,24,tzinfo=timezone.utc), min_firms=1, split_checks=checks("NEW", split)).iloc[0]
    assert row.target_firms == 0
    assert not row.qualifies


def test_unknown_split_history_cannot_qualify():
    events = pd.DataFrame([dict(ticker="NEW", firm="A", grade_at="2026-09-01", to_grade="Buy", price_target=1000)])
    prices = pd.DataFrame([dict(ticker="NEW", current_price=100)])
    row = consensus_table(events, prices, as_of=datetime(2026,9,24,tzinfo=timezone.utc), min_firms=1).iloc[0]
    assert not row.qualifies


def test_combined_alphabet_uses_each_class_quote_and_latest_firm():
    from analyst_dashboard.consensus import company_events
    events = pd.DataFrame([
        dict(ticker="GOOG",firm="A",grade_at="2026-09-01",to_grade="Buy",price_target=200),
        dict(ticker="GOOGL",firm="A",grade_at="2026-09-02",to_grade="Hold",price_target=120),
        dict(ticker="GOOG",firm="B",grade_at="2026-09-02",to_grade="Hold",price_target=240),
        dict(ticker="GOOGL",firm="C",grade_at="2026-09-02",to_grade="Hold",price_target=None),
    ])
    prices = pd.DataFrame([dict(ticker=t,current_price=p,observed_at="2026-09-24T00:00:00Z") for t,p in [("GOOG",200),("GOOGL",100)]])
    split = pd.concat([checks("GOOG"),checks("GOOGL")])
    as_of = datetime(2026,9,24,tzinfo=timezone.utc)
    row = consensus_table(events,prices,as_of=as_of,min_firms=2,split_checks=split).iloc[0]
    assert row.ticker == "GOOG/GOOGL"
    assert row.firm_count == 3
    assert row.target_firms == 2
    assert row.upside_share == 1
    assert row.target_above_price_pct == pytest.approx(20)
    assert row.q25_upside == pytest.approx(20)
    assert pd.isna(row.current_price)
    detail = company_events(events,prices,split,as_of)
    assert detail[detail.firm.eq("A")].iloc[0].source_ticker == "GOOGL"
    high = consensus_table(events,prices,as_of=as_of,min_firms=2,split_checks=split,hurdle=.25).iloc[0]
    assert high.upside_share == 0
    assert high.bullish_share == 1
    assert not high.qualifies


def test_window_excludes_old_opinions():
    events = pd.DataFrame([dict(ticker="NEW",firm="A",grade_at="2026-07-01",to_grade="Buy",price_target=120)])
    prices = pd.DataFrame([dict(ticker="NEW",current_price=100,observed_at="2026-09-24T00:00:00Z")])
    assert consensus_table(events,prices,as_of=datetime(2026,9,24,tzinfo=timezone.utc),min_firms=1,split_checks=checks("NEW"),window_days=30).empty

@pytest.mark.parametrize("field", ["last_move", "earnings"])
def test_event_reset_removes_same_day_and_earlier_targets(field):
    events = pd.DataFrame([
        dict(ticker="NEW", firm=str(day), grade_at=f"2026-09-{day}T15:00:00Z",
             to_grade="Buy", price_target=target)
        for day,target in [(20,900),(21,800),(22,120)]
    ])
    prices = pd.DataFrame([dict(ticker="NEW", current_price=100, observed_at="2026-09-24T00:00:00Z")])
    split = checks("NEW")
    split[field] = "2026-09-21"
    row = consensus_table(events, prices, as_of=datetime(2026,9,24,tzinfo=timezone.utc),
                          min_firms=2, split_checks=split).iloc[0]
    assert row.median_target == 120
    assert row.target_firms == 1
    assert row.unavailable == 2
    assert not row.qualifies

def test_latest_valid_target_ignores_missing_and_exact_threshold_is_not_above():
    events = pd.DataFrame([
        dict(ticker="ABC", firm="A", grade_at="2026-09-10", to_grade="Hold", price_target=110),
        dict(ticker="ABC", firm="B", grade_at="2026-09-23", to_grade="Hold", price_target=None),
    ])
    prices = pd.DataFrame([dict(ticker="ABC", current_price=100, observed_at="2026-09-24T00:00:00Z")])
    result = consensus_table(events, prices, as_of=datetime(2026, 9, 24, tzinfo=timezone.utc),
                             min_firms=1, split_checks=checks("ABC"), hurdle=.1)
    assert result.iloc[0].latest_target == pd.Timestamp("2026-09-10", tz="UTC")
    assert result.iloc[0].upside_firms == 0
