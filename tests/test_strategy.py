"""Offline macro regime and signal warm-up checks."""
import os
import unittest
from unittest.mock import patch

import pandas as pd

with patch.dict(os.environ, {'ALPACA_API_KEY': 'test', 'ALPACA_SECRET_KEY': 'test'}):
    import strategy
    import config


def regime_bars(base):
    values = [base] * 250 + [100 + i * .2 for i in range(50)] + [109.8 - i * .3 for i in range(1, 8)]
    return pd.DataFrame({c: values for c in ['open', 'high', 'low', 'close']},
                        index=pd.date_range('2026-01-01', periods=len(values), freq='15min', tz='UTC'))


class StrategyTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(config.STOP_LOSS_PCT, .01)
        self.assertEqual(config.TAKE_PROFIT_PCT, .02)
        self.assertEqual(config.EMA_TREND_SPAN, 200)
        self.assertEqual(config.RSI_BUY_THRESHOLD, 40)

    def test_regime_blocks_buy_below_macro_ema(self):
        # Fix RSI to isolate the macro gate; all EMAs use real price history.
        for base, expected in [(150, 'HOLD'), (80, 'BUY')]:
            frame = regime_bars(base)
            with patch.object(strategy, 'calculate_rsi', return_value=pd.Series(35., index=frame.index)):
                signal = strategy.generate_signals({'TEST': frame})['TEST']
                self.assertEqual(signal['signal'], expected)
                self.assertEqual(signal['current_price'] > signal['ema_200'], base == 80)
                unfiltered = strategy.generate_signals({'TEST': frame}, use_trend_filter=False)['TEST']
                self.assertEqual(unfiltered['signal'], 'BUY')

    def test_warmup_and_threshold(self):
        frame = regime_bars(80)
        short = strategy.generate_signals({'TEST': frame.iloc[:204]})['TEST']
        self.assertEqual(short['signal'], 'HOLD')
        self.assertIsNone(short['ema_200'])
        self.assertNotIn('reason', strategy.generate_signals({'TEST': frame.iloc[:205]})['TEST'])
        self.assertNotIn('reason', strategy.generate_signals({'TEST': frame.iloc[:30]}, use_trend_filter=False)['TEST'])
        with patch.object(strategy, 'calculate_rsi', return_value=pd.Series(40., index=frame.index)):
            self.assertEqual(strategy.generate_signals({'TEST': frame})['TEST']['signal'], 'HOLD')
