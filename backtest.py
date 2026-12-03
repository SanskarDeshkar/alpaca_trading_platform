"""Historical long-only simulation; no broker trading or execution imports.

Entries fill at the signal close. Exits start on the following bar, with stops
winning ambiguous bars that touch both targets. Adverse per-fill slippage is modeled; commissions and gap-through
fills are not modeled. Open positions remain marked to market at the end.
"""

import argparse
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.data.enums import DataFeed

from config import (
    ALPACA_API_KEY, ALPACA_SECRET_KEY, WATCHLIST, MAX_POSITION_SIZE_USD,
    STOP_LOSS_PCT, TAKE_PROFIT_PCT, EMA_TREND_SPAN, RSI_BUY_THRESHOLD, ALLOW_SIGNAL_SELL,
)
from strategy import calculate_rsi

TRADE_COLUMNS = ["entry_time", "exit_time", "entry_price", "exit_price", "qty",
                 "pnl", "return_pct", "exit_reason"]
BARS_PER_YEAR = 252 * 26  # 6.5 regular-session hours, four bars per hour.


def fetch_historical_bars(symbols: list[str], days: int = 180) -> dict[str, pd.DataFrame]:
    """Read split-adjusted IEX bars, excluding the current unfinished interval."""
    if type(days) is not int or days <= 0:
        raise ValueError("days must be a positive integer")
    if any(not isinstance(s, str) or not s.strip() for s in symbols):
        raise ValueError("symbols must contain non-empty ticker strings")
    symbols = list(dict.fromkeys(s.strip().upper() for s in symbols))
    if not symbols:
        return {}
    end = datetime.now(timezone.utc)
    cutoff = pd.Timestamp(end).floor("15min")
    client = StockHistoricalDataClient(ALPACA_API_KEY, ALPACA_SECRET_KEY)
    request = StockBarsRequest(
        symbol_or_symbols=symbols, start=end - timedelta(days=days), end=cutoff,
        timeframe=TimeFrame(15, TimeFrameUnit.Minute), feed=DataFeed.IEX,
        adjustment="split",
    )
    response = client.get_stock_bars(request)
    frames = {}
    for symbol in symbols:
        bars = response.data.get(symbol, [])
        frame = pd.DataFrame(
            [{c: getattr(bar, c) for c in ("open", "high", "low", "close", "volume")} for bar in bars],
            columns=["open", "high", "low", "close", "volume"], dtype=float,
        )
        frame.index = pd.DatetimeIndex(pd.to_datetime([b.timestamp for b in bars], utc=True), name="timestamp")
        frame = frame.sort_index()
        frames[symbol] = frame.loc[frame.index < cutoff]
    return frames


def _prepare(df: pd.DataFrame, use_trend_filter: bool = True) -> pd.DataFrame:
    if not isinstance(df.index, pd.DatetimeIndex) or not df.index.is_monotonic_increasing or not df.index.is_unique or df.index.hasnans:
        raise ValueError("Bars require a sorted, unique DatetimeIndex without NaT")
    bars = df.copy()
    bars.index = pd.to_datetime(bars.index, utc=True)
    prices = bars[["open", "high", "low", "close"]].astype(float)
    if not np.isfinite(prices.to_numpy()).all() or (prices <= 0).any().any():
        raise ValueError("OHLC prices must be positive and finite")
    if ((prices.low > prices[["open", "close"]].min(axis=1)) | (prices.high < prices[["open", "close"]].max(axis=1))).any():
        raise ValueError("Invalid OHLC ranges")
    bars[prices.columns] = prices
    bars["EMA_9"] = bars.close.ewm(span=9, adjust=False).mean()
    bars["EMA_21"] = bars.close.ewm(span=21, adjust=False).mean()
    bars["RSI_14"] = calculate_rsi(bars.close)
    bars["EMA_200"] = bars.close.ewm(span=EMA_TREND_SPAN, adjust=False).mean()
    bars["ready"] = np.arange(len(bars)) >= (max(205, EMA_TREND_SPAN + 5) if use_trend_filter else 25)
    return bars


