"""Synthetic OHLC simulations; no network calls."""
import importlib
import os
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

with patch.dict(os.environ, {'ALPACA_API_KEY': 'test', 'ALPACA_SECRET_KEY': 'test'}):
    backtest = importlib.import_module('backtest')


class BacktestTests(unittest.TestCase):
    # Keep original exit/cash regression fixtures explicit about their old rules.
    def legacy_symbol(self, *args, **kwargs):
        return backtest.backtest_symbol(*args, use_trend_filter=False, rsi_buy_threshold=45,
            stop_loss_pct=.02, take_profit_pct=.04, allow_signal_sell=True, **kwargs)

    def legacy_portfolio(self, *args, **kwargs):
        return backtest.run_portfolio_backtest(*args, use_trend_filter=False, rsi_buy_threshold=45,
            stop_loss_pct=.02, take_profit_pct=.04, allow_signal_sell=True, **kwargs)

    def legacy_batch(self, *args, **kwargs):
        return backtest.run_backtest(*args, use_trend_filter=False, rsi_buy_threshold=45,
            stop_loss_pct=.02, take_profit_pct=.04, allow_signal_sell=True, **kwargs)

    def setUp(self):
        guard = patch.object(backtest, 'StockHistoricalDataClient', side_effect=AssertionError('Network forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        for name, value in [('MAX_POSITION_SIZE_USD', 10000.), ('STOP_LOSS_PCT', .02), ('TAKE_PROFIT_PCT', .04)]:
            p = patch.object(backtest, name, value)
            p.start()
            self.addCleanup(p.stop)

    def bars(self, exit_close=107.1):
        close = [100 + i * .2 for i in range(50)] + [109.8 - i * .3 for i in range(1, 10)] + [exit_close]
        frame = pd.DataFrame({'open': close, 'high': close, 'low': close, 'close': close, 'volume': 100},
                             index=pd.date_range('2026-01-01', periods=len(close), freq='15min', tz='UTC'))
        return frame

    def test_take_profit(self):
        frame = self.bars()
        frame.iloc[-1, frame.columns.get_loc('high')] = 112
        result = self.legacy_symbol(frame, slippage_bps=0)
        trade = result['trades_df'].iloc[0]
        self.assertEqual(trade.exit_reason, 'TAKE_PROFIT')
        self.assertAlmostEqual(trade.entry_price, 107.1)
        self.assertAlmostEqual(trade.exit_price, 107.1 * 1.04)
        self.assertEqual(trade.qty, 93)
        self.assertAlmostEqual(trade.pnl, 93 * 107.1 * .04)
        self.assertEqual(trade.entry_time, frame.index[-2])
        self.assertEqual(result['metrics']['win_rate_pct'], 100)
        self.assertTrue(np.isinf(result['metrics']['profit_factor']))

    def test_stop_loss_and_ambiguous_bar_priority(self):
        frame = self.bars()
        frame.iloc[-1, frame.columns.get_loc('low')] = 100
        frame.iloc[-1, frame.columns.get_loc('high')] = 120
        result = self.legacy_symbol(frame, slippage_bps=0)
        trade = result['trades_df'].iloc[0]
        self.assertEqual(trade.exit_reason, 'STOP_LOSS')
        self.assertAlmostEqual(trade.exit_price, 107.1 * .98)
        self.assertLess(trade.pnl, 0)
        self.assertGreater(result['metrics']['max_drawdown_pct'], 0)

    def test_signal_sell(self):
        frame = self.bars(106.8)
        trade = self.legacy_symbol(frame, slippage_bps=0)['trades_df'].iloc[0]
        self.assertEqual(trade.exit_reason, 'SIGNAL_SELL')
        self.assertAlmostEqual(trade.exit_price, 106.8)

    def test_no_lookahead_or_input_mutation(self):
        frame = self.bars()
        original = frame.copy(deep=True)
        prefix = self.legacy_symbol(frame.iloc[:-1], slippage_bps=0)
        full = self.legacy_symbol(frame, slippage_bps=0)
        pd.testing.assert_series_equal(prefix['equity_curve'], full['equity_curve'].iloc[:-1])
        pd.testing.assert_frame_equal(frame, original)
        self.assertEqual(prefix['metrics']['total_trades'], 0)
        self.assertEqual(len(full['equity_curve']), len(frame))

    def test_empty_and_flat(self):
        frame = self.bars()
        frame.loc[:, ['open', 'high', 'low', 'close']] = 100.
        for sample in [frame, frame.iloc[:0]]:
            result = self.legacy_symbol(sample)
            self.assertEqual(result['metrics']['total_return_pct'], 0)
            self.assertEqual(result['metrics']['sharpe_ratio'], 0)
            self.assertEqual(result['metrics']['total_trades'], 0)

    def test_slippage_reduces_pnl(self):
        frame = self.bars(106.8)
        free = self.legacy_symbol(frame, slippage_bps=0)
        slipped = self.legacy_symbol(frame, slippage_bps=2)
        self.assertLess(slipped['trades_df'].pnl.sum(), free['trades_df'].pnl.sum())
        self.assertLess(slipped['metrics']['total_return_pct'], free['metrics']['total_return_pct'])
        self.assertAlmostEqual(slipped['trades_df'].iloc[0].entry_price, 107.1 * 1.0002)
        self.assertAlmostEqual(slipped['trades_df'].iloc[0].exit_price, 106.8 * .9998)

    def test_shared_cash_cap_and_determinism(self):
        frame = self.bars(106.8)
        result = self.legacy_portfolio({'BBB': frame, 'AAA': frame}, 15000, 2)
        trades = result['trades_df']
        self.assertEqual(len(trades), 2)
        costs = trades.entry_price * trades.qty
        self.assertTrue((costs <= 10000).all())
        self.assertLessEqual(costs.sum(), 15000)
        self.assertGreaterEqual(result['cash_curve'].min(), 0)
        self.assertGreater(trades.iloc[0].qty, trades.iloc[1].qty)
        reverse = self.legacy_portfolio({'AAA': frame, 'BBB': frame}, 15000, 2)
        pd.testing.assert_series_equal(result['equity_curve'], reverse['equity_curve'])

    def test_exit_summary(self):
        trades = pd.DataFrame({'exit_reason': ['TAKE_PROFIT', 'TAKE_PROFIT', 'STOP_LOSS', 'SIGNAL_SELL'],
                               'pnl': [4., 2., -2., -1.], 'return_pct': [4., 2., -2., -1.]})
        summary = backtest.summarize_exit_reasons(trades).set_index('exit_reason')
        self.assertEqual(summary.loc['TAKE_PROFIT', 'count'], 2)
        self.assertEqual(summary.loc['TAKE_PROFIT', 'share_pct'], 50)
        self.assertEqual(summary.loc['TAKE_PROFIT', 'win_rate_pct'], 100)
        self.assertEqual(summary.loc['TAKE_PROFIT', 'avg_return_pct'], 3)
        self.assertEqual(summary.loc['STOP_LOSS', 'count'], 1)
        self.assertEqual(summary.loc['SIGNAL_SELL', 'win_rate_pct'], 0)

    def test_benchmark_alignment_no_future_quotes(self):
        frame = self.bars()
        result = self.legacy_portfolio({'AAA': frame, 'SPY': frame.iloc[10:]})
        benchmark = result['benchmark_curve']
        pd.testing.assert_index_equal(benchmark.index, result['equity_curve'].index)
        self.assertTrue((benchmark.iloc[:11] == 100000).all())
        self.assertAlmostEqual(benchmark.iloc[-1], 100000 * frame.close.iloc[-1] / frame.close.iloc[10])
        prefix = self.legacy_portfolio({'AAA': frame.iloc[:-1], 'SPY': frame.iloc[10:-1]})
        pd.testing.assert_series_equal(prefix['equity_curve'], result['equity_curve'].iloc[:-1])

    def test_invalid_slippage(self):
        for value in [-1, float('nan'), 10000]:
            with self.assertRaises(ValueError):
                self.legacy_portfolio({}, slippage_bps=value)

    def test_bracket_only_suppresses_ema_exit(self):
        frame = self.bars(106.8)
        normal = self.legacy_symbol(frame, slippage_bps=0)
        bracket = self.legacy_symbol(frame, slippage_bps=0, bracket_only=True)
        self.assertEqual(normal['trades_df'].iloc[0].exit_reason, 'SIGNAL_SELL')
        self.assertTrue(bracket['trades_df'].empty)
        self.assertLess(bracket['equity_curve'].iloc[-1], 100000)
        portfolio = self.legacy_portfolio({'SPY': frame}, bracket_only=True)
        self.assertGreater(portfolio['per_symbol_df'].iloc[0].open_qty, 0)
        self.assertTrue(portfolio['trades_df'].empty)

    def test_bracket_only_preserves_targets_after_ema_reversal(self):
        for column, value, reason in [('high', 120., 'TAKE_PROFIT'), ('low', 100., 'STOP_LOSS')]:
            frame = self.bars(106.8)
            next_bar = frame.iloc[[-1]].copy()
            next_bar.index = next_bar.index + pd.Timedelta(minutes=15)
            next_bar[column] = value
            frame = pd.concat([frame, next_bar])
            result = self.legacy_batch({'SPY': frame}, bracket_only=True)['SPY']
            self.assertEqual(result['trades_df'].iloc[0].exit_reason, reason)
            self.assertEqual(result['trades_df'].iloc[0].exit_time, frame.index[-1])

    def test_macro_filter_and_new_defaults(self):
        from test_strategy import regime_bars
        for base in [150, 80]:
            frame = regime_bars(base)
            with patch.object(backtest, 'calculate_rsi', return_value=pd.Series(35., index=frame.index)):
                filtered = backtest.run_portfolio_backtest({'TEST': frame})
                unfiltered = backtest.run_portfolio_backtest({'TEST': frame}, use_trend_filter=False)
            activity = filtered['portfolio_metrics']['total_trades'] + filtered['per_symbol_df'].iloc[0].open_qty
            self.assertEqual(activity > 0, base == 80)
            self.assertGreater(unfiltered['portfolio_metrics']['total_trades'] + unfiltered['per_symbol_df'].iloc[0].open_qty, 0)
            self.assertFalse((filtered['trades_df'].exit_reason == 'SIGNAL_SELL').any())
            for trade in filtered['trades_df'].itertuples():
                target = 1.02 if trade.exit_reason == 'TAKE_PROFIT' else .99
                self.assertAlmostEqual(trade.exit_price, trade.entry_price * target * .9998)

    def test_205_bar_skip(self):
        values = np.arange(210, dtype=float) * .1 + 100
        frame = pd.DataFrame({c: values for c in ['open', 'high', 'low', 'close']},
                             index=pd.date_range('2026-01-01', periods=210, freq='15min', tz='UTC'))
        with patch.object(backtest, 'calculate_rsi', return_value=pd.Series(35., index=frame.index)):
            result = backtest.run_portfolio_backtest({'TEST': frame})
        self.assertTrue((result['cash_curve'].iloc[:205] == 100000).all())
        self.assertLess(result['cash_curve'].iloc[205], 100000)


if __name__ == '__main__':
    unittest.main()
