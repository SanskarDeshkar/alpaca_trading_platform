"""Render the cockpit offline and verify monitoring never mutates broker state."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import pandas as pd
from streamlit.testing.v1 import AppTest


class DashboardTests(unittest.TestCase):
    def test_render_and_read_only_calls(self):
        import streamlit as st
        st.cache_data.clear()
        client = MagicMock()
        client.get_account.return_value = SimpleNamespace(equity='100000', cash='90000', buying_power='180000')
        client.get_clock.return_value = SimpleNamespace(is_open=True)
        client.get_all_positions.return_value = []
        frame = pd.DataFrame({'close': range(100, 140)}, index=pd.date_range('2020-01-01', periods=40, freq='15min', tz='UTC'))
        with patch.dict(os.environ, {'ALPACA_API_KEY': 'test', 'ALPACA_SECRET_KEY': 'test'}), patch('alpaca.trading.client.TradingClient', return_value=client), patch('data_feed.get_recent_bars', return_value={s: frame.copy() for s in ['SPY','QQQ','AAPL','MSFT','NVDA']}) as fetch, patch('database.init_db'), patch('database.get_recent_signals', return_value=pd.DataFrame()), patch('database.get_order_history', return_value=pd.DataFrame()), patch('database.log_signal') as log_signal, patch('database.log_order') as log_order:
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py')).run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(app.metric), 4)
            self.assertEqual(app.metric[3].value, 'OPEN')
            self.assertEqual(len(app.get('plotly_chart')), 2)
            app.sidebar.button[0].click().run()
            self.assertEqual(len(app.exception), 0)
            fetch.assert_called_once()
            with patch('backtest.fetch_historical_bars', return_value={'SPY': frame.assign(open=frame.close, high=frame.close, low=frame.close, volume=100)}) as history_fetch:
                next(button for button in app.button if button.label == 'Run Portfolio Backtest').click().run()
                self.assertEqual(len(app.exception), 0)
                self.assertEqual(len(app.metric), 10)
                self.assertEqual(len(app.get('plotly_chart')), 3)
                app.number_input[0].set_value(5.0).run()
                next(button for button in app.button if button.label == 'Run Portfolio Backtest').click().run()
                self.assertEqual(len(app.exception), 0)
                app.checkbox[1].set_value(True).run()
                next(button for button in app.button if button.label == 'Run Portfolio Backtest').click().run()
                self.assertEqual(len(app.exception), 0)
                self.assertTrue(app.session_state['portfolio_backtest']['params']['allow_signal_sell'])
                history_fetch.assert_called_once()
            client.submit_order.assert_not_called()
            client.close_position.assert_not_called()
            log_signal.assert_not_called()
            log_order.assert_not_called()
        st.cache_data.clear()

    def test_unavailable_services(self):
        import streamlit as st
        st.cache_data.clear()
        with patch.dict(os.environ, {'ALPACA_API_KEY': 'test', 'ALPACA_SECRET_KEY': 'test'}), patch('alpaca.trading.client.TradingClient', side_effect=ConnectionError()), patch('data_feed.get_recent_bars', side_effect=ConnectionError()), patch('database.init_db', side_effect=OSError()):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py')).run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(app.metric), 4)
            self.assertTrue(all(metric.value == 'Unavailable' for metric in app.metric))
        st.cache_data.clear()