def summarize_exit_reasons(trades_df: pd.DataFrame) -> pd.DataFrame:
    """Include zero-count exit reasons; shares and win rates are percentages."""
    rows = []
    for reason in ["TAKE_PROFIT", "STOP_LOSS", "SIGNAL_SELL"]:
        group = trades_df.loc[trades_df.exit_reason == reason] if not trades_df.empty else trades_df
        rows.append(dict(exit_reason=reason, count=len(group),
                         share_pct=100 * len(group) / len(trades_df) if len(trades_df) else 0.,
                         win_rate_pct=100 * (group.pnl > 0).mean() if len(group) else 0.,
                         avg_return_pct=group.return_pct.mean() if len(group) else 0.))
    return pd.DataFrame(rows)


def _metrics(equity: pd.Series, benchmark: pd.Series, trades: pd.DataFrame, capital: float) -> dict:
    pnl = trades.pnl.astype(float)
    gains, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    returns = equity.pct_change().dropna()
    std = returns.std(ddof=1)
    return {
        "total_return_pct": (equity.iloc[-1] / capital - 1) * 100 if len(equity) else 0.,
        "benchmark_return_pct": (benchmark.iloc[-1] / capital - 1) * 100 if len(benchmark) else 0.,
        "win_rate_pct": float((pnl > 0).mean() * 100) if len(pnl) else 0.,
        "profit_factor": float(gains / losses) if losses else (float("inf") if gains else 0.),
        "max_drawdown_pct": float((1 - equity / equity.cummax().clip(lower=capital)).max() * 100) if len(equity) else 0.,
        "sharpe_ratio": float(returns.mean() / std * np.sqrt(BARS_PER_YEAR)) if np.isfinite(std) and std > 0 else 0.,
        "total_trades": len(trades),
    }


