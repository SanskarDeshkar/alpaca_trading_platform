# Alpaca Autonomous Trading Platform

An algorithmic trading platform built in Python using Alpaca's API, being developed toward an event-driven system for automated equity analysis, systematic order routing, and capital preservation. Decoupled modules handle account connectivity, historical market data ingestion, systematic signals, paper order routing, SQLite audit persistence, and a read-only Streamlit monitoring cockpit.

## Architecture

The platform follows a decoupled architecture with four core pillars:

| Pillar | Responsibility |
| --- | --- |
| Data Ingestion | Retrieve multi-asset historical OHLCV bars and normalize them into UTC-indexed pandas DataFrames. |
| Signal Engine | Evaluate EMA trend filters and RSI pullback conditions on completed bars. |
| Risk & Execution | Apply capital limits, size positions, and route bracket orders with stop-loss and take-profit protection. |
| Audit Logging | Persist evaluated signals and submitted orders in SQLite, with pandas queries for analysis. |

A Streamlit presentation layer reads broker snapshots, evaluates signals in memory, and displays SQLite history without invoking execution. Event-driven orchestration is the target architecture; the trading entry points currently execute on demand.

## Setup on macOS

You need Python 3.10 or newer, an Alpaca paper-trading account with API credentials, and an internet connection for API requests. Run the following from the project directory:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Create a file named `.env` in the project root:

```dotenv
ALPACA_API_KEY=your_paper_api_key
ALPACA_SECRET_KEY=your_paper_secret_key
```

Use your actual paper-trading credentials only in the local file. `.env` and `.venv` are excluded by `.gitignore`. Missing or empty credentials produce a configuration error. Both configuration loaders resolve `.env` relative to their Python file, and existing environment variables take precedence over values in `.env`.

## Run the project

Activate the environment in each new terminal session:

```bash
source .venv/bin/activate
```

### Check account status and cash balance

```bash
python test_connection.py
```

Prints a console table with account status, cash balance, buying power, portfolio equity, and market OPEN/CLOSED status. Missing dependencies trigger a macOS setup guide; account request failures produce a concise error without printing API exception payloads.

### Inspect market data

```bash
python data_feed.py
```

Fetches the watchlist and prints the last five rows for SPY and NVDA. Defaults are 15-minute bars over the past five calendar days, using UTC timestamps.

### Generate strategy signals

```bash
python strategy.py
```

Prints the signal, latest close, EMA 9, EMA 21, RSI 14, and bar timestamp for each watchlist asset. The command excludes the ongoing 15-minute bar before calculating signals. Each command runs once and exits; there is no background polling or trading loop.

### Open the monitoring cockpit

From the project root, install the dashboard dependencies and launch Streamlit:

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Open the local URL printed in the terminal. Keep the terminal running while using the dashboard; press `Ctrl+C` to stop it.

The read-only dashboard displays paper equity, cash, buying power, market status, held positions, watchlist signals, interactive close/EMA and RSI charts, and the latest 100 records from each SQLite audit table. The sidebar refresh button reruns the dashboard; API snapshots are cached for 60 seconds, including across symbol changes. Charts and signals use completed 15-minute IEX bars.

| Dashboard section | Contents |
| --- | --- |
| Account & market snapshot | Paper equity, cash balance, buying power, and OPEN/CLOSED market status. |
| Held positions | Symbol, quantity, current price, market value, and unrealized P/L; an info message when no positions are held. |
| Watchlist signals | Symbol, latest close, EMA 9, EMA 21, RSI 14, and BUY/SELL/HOLD. |
| Technical chart | Symbol selector, close and EMA overlays, and RSI reference levels at 70, 30, and the 45 pullback threshold. |
| Audit history | **Signals Log (SQLite)** and **Orders Log (SQLite)** tabs with interactive tables. |

**Refresh Market Data & Signals** reuses cached API results until their 60-second TTL expires; it does not force an API call on every click. There is no automatic polling. The displayed fetch timestamp identifies the market snapshot, and SQLite logs are reread on each dashboard rerun.

The cockpit never routes orders or logs evaluated signals. Its only database write is idempotent schema initialization. Account, market-data, and database failures are shown independently so available sections remain usable.

### Route signals to paper orders

```bash
python execution.py
```

Fetches completed bars, generates signals, and submits paper orders. BUY checks existing positions, pending buys, and buying power before submitting a GTC market bracket. SELL requests closure of a held position. HOLD places no order. The pipeline initializes SQLite, logs signals before evaluation, and records successful BUY and SELL submissions. The console summary reports submission outcomes, not confirmed fills.

Run one router instance at a time. Broker queries and submission are not atomic. Failed or ambiguous submissions are not automatically retried; reconcile broker orders first. Existing protective orders are left intact during a close request; Alpaca may reject the close if those orders reserve shares. Reconcile those orders before retrying. Bracket prices use the signal close rather than the eventual fill price.

