"""Route strategy signals to Alpaca paper orders with position checks."""

import math
import sys
from typing import Any

from database import init_db, log_signal, log_order

import pandas as pd
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass, QueryOrderStatus
from alpaca.trading.requests import (
    MarketOrderRequest, TakeProfitRequest, StopLossRequest, GetOrdersRequest,
)

from config import (
    ALPACA_API_KEY, ALPACA_SECRET_KEY, MAX_POSITION_SIZE_USD,
    STOP_LOSS_PCT, TAKE_PROFIT_PCT, ALLOW_SIGNAL_SELL,
)

client = TradingClient(api_key=ALPACA_API_KEY, secret_key=ALPACA_SECRET_KEY, paper=True)


def get_open_positions() -> dict[str, float]:
    """Return signed held quantities; lookup failures propagate to the caller."""
    return {position.symbol: float(position.qty) for position in client.get_all_positions()}


def has_pending_order(symbol: str) -> bool:
    """Include partially filled buys by querying all open buy orders."""
    request = GetOrdersRequest(
        status=QueryOrderStatus.OPEN, symbols=[symbol], side=OrderSide.BUY,
        limit=1,
    )
    return bool(client.get_orders(filter=request))


def calculate_quantity(price: float) -> int:
    """Size whole shares against the configured notional allocation."""
    if not math.isfinite(price) or price <= 0:
        return 0
    return max(0, math.floor(MAX_POSITION_SIZE_USD / price))


def submit_bracket_buy(symbol: str, qty: int, current_price: float) -> Any | None:
    """Submit a paper bracket; return its order or None on failure."""
    try:
        if type(qty) is not int or qty < 1 or qty > calculate_quantity(current_price):
            raise ValueError("Invalid quantity or allocation exceeded")
        take_profit_price = round(current_price * (1 + TAKE_PROFIT_PCT), 2)
        stop_loss_price = round(current_price * (1 - STOP_LOSS_PCT), 2)
        if not 0 < stop_loss_price < current_price < take_profit_price:
            raise ValueError("Invalid bracket prices")
        request = MarketOrderRequest(
            symbol=symbol, qty=qty, side=OrderSide.BUY,
            time_in_force=TimeInForce.GTC, order_class=OrderClass.BRACKET,
            take_profit=TakeProfitRequest(limit_price=take_profit_price),
            stop_loss=StopLossRequest(stop_price=stop_loss_price),
        )
        order = client.submit_order(order_data=request)
        print(f"[SUBMITTED] {symbol}: BUY {qty} shares; TP ${take_profit_price:.2f}; SL ${stop_loss_price:.2f}")
    except Exception as exc:
        print(f"[ERROR] {symbol}: bracket submission failed ({exc}); check broker orders before retrying.")
        return None
    _persist_order(
        symbol=symbol, side="BUY", qty=qty, price=current_price,
        take_profit=take_profit_price, stop_loss=stop_loss_price,
        order_id=str(order.id), status="SUBMITTED",
    )
    return order


def _persist_order(**details: Any) -> None:
    """Keep a persistence failure distinct from an already submitted order."""
    try:
        log_order(**details)
    except Exception as exc:
        print(f"[AUDIT ERROR] {details['symbol']}: order {details['order_id']} was submitted "
              f"but database logging failed ({exc}); reconcile the log, do not resubmit.")


def close_position_if_held(symbol: str) -> Any | None:
    """Request a full position close, leaving existing orders untouched."""
    try:
        position = next((p for p in client.get_all_positions() if p.symbol == symbol and float(p.qty)), None)
        if position is None:
            print(f"[SKIP] {symbol}: no position to close.")
            return None
        qty = abs(float(position.qty))
        price = float(position.current_price)
        order = client.close_position(symbol)
        print(f"[SUBMITTED] {symbol}: position close requested.")
    except Exception as exc:
        print(f"[ERROR] {symbol}: close failed ({exc}); check broker orders before retrying.")
        return None
    _persist_order(
        symbol=symbol, side="SELL", qty=int(qty) if qty.is_integer() else qty,
        price=price, order_id=str(order.id), status="SUBMITTED",
    )
    return order


