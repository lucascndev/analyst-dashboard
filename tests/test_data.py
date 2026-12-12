from datetime import datetime, timezone
from contextlib import closing

import pandas as pd

from analyst_dashboard.data import (
    connect,
    load_data,
    load_events,
    load_latest_price_targets,
    normalize_events,
    normalize_price_targets,
    normalize_recommendations,
    save_price_target,
    save_events,
    save_rows,
)


def test_month_mapping_score_and_upsert(tmp_path):
    frame = pd.DataFrame([
        {"period": "0m", "strongBuy": 2, "buy": 1, "hold": 1, "sell": 0, "strongSell": 0},
        {"period": "-1m", "strongBuy": 0, "buy": 0, "hold": 1, "sell": 1, "strongSell": 0},
        {"period": "+1m", "strongBuy": 1, "buy": 0, "hold": 0, "sell": 0, "strongSell": 0},
    ])
    rows = normalize_recommendations("MSFT", frame, datetime(2026, 1, 15, tzinfo=timezone.utc))
    assert [row[1] for row in rows] == ["2026-01", "2025-12"]
    assert rows[0][-2] == 1.25
    assert rows[1][-2] == -0.5

    with closing(connect(tmp_path / "sentiment.sqlite3")) as connection:
        save_rows(connection, rows)
        save_rows(connection, rows)
        data = load_data(connection)
    assert len(data) == 2


def test_price_target_snapshot(tmp_path):
    as_of = datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
    target = normalize_price_targets(
        "MSFT", {"current": 100, "mean": 120, "median": 115}, as_of
    )
    assert target[:5] == ("MSFT", "2026-09-24", 100.0, 120.0, 115.0)
    assert normalize_price_targets("MSFT", {"current": 0, "mean": 120}, as_of) is None

    with closing(connect(tmp_path / "sentiment.sqlite3")) as connection:
        save_price_target(connection, target)
        save_price_target(connection, target)
        data = load_latest_price_targets(connection)
    assert len(data) == 1
    assert data.iloc[0]["target_mean"] == 120.0


def test_firm_event_history_is_saved_once(tmp_path):
    frame = pd.DataFrame(
        [
            {"Firm": "Alpha Research", "ToGrade": "Overweight", "FromGrade": "Neutral", "Action": "up", "currentPriceTarget": 125},
            {"Firm": "Alpha Research", "ToGrade": "Buy", "FromGrade": "Overweight", "Action": "main", "currentPriceTarget": 130},
        ],
        index=pd.to_datetime(["2026-04-01", "2026-09-01"]),
    )
    events = normalize_events("MSFT", frame)
    with closing(connect(tmp_path / "sentiment.sqlite3")) as connection:
        save_events(connection, events)
        save_events(connection, events)
        stored = load_events(connection)
    assert len(stored) == 2
    assert stored.iloc[0]["to_grade"] == "Buy"
    assert stored.iloc[0]["price_target"] == 130


def test_nasdaq_cap_floor_and_deduplication():
    from analyst_dashboard.data import normalize_universe
    rows = normalize_universe([
        {"symbol":"ABC", "marketCap":"2,000,000,000", "name":"ABC"},
        {"symbol":"ABC", "marketCap":"2,000,000,000", "name":"ABC"},
        {"symbol":"SMALL", "marketCap":"1999999999"},
        {"symbol":"BAD", "marketCap":"N/A"},
    ], datetime(2026,9,24,tzinfo=timezone.utc))
    assert len(rows) == 1
    assert rows[0][0] == "ABC"


def test_refresh_uses_nasdaq_membership_and_records_split_check(tmp_path, monkeypatch):
    import analyst_dashboard.data as data
    as_of = datetime(2026,9,24,tzinfo=timezone.utc)
    monkeypatch.setattr(data, "fetch_universe", lambda _: [("NEW", "New Co", 3e9, as_of.isoformat())])
    class Stock:
        fast_info = {"currency":"USD", "last_price":100}
        def get_upgrades_downgrades(self):
            return pd.DataFrame([{"Firm":"A", "ToGrade":"Hold", "currentPriceTarget":120}], index=pd.to_datetime(["2026-09-23"]))
        def history(self, **kwargs):
            return pd.DataFrame({"Close":[100], "Stock Splits":[0]}, index=pd.to_datetime(["2026-09-24"]))
    monkeypatch.setattr(data.yf, "Ticker", lambda _: Stock())
    with closing(connect(tmp_path / "refresh.sqlite3")) as connection:
        result = data.refresh(connection, as_of)
        assert "failed" not in result["NEW"].lower()
        assert data.load_universe(connection).ticker.tolist() == ["NEW"]
        assert data.load_latest_price_targets(connection).iloc[0].current_price == 100
        assert len(data.load_split_checks(connection)) == 1
        assert len(data.load_events(connection)) == 1


def test_temporary_universe_limit_preserves_full_membership():
    from analyst_dashboard.data import select_universe
    universe = pd.DataFrame([
        dict(ticker="C", market_cap=3e9),
        dict(ticker="B", market_cap=4e9),
        dict(ticker="A", market_cap=4e9),
    ])
    assert select_universe(universe, 2).ticker.tolist() == ["A", "B"]
    assert len(select_universe(universe)) == 3
    assert len(universe) == 3


def test_latest_large_move_ignores_split():
    from analyst_dashboard.data import latest_move
    history = pd.DataFrame({"Close":[100,112,100,50], "Stock Splits":[0,0,0,2]},
                           index=pd.date_range("2026-09-01", periods=4))
    date, change = latest_move(history)
    assert date == "2026-09-03"
    assert change < -.1


def test_exchange_membership(monkeypatch):
    import analyst_dashboard.data as data
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(data, "fetch_exchange", lambda exchange, stamp:
        [(exchange[:2].upper(), "Test", 3e9, stamp.isoformat())])
    assert [row[-1] for row in data.fetch_universe(now)] == ["NASDAQ","NYSE"]


def test_earnings_requires_actual_eps_and_past_timestamp():
    from analyst_dashboard.data import latest_earnings
    class Stock:
        def get_earnings_dates(self, limit):
            return pd.DataFrame({"Reported EPS":[1,None,2]},
                index=pd.date_range("2026-09-01 15:00", periods=3, tz="UTC"))
    assert latest_earnings(Stock(), datetime(2026,9,3,tzinfo=timezone.utc)) == "2026-09-01"
