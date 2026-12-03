"""Read-only paper account cockpit; only schema initialization writes to SQLite."""

# streamlit run app.py

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from alpaca.trading.client import TradingClient

from database import init_db, get_recent_signals, get_order_history
from strategy import generate_signals, calculate_rsi

st.set_page_config(page_title="Alpaca Trading Cockpit", layout="wide")
st.title("Alpaca Trading Cockpit")
st.caption("Paper account monitoring · IEX data · No order execution")

try:
    from config import ALPACA_API_KEY, ALPACA_SECRET_KEY, WATCHLIST, EMA_TREND_SPAN, RSI_BUY_THRESHOLD, STOP_LOSS_PCT, TAKE_PROFIT_PCT, ALLOW_SIGNAL_SELL
    from data_feed import get_recent_bars
except (ValueError, ImportError):
    st.error("Check dependencies and set ALPACA_API_KEY and ALPACA_SECRET_KEY in .env.")
    st.stop()


@st.cache_data(ttl=60)
def account_snapshot() -> tuple[dict, bool, pd.DataFrame]:
    """Read account, clock, and positions; never mutate broker state."""
    client = TradingClient(ALPACA_API_KEY, ALPACA_SECRET_KEY, paper=True)
    account = client.get_account()
    clock = client.get_clock()
    positions = client.get_all_positions()
    return (
        {"equity": float(account.equity), "cash": float(account.cash),
         "buying_power": float(account.buying_power)},
        bool(clock.is_open),
        pd.DataFrame([{
            "symbol": p.symbol, "qty": float(p.qty),
            "current_price": float(p.current_price),
            "market_value": float(p.market_value),
            "unrealized_pl": float(p.unrealized_pl),
        } for p in positions]),
    )


@st.cache_data(ttl=60)
def market_snapshot() -> tuple[dict[str, pd.DataFrame], pd.DataFrame, str]:
    """Evaluate completed bars in memory without persisting signals."""
    bars = get_recent_bars(WATCHLIST)
    fetched_at = pd.Timestamp.now(tz="UTC")
    cutoff = fetched_at.floor("15min")
    completed = {symbol: frame.loc[frame.index < cutoff].copy()
                 for symbol, frame in bars.items()}
    signals = generate_signals(completed)
    # Short histories still get chart indicators, while their signal stays HOLD.
    for frame in completed.values():
        if not frame.empty and "EMA_9" not in frame:
            close = pd.to_numeric(frame["close"], errors="coerce")
            frame["EMA_9"] = close.ewm(span=9, adjust=False).mean()
            frame["EMA_21"] = close.ewm(span=21, adjust=False).mean()
            frame["EMA_200"] = close.ewm(span=EMA_TREND_SPAN, adjust=False).mean()
            frame["RSI_14"] = calculate_rsi(close)
    return completed, pd.DataFrame(signals.values()), fetched_at.isoformat()


st.sidebar.header("Monitor")
st.sidebar.button("Refresh Market Data & Signals", help="Reruns the dashboard. Cached API data is reused for up to 60 seconds.")
st.sidebar.caption("API snapshots are cached for 60 seconds. Refresh after that interval to fetch new data.")

try:
    init_db()
    database_ready = True
except Exception:
    database_ready = False
    st.warning("SQLite initialization failed. Check the database path and directory permissions.")

st.subheader("Account & market snapshot")
try:
    account, market_open, positions = account_snapshot()
    values = [f"${account['equity']:,.2f}", f"${account['cash']:,.2f}",
              f"${account['buying_power']:,.2f}", "OPEN" if market_open else "CLOSED"]
except Exception:
    values = ["Unavailable"] * 4
    positions = None
    st.error("Account snapshot unavailable. Check paper credentials, connectivity, and Alpaca availability.")
for column, label, value in zip(st.columns(4), ["Paper Equity", "Cash Balance", "Buying Power", "Market Status"], values):
    column.metric(label, value)

st.subheader("Held positions")
if positions is None:
    st.info("Positions unavailable while the account connection is unavailable.")
