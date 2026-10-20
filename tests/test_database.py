"""Persistence checks using isolated temporary SQLite files."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = str(Path(directory.name) / 'test.db')
        database.init_db(self.db)

    def signal(self, timestamp, symbol='SPY'):
        return dict(timestamp=timestamp, symbol=symbol, signal='HOLD', current_price=100)

    def test_schema_idempotence_and_empty_queries(self):
        database.init_db(self.db)
        self.assertTrue(database.get_recent_signals(db_name=self.db).empty)
        self.assertIn('alpaca_order_id', database.get_order_history(db_name=self.db).columns)

    def test_timestamp_ordering_and_parameters(self):
        symbol = "SPY'); DROP TABLE signals_log; --"
        database.log_signal(self.signal('2026-10-20T10:00:00-04:00', symbol), self.db)
        database.log_signal(self.signal('2026-10-20T13:00:00Z'), self.db)
        result = database.get_recent_signals(limit=1, db_name=self.db)
        self.assertEqual(result.iloc[0]['symbol'], symbol)
        self.assertEqual(result.iloc[0]['timestamp'], '2026-10-20T14:00:00.000000+00:00')
        self.assertEqual(len(database.get_recent_signals(db_name=self.db)), 2)

    def test_order_round_trip(self):
        database.log_order('SPY', 'BUY', 2, 100, 104, 98, 'order-1', db_name=self.db)
        row = database.get_order_history(db_name=self.db).iloc[0]
        self.assertEqual(row['qty'], 2)
        self.assertEqual(row['take_profit'], 104)
        self.assertEqual(row['alpaca_order_id'], 'order-1')
        self.assertEqual(row['status'], 'SUBMITTED')

    def test_required_values_and_limits(self):
        record = self.signal('2026-10-20T14:00:00Z')
        record['current_price'] = None
        with self.assertRaises(sqlite3.IntegrityError):
            database.log_signal(record, self.db)
        self.assertTrue(database.get_recent_signals(db_name=self.db).empty)
        with self.assertRaises(ValueError):
            database.get_order_history(-1, self.db)
        self.assertTrue(database.get_recent_signals(0, self.db).empty)


if __name__ == '__main__':
    unittest.main()
