# -*- coding: utf-8 -*-
"""
shoonya_wrapper.py — Thin, error-tolerant wrapper around the Shoonya
(Finvasia) NorenRestApi.

Key design notes
────────────────
• Uses trade.shoonya.com (configured in config.SHOONYA_HOST) instead of the
  library's default api.shoonya.com.
• The library's NorenApi.login() always SHA-256s the password internally.
  Many Shoonya setups supply SHOONYA_PWD already as a SHA-256 hex string.
  _TradeShoonya.login() detects that case and sends the hash as-is so it
  is NOT double-hashed.
• Every public method catches exceptions and returns None on failure so
  the strategy threads never crash on transient API errors.
"""

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import pyotp
import requests

import config

logger = logging.getLogger(__name__)

# ── Library import guard ──────────────────────────────────────────────────────
try:
    from NorenRestApiPy.NorenApi import NorenApi
    _SHOONYA_OK = True
except ImportError:
    _SHOONYA_OK = False
    logger.warning(
        "NorenRestApiPy not found. "
        "Install from: dist/NorenRestApi-*.whl in the ShoonyaApi-py repo."
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _is_sha256_hex(s: str) -> bool:
    """True when s is already a 64-char hex SHA-256 digest."""
    return (
        isinstance(s, str)
        and len(s) == 64
        and all(c in "0123456789abcdefABCDEF" for c in s)
    )


# ── Custom NorenApi subclass pointed at trade.shoonya.com ─────────────────────

class _TradeShoonya(NorenApi):
    """
    NorenApi with two overrides:
      1. Pointed at trade.shoonya.com (config.SHOONYA_HOST)
      2. login() handles pre-hashed (SHA-256) passwords without double-hashing
    """

    def __init__(self) -> None:
        NorenApi.__init__(
            self,
            host=config.SHOONYA_HOST,
            websocket=config.SHOONYA_WS,
        )

    def login(                          # type: ignore[override]
        self,
        userid: str,
        password: str,
        twoFA: str,
        vendor_code: str,
        api_secret: str,
        imei: str,
    ) -> Optional[Dict]:
        """
        Authenticate with smart password handling.
        Accepts either plain-text password OR a pre-computed SHA-256 hex string.
        """
        # Password: use as-is if already SHA-256, else hash it
        pwd = password.lower() if _is_sha256_hex(password) \
              else hashlib.sha256(password.encode()).hexdigest()

        # AppKey = SHA-256("{userid}|{api_secret}")
        app_key = hashlib.sha256(
            f"{userid}|{api_secret}".encode()
        ).hexdigest()

        url = f"{config.SHOONYA_HOST}QuickAuth"
        body = "jData=" + json.dumps({
            "source":     "API",
            "apkversion": "1.0.0",
            "uid":        userid,
            "pwd":        pwd,
            "factor2":    twoFA,
            "vc":         vendor_code,
            "appkey":     app_key,
            "imei":       imei,
        })

        logger.debug("POST %s", url)
        try:
            resp     = requests.post(url, data=body, timeout=15)
            res_dict = json.loads(resp.text)
        except Exception as exc:
            logger.error("Login HTTP error: %s", exc)
            return None

        if res_dict.get("stat") == "Ok":
            # Inject auth token into NorenApi private attributes so that
            # all subsequent library calls (get_quotes, place_order …) work.
            self._NorenApi__username   = userid
            self._NorenApi__accountid  = userid
            self._NorenApi__password   = password
            self._NorenApi__susertoken = res_dict["susertoken"]
            logger.info("Shoonya login OK  user=%s", userid)
        else:
            logger.error("Login failed: %s", res_dict.get("emsg", resp.text))

        return res_dict


# ── Public wrapper ────────────────────────────────────────────────────────────

class ShoonyaWrapper:
    """Production wrapper for the Shoonya broker API."""

    def __init__(self) -> None:
        self._api         = None
        self.is_logged_in = False
        self._user_id     = ""

    # ── Authentication ────────────────────────────────────────────────────────

    def login(
        self,
        user_id: str,
        password: str,
        vendor_code: str,
        api_secret: str,
        totp_secret: str,
        imei: str = "abc1234",
    ) -> Tuple[bool, str]:
        """
        Authenticate with Shoonya.  Generates a live TOTP pin from totp_secret.
        password may be plain-text OR a SHA-256 hex digest.
        """
        if not _SHOONYA_OK:
            return False, "NorenRestApiPy not installed — see requirements."

        try:
            api      = _TradeShoonya()
            totp_pin = pyotp.TOTP(totp_secret).now()

            resp = api.login(
                userid=user_id,
                password=password,
                twoFA=totp_pin,
                vendor_code=vendor_code,
                api_secret=api_secret,
                imei=imei,
            )

            if resp and resp.get("stat") == "Ok":
                self._api         = api
                self.is_logged_in = True
                self._user_id     = user_id
                return True, f"Connected as {user_id}"

            err = (resp or {}).get("emsg", "No response from server")
            return False, f"Login failed: {err}"

        except Exception as exc:
            logger.exception("Login exception")
            return False, f"Exception: {exc}"

    def logout(self) -> None:
        try:
            if self._api and self.is_logged_in:
                self._api.logout()
        except Exception:
            pass
        finally:
            self.is_logged_in = False
            logger.info("Logged out")

    # ── Market data ───────────────────────────────────────────────────────────

    def get_ltp(self, exchange: str, token: str) -> Optional[float]:
        """Return Last Traded Price, or None on failure."""
        if not self.is_logged_in:
            return None
        try:
            resp = self._api.get_quotes(exchange=exchange, token=token)
            if resp and resp.get("stat") == "Ok":
                return float(resp.get("lp", 0) or 0)
        except Exception as exc:
            logger.error("get_ltp %s:%s — %s", exchange, token, exc)
        return None

    def get_full_quote(self, exchange: str, token: str) -> Optional[Dict]:
        if not self.is_logged_in:
            return None
        try:
            resp = self._api.get_quotes(exchange=exchange, token=token)
            if resp and resp.get("stat") == "Ok":
                return resp
        except Exception as exc:
            logger.error("get_full_quote %s:%s — %s", exchange, token, exc)
        return None

    def get_candles(
        self,
        exchange: str,
        token: str,
        interval_minutes: int = 1,
        lookback_minutes: int = 45,
    ) -> Optional[List[Dict]]:
        """Fetch 1-minute OHLC bars; returns list of dicts or None."""
        if not self.is_logged_in:
            return None
        try:
            end_ts   = datetime.now()
            start_ts = end_ts - timedelta(minutes=lookback_minutes)

            raw = self._api.get_time_price_series(
                exchange=exchange,
                token=token,
                starttime=start_ts.timestamp(),
                endtime=end_ts.timestamp(),
                interval=interval_minutes,
            )
            if not isinstance(raw, list):
                return None

            candles: List[Dict] = []
            for bar in raw:
                try:
                    o = float(bar.get("into", 0))
                    c = float(bar.get("intc", 0))
                    candles.append({
                        "time":   bar.get("time", ""),
                        "open":   o,
                        "high":   float(bar.get("inth", 0)),
                        "low":    float(bar.get("intl", 0)),
                        "close":  c,
                        "volume": int(bar.get("intv", 0)),
                        "color":  "GREEN" if c >= o else "RED",
                    })
                except (TypeError, ValueError):
                    continue
            return candles
        except Exception as exc:
            logger.error("get_candles %s:%s — %s", exchange, token, exc)
        return None

    # ── Option token resolution ───────────────────────────────────────────────

    def search_scrip(self, exchange: str, searchtext: str) -> Optional[List[Dict]]:
        if not self.is_logged_in:
            return None
        try:
            resp = self._api.searchscrip(exchange=exchange, searchtext=searchtext)
            if resp and resp.get("stat") == "Ok":
                return resp.get("values", [])
        except Exception as exc:
            logger.error("search_scrip '%s' — %s", searchtext, exc)
        return None

    def get_option_token(
        self, instrument: str, strike: int, option_type: str
    ) -> Optional[Tuple[str, str]]:
        """
        Find (token, trading_symbol) for the nearest-expiry option.
        Returns None if not found.
        """
        results = self.search_scrip(
            exchange="NFO", searchtext=f"{instrument}{strike}{option_type}"
        )
        if not results:
            return None

        today    = datetime.now()
        best     = None
        min_days = float("inf")

        for item in results:
            tsym   = item.get("tsym", "")
            expiry = item.get("exd", "")
            if not tsym.upper().startswith(instrument.upper()):
                continue
            try:
                exp_date = datetime.strptime(expiry, "%d-%m-%Y")
                days     = (exp_date - today).days
                if 0 <= days < min_days:
                    min_days = days
                    best = (item.get("token"), tsym)
            except ValueError:
                continue

        if best:
            logger.info("Option resolved: %s (dte=%d)", best[1], min_days)
        return best

    # ── Strike helpers ────────────────────────────────────────────────────────

    @staticmethod
    def get_atm_strike(spot: float, instrument: str) -> int:
        interval = (
            config.NIFTY_STRIKE_INTERVAL
            if instrument.upper() == "NIFTY"
            else config.BANKNIFTY_STRIKE_INTERVAL
        )
        return round(spot / interval) * interval

    # ── Order placement ───────────────────────────────────────────────────────

    def _place_order(
        self, side: str, exchange: str, trading_symbol: str, qty: int
    ) -> Optional[Dict]:
        if not self.is_logged_in:
            logger.error("Cannot place order — not logged in")
            return None
        try:
            resp = self._api.place_order(
                buy_or_sell=side,
                product_type=config.PRODUCT_TYPE_INTRADAY,
                exchange=exchange,
                tradingsymbol=trading_symbol,
                quantity=qty,
                discloseqty=0,
                price_type=config.PRICE_TYPE_MARKET,
                price=0,
                trigger_price=None,
                retention=config.ORDER_RETENTION,
                remarks=f"AG_{side}_{trading_symbol}",
            )
            if resp and resp.get("stat") == "Ok":
                logger.info("Order OK side=%s sym=%s qty=%d", side, trading_symbol, qty)
                return resp
            logger.error("Order rejected: %s", resp)
            return None
        except Exception as exc:
            logger.exception("place_order exception: %s", exc)
            return None

    def place_sell_order(self, exchange: str, trading_symbol: str, qty: int) -> Optional[Dict]:
        return self._place_order("S", exchange, trading_symbol, qty)

    def place_buy_order(self, exchange: str, trading_symbol: str, qty: int) -> Optional[Dict]:
        return self._place_order("B", exchange, trading_symbol, qty)

    def get_order_book(self) -> Optional[List[Dict]]:
        if not self.is_logged_in:
            return None
        try:
            return self._api.get_order_book() or []
        except Exception as exc:
            logger.error("get_order_book: %s", exc)
            return None

    def get_positions(self) -> Optional[List[Dict]]:
        if not self.is_logged_in:
            return None
        try:
            return self._api.get_positions() or []
        except Exception as exc:
            logger.error("get_positions: %s", exc)
            return None

    # ── WebSocket ─────────────────────────────────────────────────────────────

    def start_websocket(
        self,
        on_tick,
        on_order=None,
        on_open=None,
        on_close=None,
        on_error=None,
    ) -> bool:
        if not self.is_logged_in or not self._api:
            logger.error("start_websocket called before login")
            return False
        try:
            self._api.start_websocket(
                subscribe_callback=on_tick,
                order_update_callback=on_order,
                socket_open_callback=on_open,
                socket_close_callback=on_close,
                socket_error_callback=on_error,
            )
            logger.info("WebSocket started")
            return True
        except Exception as exc:
            logger.error("start_websocket: %s", exc)
            return False

    def stop_websocket(self) -> None:
        if not self._api:
            return
        try:
            self._api.close_websocket()
            logger.info("WebSocket stopped")
        except Exception as exc:
            logger.error("stop_websocket: %s", exc)

    def subscribe_token(self, exchange: str, token: str) -> None:
        if not self.is_logged_in or not self._api:
            return
        try:
            self._api.subscribe(f"{exchange}|{token}")
            logger.info("WS subscribed %s|%s", exchange, token)
        except Exception as exc:
            logger.error("subscribe_token %s|%s — %s", exchange, token, exc)

    def unsubscribe_token(self, exchange: str, token: str) -> None:
        if not self.is_logged_in or not self._api:
            return
        try:
            self._api.unsubscribe(f"{exchange}|{token}")
            logger.info("WS unsubscribed %s|%s", exchange, token)
        except Exception as exc:
            logger.error("unsubscribe_token %s|%s — %s", exchange, token, exc)
