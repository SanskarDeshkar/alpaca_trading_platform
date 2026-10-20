"""SQLite persistence for strategy signals and order submission history.

Call init_db() before logging or querying. Relative paths resolve against the
working directory. This module records supplied data; it does not place orders.
"""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pandas as pd

DB_NAME = "trading_platform.db"


def get_connection(db_name: str = DB_NAME) -> sqlite3.Connection:
    """Open a connection; the caller is responsible for closing it."""
    return sqlite3.connect(db_name)


def init_db(db_name: str = DB_NAME) -> None:
    """Create both log tables without modifying existing records."""
    with closing(get_connection(db_name)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS signals_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                symbol TEXT NOT NULL,
                signal TEXT NOT NULL,
                price REAL NOT NULL,
                ema_9 REAL,
                ema_21 REAL,
                rsi_14 REAL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS orders_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                qty INTEGER NOT NULL,
                price REAL NOT NULL,
                take_profit REAL,
                stop_loss REAL,
                alpaca_order_id TEXT,
                status TEXT NOT NULL
            )
        """)


def _timestamp_text(value: object) -> str:
    """Normalize timestamps to UTC ISO text so textual sorting is chronological.

    Naive timestamps are interpreted as UTC. Missing timestamps are rejected.
    """
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError("A non-empty signal timestamp is required.")
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    else:
        timestamp = timestamp.tz_convert("UTC")
    return timestamp.isoformat(timespec="microseconds")


def log_signal(signal_dict: dict, db_name: str = DB_NAME) -> None:
    """Insert one signal; unavailable optional indicators are stored as NULL.

    Empty-bar signals with no price or timestamp cannot satisfy the schema.
    """
    values = (
        _timestamp_text(signal_dict["timestamp"]),
        signal_dict["symbol"], signal_dict["signal"], signal_dict["current_price"],
        signal_dict.get("ema_9"), signal_dict.get("ema_21"), signal_dict.get("rsi_14"),
    )
    with closing(get_connection(db_name)) as connection, connection:
        connection.execute("""
            INSERT INTO signals_log
                (timestamp, symbol, signal, price, ema_9, ema_21, rsi_14)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, values)


def log_order(
    symbol: str,
    side: str,
    qty: int,
    price: float,
    take_profit: float | None = None,
    stop_loss: float | None = None,
    order_id: str | None = None,
    status: str = "SUBMITTED",
    db_name: str = DB_NAME,
) -> None:
    """Insert an order record with the current UTC logging timestamp."""
    values = (
        _timestamp_text(datetime.now(timezone.utc)), symbol, side, qty, price,
        take_profit, stop_loss, order_id, status,
    )
    with closing(get_connection(db_name)) as connection, connection:
        connection.execute("""
            INSERT INTO orders_log
                (timestamp, symbol, side, qty, price, take_profit, stop_loss,
                 alpaca_order_id, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, values)


def _validate_limit(limit: int) -> None:
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a non-negative integer.")


def get_recent_signals(limit: int = 50, db_name: str = DB_NAME) -> pd.DataFrame:
    """Return newest signals first, breaking timestamp ties by insertion ID."""
    _validate_limit(limit)
    with closing(get_connection(db_name)) as connection:
        return pd.read_sql_query(
            "SELECT * FROM signals_log ORDER BY timestamp DESC, id DESC LIMIT ?",
            connection, params=(limit,),
        )


def get_order_history(limit: int = 50, db_name: str = DB_NAME) -> pd.DataFrame:
    """Return newest order records first, including submission status."""
    _validate_limit(limit)
    with closing(get_connection(db_name)) as connection:
        return pd.read_sql_query(
            "SELECT * FROM orders_log ORDER BY timestamp DESC, id DESC LIMIT ?",
            connection, params=(limit,),
        )


if __name__ == "__main__":
    init_db()
    log_signal({
        "timestamp": datetime.now(timezone.utc), "symbol": "DEMO",
        "signal": "HOLD", "current_price": 100.0,
        "ema_9": 100.0, "ema_21": 100.0, "rsi_14": 50.0,
    })
    log_order(
        "DEMO", "BUY", 1, 100.0, take_profit=104.0, stop_loss=98.0,
        order_id="dummy-order", status="DEMO",
    )
    print(f"\nSample records inserted into {DB_NAME}; no broker orders placed.")
    print("\nRecent signals")
    print(get_recent_signals().to_string(index=False))
    print("\nOrder history")
    print(get_order_history().to_string(index=False))