def run_portfolio_backtest(bars_by_symbol: dict[str, pd.DataFrame], initial_capital: float = 100000.0,
                           slippage_bps: float = 2.0, bracket_only: bool | None = None, *,
                           use_trend_filter: bool = True,
                           rsi_buy_threshold: float = RSI_BUY_THRESHOLD,
                           stop_loss_pct: float = STOP_LOSS_PCT,
                           take_profit_pct: float = TAKE_PROFIT_PCT,
                           allow_signal_sell: bool = ALLOW_SIGNAL_SELL) -> dict:
    """Simulate shared cash, exits first, then entries in sorted symbol order.

    Set bracket_only=True to disable EMA exits; only stops and targets close trades.
    Targets are based on the entry fill. Missing bars use the last observed close
    only for valuation; no signals or exits are evaluated on missing bars. A symbol
    exited on a timestamp cannot reenter until a later bar. Benchmarks are gross
    buy-and-hold; before a symbol's first quote its allocation stays in cash.
    """
    if bracket_only is not None:
        allow_signal_sell = not bracket_only  # Compatibility with earlier callers.
    if not np.isfinite(rsi_buy_threshold) or not 0 <= rsi_buy_threshold <= 100:
        raise ValueError("rsi_buy_threshold must be between 0 and 100")
    if not np.isfinite(initial_capital) or initial_capital <= 0:
        raise ValueError("initial_capital must be positive and finite")
    if not np.isfinite(slippage_bps) or not 0 <= slippage_bps < 10000:
        raise ValueError("slippage_bps must be finite and between 0 and 10000 (exclusive)")
    if not all(np.isfinite(v) for v in [MAX_POSITION_SIZE_USD, stop_loss_pct, take_profit_pct]) or MAX_POSITION_SIZE_USD <= 0 or not 0 < stop_loss_pct < 1 or take_profit_pct <= 0:
        raise ValueError("Invalid risk parameters")
    frames = {s: _prepare(bars_by_symbol[s], use_trend_filter) for s in sorted(bars_by_symbol)}
    timeline = pd.DatetimeIndex([], tz="UTC")
    events = {}
    for symbol, frame in frames.items():
        timeline = timeline.union(frame.index)
        for timestamp, bar in frame.iterrows():
            events.setdefault(timestamp, {})[symbol] = bar
    timeline = timeline.sort_values()
    cash = float(initial_capital)
    slip = slippage_bps / 10000
    positions, last_prices = {}, {}
    trades, equity_values, cash_values = [], [], []
    for timestamp in timeline:
        current = events[timestamp]
        exited = set()
        for symbol, bar in current.items():
            last_prices[symbol] = float(bar.close)
        for symbol in sorted(list(positions)):
            if symbol not in current:
                continue
            bar, position = current[symbol], positions[symbol]
            raw, reason = None, None
            if bar.low <= position['stop']:
                raw, reason = position['stop'], 'STOP_LOSS'
            elif bar.high >= position['target']:
                raw, reason = position['target'], 'TAKE_PROFIT'
            elif allow_signal_sell and bar.EMA_9 < bar.EMA_21:
                raw, reason = bar.close, 'SIGNAL_SELL'
            if raw is not None:
                fill = float(raw * (1 - slip))
                qty, entry = position['qty'], position['entry']
                cash += qty * fill
                trades.append(dict(symbol=symbol, entry_time=position['time'], exit_time=timestamp,
                                   entry_price=entry, exit_price=fill, qty=qty, pnl=qty * (fill - entry),
                                   return_pct=(fill / entry - 1) * 100, exit_reason=reason))
                del positions[symbol]
                exited.add(symbol)
        for symbol in sorted(current):
            bar = current[symbol]
            if symbol in positions or symbol in exited or not bar.ready:
                continue
            if bar.EMA_9 > bar.EMA_21 and bar.RSI_14 < rsi_buy_threshold and (not use_trend_filter or bar.close > bar.EMA_200):
                fill = float(bar.close * (1 + slip))
                qty = int(min(cash, MAX_POSITION_SIZE_USD) // fill)
                if qty > 0:
                    cash -= qty * fill
                    positions[symbol] = dict(qty=qty, entry=fill, time=timestamp,
                                             stop=fill * (1 - stop_loss_pct), target=fill * (1 + take_profit_pct))
        equity_values.append(cash + sum(p['qty'] * last_prices[s] for s, p in positions.items()))
        cash_values.append(cash)
    equity = pd.Series(equity_values, index=timeline, name='equity', dtype=float)
    available = [s for s, f in frames.items() if not f.empty]
    benchmark_symbols = ['SPY'] if 'SPY' in available else available
    benchmark = pd.Series(initial_capital, index=timeline, name='benchmark', dtype=float)
    if benchmark_symbols:
        normalized = [frames[s].close.reindex(timeline).ffill().div(frames[s].close.iloc[0]).fillna(1.) for s in benchmark_symbols]
        benchmark = pd.concat(normalized, axis=1).mean(axis=1).mul(initial_capital).rename('benchmark')
    trades_df = pd.DataFrame(trades, columns=['symbol'] + TRADE_COLUMNS)
    rows = []
    for symbol in frames:
        closed = trades_df.loc[trades_df.symbol == symbol]
        position = positions.get(symbol)
        unrealized = position['qty'] * (last_prices[symbol] - position['entry']) if position else 0.
        rows.append(dict(symbol=symbol, total_trades=len(closed),
                         win_rate_pct=100 * (closed.pnl > 0).mean() if len(closed) else 0.,
                         realized_pnl=float(closed.pnl.sum()), unrealized_pnl=unrealized,
                         total_pnl=float(closed.pnl.sum()) + unrealized,
                         open_qty=position['qty'] if position else 0))
    return dict(portfolio_metrics=_metrics(equity, benchmark, trades_df, initial_capital),
                per_symbol_df=pd.DataFrame(rows, columns=['symbol', 'total_trades', 'win_rate_pct', 'realized_pnl', 'unrealized_pnl', 'total_pnl', 'open_qty']),
                exit_summary_df=summarize_exit_reasons(trades_df), trades_df=trades_df,
                equity_curve=equity, benchmark_curve=benchmark, spy_benchmark_curve=benchmark,
                benchmark_label='SPY' if benchmark_symbols == ['SPY'] else 'Equal-weight',
                cash_curve=pd.Series(cash_values, index=timeline, name='cash', dtype=float))


def backtest_symbol(df: pd.DataFrame, initial_capital: float = 100000.0, slippage_bps: float = 2.0, bracket_only: bool | None = None, *,
                           use_trend_filter: bool = True,
                           rsi_buy_threshold: float = RSI_BUY_THRESHOLD,
                           stop_loss_pct: float = STOP_LOSS_PCT,
                           take_profit_pct: float = TAKE_PROFIT_PCT,
                           allow_signal_sell: bool = ALLOW_SIGNAL_SELL) -> dict:
    """Single-symbol simulation using the same fill and indicator logic."""
    result = run_portfolio_backtest({'SYMBOL': df}, initial_capital, slippage_bps, bracket_only, use_trend_filter=use_trend_filter, rsi_buy_threshold=rsi_buy_threshold, stop_loss_pct=stop_loss_pct, take_profit_pct=take_profit_pct, allow_signal_sell=allow_signal_sell)
    metrics = dict(result['portfolio_metrics'])
    metrics['buy_and_hold_return_pct'] = metrics.pop('benchmark_return_pct')
    return dict(metrics=metrics, trades_df=result['trades_df'].drop(columns='symbol'),
                equity_curve=result['equity_curve'], exit_summary_df=result['exit_summary_df'])


def run_backtest(data_dict: dict[str, pd.DataFrame], initial_capital: float = 100000.0,
                 slippage_bps: float = 2.0, bracket_only: bool | None = None, *,
                           use_trend_filter: bool = True,
                           rsi_buy_threshold: float = RSI_BUY_THRESHOLD,
                           stop_loss_pct: float = STOP_LOSS_PCT,
                           take_profit_pct: float = TAKE_PROFIT_PCT,
                           allow_signal_sell: bool = ALLOW_SIGNAL_SELL) -> dict[str, dict]:
    return {s: backtest_symbol(f, initial_capital, slippage_bps, bracket_only, use_trend_filter=use_trend_filter, rsi_buy_threshold=rsi_buy_threshold, stop_loss_pct=stop_loss_pct, take_profit_pct=take_profit_pct, allow_signal_sell=allow_signal_sell) for s, f in data_dict.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only historical portfolio simulation")
    parser.add_argument('--bracket-only', action='store_true', help='Disable early EMA exits; use only stop-loss and take-profit')
    parser.add_argument('--allow-signal-sell', action='store_true', default=ALLOW_SIGNAL_SELL, help='Enable early EMA reversal exits')
    args = parser.parse_args()
    allow_signal_sell = args.allow_signal_sell and not args.bracket_only
    print("Exit mode:", "Bracket + EMA reversal" if allow_signal_sell else "Bracket only")
    print(f"EMA {EMA_TREND_SPAN} filter · RSI < {RSI_BUY_THRESHOLD:g} · TP {TAKE_PROFIT_PCT:.1%} / SL {STOP_LOSS_PCT:.1%}")
    bars = fetch_historical_bars(WATCHLIST, days=180)
    results = run_backtest(bars, allow_signal_sell=allow_signal_sell)
    rows = []
    for symbol, result in results.items():
        m = result['metrics']
        rows.append({'Symbol': symbol, 'Trades': m['total_trades'], 'Win Rate %': m['win_rate_pct'],
                     'Strategy Return %': m['total_return_pct'], 'Buy & Hold %': m['buy_and_hold_return_pct'],
                     'Max Drawdown %': m['max_drawdown_pct'], 'Sharpe': m['sharpe_ratio']})
    print('\nSingle-symbol simulations · 2 bps slippage per fill')
    print(pd.DataFrame(rows).to_string(index=False, float_format=lambda x: f'{x:,.2f}'))
    portfolio = run_portfolio_backtest(bars, allow_signal_sell=allow_signal_sell)
    print(f"\nShared $100,000 portfolio vs. {portfolio['benchmark_label']} benchmark")
    print(pd.Series(portfolio['portfolio_metrics']).to_string())
    print('\nExit-reason breakdown')
    print(portfolio['exit_summary_df'].to_string(index=False))


if __name__ == '__main__':
    main()