## Configuration

Edit these constants in `config.py`:

| Constant | Default |
| --- | --- |
| `WATCHLIST` | `["SPY", "QQQ", "AAPL", "MSFT", "NVDA"]` |
| `MAX_POSITION_SIZE_USD` | `10000.0` |
| `STOP_LOSS_PCT` | `0.02` (2%) |
| `TAKE_PROFIT_PCT` | `0.04` (4%) |

The execution module uses these parameters to size whole-share entries and set bracket exit prices. Sizing uses the signal price; market fills can differ, so the configured allocation is not a guaranteed fill-value cap.

## Market data interface

```python
from data_feed import get_recent_bars

bars = get_recent_bars(
    symbols=["SPY", "NVDA"],
    timeframe_minutes=15,
    lookback_days=5,
)
print(bars["SPY"].tail())
```

`get_recent_bars(...) -> dict[str, pd.DataFrame]` returns a frame for each requested symbol, with:

- A sorted, UTC-aware index named `timestamp`.
- Columns `open`, `high`, `low`, `close`, `volume`, and `vwap`.
- An empty frame with the same schema when a symbol has no returned bars.

Ticker strings are stripped, uppercased, and deduplicated. An empty symbol list returns an empty dictionary. Minute intervals must be integers from 1 to 59; the lookback must be a positive integer.

The feed explicitly requests IEX data, which represents IEX activity rather than consolidated SIP market data. The lookback counts calendar days, so weekends and holidays can reduce the number of available bars. The data function can include an ongoing bar; the strategy command filters it out. API errors propagate to callers of the function, while the command-line entry point displays a general diagnostic message.

## Strategy interface and rules

```python
from strategy import generate_signals

# completed_bars is a dictionary of chronological DataFrames containing
# completed bars, such as the filtered frames used in strategy.main().
signals = generate_signals(completed_bars)
print(signals["SPY"])
```

`generate_signals(data_dict: dict[str, pd.DataFrame]) -> dict[str, dict]` evaluates the final row of each input frame. Direct callers must supply chronological, completed bars; completion filtering is handled by the command-line workflow, not by this function.

For frames with at least 30 rows, the function appends `EMA_9`, `EMA_21`, and `RSI_14` columns **in place**. EMAs use pandas exponential weighting with `adjust=False`. RSI uses Wilder smoothing, initialized with the average gains and losses over the first 14 price changes. All-gain prices produce RSI 100, all-loss prices produce RSI 0, and flat prices produce RSI 50. No external technical-analysis library is required.

| Signal | Condition on the final bar |
| --- | --- |
| BUY | `EMA_9 > EMA_21` **and** `RSI_14 < 45` |
| SELL | `EMA_9 < EMA_21` **or** `RSI_14 > 70` |
| HOLD | Neither condition applies, or fewer than 30 bars are available. |

These rules compare current indicator values; they do not require an EMA crossover between consecutive bars.

Each symbol's result contains:

```python
{
    "symbol": ticker,
    "signal": "BUY",  # or "SELL" / "HOLD"
    "current_price": latest_close,
    "ema_9": latest_ema_9,
    "ema_21": latest_ema_21,
    "rsi_14": latest_rsi_14,
    "timestamp": latest_timestamp,
}
```

Insufficient data returns HOLD with a `reason` field and `None` for the indicators. An empty frame also has `None` for its price and timestamp. Unsorted indexes are rejected; frames eligible for indicator calculation must contain finite numeric close prices.

## SQLite persistence

`database.py` uses Python's built-in `sqlite3` library and pandas. The default file, `trading_platform.db`, is created in the current working directory. Run commands from the project root to use a consistent database. Both `*.db` and `trading_platform.db` are ignored by Git.

| Table | Recorded fields |
| --- | --- |
| `signals_log` | Bar timestamp, symbol, signal, current price, EMA 9, EMA 21, and RSI 14. |
| `orders_log` | Logging timestamp, symbol, side, quantity, reference price, bracket targets, Alpaca order ID, and submission status. |

Each table also has an automatically incremented ID. Inserts use parameterized SQL, and timestamps are normalized to UTC. Signal timestamps identify the evaluated bar; order timestamps identify when the submission was logged.

`execution.py` initializes the schema automatically. Every signal is passed to `log_signal()` before routing, including HOLD and signals skipped by position or buying-power checks. Successful bracket submissions are logged as BUY with their targets; successful position-close requests are logged as SELL. Running `strategy.py` alone does not write audit records.

If signal logging fails, that symbol is skipped without submitting an order. Empty-bar signals without a timestamp or price cannot satisfy the database schema and follow this path. If order logging fails after broker submission, an `AUDIT ERROR` identifies the submitted order for reconciliation; the router does not resubmit it.

