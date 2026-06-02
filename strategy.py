"""
strategy.py — Core strategy engine.

Two background daemon threads:
  CandleMonitor  – runs every 60 s, fetches 1-min OHLC, detects colour-change
                   signals, and triggers breakout entries.
  PositionMonitor – runs every 1 s, polls option LTP, fires Target/SL exits.

Colour-change signal logic
──────────────────────────
  Scan the completed candle list (oldest → newest) for the most recent
  transition where candle[i-1].colour ≠ candle[i].colour.
    • Candle A = last candle of the OLD colour
    • Candle B = first candle of the NEW colour
    • Signal HIGH = max(A.high, B.high)
    • Signal LOW  = min(A.low,  B.low)

  A SUBSEQUENT candle (after Candle B) breaking:
    above Signal HIGH → sell ATM PE (upside breakout, market will rally)
    below Signal LOW  → sell ATM CE (downside breakout, market will fall)
"""

import threading
import time
import uuid
import logging
from datetime import datetime
from typing import List, Optional, Tuple, Dict

import config
import database as db
from shoonya_wrapper import ShoonyaWrapper
from state import AppState, Position, InstrumentState, get_state

logger = logging.getLogger(__name__)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_candle_time(raw: str) -> Optional[datetime]:
    """Parse Shoonya candle time string: '31-01-2024 09:16:00'."""
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%b-%Y %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _is_trading_window() -> bool:
    """True if current time is within the strategy execution window."""
    now = datetime.now()
    if now.weekday() >= 5:                      # Saturday / Sunday
        return False
    start = now.replace(
        hour=config.STRATEGY_START_HOUR,
        minute=config.STRATEGY_START_MINUTE,
        second=0, microsecond=0,
    )
    end = now.replace(
        hour=config.MARKET_CLOSE_HOUR,
        minute=config.MARKET_CLOSE_MINUTE,
        second=0, microsecond=0,
    )
    return start <= now <= end


def _filter_to_market_candles(candles: List[Dict]) -> List[Dict]:
    """Keep only candles from 09:16 onward (skip the opening reference candle)."""
    result = []
    for c in candles:
        t = _parse_candle_time(c.get("time", ""))
        if t is None:
            continue
        threshold = t.replace(
            hour=config.STRATEGY_START_HOUR,
            minute=config.STRATEGY_START_MINUTE,
            second=0, microsecond=0,
        )
        if t >= threshold:
            result.append(c)
    return result


# ── Signal detection ──────────────────────────────────────────────────────────

def detect_colour_change(
    candles: List[Dict],
) -> Optional[Tuple[Dict, Dict]]:
    """
    Find the most recent colour-change pair (Candle A, Candle B).

    Iterates from newest to oldest so the *most recent* transition is found
    first.  Returns (candle_A, candle_B) or None if no change found.
    """
    for i in range(len(candles) - 1, 0, -1):
        b = candles[i]
        a = candles[i - 1]
        if a["color"] != b["color"]:
            return a, b
    return None


# ── Strategy engine ───────────────────────────────────────────────────────────

