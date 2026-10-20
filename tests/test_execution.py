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
        self.assertEqual(request.take_profit.limit_price, 104)
        self.assertEqual(request.stop_loss.stop_price, 98)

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
        self.client.get_all_positions.return_value = [SimpleNamespace(symbol='SPY', qty='2')]
        execution.process_signals({'SPY': {'signal': 'SELL'}, 'NVDA': {'signal': 'HOLD'}})
        self.client.close_position.assert_called_once_with('SPY')
        self.client.submit_order.assert_not_called()

    def test_submission_failure(self):
        self.client.submit_order.side_effect = ConnectionError()
        result = execution.process_signals({'SPY': {'signal': 'BUY', 'current_price': 100}})
        self.assertEqual(result[0]['status'], 'ERROR')
        self.assertEqual(self.client.submit_order.call_count, 1)


if __name__ == '__main__':
    unittest.main()