Order rows describe submissions, not confirmed fills. BUY reference prices come from the signal; SELL reference prices come from the position snapshot. Fill prices, subsequent status changes, and automatic bracket exits are not synchronized into SQLite. Repeated runs append records; there is no signal deduplication.

### Query audit history

```python
from database import init_db, get_recent_signals, get_order_history

init_db()
print(get_recent_signals(limit=50))
print(get_order_history(limit=50))
```

Both query helpers return pandas DataFrames sorted by timestamp descending, then ID descending. All database helpers accept a `db_name` argument for a separate database file. The Streamlit cockpit uses these functions to display audit history.

### Run the database sample

```bash
python database.py
```

Creates the schema and appends one `DEMO` signal and one `DEMO` order record to the default database, then prints both tables' recent records. Each run adds another pair of dummy records; no broker orders are placed. This sample is optional and is not needed before running `execution.py`.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Missing `alpaca`, `dotenv`, `pandas`, `streamlit`, or `plotly` | Activate `.venv` and run `python -m pip install -r requirements.txt`. The Alpaca package name is `alpaca-py`. |
| Yellow import underline in the editor | Use **Python: Select Interpreter** and choose `.venv/bin/python`. |
| Missing or empty credentials | Set both credential names exactly as shown in the root `.env`; also check for empty exported environment variables. |
| Account or market data request fails | Verify paper credentials, connectivity, and market data access. |
| No bars or HOLD due to insufficient data | Check the date range and available trading sessions; increase `lookback_days` when calling the feed if needed. |
| Signal logging fails | Check database directory permissions and that the signal includes a valid timestamp and price. That symbol is skipped. |
| `AUDIT ERROR` after submission | Reconcile the displayed Alpaca order ID with SQLite. The broker submission succeeded; do not resubmit it to repair the log. |
| Dashboard data appears unchanged after refresh | API snapshots are cached for 60 seconds. Refresh after expiry; signal calculations use completed 15-minute bars. |
| Dashboard audit tabs are empty | Launch from the same project directory as the execution pipeline. Monitoring does not create audit events. |
| Dashboard launched with `python app.py` | Use `python -m streamlit run app.py` to start the Streamlit server. |

## Validation and development workflow

Integration and connectivity were validated directly against the live Alpaca Paper Trading REST API and IEX historical data endpoints using the local `.venv` environment:

| Integration check | Result |
| --- | --- |
| Paper account authentication and account retrieval | Passed. |
| Market clock retrieval | Passed. |
| IEX historical bars for SPY, QQQ, AAPL, MSFT, and NVDA | Passed; non-empty data returned for all five assets. |

These were read-only API checks; no orders were submitted. Indicator calculations and signal boundaries were also checked with sample price series, including Wilder RSI reference values, rising/falling/flat prices, and insufficient-data handling. The offline suite covers routing, signal and order logging calls, audit failures, schema initialization, SQL parameterization, UTC ordering, and database round trips. Dashboard tests additionally cover rendering, cached refreshes, unavailable services, and absence of broker or audit mutations. A separate temporary-database integration check confirmed three signal records and two order records with a mocked broker client. Run the suite with `python -m unittest discover -s tests -v`. Connectivity validation does not establish strategy performance.

For local development, activate `.venv`, install `requirements.txt`, and run `test_connection.py`, `data_feed.py`, and `strategy.py` in sequence. Recheck connectivity after credential or dependency changes, and validate indicator behavior after strategy changes.

## Project structure

| File | Purpose |
| --- | --- |
| `config.py` | Loads and validates credentials from `.env`; exports the watchlist and risk settings. |
| `test_connection.py` | Connects to the paper account and prints account status, cash, buying power, equity, and whether the market is open. |
| `data_feed.py` | Fetches historical IEX bars and returns one pandas DataFrame per symbol. |
| `strategy.py` | Calculates EMA 9, EMA 21, and RSI 14; generates BUY, SELL, or HOLD signals and prints a watchlist table. |
| `execution.py` | Routes paper bracket entries and position exits with position, pending-order, and buying-power checks. |
| `app.py` | Read-only Streamlit account monitoring, Plotly charts, and SQLite audit views. |
| `database.py` | Creates SQLite log tables, persists signals and orders, and exposes pandas history queries. |
| `tests/` | Offline dashboard rendering, read-only behavior, execution, and SQLite persistence tests. |
| `requirements.txt` | Declares `alpaca-py`, `python-dotenv`, `pandas`, `streamlit`, and `plotly`. |
| `.vscode/settings.json` | Sets the default Python interpreter to the project's `.venv`. |

Data flows from `.env` through `config.py` into `data_feed.py`, then into `strategy.py` and `execution.py`. The execution pipeline writes audit records through `database.py`. Separately, `app.py` reads the paper account, obtains bars and signals through the data and strategy modules, and queries SQLite history; it does not import the execution module. The account diagnostic script loads `.env` independently and uses `TradingClient(..., paper=True)`.
