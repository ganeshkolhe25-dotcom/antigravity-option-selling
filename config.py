"""
Application-wide constants.  Change these to tune risk, lot sizes,
or timing without touching any logic files.
"""

# ── App metadata ─────────────────────────────────────────────────────────────
APP_TITLE = "AntiGravity Option Selling Engine"
APP_VERSION = "1.0.0"

# ── Shoonya API endpoints ─────────────────────────────────────────────────────
# Override the default api.shoonya.com; use trade.shoonya.com for this account
SHOONYA_HOST = "https://trade.shoonya.com/NorenWClientAPI/"
SHOONYA_WS   = "wss://trade.shoonya.com/NorenWSTP/"

# ── Database ──────────────────────────────────────────────────────────────────
DB_NAME = "trading_app.db"

# ── Exchanges ─────────────────────────────────────────────────────────────────
NSE_EXCHANGE = "NSE"
NFO_EXCHANGE = "NFO"

# ── Index tokens (NSE scrip tokens for Nifty & BankNifty) ────────────────────
NIFTY_INDEX_TOKEN    = "26000"
BANKNIFTY_INDEX_TOKEN = "26009"

# ── Strike intervals ──────────────────────────────────────────────────────────
NIFTY_STRIKE_INTERVAL    = 50
BANKNIFTY_STRIKE_INTERVAL = 100

# ── Lot sizes (update when SEBI/exchange revises) ────────────────────────────
NIFTY_LOT_SIZE    = 25
BANKNIFTY_LOT_SIZE = 15

# ── Market timing ─────────────────────────────────────────────────────────────
MARKET_OPEN_HOUR     = 9
MARKET_OPEN_MINUTE   = 15
STRATEGY_START_HOUR  = 9
STRATEGY_START_MINUTE = 16   # first actionable candle is 09:16
MARKET_CLOSE_HOUR   = 15
MARKET_CLOSE_MINUTE = 29     # exit all positions before 15:30

# ── Risk management ───────────────────────────────────────────────────────────
TARGET_PCT = 25.0   # % fall in premium → take profit
SL_PCT     = 20.0   # % rise in premium → stop loss

# ── Polling cadence ───────────────────────────────────────────────────────────
CANDLE_POLL_SECONDS   = 60   # 1-minute candle refresh
POSITION_POLL_SECONDS = 1    # 1-second position LTP monitor

# ── Order params ──────────────────────────────────────────────────────────────
PRODUCT_TYPE_INTRADAY = "I"   # MIS intraday
PRODUCT_TYPE_NRML     = "M"   # NRML overnight
PRICE_TYPE_MARKET     = "MKT"
PRICE_TYPE_LIMIT      = "LMT"
ORDER_RETENTION       = "DAY"
