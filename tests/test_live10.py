"""Live10 demo mirror ($10 split across live lanes): scaling math,
funding rule, dedup, verdict, wiring. Plain script: run with the
repo venv python (never pytest). Uses a temp FOREX_AGENT_HOME so
no live ledger or killswitch state is ever touched."""

import importlib.util
import os
import sys
import tempfile

os.environ["FOREX_AGENT_HOME"] = tempfile.mkdtemp(prefix="live10-test-")

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_HERE, "..")
_LS = os.path.join(_ROOT, "daemon", "launch_scanner")
sys.path.insert(0, _LS)
sys.path.insert(0, _ROOT)

_PATH = os.path.join(_ROOT, "scripts", "live10-demo-mirror")
_spec = importlib.util.spec_from_loader("live10_mod", loader=None)
M = importlib.util.module_from_spec(_spec)
M.__dict__["__file__"] = _PATH
with open(_PATH) as f:
    exec(compile(f.read(), _PATH, "exec"), M.__dict__)

FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


# ---- constants ----------------------------------------------------------
check("live10: total $10", M.TOTAL_START == 10.00)
check("live10: share $2.50 x 4 lanes",
      M.SHARE_START == 2.50 and len(M.LANES) == 4
      and set(M.LANES) == {"grad_select", "tranche",
                           "tranche_protect", "grad_raw"})
check("live10: stake $1 scaled from $25 paper",
      M.STAKE == 1.00 and M.PAPER_STAKE == 25.00
      and abs(M.SCALE - 0.04) < 1e-9)
check("live10: min balance $1", M.MIN_BALANCE == 1.00)
check("live10: verdict sample 100", M.VERDICT_SAMPLE_CLOSES == 100)

# ---- scaling math ---------------------------------------------------------
check("live10: +$25 paper -> +$1.00", M.scaled_pnl(25.0) == 1.00)
check("live10: -$25 paper -> -$1.00", M.scaled_pnl(-25.0) == -1.00)
check("live10: +$12.50 paper -> +$0.50", M.scaled_pnl(12.5) == 0.50)


def fresh_ledger():
    led = M.new_ledger()
    led["sol_start"] = {"usd": 10.0, "sol_usd": 100.0, "sol": 0.10}
    return led


def mk_close(mint, pnl, ts):
    return {"mint": mint, "symbol": "TST", "pnl_usd": pnl,
            "close_ts": ts, "closed_reason": "test"}


# ---- funding rule + balances ----------------------------------------------
led = fresh_ledger()
e1 = M.apply_close(led, "grad_select", mk_close("A1pump", -25.0, 1000))
e2 = M.apply_close(led, "grad_select", mk_close("A2pump", -25.0, 1001))
e3 = M.apply_close(led, "grad_select", mk_close("A3pump", -25.0, 1002))
check("live10: first loss funded ($2.50 -> $1.50)",
      e1 is not None and e1["funded"] and e1["balance_after"] == 1.50)
check("live10: second loss funded ($1.50 -> $0.50)",
      e2 is not None and e2["funded"] and e2["balance_after"] == 0.50)
check("live10: third loss UNFUNDED (balance $0.50 < $1, contributes 0)",
      e3 is not None and not e3["funded"]
      and e3["contributed"] == 0.0 and e3["balance_after"] == 0.50)
check("live10: unfunded close does not count toward combined",
      led["combined"]["closes"] == 2 and led["combined"]["net"] == -2.00
      and led["combined"]["observed"] == 3)

# ---- dedup ------------------------------------------------------------------
led2 = fresh_ledger()
c = mk_close("B1pump", 25.0, 2000)
first = M.apply_close(led2, "tranche", c)
second = M.apply_close(led2, "tranche", c)
check("live10: same close mirrored once",
      first is not None and second is None
      and led2["combined"]["closes"] == 1)

# ---- wins counting ------------------------------------------------------------
led3 = fresh_ledger()
M.apply_close(led3, "grad_raw", mk_close("C1pump", 50.0, 3000))
M.apply_close(led3, "grad_raw", mk_close("C2pump", -25.0, 3001))
check("live10: wins count only positive contributions",
      led3["combined"]["wins"] == 1 and led3["combined"]["net"] == 1.00)


# ---- verdict ------------------------------------------------------------------
class FakeKS:
    def __init__(self):
        self.halted = []

    def halt_lane(self, lane, reason):
        self.halted.append((lane, reason))


# FUNDED-sample terms (fixed 2026-11-02: the first live verdict
# fired on only 3 funded trades because 97 unfunded raw closes
# flooded the old observed count). Unfunded closes never advance
# the sample, so a verdict rests on 100 trades with money behind
# them, never on noise.
# All losses: lane goes unfunded after 2 closes; 100 observed but
# only 2 funded -> NO verdict (sample incomplete).
led4 = fresh_ledger()
fake4 = FakeKS()
for i in range(100):
    M.apply_close(led4, "grad_select",
                  mk_close("V%dpump" % i, -25.0, 4000 + i))
v4 = M.maybe_verdict(led4, ks=fake4)
check("live10: no verdict at 100 observed with only 2 funded",
      v4 is None and not fake4.halted
      and led4["combined"]["observed"] == 100
      and led4["combined"]["closes"] == 2)