elif positions.empty:
    st.info("No positions are currently held.")
else:
    st.dataframe(positions, hide_index=True, width="stretch")

st.subheader("Watchlist signals")
try:
    frames, signals, fetched_at = market_snapshot()
    st.caption(f"Fetched {fetched_at} · Completed 15-minute bars · 25 calendar days · UTC")
    columns = ["symbol", "current_price", "ema_9", "ema_21", "ema_200", "rsi_14", "signal"]
    st.dataframe(signals.reindex(columns=columns), hide_index=True, width="stretch")
    if "reason" in signals and signals["reason"].notna().any():
        st.info("Some symbols have fewer than 205 completed bars; their signal is HOLD and signal metrics are unavailable.")
except Exception:
    frames = {}
    st.error("Market data unavailable. Check connectivity, credentials, and IEX data access.")

st.subheader("Technical chart")
symbol = st.selectbox("Symbol", WATCHLIST)
frame = frames.get(symbol, pd.DataFrame())
if frame.empty:
    st.info("No completed bars available for this symbol.")
else:
    price_chart = go.Figure()
    for name, column, color in [("Close", "close", "#64748b"), ("EMA 9", "EMA_9", "#06b6d4"), ("EMA 21", "EMA_21", "#f59e0b"), ("EMA 200", "EMA_200", "#a855f7")]:
        price_chart.add_trace(go.Scatter(x=frame.index, y=frame[column], name=name,
                                        mode="lines", line={"color": color}))
    price_chart.update_layout(title=f"{symbol} · Close & EMA", yaxis_title="Price ($)",
                              xaxis_title="Timestamp (UTC)", hovermode="x unified", height=420)
    st.plotly_chart(price_chart, width="stretch")
    rsi_chart = go.Figure(go.Scatter(x=frame.index, y=frame["RSI_14"], name="RSI 14", mode="lines"))
    for level, label in [(70, "70 · Overbought"), (30, "30 · Oversold"), (RSI_BUY_THRESHOLD, f"{RSI_BUY_THRESHOLD:g} · Pullback")]:
        rsi_chart.add_hline(y=level, line_dash="dash", annotation_text=label)
    rsi_chart.update_layout(title="RSI (14)", yaxis={"range": [0, 100]},
                            xaxis_title="Timestamp (UTC)", height=280)
    st.plotly_chart(rsi_chart, width="stretch")

st.subheader("Audit history")
st.caption("Recorded submissions are not confirmed fills. Monitoring does not append signals or orders.")
for tab, query in zip(st.tabs(["Signals Log (SQLite)", "Orders Log (SQLite)"]),
                      [get_recent_signals, get_order_history]):
    with tab:
        if not database_ready:
            st.info("Audit database unavailable.")
            continue
        try:
            history = query(limit=100)
            if history.empty:
                st.info("No records logged yet.")
            st.dataframe(history, hide_index=True, width="stretch")
        except Exception:
            st.error("Unable to read audit history. Check SQLite access and schema.")


@st.cache_data(ttl=900)
def historical_snapshot(days: int) -> dict[str, pd.DataFrame]:
    """Cache only downloaded bars; slippage is deliberately not a cache key."""
    from backtest import fetch_historical_bars
    return fetch_historical_bars(WATCHLIST, days=days)


