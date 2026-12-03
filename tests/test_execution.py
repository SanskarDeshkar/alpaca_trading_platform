"""Offline routing tests; no API calls or orders are made."""
import contextlib
import importlib
import io
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

with patch.dict(os.environ, {'ALPACA_API_KEY': 'test', 'ALPACA_SECRET_KEY': 'test'}):
    execution = importlib.import_module('execution')


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        for name in ('init_db', 'log_signal', 'log_order'):
            patcher = patch.object(execution, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.client = MagicMock()
        self.client.get_all_positions.return_value = []
        self.client.get_orders.return_value = []
        self.client.get_account.return_value = SimpleNamespace(buying_power='15000')
        self.patch = patch.object(execution, 'client', self.client)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def test_signal_logging_failure_blocks_submission(self):
        self.log_signal.side_effect = OSError('disk full')
        result = execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.assertEqual(result[0]['status'], 'ERROR')
        self.client.submit_order.assert_not_called()

    def test_order_logging_failure_preserves_submission(self):
        self.log_order.side_effect = OSError('disk full')
        result = execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.assertEqual(result[0]['status'], 'SUBMITTED')
        self.client.submit_order.assert_called_once()

    def test_quantity(self):
        for price in [0, -1, float('nan'), float('inf'), 10001]:
            self.assertEqual(execution.calculate_quantity(price), 0)
        self.assertEqual(execution.calculate_quantity(300), 33)

    def test_bracket(self):
        execution.submit_bracket_buy('SPY', 100, 100)
        request = self.client.submit_order.call_args.kwargs['order_data']
        self.assertEqual(request.qty, 100)
        self.assertEqual(request.order_class.value, 'bracket')
        self.assertEqual(request.time_in_force.value, 'gtc')
        self.assertEqual(request.take_profit.limit_price, 102)
        self.assertEqual(request.stop_loss.stop_price, 99)
        self.log_order.assert_called_once_with(symbol='SPY', side='BUY', qty=100,
            price=100, take_profit=102, stop_loss=99,
            order_id=str(self.client.submit_order.return_value.id), status='SUBMITTED')

    def test_duplicate_checks(self):
        self.client.get_all_positions.return_value = [SimpleNamespace(symbol='SPY', qty='1')]
        execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.client.submit_order.assert_not_called()
        self.client.get_all_positions.return_value = []
        self.client.get_orders.return_value = [object()]
        execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.client.submit_order.assert_not_called()
        request = self.client.get_orders.call_args.kwargs['filter']
        self.assertEqual(request.side.value, 'buy')
        self.assertEqual(request.status.value, 'open')

    def test_batch_reservation(self):
        result = execution.process_signals({s: {'signal': 'BUY', 'current_price': 100} for s in ['SPY', 'QQQ']})
        self.assertEqual(self.client.submit_order.call_count, 1)
        self.assertEqual(result[1]['detail'], 'Insufficient buying power')

    def test_lookup_failure_blocks_buy(self):
        self.client.get_all_positions.side_effect = ConnectionError()
        result = execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.assertEqual(result[0]['status'], 'ERROR')
        self.client.submit_order.assert_not_called()

    def test_close_and_hold(self):
        self.client.get_all_positions.return_value = [SimpleNamespace(symbol='SPY', qty='2', current_price='101')]
        execution.process_signals({'SPY': {'signal': 'SELL'}, 'NVDA': {'signal': 'HOLD'}}, allow_signal_sell=True)
        self.client.close_position.assert_called_once_with('SPY')
        self.assertEqual(self.log_signal.call_count, 2)
        self.log_order.assert_called_once_with(symbol='SPY', side='SELL', qty=2,
            price=101, order_id=str(self.client.close_position.return_value.id), status='SUBMITTED')
        self.client.submit_order.assert_not_called()

    def test_default_sell_skipped_but_logged(self):
        self.client.get_all_positions.return_value = [SimpleNamespace(symbol='SPY', qty='2', current_price='101')]
        signal = dict(symbol='SPY', signal='SELL', timestamp='2026-12-02T15:00:00Z',
                      current_price=101., ema_9=100., ema_21=102., ema_200=99., rsi_14=42.)
        with patch.object(execution, 'close_position_if_held') as close, patch('builtins.print') as output:
            result = execution.process_signals({'SPY': signal})
        close.assert_not_called()
        self.client.close_position.assert_not_called()
        self.client.close_all_positions.assert_not_called()
        self.client.submit_order.assert_not_called()
        self.log_signal.assert_called_once_with(signal)
        self.log_order.assert_not_called()
        self.assertEqual(result[0]['status'], 'SKIPPED')
        self.assertEqual(result[0]['detail'], 'Bracket-only exit mode (SIGNAL_SELL disabled)')
        output.assert_any_call('[SKIPPED] SPY: SELL ignored in bracket-only mode (TP/SL active)')

    def test_submission_failure(self):
        self.client.submit_order.side_effect = ConnectionError()
        result = execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.assertEqual(result[0]['status'], 'ERROR')
        self.assertEqual(self.client.submit_order.call_count, 1)


if __name__ == '__main__':
    unittest.main()
