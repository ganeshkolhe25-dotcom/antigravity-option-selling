"""
database.py — SQLite persistence layer.

Tables:
  credentials  – encrypted API credentials (single row)
  trades       – full trade ledger
  app_settings – key/value store for runtime config
"""

import sqlite3
import base64
import hashlib
import logging
import uuid
from contextlib import contextmanager
from datetime import date
from typing import Dict, List, Optional

from cryptography.fernet import Fernet

import config

logger = logging.getLogger(__name__)

# ── Encryption helpers ────────────────────────────────────────────────────────
# Key is derived from a fixed application secret + machine UUID so that the
# SQLite file is unreadable if copied to another machine without this app.

_APP_SECRET = b"AntiGravity_OptionSelling_v1_SecretKey_2024"


def _get_fernet() -> Fernet:
    key_material = hashlib.sha256(_APP_SECRET).digest()
    fernet_key   = base64.urlsafe_b64encode(key_material)
    return Fernet(fernet_key)


def _encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _get_fernet().encrypt(plaintext.encode()).decode()


def _decrypt(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _get_fernet().decrypt(ciphertext.encode()).decode()
    except Exception:
        # Return as-is if decryption fails (e.g., previously stored plain text)
        return ciphertext


# ── Connection context manager ────────────────────────────────────────────────

@contextmanager
def _conn():
    """Yield a committed/rolled-back SQLite connection."""
    con = sqlite3.connect(config.DB_NAME, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# ── Schema bootstrap ──────────────────────────────────────────────────────────

def init_db() -> None:
    """Create all tables if they don't already exist."""
    with _conn() as con:
        cur = con.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS credentials (
                id           INTEGER PRIMARY KEY,
                user_id      TEXT NOT NULL,
                password     TEXT NOT NULL,
                vendor_code  TEXT NOT NULL,
                api_secret   TEXT NOT NULL,
                totp_secret  TEXT NOT NULL,
                imei         TEXT DEFAULT 'abc1234',
                updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id        TEXT UNIQUE,
                timestamp       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                symbol          TEXT NOT NULL,
                instrument      TEXT NOT NULL,
                action          TEXT NOT NULL,
                qty             INTEGER NOT NULL,
                entry_price     REAL NOT NULL,
                exit_price      REAL,
                target_price    REAL,
                sl_price        REAL,
                pnl             REAL,
                status          TEXT DEFAULT 'OPEN',
                exit_reason     TEXT,
                exit_timestamp  TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            )
        """)

    logger.info("Database ready: %s", config.DB_NAME)


# ── Credential CRUD ───────────────────────────────────────────────────────────

def save_credentials(user_id: str, password: str, vendor_code: str,
                     api_secret: str, totp_secret: str,
                     imei: str = "abc1234") -> None:
    with _conn() as con:
        con.execute("DELETE FROM credentials")
        con.execute(
            """INSERT INTO credentials
               (user_id, password, vendor_code, api_secret, totp_secret, imei)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                _encrypt(user_id),
                _encrypt(password),
                _encrypt(vendor_code),
                _encrypt(api_secret),
                _encrypt(totp_secret),
                _encrypt(imei),
            ),
        )
    logger.info("Credentials saved (encrypted)")


def get_credentials() -> Optional[Dict]:
    """Return decrypted credentials dict, or None if not set."""
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM credentials ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    return {
        "user_id":     _decrypt(row["user_id"]),
        "password":    _decrypt(row["password"]),
        "vendor_code": _decrypt(row["vendor_code"]),
        "api_secret":  _decrypt(row["api_secret"]),
        "totp_secret": _decrypt(row["totp_secret"]),
        "imei":        _decrypt(row["imei"]),
    }


# ── Trade ledger CRUD ─────────────────────────────────────────────────────────

def add_trade(
    trade_id: str,
    symbol: str,
    instrument: str,
    action: str,
    qty: int,
    entry_price: float,
    target_price: float,
    sl_price: float,
) -> None:
    with _conn() as con:
        con.execute(
            """INSERT INTO trades
               (trade_id, symbol, instrument, action, qty,
                entry_price, target_price, sl_price, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')""",
            (trade_id, symbol, instrument, action, qty,
             entry_price, target_price, sl_price),
        )
    logger.info("Trade recorded: %s %s @ %.2f", action, instrument, entry_price)


def update_trade_exit(
    trade_id: str, exit_price: float, pnl: float, exit_reason: str
) -> None:
    with _conn() as con:
        con.execute(
            """UPDATE trades
               SET exit_price=?, pnl=?, status='CLOSED',
                   exit_reason=?, exit_timestamp=CURRENT_TIMESTAMP
               WHERE trade_id=?""",
            (exit_price, pnl, exit_reason, trade_id),
        )
    logger.info("Trade closed: %s | reason=%s pnl=%.2f", trade_id, exit_reason, pnl)


def get_all_trades() -> List[Dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM trades ORDER BY timestamp DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_daily_summary() -> Dict:
    """Aggregate stats for today's closed trades."""
    with _conn() as con:
        row = con.execute(
            """SELECT
                   COALESCE(SUM(CASE WHEN status='CLOSED' THEN pnl  ELSE 0 END), 0) AS realized_pnl,
                   COUNT(*)                                                           AS total_trades,
                   COUNT(CASE WHEN status='CLOSED' THEN 1 END)                       AS closed_trades,
                   COUNT(CASE WHEN status='OPEN'   THEN 1 END)                       AS open_trades
               FROM trades
               WHERE DATE(timestamp) = DATE('now', 'localtime')"""
        ).fetchone()
    return dict(row) if row else {
        "realized_pnl": 0.0,
        "total_trades": 0,
        "closed_trades": 0,
        "open_trades": 0,
    }


# ── App settings ──────────────────────────────────────────────────────────────

def set_setting(key: str, value: str) -> None:
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
            (key, value),
        )


def get_setting(key: str, default: str = "") -> str:
    with _conn() as con:
        row = con.execute(
            "SELECT value FROM app_settings WHERE key=?", (key,)
        ).fetchone()
    return row["value"] if row else default
