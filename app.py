# -*- coding: utf-8 -*-
"""
app.py — Streamlit UI for the AntiGravity Option Selling Engine.

Pages
─────
  1. Connection     – enter / save / test Shoonya API credentials
  2. Live Dashboard – signal levels, active positions, live PnL stream
  3. Trading Ledger – historical trades table + cumulative PnL chart

Run with:
    streamlit run app.py
"""

import time
import logging
from datetime import datetime
from typing import Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import config
import database as db
from shoonya_wrapper import ShoonyaWrapper
from strategy import StrategyEngine
from state import get_state, AppState

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(name)-18s  %(levelname)-7s  %(message)s",
    handlers=[
        logging.FileHandler("trading_app.log"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

# ── Streamlit page config (MUST be first st call) ─────────────────────────────
st.set_page_config(
    page_title=config.APP_TITLE,
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Bootstrap database ────────────────────────────────────────────────────────
db.init_db()

# ── Process-level singletons (survive Streamlit reruns) ───────────────────────
# These live at module scope so they persist across the lifetime of the
# Streamlit server process, even as individual user sessions reload.
_api_singleton:    Optional[ShoonyaWrapper] = None
_engine_singleton: Optional[StrategyEngine] = None


def _get_api() -> Optional[ShoonyaWrapper]:
    return _api_singleton


def _set_api(api: Optional[ShoonyaWrapper]) -> None:
    global _api_singleton
    _api_singleton = api


def _get_engine() -> Optional[StrategyEngine]:
    return _engine_singleton


def _set_engine(engine: Optional[StrategyEngine]) -> None:
    global _engine_singleton
    _engine_singleton = engine


# ── Custom CSS ────────────────────────────────────────────────────────────────
_CSS = """
<style>
/* Sidebar dark strip */
section[data-testid="stSidebar"] > div {
    background: #0d1117;
    border-right: 1px solid #30363d;
}
/* Metric cards */
div[data-testid="metric-container"] {
    background: #161b22;
    border-radius: 8px;
    padding: 12px 16px;
    border: 1px solid #30363d;
}
/* Positive PnL flash */
.pnl-positive { color: #3fb950; font-weight: 700; }
/* Negative PnL flash */
.pnl-negative { color: #f85149; font-weight: 700; }
/* Log container */
.log-box {
    background: #0d1117;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 10px;
    font-family: monospace;
    font-size: 12px;
    max-height: 220px;
    overflow-y: auto;
}
</style>
"""


# ════════════════════════════════════════════════════════════════════════════
# PAGE 1 — CONNECTION
# ════════════════════════════════════════════════════════════════════════════

def page_connection(state: AppState) -> None:
    st.title("🔗 API Connection")

    # Status banner
    col_s, _ = st.columns([2, 6])
    with col_s:
        if state.is_connected:
            st.success("● CONNECTED", icon="✅")
        else:
            st.error("● DISCONNECTED", icon="❌")

    st.divider()

    # Load saved credentials to pre-fill the form
    saved = db.get_credentials() or {}

    with st.form("credentials_form", clear_on_submit=False):
        st.subheader("Shoonya (Finvasia) API Credentials")

        col1, col2 = st.columns(2)
        with col1:
            user_id = st.text_input(
                "User ID *",
                value=saved.get("user_id", ""),
                placeholder="e.g. FA12345",
            )
            password = st.text_input(
                "Password *",
                type="password",
                value=saved.get("password", ""),
                placeholder="Account login password",
            )
            vendor_code = st.text_input(
                "Vendor Code *",
                value=saved.get("vendor_code", ""),
                placeholder="Provided by Finvasia",
            )

        with col2:
            api_secret = st.text_input(
                "API Secret *",
                type="password",
                value=saved.get("api_secret", ""),
                placeholder="API key secret",
            )
            totp_secret = st.text_input(
                "TOTP Secret *",
                type="password",
                value=saved.get("totp_secret", ""),
                placeholder="Base32 secret from authenticator app",
            )
            imei = st.text_input(
                "IMEI / Device ID",
                value=saved.get("imei", "abc1234"),
                placeholder="Optional – leave default",
            )

        col_a, col_b, col_c = st.columns(3)
        with col_a:
            save_btn = st.form_submit_button(
                "💾  Save Credentials", use_container_width=True
            )
        with col_b:
            connect_btn = st.form_submit_button(
                "⚡  Connect", use_container_width=True, type="primary"
            )
        with col_c:
            disconnect_btn = st.form_submit_button(
                "🔌  Disconnect", use_container_width=True
            )

        # ── Form logic ────────────────────────────────────────────────────────
        required = [user_id, password, vendor_code, api_secret, totp_secret]

        if (save_btn or connect_btn) and not all(required):
            st.error("All fields marked * are required.")

        elif save_btn and all(required):
            db.save_credentials(user_id, password, vendor_code, api_secret, totp_secret, imei)
            st.success("Credentials saved (encrypted).")

        elif connect_btn and all(required):
            db.save_credentials(user_id, password, vendor_code, api_secret, totp_secret, imei)

            with st.spinner("Authenticating with Shoonya API …"):
                api = ShoonyaWrapper()
                ok, msg = api.login(
                    user_id=user_id,
                    password=password,
                    vendor_code=vendor_code,
                    api_secret=api_secret,
                    totp_secret=totp_secret,
                    imei=imei,
                )

            if ok:
                _set_api(api)
                _set_engine(StrategyEngine(api))
                state.is_connected = True
                state.log(f"API connected — user={user_id}")
                st.success(f"✓ {msg}")
            else:
                state.is_connected = False
                st.error(f"✗ {msg}")

        elif disconnect_btn:
            engine = _get_engine()
            if engine and state.is_running:
                engine.stop()

            api = _get_api()
            if api:
                api.logout()

            _set_api(None)
            _set_engine(None)
            state.is_connected = False
            state.is_running   = False
            state.log("API disconnected")
            st.warning("Disconnected.")

    # ── Help expander ─────────────────────────────────────────────────────────
    with st.expander("📖  Where to find these credentials"):
        st.markdown("""
**Step-by-step**

1. Log in to [Shoonya / Finvasia](https://shoonya.finvasia.com).
2. Navigate to **Settings → API** and generate your API key.
   You'll receive a **Vendor Code** and **API Secret**.
3. Enable TOTP on your account and scan the QR code with
   **Google Authenticator** or **Authy**.
   Copy the underlying **Base32 secret** (shown once during setup).
4. Your **User ID** is your Finvasia client code (e.g. `FA12345`).
5. **Password** is your regular login password — it is hashed
   (SHA-256) before being sent to the API.

> ⚠ Never share these credentials.  They are stored encrypted
> in the local SQLite database.
""")


# ════════════════════════════════════════════════════════════════════════════
# PAGE 2 — LIVE DASHBOARD
# ════════════════════════════════════════════════════════════════════════════

def page_dashboard(state: AppState) -> None:
    st.title("📊 Live Trading Dashboard")

    if not state.is_connected:
        st.warning("Not connected. Go to **Connection** and authenticate first.")
        return

    engine = _get_engine()

    # ── Engine controls ───────────────────────────────────────────────────────
    ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([1, 1, 4])
    with ctrl_col1:
        if not state.is_running:
            if st.button("▶  Start Engine", type="primary", use_container_width=True):
                if engine:
                    engine.start()
                st.rerun()
        else:
            st.success("Engine: RUNNING")
    with ctrl_col2:
        if state.is_running:
            if st.button("⏹  Stop Engine", use_container_width=True):
                if engine:
                    engine.stop()
                st.rerun()
    with ctrl_col3:
        st.caption(f"Last refresh: {datetime.now().strftime('%H:%M:%S')}")

    st.divider()

    # ── PnL summary row ───────────────────────────────────────────────────────
    unrealized  = state.total_unrealized_pnl()
    realized    = state.daily_pnl
    positions   = state.get_positions()
    daily_stats = db.get_daily_summary()

    kpi1, kpi2, kpi3, kpi4 = st.columns(4)
    kpi1.metric(
        "Unrealized PnL",
        f"₹ {unrealized:+,.2f}",
        delta=f"{unrealized:+,.2f}",
        delta_color="normal",
    )
    kpi2.metric(
        "Realized PnL (today)",
        f"₹ {realized:+,.2f}",
        delta=f"{realized:+,.2f}",
        delta_color="normal",
    )
    kpi3.metric("Open Positions", len(positions))
    kpi4.metric(
        "Trades today",
        f"{daily_stats.get('closed_trades', 0)} closed / "
        f"{daily_stats.get('total_trades', 0)} total",
    )

    st.divider()

    # ── Signal level panels ───────────────────────────────────────────────────
    st.subheader("Signal Levels")
    panel_nifty, panel_bnf = st.columns(2)

    for panel, iname in [(panel_nifty, "NIFTY"), (panel_bnf, "BANKNIFTY")]:
        with panel:
            inst = state.get_instrument(iname)
            with st.container(border=True):
                header_col, badge_col = st.columns([3, 1])
                with header_col:
                    st.markdown(f"### {iname}")
                with badge_col:
                    if inst.has_position:
                        st.error("IN POSITION")
                    elif inst.has_signal:
                        st.warning("SIGNAL ACTIVE")
                    else:
                        st.info("MONITORING")

                if inst.has_signal and inst.signal_high is not None:
                    hcol, lcol = st.columns(2)
                    hcol.metric("Signal HIGH 🔴", f"{inst.signal_high:.2f}")
                    lcol.metric("Signal LOW  🟢", f"{inst.signal_low:.2f}")

                    if inst.candle_a and inst.candle_b:
                        st.caption(
                            f"Candle A: {inst.candle_a.get('time','')} "
                            f"({inst.candle_a.get('color','')})"
                            f"  →  "
                            f"Candle B: {inst.candle_b.get('time','')} "
                            f"({inst.candle_b.get('color','')})"
                        )
                else:
                    st.info("Waiting for colour-change signal …")

                # Recent candles mini-table
                if inst.candles:
                    recent = inst.candles[-6:]
                    cdf = pd.DataFrame(recent)[["time", "open", "high", "low", "close", "color"]]
                    cdf.columns = ["Time", "O", "H", "L", "C", "Colour"]

                    def _row_bg(row):
                        bg = "#1a3a1a" if row["Colour"] == "GREEN" else "#3a1a1a"
                        return [f"background-color:{bg}"] * len(row)

                    st.dataframe(
                        cdf.style.apply(_row_bg, axis=1),
                        hide_index=True,
                        use_container_width=True,
                    )

    # ── Active positions table ────────────────────────────────────────────────
    st.divider()
    st.subheader("Active Positions")

    if positions:
        rows = []
        for p in positions:
            chg_pct = ((p.current_ltp - p.entry_price) / p.entry_price * 100)
            rows.append({
                "Instrument": p.instrument,
                "Symbol":     p.symbol,
                "Type":       p.option_type,
                "Qty":        p.qty,
                "Entry ₹":   f"{p.entry_price:.2f}",
                "LTP ₹":     f"{p.current_ltp:.2f}",
                "Chg %":     f"{chg_pct:+.2f}%",
                "Target ₹":  f"{p.target_price:.2f}",
                "SL ₹":      f"{p.sl_price:.2f}",
                "P&L ₹":     f"{p.unrealized_pnl:+.2f}",
            })

        pos_df = pd.DataFrame(rows)

        def _pnl_colour(row):
            pnl = float(row["P&L ₹"].replace(",", ""))
            bg  = "#1a3a1a" if pnl >= 0 else "#3a1a1a"
            return [""] * (len(row) - 1) + [f"background-color:{bg}"]

        st.dataframe(
            pos_df.style.apply(_pnl_colour, axis=1),
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("No active positions.")

    # ── Activity log ──────────────────────────────────────────────────────────
    st.divider()
    st.subheader("Activity Log")

    log_entries = state.get_log(last_n=25)
    log_html    = ""
    for entry in reversed(log_entries):
        colour = (
            "#f85149" if entry.level == "ERROR"
            else "#d29922" if entry.level == "WARNING"
            else "#8b949e"
        )
        log_html += (
            f'<div style="color:{colour};font-size:12px;font-family:monospace;">'
            f"{entry}</div>"
        )

    st.markdown(
        f'<div class="log-box">{log_html}</div>',
        unsafe_allow_html=True,
    )

    # ── Auto-refresh while running ────────────────────────────────────────────
    if state.is_running:
        time.sleep(1)
        st.rerun()


# ════════════════════════════════════════════════════════════════════════════
# PAGE 3 — TRADING LEDGER
# ════════════════════════════════════════════════════════════════════════════

def page_ledger() -> None:
    st.title("📒 Trading Ledger")

    summary = db.get_daily_summary()

    kpi1, kpi2, kpi3 = st.columns(3)
    kpi1.metric(
        "Realized PnL (today)",
        f"₹ {summary.get('realized_pnl', 0):+,.2f}",
        delta_color="normal",
    )
    kpi2.metric("Total Trades (today)", summary.get("total_trades", 0))
    kpi3.metric("Closed Trades (today)", summary.get("closed_trades", 0))

    st.divider()

    # ── Filters ───────────────────────────────────────────────────────────────
    f1, f2, f3 = st.columns([1.5, 1.5, 3])
    with f1:
        flt_status = st.selectbox("Status", ["All", "OPEN", "CLOSED"])
    with f2:
        flt_instr = st.selectbox("Instrument", ["All", "NIFTY", "BANKNIFTY"])
    with f3:
        if st.button("🔄  Refresh", use_container_width=False):
            st.rerun()

    # ── Fetch + filter ────────────────────────────────────────────────────────
    trades = db.get_all_trades()
    if not trades:
        st.info("No trades recorded yet. Start the strategy engine to begin.")
        return

    df = pd.DataFrame(trades)

    if flt_status != "All":
        df = df[df["status"] == flt_status]
    if flt_instr != "All":
        df = df[df["symbol"] == flt_instr]

    if df.empty:
        st.info("No trades match the selected filters.")
        return

    # ── Display columns ───────────────────────────────────────────────────────
    show_cols = [
        "trade_id", "timestamp", "symbol", "instrument", "action",
        "qty", "entry_price", "exit_price", "target_price", "sl_price",
        "pnl", "status", "exit_reason",
    ]
    show_cols = [c for c in show_cols if c in df.columns]
    display   = df[show_cols].copy()

    rename = {
        "trade_id": "ID", "timestamp": "Entry Time", "symbol": "Index",
        "instrument": "Symbol", "action": "Action", "qty": "Qty",
        "entry_price": "Entry ₹", "exit_price": "Exit ₹",
        "target_price": "Target ₹", "sl_price": "SL ₹",
        "pnl": "PnL ₹", "status": "Status", "exit_reason": "Reason",
    }
    display.rename(columns=rename, inplace=True)

    for col in ("Entry ₹", "Exit ₹", "Target ₹", "SL ₹", "PnL ₹"):
        if col in display.columns:
            display[col] = display[col].apply(
                lambda x: f"{x:.2f}" if pd.notna(x) else "–"
            )

    def _row_style(row):
        status = row.get("Status", "")
        if status == "OPEN":
            return ["background-color:#1a2a3a"] * len(row)
        try:
            pnl = float(str(row.get("PnL ₹", "0")).replace(",", ""))
            bg  = "#1a3a1a" if pnl > 0 else "#3a1a1a" if pnl < 0 else ""
            return [f"background-color:{bg}"] * len(row)
        except (ValueError, TypeError):
            return [""] * len(row)

    st.dataframe(
        display.style.apply(_row_style, axis=1),
        use_container_width=True,
        hide_index=True,
        height=400,
    )

    # ── Export ────────────────────────────────────────────────────────────────
    st.download_button(
        "⬇  Export CSV",
        data=df.to_csv(index=False),
        file_name=f"trades_{datetime.now().strftime('%Y%m%d')}.csv",
        mime="text/csv",
    )

    # ── Cumulative PnL chart ──────────────────────────────────────────────────
    closed = df[df["status"] == "CLOSED"].copy()
    if not closed.empty and "pnl" in closed.columns:
        closed["timestamp"] = pd.to_datetime(closed["timestamp"])
        closed = closed.sort_values("timestamp")
        closed["cum_pnl"] = closed["pnl"].cumsum()

        final_pnl = closed["cum_pnl"].iloc[-1]
        line_col  = "#3fb950" if final_pnl >= 0 else "#f85149"

        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=closed["timestamp"],
            y=closed["cum_pnl"],
            mode="lines+markers",
            name="Cumulative PnL",
            line=dict(color=line_col, width=2),
            marker=dict(size=6),
            fill="tozeroy",
            fillcolor=line_col.replace(")", ",0.15)").replace("rgb", "rgba") if "rgb" in line_col else line_col + "33",
        ))
        fig.add_hline(y=0, line_dash="dot", line_color="#8b949e")
        fig.update_layout(
            title="Cumulative Realized PnL",
            xaxis_title="Time",
            yaxis_title="PnL (₹)",
            paper_bgcolor="#0d1117",
            plot_bgcolor="#161b22",
            font=dict(color="#c9d1d9"),
            height=320,
            margin=dict(l=0, r=0, t=40, b=0),
        )
        st.plotly_chart(fig, use_container_width=True)


# ════════════════════════════════════════════════════════════════════════════
# MAIN ENTRY POINT
# ════════════════════════════════════════════════════════════════════════════

def main() -> None:
    st.markdown(_CSS, unsafe_allow_html=True)

    state = get_state()

    # ── Sidebar ───────────────────────────────────────────────────────────────
    with st.sidebar:
        st.markdown(
            f"<h2 style='color:#3fb950;margin-bottom:0'>AntiGravity</h2>"
            f"<p style='color:#8b949e;margin-top:0'>Option Selling Engine v{config.APP_VERSION}</p>",
            unsafe_allow_html=True,
        )
        st.divider()

        if state.is_connected:
            st.success("API Connected")
        else:
            st.error("API Disconnected")

        if state.is_running:
            st.info("⚙ Engine Running")
        else:
            st.caption("Engine Stopped")

        st.divider()

        page = st.radio(
            "Navigation",
            ["🔗 Connection", "📊 Live Dashboard", "📒 Trading Ledger"],
        )

        st.divider()
        st.caption(f"Today: {datetime.now().strftime('%d %b %Y')}")
        st.caption("Risk: TARGET=25%  SL=20%")

    # ── Route ─────────────────────────────────────────────────────────────────
    if page == "🔗 Connection":
        page_connection(state)
    elif page == "📊 Live Dashboard":
        page_dashboard(state)
    elif page == "📒 Trading Ledger":
        page_ledger()


if __name__ == "__main__":
    main()