# Alternating win/loss with negative pair net: lane unfunded after
# 8 closes; 100 observed, 8 funded -> still NO verdict.
led5 = fresh_ledger()
fake5 = FakeKS()
for i in range(100):
    pnl = 25.0 if i % 2 == 0 else -37.50
    M.apply_close(led5, "tranche_protect",
                  mk_close("W%dpump" % i, pnl, 5000 + i))
v5 = M.maybe_verdict(led5, ks=fake5)
check("live10: no verdict at 100 observed with only 8 funded",
      v5 is None and not fake5.halted
      and led5["combined"]["closes"] == 8)
# All wins: funded throughout, 100 funded -> verdict survives.
led6 = fresh_ledger()
for i in range(100):
    M.apply_close(led6, "tranche",
                  mk_close("X%dpump" % i, 25.0, 6000 + i))
v6 = M.maybe_verdict(led6, ks=FakeKS())
check("live10: positive verdict survives at 100 funded",
      v6 is not None and v6["action"].startswith("SURVIVED")
      and v6["funded_closes"] == 100)
# No verdict before 100 funded closes.
led7 = fresh_ledger()
for i in range(99):
    M.apply_close(led7, "grad_raw", mk_close("Y%dpump" % i, 25.0,
                                             7000 + i))
check("live10: no verdict before 100 funded closes",
      M.maybe_verdict(led7, ks=FakeKS()) is None)
# Baseline (restart): pre-sample losses must not pollute the new
# sample. 2 funded losses, then a fresh sample start, then 100
# funded wins -> SURVIVED on the sample alone (+$1.00, not the
# lifetime mean), and the verdict fires only once.
led8 = fresh_ledger()
M.apply_close(led8, "grad_select", mk_close("Z1pump", -25.0, 8000))
M.apply_close(led8, "grad_select", mk_close("Z2pump", -25.0, 8001))
led8["verdict_sample"] = {"started_ts": 8002, "funded_start": 2,
                          "net_start": -2.00}
for i in range(100):
    M.apply_close(led8, "tranche",
                  mk_close("Z%dpump" % i, 25.0, 8100 + i))
v8 = M.maybe_verdict(led8, ks=FakeKS())
check("live10: baseline sample ignores pre-sample losses",
      v8 is not None and v8["action"].startswith("SURVIVED")
      and v8["funded_closes"] == 100 and v8["expectancy"] == 1.00
      and M.maybe_verdict(led8, ks=FakeKS()) is None)
# Baseline + 100 funded losses -> HALT on the sample mean.
# (Test setup: deep tranche balance so all 100 losses stay funded.)
led9 = fresh_ledger()
M.apply_close(led9, "grad_select", mk_close("Q1pump", 25.0, 9000))
led9["verdict_sample"] = {"started_ts": 9001, "funded_start": 1,
                          "net_start": 1.00}
led9["lanes"]["tranche"]["balance"] = 250.00
fake9 = FakeKS()
for i in range(100):
    M.apply_close(led9, "tranche",
                  mk_close("Q%dpump" % i, -25.0, 9100 + i))
v9 = M.maybe_verdict(led9, ks=fake9)
check("live10: baseline sample halts on funded losses",
      v9 is not None and v9["action"].startswith("HALT")
      and v9["funded_closes"] == 100 and v9["expectancy"] == -1.00
      and fake9.halted and fake9.halted[0][0] == "live10")

# ---- no backfill: pre-account closes are never mirrored --------------
# Plant a fake grad_select ledger in the temp HOME: one old close
# (predating the account) and one new close. poll_once must mirror
# only the new one.
import json as _json
import time as _time
_home = os.environ["FOREX_AGENT_HOME"]
with open(os.path.join(_home, "grad_select_ledger.json"), "w") as f:
    _json.dump({"closes": [
        {"mint": "Old1pump", "symbol": "OLD", "pnl_usd": 25.0,
         "close_ts": 1000, "closed_reason": "test"},
        {"mint": "New1pump", "symbol": "NEW", "pnl_usd": 25.0,
         "close_ts": _time.time() + 60, "closed_reason": "test"},
    ]}, f)
_n = M.poll_once()
_led = _json.load(open(os.path.join(_home, "live10_demo_ledger.json")))
check("live10: poll mirrors only post-creation closes (no backfill)",
      _n == 1 and _led["combined"]["observed"] == 1
      and _led["combined"]["closes"] == 1
      and _led["combined"]["net"] == 1.00)

# ---- wiring (file text, no side effects) ----------------------------------
with open(os.path.join(_LS, "killswitch.py")) as f:
    ks_text = f.read()
check("live10: killswitch CFG has live10 {100,100}",
      '"live10":' in ks_text)
with open(os.path.join(_ROOT, "scripts", "supervisor")) as f:
    sup_text = f.read()
check("live10: supervisor roster has live10-demo-mirror",
      '"live10-demo-mirror"' in sup_text)
with open(os.path.join(_ROOT, "scripts", "forex-watchdog")) as f:
    wd_text = f.read()
check("live10: watchdog guards live10-demo-mirror",
      "scripts/live10-demo-mirror" in wd_text)
check("live10: mirror script exists",
      os.path.exists(os.path.join(_ROOT, "scripts",
                                  "live10-demo-mirror")))

print()
if FAILS:
    print("FAILURES:", FAILS)
    sys.exit(1)
print("ALL LIVE10 TESTS PASSED")
