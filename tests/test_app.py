from datetime import datetime, timezone
from unittest.mock import patch
import pandas as pd
from streamlit.testing.v1 import AppTest


def test_populated_dashboard_renders():
    now = datetime.now(timezone.utc).isoformat()
    universe = pd.DataFrame([dict(ticker="NEW", name="New Co", market_cap=3e9, observed_at=now)])
    events = pd.DataFrame([dict(ticker="NEW", firm=firm, grade_at=now, to_grade="Hold", price_target=120) for firm in "ABCDE"])
    prices = pd.DataFrame([dict(ticker="NEW", current_price=100, observed_at=now)])
    checks = pd.DataFrame([dict(ticker="NEW", checked_at=now, last_split=None)])
    with patch("analyst_dashboard.data.load_universe", return_value=universe), patch("analyst_dashboard.data.load_events", return_value=events), patch("analyst_dashboard.data.load_latest_price_targets", return_value=prices), patch("analyst_dashboard.data.load_split_checks", return_value=checks):
        app = AppTest.from_file("../app.py").run()
        assert not app.exception
        assert len(app.dataframe) >= 2
        assert app.session_state.selected_ticker == "NEW"
        assert not any(widget.label == "Inspect stock" for widget in app.selectbox)


        assert app.selectbox(key="stock_lookup").options == ["NEW  -  New Co"]
        app.number_input[0].set_value(6).run()
        assert not app.exception
        assert len(app.dataframe) == 0
        app.number_input[0].set_value(1).run()
        app.checkbox[0].check().run()
        assert not app.exception
        assert len(app.dataframe) >= 2

        app.radio[0].set_value("Choose firms").run()
        assert not app.exception
        assert len(app.dataframe) == 0
        app.multiselect[0].set_value(["a"]).run()
        assert not app.exception
        assert len(app.dataframe) >= 2
        app.radio[0].set_value("Most coverage").run()
        assert not app.exception
        assert len(app.dataframe) >= 2


def test_click_ranking_row_updates_detail():
    from analyst_dashboard.consensus import summarize_events

    def older_summary(*args, **kwargs):
        return summarize_events(*args, **kwargs).drop(columns="latest_target")

    now = datetime.now(timezone.utc).isoformat()
    universe = pd.DataFrame([dict(ticker=t, name=t, market_cap=3e9, observed_at=now) for t in ["AAA", "BBB"]])
    events = pd.DataFrame([dict(ticker=t, firm=firm, grade_at=now, to_grade="Hold", price_target=120 if t == "AAA" else 115) for firm in "ABCDE" for t in ["AAA", "BBB"]])
    prices = pd.DataFrame([dict(ticker=t, current_price=100, observed_at=now) for t in ["AAA", "BBB"]])
    checks = pd.DataFrame([dict(ticker=t, checked_at=now, last_split=None) for t in ["AAA", "BBB"]])
    with patch("analyst_dashboard.consensus.summarize_events", side_effect=older_summary), patch("analyst_dashboard.data.load_universe", return_value=universe), patch("analyst_dashboard.data.load_events", return_value=events), patch("analyst_dashboard.data.load_latest_price_targets", return_value=prices), patch("analyst_dashboard.data.load_split_checks", return_value=checks):
        app = AppTest.from_file("../app.py").run()
        assert not app.exception
        assert [b.label for b in app.button if b.key and b.key.startswith("stock_")] == ["AAA", "BBB"]
        assert app.session_state.selected_ticker == "AAA"
        next(button for button in app.button if button.label == "BBB").click().run()
        assert not app.exception
        assert app.session_state.selected_ticker == "BBB"
        assert any('class="stock">BBB' in item.value for item in app.markdown)

        assert [t.label for t in app.tabs][-4:] == ["Chart", "Overview", "Firms", "Sensitivity"]
        for field in ("target_above_price_pct", "q25_upside", "low_upside"):
            app.button(key="order_" + field).click().run()
            assert not app.exception
            assert not app.session_state.rank_ascending
            # A stale dropdown update can arrive with the second header click.
            app.selectbox(key="rank_method").select("Target spread")
            app.button(key="order_" + field).click().run()
            assert app.session_state.rank_ascending
            assert app.selectbox(key="rank_method").value != "Target spread"
            assert app.session_state.selected_ticker == "BBB"
            assert [b.label for b in app.button if b.key and b.key.startswith("stock_")] == ["BBB", "AAA"]
        app.selectbox(key="stock_lookup").select("AAA").run()
        assert app.session_state.selected_ticker == "AAA"
        app.selectbox(key="stock_lookup").set_value(None).run()
        assert not app.exception
        assert len([b for b in app.button if b.key and b.key.startswith("stock_")]) == 2
