"""Read-only paper account cockpit; only schema initialization writes to SQLite."""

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
    from config import ALPACA_API_KEY, ALPACA_SECRET_KEY, WATCHLIST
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
    st.caption(f"Fetched {fetched_at} · Completed 15-minute bars · Five calendar days · UTC")
    columns = ["symbol", "current_price", "ema_9", "ema_21", "rsi_14", "signal"]
    st.dataframe(signals.reindex(columns=columns), hide_index=True, width="stretch")
    if "reason" in signals and signals["reason"].notna().any():
        st.info("Some symbols have fewer than 30 completed bars; their signal is HOLD and signal metrics are unavailable.")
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
    for name, column, color in [("Close", "close", "#64748b"), ("EMA 9", "EMA_9", "#06b6d4"), ("EMA 21", "EMA_21", "#f59e0b")]:
        price_chart.add_trace(go.Scatter(x=frame.index, y=frame[column], name=name,
                                        mode="lines", line={"color": color}))
    price_chart.update_layout(title=f"{symbol} · Close & EMA", yaxis_title="Price ($)",
                              xaxis_title="Timestamp (UTC)", hovermode="x unified", height=420)
    st.plotly_chart(price_chart, width="stretch")
    rsi_chart = go.Figure(go.Scatter(x=frame.index, y=frame["RSI_14"], name="RSI 14", mode="lines"))
    for level, label in [(70, "70 · Overbought"), (30, "30 · Oversold"), (45, "45 · Pullback")]:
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
