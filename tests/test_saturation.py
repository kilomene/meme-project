#!/usr/bin/env python3
"""Ticker-saturation tests (no network: _fetch_page is monkeypatched).

Covers saturation.py's display rule (thresholds + ordinals), the
watermark delta counter (cold start, date bucketing, boundary
dedupe, incremental refresh), fail-soft behavior, and the
card_design saturation line.
"""
import os
import sys
import tempfile
import time

REPO = "/home/hatch/workspace/Forex-agent/Forex-agent-main"
sys.path.insert(0, os.path.join(REPO, "daemon", "launch_scanner"))
sys.path.insert(0, REPO)

import saturation as S
from card_design import build_card

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# ---- display rule (pure) ----
check("sat line: count 0 -> ''", S.format_line(0, "PEPE") == "")
check("sat line: count 1 -> ''", S.format_line(1, "PEPE") == "")
check("sat line: count 2 plain",
      S.format_line(2, "PEPE") == "🎭 2 coins named $PEPE today")
check("sat line: count 4 plain",
      S.format_line(4, "pepe") == "🎭 4 coins named $PEPE today")
check("sat line: count 5 farmed",
      S.format_line(5, "PEPE")
      == "🎭 5th $PEPE today — narrative getting farmed")
for n, want in ((11, "11th"), (12, "12th"), (13, "13th"), (21, "21st"),
                (22, "22nd"), (23, "23rd"), (101, "101st"),
                (111, "111th")):
    check("sat line: ordinal %d" % n, S._ordinal(n) == want)
check("sat line: $-prefixed symbol normalized",
      S.format_line(3, "$pepe") == "🎭 3 coins named $PEPE today")
check("sat line: blank symbol -> ''", S.format_line(9, "  ") == "")

# ---- card integration ----
card = build_card(symbol="PEPE", score=70, mint="MINTX",
                  saturation=S.format_line(7, "PEPE"))
check("card: saturation line present exactly once",
      card.count("🎭 7th $PEPE today") == 1)
card = build_card(symbol="PEPE", score=70, mint="MINTX")
check("card: no saturation param -> no line", "🎭" not in card)

# ---- counter with a scripted firehose ----
_tmp = tempfile.mkdtemp(prefix="sat-test-")
_orig_fetch = S._fetch_page
_orig_path = S.STATE_PATH
_orig_interval = S.REFRESH_MIN_INTERVAL_S
S.STATE_PATH = os.path.join(_tmp, "ticker_saturation.json")

NOW = int(time.time() * 1000)


def _coin(sym, ts, mint):
    return {"symbol": sym, "created_timestamp": ts, "mint": mint}


# Phase 1 (cold start): page 1 full (100), page 2 short (5).
page1 = []
for i in range(100):
    page1.append(_coin("F%03d" % i, NOW - 1000 - i * 1000,
                       "FILLMINT%03d" % i))
page1[10] = _coin("pepe", NOW - 11000, "PEPE1")
page1[20] = _coin("$PEPE", NOW - 21000, "PEPE2")
page1[30] = _coin("Pepe", NOW - 31000, "PEPE3")
page1[40] = _coin("DOGE", NOW - 41000, "DOGE1")
page1[0] = _coin("SOLX", NOW - 1000, "WMINT")  # newest = watermark coin
page2 = [_coin("F100", NOW - 101000, "FILLMINT100"),
         _coin("F101", NOW - 102000, "FILLMINT101"),
         _coin("PEPE", NOW - 86400000 - 5000, "PEPEOLD"),  # yesterday
         _coin("F102", NOW - 103000, "FILLMINT102"),
         _coin("F103", NOW - 104000, "FILLMINT103")]
_script = {0: page1, 100: page2}
S._fetch_page = lambda offset, limit: _script.get(offset, [])
S._cache.clear()
S._last_fail = 0.0

check("sat counter: cold start counts today's PEPE variants",
      S.today_count("PEPE") == 3)
check("sat counter: DOGE counted once", S.today_count("doge") == 1)
check("sat counter: line for 3 is the plain form",
      S.saturation_line("PEPE") == "🎭 3 coins named $PEPE today")
check("sat counter: line for 1 is ''", S.saturation_line("DOGE") == "")
_state = S._load_state()
check("sat counter: yesterday's PEPE bucketed yesterday, not today",
      _state["days"].get(S._day_key(NOW - 86400000 - 5000),
                         {}).get("PEPE") == 1)
check("sat counter: watermark at newest coin",
      _state["wm_ts"] == NOW - 1000 and _state["wm_mints"] == ["WMINT"])

# Phase 2 (delta): two fresh PEPE + the watermark coin replayed.
page3 = [_coin("PEPE", NOW + 121000, "PEPE4"),
         _coin("PEPE", NOW + 120000, "PEPE5"),
         _coin("SOLX", NOW - 1000, "WMINT")]  # boundary replay: dedupe
_script = {0: page3}
S.REFRESH_MIN_INTERVAL_S = 0
S._cache.clear()
check("sat counter: delta adds exactly the 2 new PEPE",
      S.today_count("PEPE") == 5)
check("sat counter: boundary coin not double-counted",
      S.today_count("SOLX") == 1)
check("sat counter: 5 flips the line to the farmed form",
      S.saturation_line("PEPE")
      == "🎭 5th $PEPE today — narrative getting farmed")

# Phase 3 (fail-soft): API dark -> stale counts still served, no raise.
S._fetch_page = lambda offset, limit: None
S._cache.clear()
check("sat counter: fetch failure serves stale count",
      S.today_count("PEPE") == 5)

def _boom(offset, limit):
    raise RuntimeError("boom")
S._fetch_page = _boom
S._cache.clear()
S._last_fail = 0.0
check("sat counter: fetch explosion never raises",
      S.today_count("PEPE") == 5 and S.saturation_line("ZZZ") == "")

# Cold + dark: no state at all and the API is down -> 0 / "".
os.remove(S.STATE_PATH)
S._fetch_page = lambda offset, limit: None
S._cache.clear()
S._last_fail = 0.0
check("sat counter: cold and dark -> 0", S.today_count("PEPE") == 0)
check("sat counter: cold and dark -> ''",
      S.saturation_line("PEPE") == "")

S._fetch_page = _orig_fetch
S.STATE_PATH = _orig_path
S.REFRESH_MIN_INTERVAL_S = _orig_interval

print()
if fails:
    print("FAILURES:", fails)
    sys.exit(1)
print("ALL SATURATION TESTS PASSED")
