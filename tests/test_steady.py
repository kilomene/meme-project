#!/usr/bin/env python3
"""Steady lane tests: scoring, exits, risk limits, consistency gate."""
import sys
sys.path.insert(0, "/home/hatch/workspace/Forex-agent/Forex-agent-main/daemon/launch_scanner")
from steady import score_steady, SteadyLedger, CFG
import killswitch
_orig = killswitch.gate
killswitch.gate = lambda lane: True  # bypass for tests

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)

# --- Scoring ---
t = {"drawdown_7d_pct": 75, "smart_buyers_30m": 4, "vol24h": 100_000,
     "liquidity": 60_000, "bounce_pct": 12, "has_catalyst": True}
r = score_steady(t)
check("sweet spot scores high", r["score"] >= 80 and r["pass"])

t2 = dict(t); t2["drawdown_7d_pct"] = 30
r2 = score_steady(t2)
check("outside dd zone rejected", not r2["pass"])

t3 = dict(t); t3["drawdown_7d_pct"] = 95
check("too deep rejected", not score_steady(t3)["pass"])

t4 = dict(t); t4["liquidity"] = 5000
check("low liq hard block", not score_steady(t4)["pass"])

# --- Ledger ---
T0 = 1_700_000_000
L = SteadyLedger()
p = L.enter("m1", "TKN", T0, 1.00, portfolio_usd=100.0)
check("enter ok", p is not None and p.size_usd == 1.0)
check("dup blocked", L.enter("m1", "TKN", T0, 1.00) is None)

# Max concurrent = 3
L.enter("m2", "A", T0, 1.0); L.enter("m3", "B", T0, 1.0)
check("max 3 concurrent", L.enter("m4", "C", T0, 1.0) is None)

# TP1 at 1.5x: half sold
L2 = SteadyLedger()
L2.enter("w1", "WIN", T0, 1.00, portfolio_usd=100)
ev = L2.on_price("w1", T0+3600, 1.55)
check("TP1 fires", any("TP1" in e for e in ev))
pos = L2.positions[0]
check("tp1 flag", pos.tp1_done and pos.exit_ts is None)

# TP2 at 2x: quarter more
ev = L2.on_price("w1", T0+7200, 2.05)
check("TP2 fires", any("TP2" in e for e in ev))

# Trail 25%: peak 2.05, trail at 1.5375
ev = L2.on_price("w1", T0+10800, 1.50)
check("trail fires", any("TRAIL" in e for e in ev))
check("trail closed", pos.exit_ts is not None)

# Hard stop -25%
L3 = SteadyLedger()
L3.enter("s1", "STP", T0, 1.00, portfolio_usd=100)
ev = L3.on_price("s1", T0+3600, 0.74)
check("hard stop", any("STOP" in e for e in ev))

# Time exit 24h
L4 = SteadyLedger()
L4.enter("e1", "OLD", T0, 1.00, portfolio_usd=100)
ev = L4.on_price("e1", T0 + 25*3600, 1.10)
check("time exit", any("TIME EXIT" in e for e in ev))

# Daily loss limit: 3%
L5 = SteadyLedger()
import datetime
today = datetime.datetime.fromtimestamp(T0).strftime("%Y-%m-%d")
L5.daily_pnl[today] = -3.5
ok, reason = L5.can_enter(T0)
check("daily loss blocks", not ok and "daily loss" in reason)

# --- Consistency gate ---
L6 = SteadyLedger()
# 20 trades: 12 wins (+$2), 8 losses (-$1) → 60% WR, profitable ex-top-3
for i in range(20):
    p = L6.enter(f"g{i}", "G", T0+i, 1.0, portfolio_usd=100)
    pnl = 2.0 if i < 12 else -1.0
    p.pnl = pnl
    p.exit_ts = T0+i+1
    L6.closed.append(p)
g = L6.consistency_check()
check("good lane passes gate", g["pass"])

# Bad: 30% WR
L7 = SteadyLedger()
for i in range(20):
    p = L7.enter(f"b{i}", "B", T0+i, 1.0, portfolio_usd=100)
    p.pnl = 2.0 if i < 6 else -1.0  # 30% WR
    p.exit_ts = T0+i+1
    L7.closed.append(p)
g = L7.consistency_check()
check("low WR fails gate", not g["pass"])

# Fragile: profitable only due to top-3
L8 = SteadyLedger()
for i in range(20):
    p = L8.enter(f"f{i}", "F", T0+i, 1.0, portfolio_usd=100)
    # 3 huge wins, 17 small losses → profitable overall, not ex-top-3
    p.pnl = 10.0 if i < 3 else -1.0
    p.exit_ts = T0+i+1
    L8.closed.append(p)
g = L8.consistency_check()
# WR = 3/20 = 15% < 40%, so fails on WR first
check("fragile fails gate", not g["pass"])

killswitch.gate = _orig
print("\n%d failures" % len(fails))
sys.exit(1 if fails else 0)