with st.tabs(["Historical Backtest"])[0]:
    st.subheader("Shared-capital portfolio simulation")
    st.caption("$100,000 shared cash · 15-minute IEX bars · Local simulation only")
    controls = st.columns(2)
    days = controls[0].selectbox("Lookback Days", [60, 120, 180], index=2)
    slippage = controls[1].number_input("Slippage (bps)", min_value=0.0, max_value=10.0, value=2.0, step=0.5)
    use_trend_filter = st.checkbox("Require Price > EMA 200 Trend Filter", value=True)
    allow_signal_sell = st.checkbox("Enable Early EMA Crossover Exit (SIGNAL_SELL)", value=ALLOW_SIGNAL_SELL)
    target_controls = st.columns(3)
    take_profit = target_controls[0].number_input("Take-Profit %", min_value=0.1, max_value=100.0, value=TAKE_PROFIT_PCT * 100, step=0.1)
    stop_loss = target_controls[1].number_input("Stop-Loss %", min_value=0.1, max_value=99.0, value=STOP_LOSS_PCT * 100, step=0.1)
    rsi_threshold = target_controls[2].number_input("RSI Buy Threshold", min_value=0.0, max_value=100.0, value=RSI_BUY_THRESHOLD, step=1.0)
    params = dict(slippage_bps=slippage, use_trend_filter=use_trend_filter,
                  allow_signal_sell=allow_signal_sell, take_profit_pct=take_profit / 100,
                  stop_loss_pct=stop_loss / 100, rsi_buy_threshold=rsi_threshold)
    if st.button("Run Portfolio Backtest"):
        try:
            from backtest import run_portfolio_backtest
            with st.spinner("Loading history and simulating portfolio…"):
                historical = historical_snapshot(days)
                if not any(not frame.empty for frame in historical.values()):
                    raise ValueError("No historical bars returned")
                result = run_portfolio_backtest(historical, **params)
            st.session_state['portfolio_backtest'] = dict(days=days, params=params.copy(), result=result)
        except Exception:
            st.error("Backtest unavailable. Check historical data access, connectivity, and valid price bars.")
    saved = st.session_state.get('portfolio_backtest')
    if isinstance(saved, dict):
        result, run_params = saved['result'], saved['params']
        st.caption(f"Displayed run: {saved['days']} days · {run_params['slippage_bps']:g} bps · "
                   f"EMA 200 filter: {'on' if run_params['use_trend_filter'] else 'off'} · "
                   f"RSI < {run_params['rsi_buy_threshold']:g} · TP {run_params['take_profit_pct']:.1%} / "
                   f"SL {run_params['stop_loss_pct']:.1%} · Early EMA exit: "
                   f"{'on' if run_params['allow_signal_sell'] else 'off'}. History cached for 15 minutes.")
        if saved['days'] != days or run_params != params:
            st.info("Settings changed. Run the backtest to update these results.")
        benchmark_label = result['benchmark_label']
        m = result['portfolio_metrics']
        labels = ['Portfolio Return %', f'{benchmark_label} Benchmark Return %', 'Sharpe Ratio', 'Max Drawdown %', 'Win Rate %', 'Total Trades']
        keys = ['total_return_pct', 'benchmark_return_pct', 'sharpe_ratio', 'max_drawdown_pct', 'win_rate_pct', 'total_trades']
        for column, label, key in zip(st.columns(6), labels, keys):
            column.metric(label, str(m[key]) if key == 'total_trades' else f'{m[key]:.2f}')
        chart = go.Figure()
        for name, curve in [('Portfolio Equity', result['equity_curve']), (f'{benchmark_label} Buy-and-Hold', result['benchmark_curve'])]:
            chart.add_trace(go.Scatter(x=curve.index, y=curve.values, name=name, mode='lines'))
        chart.update_layout(yaxis_title='Equity ($)', xaxis_title='Timestamp (UTC)', hovermode='x unified')
        st.plotly_chart(chart, width='stretch')
        left, right = st.columns(2)
        with left:
            st.markdown('**Exit reasons**')
            st.dataframe(result['exit_summary_df'], hide_index=True, width='stretch')
        with right:
            st.markdown('**Per-symbol attribution**')
            st.dataframe(result['per_symbol_df'], hide_index=True, width='stretch')
        with st.expander('Recent simulated trades'):
            st.dataframe(result['trades_df'].tail(100).iloc[::-1], hide_index=True, width='stretch')
        st.caption('Targets use entry fills; stops take priority when both targets are touched. Open positions stay marked to market. No commissions or gap-through fills; benchmark excludes slippage. Sharpe assumes 252 × 26 bars/year.')
