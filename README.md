# Alpaca Autonomous Trading Platform

A modular Python platform for Alpaca paper trading: market data, technical signals, bracket-order execution, historical backtesting, and a read-only Streamlit dashboard. Trading scripts run on demand; there is no background trading loop.

## Modules

| File | Purpose |
| --- | --- |
| `config.py` | Credentials, watchlist, and strategy defaults. |
| `test_connection.py` | Paper account balances, account status, and market clock. |
| `data_feed.py` | Historical IEX bars as UTC-indexed pandas DataFrames. |
| `strategy.py` | EMA 9/21/200 and Wilder RSI 14 signal generation. |
| `execution.py` | Paper bracket orders, position checks, buying-power checks, and audit logging. |
| `database.py` | SQLite signal and order logs with pandas query helpers. |
| `backtest.py` | Single-symbol and shared-capital portfolio simulations. |
| `app.py` | Read-only account monitoring, charts, audit tables, and interactive backtests. |
| `tests/` | Offline strategy, execution, persistence, backtest, and dashboard tests. |

## Setup on macOS

Use Python 3.10 or newer and run commands from the project root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Create `.env` in the project root with your Alpaca **paper-trading** credentials:

```dotenv
ALPACA_API_KEY=your_paper_api_key
ALPACA_SECRET_KEY=your_paper_secret_key
```

Credentials load through `python-dotenv`; existing environment variables take precedence. `.env`, `.venv`, and local `*.db` files are ignored by Git. In a new terminal, reactivate the environment with `source .venv/bin/activate`.

## Configuration

Defaults in `config.py`:

| Setting | Default | Purpose |
| --- | --- | --- |
| `WATCHLIST` | `SPY`, `QQQ`, `AAPL`, `MSFT`, `NVDA` | Symbols to analyze. |
| `MAX_POSITION_SIZE_USD` | `10000.0` | Maximum entry allocation, sized in whole shares. |
| `STOP_LOSS_PCT` | `0.01` | −1.0% stop-loss. |
| `TAKE_PROFIT_PCT` | `0.02` | +2.0% take-profit. |
| `EMA_TREND_SPAN` | `200` | Macro trend EMA span. |
| `RSI_BUY_THRESHOLD` | `40.0` | Buy only below this RSI value. |
| `ALLOW_SIGNAL_SELL` | `False` | Ignore early SELL signals and use attached bracket exits. |

Execution and backtesting share these defaults. Dashboard backtest overrides affect simulations only.

## Strategy and execution

The live data feed requests **15-minute IEX bars** over **25 calendar days**. Signal evaluation uses completed bars and requires at least 205 bars with the trend filter enabled. Insufficient history returns HOLD.

EMAs use `ewm(span=..., adjust=False)`. RSI uses Wilder smoothing seeded with the mean gains and losses of the first 14 price changes.

| Signal | Condition |
| --- | --- |
| BUY | `EMA_9 > EMA_21`, `RSI_14 < RSI_BUY_THRESHOLD`, and `close > EMA_200`. |
| SELL | `EMA_9 < EMA_21` or `RSI_14 > 70`. |
| HOLD | Neither rule applies, or history is insufficient. |

The execution pipeline checks existing positions, pending buys, and buying power before submitting a GTC market bracket with **+2% take-profit / −1% stop-loss** targets. Market fills may differ from the signal price used for sizing and targets.

With `ALLOW_SIGNAL_SELL=False`, SELL signals are logged and marked `SKIPPED`; no close request is sent. Attached Alpaca brackets handle exits. Explicitly passing `allow_signal_sell=True` to `process_signals()` enables signal-driven closes. Run one execution process at a time to avoid competing submissions.

## Run commands

Run these from the project root with `.venv` active:

```bash
# Check paper account status and balances
python test_connection.py

# Print recent SPY and NVDA bars
python data_feed.py

# Print watchlist signals without placing orders
python strategy.py

# Run historical single-symbol and portfolio simulations
python backtest.py

# Launch the read-only monitoring dashboard
python -m streamlit run app.py
```

**The execution command submits paper orders:**

```bash
python execution.py
```

## Backtesting and dashboard

The backtest CLI fetches 180 days of split-adjusted IEX bars and compares independent symbol simulations with a **shared $100,000 portfolio**. Defaults are 2 bps adverse slippage per fill, the EMA 200 trend filter, and bracket-only exits.

The portfolio processes exits before entries, shares cash across symbols, and applies the position-size cap. It skips the first 205 bars per symbol with the trend filter enabled, or 25 without it. Stops take priority when a bar touches both bracket targets. Open positions remain marked to market at the end.

Results include equity curves, completed trades, per-symbol P/L, exit-reason statistics, return, Sharpe, drawdown, win rate, and profit factor. The benchmark is SPY buy-and-hold, or equal-weight buy-and-hold when SPY data is absent. Commissions and gap-through fills are not modeled; Sharpe assumes `252 × 26` bars per year.

To enable early EMA-reversal exits in a CLI simulation:

```bash
python backtest.py --allow-signal-sell
```

The Streamlit cockpit displays account metrics, held positions, signals, EMA/RSI charts, and SQLite history. Its **Historical Backtest** tab exposes lookback, slippage, trend filter, early EMA exit, take-profit, stop-loss, and RSI controls. Account and recent-market snapshots cache for 60 seconds; backtest history caches for 15 minutes independently of simulation settings.

`app.py` is read-only for broker activity and audit records: it never imports execution, submits or cancels orders, or logs signals. Its only database write is creating missing tables at startup. `backtest.py` uses historical data only and never imports the trading client or execution module.

## SQLite audit logs

`trading_platform.db` is created in the working directory. The execution pipeline initializes it automatically and writes:

| Table | Contents |
| --- | --- |
| `signals_log` | Signal timestamp, symbol, signal, price, EMA 9/21, and RSI 14. Includes skipped SELL signals. |
| `orders_log` | Submitted order details, bracket targets, Alpaca order ID, and submission status. |

Order logs record submissions, not confirmed fills. Automatic bracket fills and later broker status changes are not synchronized. `get_recent_signals()` and `get_order_history()` return pandas DataFrames for analysis and dashboard display.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests use synthetic data, temporary databases, and mocked broker clients. They cover strategy filters, warm-up, bracket-only execution, cash limits, slippage, persistence, and read-only dashboard behavior without queuing broker orders.

For missing imports, activate `.venv` and reinstall `requirements.txt`. If your editor still flags imports, select `.venv/bin/python` as its interpreter.
