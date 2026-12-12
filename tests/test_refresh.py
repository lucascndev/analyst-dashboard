from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
from threading import Barrier, Event

import pandas as pd
import pytest

from analyst_dashboard import data, jobs

NOW = datetime(2026, 12, 11, 20, tzinfo=timezone.utc)


@pytest.mark.parametrize("ticker,name,expected", [
    ("AGNCZ", "Depositary Shares representing Preferred Stock", False),
    ("OXY.WS", "Occidental Petroleum Corporation Warrants", False),
    ("ADAMI", "Adamas Trust 9.125% Senior Notes Due 2029", False),
    ("EAI", "First Mortgage Bonds, 4.875% Series Due October 1, 2066", False),
    ("PDI", "PIMCO Dynamic Income Fund Common Stock", False),
    ("AAUC", "Allied Gold Corporation Common Shares", True),
    ("CRVL", "CorVel Corp. Common Stock", True),
    ("ELPC", "COPEL American Depositary Shares", True),
    ("LEN.B", "Class B Common Stock", True),
])
def test_security_filter(ticker, name, expected):
    assert data.eligible(ticker, name) is expected


def test_parallel_batch_and_cache(tmp_path, monkeypatch, caplog):
    calls = Counter()
    barrier = Barrier(2, timeout=5)

    class Stock:
        def __init__(self, ticker):
            self.ticker = ticker

        def get_upgrades_downgrades(self):
            calls[self.ticker] += 1
            if self.ticker == "MISS":
                logging.getLogger("yfinance").error("HTTP Error 404: No fundamentals data found for symbol: MISS")
                return pd.DataFrame()
            barrier.wait()
            return pd.DataFrame([dict(Firm="A", ToGrade="Buy", currentPriceTarget=120)],
                                index=pd.to_datetime(["2026-12-10"]))

        def get_earnings_dates(self, **kwargs):
            logging.getLogger("yfinance").error("No earnings dates found, symbol may be delisted")
            return None

    def download(symbols, **kwargs):
        calls["batch"] += 1
        assert set(symbols) == {"AAA","BBB-B"}
        assert kwargs["threads"] == 4 and kwargs["actions"]
        return pd.concat({s: pd.DataFrame({"Close":[99,100], "Stock Splits":[0,0]},
                            index=pd.date_range("2026-12-10", periods=2)) for s in symbols},axis=1)

    monkeypatch.setattr(data.yf,"Ticker",Stock)
    monkeypatch.setattr(data.yf,"download",download)
    monkeypatch.setattr(data,"fetch_universe",lambda now: [
        (t,t,3e9,now.isoformat(),"NYSE",101) for t in ["AAA","BBB.B","MISS"]])
    with closing(data.connect(tmp_path/"db")) as db:
        results = data.refresh(db,NOW)
        assert results["MISS"] == "No analyst coverage"
        assert "earnings unavailable" in results["AAA"]
        assert "No fundamentals" not in caplog.text and "delisted" not in caplog.text
        assert data.load_latest_price_targets(db).current_price.tolist() == [101,101]
        data.refresh(db,NOW+timedelta(minutes=10))
        assert calls == {"AAA":1,"BBB-B":1,"MISS":1,"batch":1}
        data.refresh(db,NOW+timedelta(hours=1))
        assert calls == {"AAA":1,"BBB-B":1,"MISS":1,"batch":2}
        data.refresh(db,NOW+timedelta(hours=7))
        assert calls == {"AAA":2,"BBB-B":2,"MISS":1,"batch":3}
        data.refresh(db,NOW+timedelta(hours=8),force=True)
        assert calls == {"AAA":3,"BBB-B":3,"MISS":2,"batch":4}
        assert len(data.load_events(db)) == 2


def test_background_refresh_deduplicates_and_recovers(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    def blocked(db, **kwargs):
        db.execute("SELECT 1")
        kwargs["progress"](1,2,"AAA")
        entered.set()
        release.wait(5)
        raise ValueError("provider offline")

    monkeypatch.setattr(jobs,"connect",lambda: data.connect(tmp_path/"db"))
    monkeypatch.setattr(jobs,"refresh",blocked)
    job = jobs.RefreshJob()
    assert job.start()
    assert entered.wait(5)
    assert job.snapshot()[:2] == (True,(1,2,"AAA"))
    assert not job.start()
    release.set()
    for _ in range(100):
        if not job.snapshot()[0]:
            break
        Event().wait(.02)
    assert "provider offline" in job.snapshot()[2]["Provider"]


def test_rate_limit_stops_before_next_batch(tmp_path, monkeypatch):
    calls = []
    def throttled(ticker):
        calls.append(ticker)
        raise ValueError("HTTP 429")
    monkeypatch.setattr(data.yf,"Ticker",throttled)
    monkeypatch.setattr(data,"fetch_universe",lambda now: [
        (str(i),"Common Stock",3e9,now.isoformat(),"NYSE",101) for i in range(80)])
    with closing(data.connect(tmp_path/"db")) as db:
        result = data.refresh(db,NOW)
        assert "Rate limited" in result["Provider"]
        assert 1 <= len(calls) <= 4
        assert not db.execute("SELECT * FROM refresh_cache").fetchall()


def test_screener_bulk_prices_and_filter(monkeypatch):
    from io import BytesIO
    import json
    payload = {"data":{"totalrecords":2, "table":{"rows":[
        {"symbol":"AAA","name":"Common Stock","marketCap":"3,000,000,000","lastsale":"$1,234.50"},
        {"symbol":"OXY.WS","name":"Warrants","marketCap":"3,000,000,000","lastsale":"$12"}
    ]}}}
    monkeypatch.setattr(data,"urlopen",lambda *a, **k: BytesIO(json.dumps(payload).encode()))
    assert data.fetch_exchange("nyse",NOW) == [("AAA","Common Stock",3e9,NOW.isoformat(),1234.5)]


def test_bad_batch_price_does_not_replace_snapshot(tmp_path, monkeypatch):
    class Stock:
        def get_upgrades_downgrades(self):
            return pd.DataFrame([dict(Firm="A", ToGrade="Buy", currentPriceTarget=120)],
                                index=pd.to_datetime(["2026-12-10"]))
        def get_earnings_dates(self, **kwargs):
            return None
    monkeypatch.setattr(data.yf,"Ticker",lambda _: Stock())
    monkeypatch.setattr(data,"fetch_universe",lambda now: [
        ("AAA","Common Stock",3e9,now.isoformat(),"NYSE",101)])
    monkeypatch.setattr(data,"download_histories",lambda _: {})
    with closing(data.connect(tmp_path/"db")) as db:
        db.execute("INSERT INTO quotes VALUES (?,?,?)",("AAA",99,NOW.isoformat()))
        result = data.refresh(db,NOW)
        assert "failed" in result["AAA"]
        assert db.execute("SELECT current_price FROM quotes").fetchone()[0] == 99
        assert data.load_events(db).empty