class StrategyEngine:
    """Manages the two background threads that drive the strategy."""

    def __init__(self, api: ShoonyaWrapper) -> None:
        self._api          = api
        self._state        = get_state()
        self._stop         = threading.Event()
        self._candle_thr:  Optional[threading.Thread] = None
        self._position_thr: Optional[threading.Thread] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._state.is_running:
            return

        self._stop.clear()
        self._state.is_running = True

        self._candle_thr = threading.Thread(
            target=self._candle_loop, name="CandleMonitor", daemon=True
        )
        self._position_thr = threading.Thread(
            target=self._position_loop, name="PositionMonitor", daemon=True
        )
        self._candle_thr.start()
        self._position_thr.start()
        self._state.log("Strategy engine STARTED")
        self._api.start_websocket(
            on_tick=self._on_tick,
            on_open=self._on_ws_open,
            on_close=lambda: self._state.log("WebSocket disconnected", "WARNING"),
            on_error=lambda e: self._state.log(f"WebSocket error: {e}", "ERROR"),
        )

    def stop(self) -> None:
        self._stop.set()
        self._api.stop_websocket()
        self._state.is_running = False
        for thr in (self._candle_thr, self._position_thr):
            if thr and thr.is_alive():
                thr.join(timeout=5)
        self._state.log("Strategy engine STOPPED")

    # ── WebSocket callbacks ───────────────────────────────────────────────────

    def _on_tick(self, tick: Dict) -> None:
        """WebSocket tick callback — fires in the WS daemon thread."""
        if tick.get("t") not in ("tk", "tf"):
            return
        token = tick.get("tk", "")
        lp    = tick.get("lp")
        if not token or lp is None:
            return
        try:
            self._state.update_ltp_by_token(
                tick.get("e", config.NFO_EXCHANGE), token, float(lp)
            )
        except (TypeError, ValueError):
            pass

    def _on_ws_open(self) -> None:
        """Re-subscribe all active positions after WS connects / reconnects."""
        self._state.log("WebSocket connected — live LTP feed active")
        for pos in self._state.get_positions():
            if pos.is_active:
                self._api.subscribe_token(config.NFO_EXCHANGE, pos.token)

    # ── Candle monitor loop (every 60 s) ──────────────────────────────────────

    def _candle_loop(self) -> None:
        self._state.log("CandleMonitor thread started")

        while not self._stop.is_set():
            try:
                if _is_trading_window():
                    for name, token in [
                        ("NIFTY",     config.NIFTY_INDEX_TOKEN),
                        ("BANKNIFTY", config.BANKNIFTY_INDEX_TOKEN),
                    ]:
                        self._process_instrument(name, token)
                else:
                    self._state.log("Outside trading window – standby")

            except Exception as exc:
                self._state.log(f"CandleMonitor error: {exc}", "ERROR")

            # Sleep 60 s but remain responsive to stop signal
            for _ in range(config.CANDLE_POLL_SECONDS):
                if self._stop.is_set():
                    break
                time.sleep(1)

    def _process_instrument(self, name: str, token: str) -> None:
        inst = self._state.get_instrument(name)

        # Skip instruments already in a position
        if inst.has_position:
            return

        candles = self._api.get_candles(
            exchange=config.NSE_EXCHANGE, token=token, interval_minutes=1
        )
        if not candles:
            self._state.log(f"{name}: No candle data received", "WARNING")
            return

        candles = _filter_to_market_candles(candles)
        if len(candles) < 2:
            return

        self._state.set_candles(name, candles)

        # Detect (or refresh) the colour-change signal
        pair = detect_colour_change(candles)
        if pair:
            candle_a, candle_b = pair
            sig_high = max(candle_a["high"], candle_b["high"])
            sig_low  = min(candle_a["low"],  candle_b["low"])

            # Only update if the signal changed (new colour-change detected)
            if (
                inst.candle_b is None
                or inst.candle_b.get("time") != candle_b.get("time")
            ):
                self._state.set_signal(name, sig_high, sig_low, candle_a, candle_b)
                self._state.log(
                    f"{name}: New signal – {candle_a['color']}→{candle_b['color']} "
                    f"H={sig_high:.2f} L={sig_low:.2f}"
                )

        # Check breakout only if we have an active signal
        if inst.has_signal:
            self._check_breakout(name, token, inst, candles)

    def _check_breakout(
        self,
        name: str,
        token: str,
        inst: InstrumentState,
        candles: List[Dict],
    ) -> None:
        """
        Look at all candles strictly AFTER Candle B for a breakout of the
        signal high/low.  We act on the first such candle.
        """
        sig_b_time = inst.candle_b.get("time", "") if inst.candle_b else ""

        post_signal = [
            c for c in candles
            if c.get("time", "") > sig_b_time
        ]

        for candle in post_signal:
            if candle["high"] > inst.signal_high:
                self._state.log(
                    f"{name}: UPSIDE BREAKOUT  candle_H={candle['high']:.2f} "
                    f"> sig_H={inst.signal_high:.2f}"
                )
                self._enter_trade(name, token, "UPSIDE")
                break
            if candle["low"] < inst.signal_low:
                self._state.log(
                    f"{name}: DOWNSIDE BREAKOUT  candle_L={candle['low']:.2f} "
                    f"< sig_L={inst.signal_low:.2f}"
                )
                self._enter_trade(name, token, "DOWNSIDE")
                break

    # ── Trade entry ───────────────────────────────────────────────────────────

    def _enter_trade(self, name: str, index_token: str, direction: str) -> None:
        inst = self._state.get_instrument(name)
        if inst.has_position:
            return

        # Get current spot price of the index
        spot = self._api.get_ltp(exchange=config.NSE_EXCHANGE, token=index_token)
        if not spot:
            self._state.log(f"{name}: Cannot fetch spot price – aborting entry", "ERROR")
            return

        # Upside breakout → sell PE (collect premium, expect market to keep rising)
        # Downside breakout → sell CE
        opt_type = "PE" if direction == "UPSIDE" else "CE"
        atm      = ShoonyaWrapper.get_atm_strike(spot, name)

        self._state.log(
            f"{name}: Entering {opt_type} short – spot={spot:.2f} ATM={atm}"
        )

        # Resolve option token from NFO scrip search
        result = self._api.get_option_token(
            instrument=name, strike=atm, option_type=opt_type
        )
        if not result:
            self._state.log(
                f"{name}: Option token not found for {name}{atm}{opt_type}", "ERROR"
            )
            return

        opt_token, trading_symbol = result

        # Get option premium (LTP)
        opt_ltp = self._api.get_ltp(exchange=config.NFO_EXCHANGE, token=opt_token)
        if not opt_ltp or opt_ltp <= 0:
            self._state.log(f"{name}: Option LTP unavailable – aborting", "ERROR")
            return

        lot = config.NIFTY_LOT_SIZE if name == "NIFTY" else config.BANKNIFTY_LOT_SIZE

        # Place SELL order
        order = self._api.place_sell_order(
            exchange=config.NFO_EXCHANGE,
            trading_symbol=trading_symbol,
            qty=lot,
        )
        if not order:
            self._state.log(f"{name}: SELL order rejected!", "ERROR")
            return

        target = round(opt_ltp * (1 - config.TARGET_PCT / 100), 2)
        sl     = round(opt_ltp * (1 + config.SL_PCT     / 100), 2)

        trade_id = uuid.uuid4().hex[:10].upper()

        position = Position(
            trade_id=trade_id,
            instrument=name,
            symbol=trading_symbol,
            token=opt_token,
            option_type=opt_type,
            qty=lot,
            entry_price=opt_ltp,
            target_price=target,
            sl_price=sl,
            current_ltp=opt_ltp,
        )
        self._state.add_position(position)
        inst.has_position = True
        self._state.register_token(config.NFO_EXCHANGE, opt_token, trade_id)
        self._api.subscribe_token(config.NFO_EXCHANGE, opt_token)

        db.add_trade(
            trade_id=trade_id,
            symbol=name,
            instrument=trading_symbol,
            action=f"SELL_{opt_type}",
            qty=lot,
            entry_price=opt_ltp,
            target_price=target,
            sl_price=sl,
        )

        self._state.log(
            f"{name}: ✓ SHORT {opt_type} {trading_symbol} "
            f"entry={opt_ltp:.2f}  target={target:.2f}  SL={sl:.2f}"
        )

    # ── Position monitor loop (every 1 s) ─────────────────────────────────────

    def _position_loop(self) -> None:
        self._state.log("PositionMonitor thread started")

        while not self._stop.is_set():
            try:
                positions = self._state.get_positions()

                for pos in positions:
                    if not pos.is_active:
                        continue
                    self._poll_position(pos)

                # Refresh daily PnL from DB once per cycle
                summary = db.get_daily_summary()
                self._state.daily_pnl = summary.get("realized_pnl", 0.0)

            except Exception as exc:
                self._state.log(f"PositionMonitor error: {exc}", "ERROR")

            time.sleep(config.POSITION_POLL_SECONDS)

    def _poll_position(self, pos: Position) -> None:
        ltp = pos.current_ltp
        if ltp <= 0:
            # WebSocket hasn't delivered a tick yet — fall back to REST once
            ltp = self._api.get_ltp(exchange=config.NFO_EXCHANGE, token=pos.token)
            if ltp is None:
                return
            self._state.update_ltp(pos.trade_id, ltp)

        if ltp <= pos.target_price:
            self._state.log(
                f"{pos.instrument}: TARGET HIT – {pos.symbol} "
                f"entry={pos.entry_price:.2f} ltp={ltp:.2f} target={pos.target_price:.2f}"
            )
            self._exit_trade(pos, ltp, "TARGET")

        elif ltp >= pos.sl_price:
            self._state.log(
                f"{pos.instrument}: STOP-LOSS HIT – {pos.symbol} "
                f"entry={pos.entry_price:.2f} ltp={ltp:.2f} SL={pos.sl_price:.2f}",
                "WARNING",
            )
            self._exit_trade(pos, ltp, "SL")

    # ── Trade exit ────────────────────────────────────────────────────────────

    def _exit_trade(self, pos: Position, exit_price: float, reason: str) -> None:
        # Prevent re-entry into the exit logic if already processing
        if not pos.is_active:
            return
        pos.is_active = False
        self._api.unsubscribe_token(config.NFO_EXCHANGE, pos.token)
        self._state.unregister_token(config.NFO_EXCHANGE, pos.token)

        order = self._api.place_buy_order(
            exchange=config.NFO_EXCHANGE,
            trading_symbol=pos.symbol,
            qty=pos.qty,
        )
        if not order:
            self._state.log(
                f"EXIT order FAILED for {pos.symbol} – manual intervention required!",
                "ERROR",
            )
            pos.is_active = True   # revert so we retry next cycle
            return

        # For short position: profit when exit < entry
        pnl = (pos.entry_price - exit_price) * pos.qty

        db.update_trade_exit(
            trade_id=pos.trade_id,
            exit_price=exit_price,
            pnl=pnl,
            exit_reason=reason,
        )

        self._state.remove_position(pos.trade_id)
        self._state.clear_signal(pos.instrument)

        self._state.log(
            f"{pos.instrument}: ✓ EXIT [{reason}] {pos.symbol} "
            f"exit={exit_price:.2f}  PnL={pnl:+.2f}"
        )
