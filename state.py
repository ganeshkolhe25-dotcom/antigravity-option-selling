"""
state.py — Thread-safe singleton that all components read/write.

Both the Streamlit UI (main thread) and the background strategy threads
share this object.  Every public method acquires the internal RLock so
callers never need to manage locking themselves.
"""

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class Position:
    """Represents one open short-option trade."""
    trade_id:      str
    instrument:    str           # "NIFTY" | "BANKNIFTY"
    symbol:        str           # full NFO trading symbol
    token:         str           # NFO scrip token
    option_type:   str           # "CE" | "PE"
    qty:           int
    entry_price:   float
    target_price:  float         # 25 % below entry
    sl_price:      float         # 20 % above entry
    current_ltp:   float = 0.0
    unrealized_pnl: float = 0.0
    is_active:     bool = True


@dataclass
class InstrumentState:
    """Per-instrument signal and candle state."""
    name:           str
    index_token:    str
    candles:        List[Dict] = field(default_factory=list)
    signal_high:    Optional[float] = None
    signal_low:     Optional[float] = None
    candle_a:       Optional[Dict]  = None   # last candle of old colour
    candle_b:       Optional[Dict]  = None   # first candle of new colour
    has_signal:     bool = False
    has_position:   bool = False


@dataclass
class LogEntry:
    timestamp: str
    level:     str
    message:   str

    def __str__(self) -> str:
        return f"[{self.timestamp}] [{self.level}] {self.message}"


# ── Singleton AppState ────────────────────────────────────────────────────────

class AppState:
    """
    Module-level singleton shared by UI and strategy threads.

    Usage
    ─────
        from state import get_state
        state = get_state()
    """

    _instance   = None
    _class_lock = threading.Lock()

    # ── Construction (singleton) ──────────────────────────────────────────────

    def __new__(cls):
        if cls._instance is None:
            with cls._class_lock:
                if cls._instance is None:
                    obj = super().__new__(cls)
                    object.__setattr__(obj, "_lock", threading.RLock())
                    object.__setattr__(obj, "_ready", False)
                    cls._instance = obj
        return cls._instance

    def __init__(self) -> None:
        with self._lock:
            if self._ready:
                return
            self._init_fields()
            object.__setattr__(self, "_ready", True)

    def _init_fields(self) -> None:
        import config
        self.is_connected:  bool  = False
        self.is_running:    bool  = False
        self.daily_pnl:     float = 0.0
        self._log:          List[LogEntry] = []

        self.nifty = InstrumentState(
            name="NIFTY", index_token=config.NIFTY_INDEX_TOKEN
        )
        self.banknifty = InstrumentState(
            name="BANKNIFTY", index_token=config.BANKNIFTY_INDEX_TOKEN
        )
        self._positions: List[Position] = []
        self._token_map: Dict[str, str] = {}  # "NFO|55123" -> trade_id

    # ── Logging ───────────────────────────────────────────────────────────────

    def log(self, message: str, level: str = "INFO") -> None:
        entry = LogEntry(
            timestamp=datetime.now().strftime("%H:%M:%S"),
            level=level,
            message=message,
        )
        with self._lock:
            self._log.append(entry)
            if len(self._log) > 500:
                self._log = self._log[-300:]

        import logging
        lg = logging.getLogger("strategy")
        getattr(lg, level.lower(), lg.info)(message)

    def get_log(self, last_n: int = 30) -> List[LogEntry]:
        with self._lock:
            return list(self._log[-last_n:])

    # ── Positions ─────────────────────────────────────────────────────────────

    def add_position(self, pos: Position) -> None:
        with self._lock:
            self._positions.append(pos)

    def remove_position(self, trade_id: str) -> None:
        with self._lock:
            self._positions = [p for p in self._positions if p.trade_id != trade_id]

    def update_ltp(self, trade_id: str, ltp: float) -> None:
        with self._lock:
            for p in self._positions:
                if p.trade_id == trade_id:
                    p.current_ltp    = ltp
                    # Short position profit: premium falls → we gain
                    p.unrealized_pnl = (p.entry_price - ltp) * p.qty
                    break

    def get_positions(self) -> List[Position]:
        with self._lock:
            return list(self._positions)

    def total_unrealized_pnl(self) -> float:
        with self._lock:
            return sum(p.unrealized_pnl for p in self._positions)

    def register_token(self, exchange: str, token: str, trade_id: str) -> None:
        with self._lock:
            self._token_map[f"{exchange}|{token}"] = trade_id

    def unregister_token(self, exchange: str, token: str) -> None:
        with self._lock:
            self._token_map.pop(f"{exchange}|{token}", None)

    def update_ltp_by_token(self, exchange: str, token: str, ltp: float) -> None:
        with self._lock:
            trade_id = self._token_map.get(f"{exchange}|{token}")
        if trade_id:
            self.update_ltp(trade_id, ltp)

    # ── Instrument helpers ────────────────────────────────────────────────────

    def get_instrument(self, name: str) -> InstrumentState:
        """Return InstrumentState for 'NIFTY' or 'BANKNIFTY'."""
        return self.nifty if name.upper() == "NIFTY" else self.banknifty

    def set_candles(self, name: str, candles: List[Dict]) -> None:
        with self._lock:
            self.get_instrument(name).candles = candles

    def set_signal(
        self,
        name: str,
        high: float,
        low: float,
        candle_a: Dict,
        candle_b: Dict,
    ) -> None:
        with self._lock:
            inst            = self.get_instrument(name)
            inst.signal_high = high
            inst.signal_low  = low
            inst.candle_a    = candle_a
            inst.candle_b    = candle_b
            inst.has_signal  = True

    def clear_signal(self, name: str) -> None:
        with self._lock:
            inst             = self.get_instrument(name)
            inst.has_signal  = False
            inst.signal_high = None
            inst.signal_low  = None
            inst.candle_a    = None
            inst.candle_b    = None
            inst.has_position = False


# ── Module-level accessor ─────────────────────────────────────────────────────

_state: Optional[AppState] = None


def get_state() -> AppState:
    """Return the process-wide singleton AppState (thread-safe)."""
    global _state
    if _state is None:
        _state = AppState()
    return _state