def process_signals(signals: dict[str, dict], allow_signal_sell: bool = ALLOW_SIGNAL_SELL) -> list[dict[str, Any]]:
    """Process one batch serially; failed checks never authorize a buy.

    Run a single router instance. Broker checks do not provide an atomic lock
    against another process placing orders at the same time.
    """
    init_db()
    summary: list[dict[str, Any]] = []
    remaining_power: float | None = None
    for ticker, signal_data in signals.items():
        symbol = ticker.strip().upper()
        signal = signal_data.get("signal", "HOLD")
        row: dict[str, Any] = {"symbol": symbol, "signal": signal, "status": "SKIPPED", "detail": ""}
        try:
            log_signal({**signal_data, "symbol": symbol, "signal": signal})
        except Exception as exc:
            row.update(status="ERROR", detail=f"Signal logging failed ({exc}); no order submitted")
            print(f"[ERROR] {symbol}: {row['detail']}")
            summary.append(row)
            continue
        try:
            if signal == "BUY":
                if get_open_positions().get(symbol, 0) or has_pending_order(symbol):
                    row["detail"] = "Position or pending buy already exists"
                else:
                    price = float(signal_data["current_price"])
                    qty = calculate_quantity(price)
                    power = float(client.get_account().buying_power)
                    if not math.isfinite(power) or power < 0:
                        raise ValueError("Invalid buying power")
                    remaining_power = power if remaining_power is None else min(power, remaining_power)
                    cost = qty * price
                    if qty < 1:
                        row["detail"] = "Invalid price or allocation below one share"
                    elif cost > remaining_power:
                        row["detail"] = "Insufficient buying power"
                    else:
                        # Reserve even after ambiguous submission failure to avoid
                        # reusing funds within this batch; never retry automatically.
                        remaining_power -= cost
                        order = submit_bracket_buy(symbol, qty, price)
                        row.update(status="SUBMITTED" if order is not None else "ERROR",
                                   detail=f"BUY {qty} shares" if order is not None else "Submission failed; reconcile broker state")
            elif signal == "SELL":
                if not allow_signal_sell:
                    row.update(status="SKIPPED", detail="Bracket-only exit mode (SIGNAL_SELL disabled)")
                    print(f"[SKIPPED] {symbol}: SELL ignored in bracket-only mode (TP/SL active)")
                else:
                    order = close_position_if_held(symbol)
                    row.update(status="SUBMITTED" if order is not None else "NOT_SUBMITTED",
                               detail="Close requested" if order is not None else "No close submitted; see diagnostic")
            elif signal == "HOLD":
                row["detail"] = "No action taken"
            else:
                row["detail"] = "Unknown signal"
        except Exception as exc:
            row.update(status="ERROR", detail=f"Safety check failed ({exc})")
        print(f"[{row['status']}] {symbol}: {row['detail']}")
        summary.append(row)
    return summary


def main() -> int:
    """Fetch complete bars and route signals to the paper account."""
    from config import WATCHLIST
    from data_feed import get_recent_bars
    from strategy import generate_signals

    try:
        init_db()
        bars = get_recent_bars(WATCHLIST)
        cutoff = pd.Timestamp.now(tz="UTC").floor("15min")
        completed = {symbol: frame.loc[frame.index < cutoff].copy() for symbol, frame in bars.items()}
        summary = process_signals(generate_signals(completed))
        print("\nPaper execution summary (submitted does not mean filled)")
        print(pd.DataFrame(summary).to_string(index=False))
        return int(any(row["status"] in {"ERROR", "NOT_SUBMITTED"} for row in summary))
    except Exception as exc:
        print(f"[ERROR] Execution pipeline failed ({exc}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
