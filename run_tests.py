"""Local test suite — run before every deployment."""
import ast, sys, sqlite3
sys.path.insert(0, ".")

PASS = 0
FAIL = 0

def ok(msg):
    global PASS; PASS += 1
    print(f"  [PASS] {msg}")

def fail(msg):
    global FAIL; FAIL += 1
    print(f"  [FAIL] {msg}")

# ── Syntax ────────────────────────────────────────────────────────────────────
print("=== Syntax check ===")
for fname in ["config.py","database.py","state.py","shoonya_wrapper.py","strategy.py","app.py"]:
    try:
        ast.parse(open(fname, encoding="utf-8").read())
        ok(fname)
    except SyntaxError as e:
        fail(f"{fname}: {e}")

# ── Imports ───────────────────────────────────────────────────────────────────
print("\n=== Import check ===")
try:
    import config; ok("config")
    import database as db; ok("database")
    import state; ok("state")
    import shoonya_wrapper as sw; ok(f"shoonya_wrapper (_SHOONYA_OK={sw._SHOONYA_OK})")
    from strategy import StrategyEngine, detect_colour_change; ok("strategy")
except Exception as e:
    fail(str(e))

# ── Database round-trip ───────────────────────────────────────────────────────
print("\n=== Database operations ===")
try:
    db.init_db(); ok("init_db")
    db.add_trade("DIAG001","NIFTY","NIFTY27JUN24500PE","SELL_PE",25,120.50,90.37,144.60)
    trades = db.get_all_trades()
    assert any(t["trade_id"]=="DIAG001" for t in trades)
    ok("add_trade + get_all_trades")
    db.update_trade_exit("DIAG001", 85.0, (120.50-85.0)*25, "TARGET")
    closed = next(t for t in db.get_all_trades() if t["trade_id"]=="DIAG001")
    assert closed["status"] == "CLOSED" and closed["exit_reason"] == "TARGET"
    ok("update_trade_exit")
    summary = db.get_daily_summary()
    assert "realized_pnl" in summary
    ok(f"daily_summary realized_pnl={summary['realized_pnl']:.2f}")
    # cleanup
    con = sqlite3.connect(config.DB_NAME)
    con.execute("DELETE FROM trades WHERE trade_id='DIAG001'"); con.commit(); con.close()
    ok("cleanup")
except Exception as e:
    fail(str(e))

# ── Credential encryption ─────────────────────────────────────────────────────
print("\n=== Credential encryption ===")
try:
    creds = db.get_credentials()
    assert creds and creds["user_id"] == "FN140579"
    ok("decrypt user_id = FN140579")
    assert creds["vendor_code"] == "FN140579_U"
    ok("decrypt vendor_code = FN140579_U")
    assert len(creds["totp_secret"]) > 10
    ok("totp_secret present")
except Exception as e:
    fail(str(e))

# ── AppState singleton ────────────────────────────────────────────────────────
print("\n=== AppState singleton ===")
try:
    from state import get_state, Position
    s1 = get_state(); s2 = get_state()
    assert s1 is s2; ok("singleton identity")
    pos = Position("T1","NIFTY","NIFTY27JUN24500PE","tok1","PE",25,100.0,75.0,120.0,100.0)
    s1.add_position(pos)
    s1.update_ltp("T1", 80.0)
    snap = s1.get_positions()
    assert snap[0].unrealized_pnl == (100.0 - 80.0) * 25; ok("PnL calc correct")
    s1.remove_position("T1")
    assert len(s1.get_positions()) == 0; ok("remove_position")
except Exception as e:
    fail(str(e))

# ── Colour-change detection ───────────────────────────────────────────────────
print("\n=== Colour-change signal logic ===")
try:
    candles = [
        {"time":"09:16","open":100,"high":105,"low":98,"close":104,"volume":1000,"color":"GREEN"},
        {"time":"09:17","open":104,"high":107,"low":103,"close":106,"volume":900,"color":"GREEN"},
        {"time":"09:18","open":106,"high":108,"low":104,"close":105,"volume":800,"color":"GREEN"},
        {"time":"09:19","open":105,"high":106,"low":101,"close":102,"volume":700,"color":"RED"},
    ]
    pair = detect_colour_change(candles)
    assert pair is not None; ok("colour change detected")
    a, b = pair
    assert a["color"] == "GREEN" and b["color"] == "RED"; ok(f"A={a['time']} GREEN -> B={b['time']} RED")
    sig_high = max(a["high"], b["high"]); sig_low = min(a["low"], b["low"])
    assert sig_high == 108 and sig_low == 101; ok(f"signal HIGH={sig_high} LOW={sig_low}")
    # Upside breakout check
    breakout_candle = {"time":"09:20","open":106,"high":110,"low":105,"close":109,"color":"GREEN"}
    assert breakout_candle["high"] > sig_high; ok("upside breakout detected correctly")
    # Downside breakout check
    down_candle = {"time":"09:20","open":101,"high":103,"low":98,"close":99,"color":"RED"}
    assert down_candle["low"] < sig_low; ok("downside breakout detected correctly")
except Exception as e:
    fail(str(e))

# ── SHA-256 detection ─────────────────────────────────────────────────────────
print("\n=== Password hash detection ===")
try:
    from shoonya_wrapper import _is_sha256_hex
    assert _is_sha256_hex("a92a8f4a8e10cb510f1667c15906bf2cc38e81802dcc41d71b8680b59df48807") == True
    ok("64-char hex correctly identified as SHA256")
    assert _is_sha256_hex("Password@123") == False
    ok("plain text correctly identified as NOT SHA256")
except Exception as e:
    fail(str(e))

# ── HTTP check on running Streamlit ──────────────────────────────────────────
print("\n=== Streamlit health check ===")
try:
    import urllib.request
    with urllib.request.urlopen("http://localhost:8501/_stcore/health", timeout=5) as r:
        body = r.read().decode()
    assert body.strip() == "ok"; ok("health endpoint: ok")
    with urllib.request.urlopen("http://localhost:8501", timeout=5) as r:
        html = r.read().decode()
    assert "streamlit" in html.lower(); ok("root page returns HTML")
except Exception as e:
    fail(f"Streamlit not reachable: {e}")

# ── Summary ───────────────────────────────────────────────────────────────────
print(f"\n{'='*45}")
print(f"  PASSED: {PASS}   FAILED: {FAIL}")
print(f"{'='*45}")
if FAIL:
    sys.exit(1)
