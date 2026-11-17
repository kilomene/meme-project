#!/usr/bin/env python3
"""Rule A entry-age re-check (Item 6, 2026-11-16).

Bug: Rule A gated the age at EVALUATION time, but the entry could
land minutes later (entry-stage RPC delays) — 15 post-Rule-A stream
entries entered Nov 16 08:32-15:41 UTC at grad_age 51-261s with ZERO
slow_entry ever journaled. The re-check (grad_select.
recheck_entry_age, called from both lanes' _scan_once between the
filter stage and the entry stage) recomputes the age at entry time
for stream candidates and rejects slow/unknown ones, journaled,
popped, and marked dead. Backfill exempt, same as Rule A.

Plain script: run with the repo venv python from the repo root.
No network, no live state.
"""
import contextlib
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                ".."))

from daemon.launch_scanner import grad_select as gs  # noqa: E402

if not hasattr(gs, "recheck_entry_age"):
    # The helper itself is absent (pre-fix code): report it as a
    # check failure instead of crashing on the missing attribute.
    print("FAIL entry-age recheck helper missing "
          "(recheck_entry_age not defined)")
    print("FAILED: 1 check(s): helper missing")
    sys.exit(1)

FAILURES = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name
          + ((" — " + detail) if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


class FakeEngine:
    """Minimal ledger holder: _ledger_lock/_read/_write only."""

    def __init__(self, d):
        self._d = d

    @contextlib.contextmanager
    def _ledger_lock(self):
        yield

    def _read(self):
        return self._d

    def _write(self, d):
        self._d = d


NOW = 1_000_000.0


def _cand(mint, source, age_s=None, future_s=None):
    c = {"mint": mint, "symbol": "S" + mint[-2:], "source": source}
    if age_s is not None:
        c["created_ts"] = NOW - age_s
    if future_s is not None:
        c["created_ts"] = NOW + future_s
    return c


passed = [
    _cand("fresh10", "pumpportal-migration", age_s=10),      # keep
    _cand("edge30", "pumpportal-migration", age_s=30.0),     # keep (==30)
    _cand("slow301", "pumpportal-migration", age_s=30.1),    # slow_entry
    _cand("slow45", "pumpportal-migration", age_s=45),        # slow_entry
    _cand("slow261", "pumpportal-migration", age_s=261),      # slow_entry
    _cand("nocreated", "pumpportal-migration"),               # unknown
    _cand("future60", "pumpportal-migration", future_s=60),   # unknown
    _cand("future4", "pumpportal-migration", future_s=4),     # keep (<5s skew)
    _cand("bf1000", "geckoterminal-backfill", age_s=1000),    # keep (exempt)
    _cand("bfnone", "geckoterminal-backfill"),                # keep (exempt)
    _cand("nosource", "", age_s=500),                         # keep (not stream)
]
ledger = {"watchlist": {c["mint"]: dict(c) for c in passed},
          "dead_mints": {}}
eng = FakeEngine(ledger)
out = {"select_rejected": 0, "select_reasons": {}}

result = gs.recheck_entry_age(passed, eng, out, entry_now=NOW)

kept = {c["mint"] for c in result}
check("keeps fresh stream + boundary + skew + backfill + no-source",
      kept == {"fresh10", "edge30", "future4", "bf1000", "bfnone",
               "nosource"}, str(sorted(kept)))
check("returns a new list without the stale five",
      len(result) == 6, str(len(result)))

d = eng._read()
j = d.get("select_journal") or {}
counts = j.get("counts") or {}
check("journal counts slow_entry=3", counts.get("slow_entry") == 3,
      str(counts))
check("journal counts unknown_grad_age=2",
      counts.get("unknown_grad_age") == 2, str(counts))
day = time.strftime("%Y-%m-%d", time.gmtime(NOW + 3600))
by_day = (j.get("counts_by_day") or {}).get(day) or {}
check("journal counts_by_day matches",
      by_day.get("slow_entry") == 3
      and by_day.get("unknown_grad_age") == 2, str(by_day))
recent = {r["mint"]: r for r in (j.get("recent") or [])}
check("journal recent holds all five rejects",
      set(recent) == {"slow301", "slow45", "slow261", "nocreated",
                      "future60"}, str(sorted(recent)))
check("journal recent marks stage=entry_recheck",
      all((r.get("values") or {}).get("stage") == "entry_recheck"
          for r in recent.values()), str(recent))
check("journal recent records grad_age_s",
      recent["slow261"].get("values", {}).get("grad_age_s") == 261.0,
      str(recent.get("slow261")))
check("watchlist popped the five stale",
      set(d["watchlist"]) == kept, str(sorted(d["watchlist"])))
dead = d.get("dead_mints") or {}
check("dead_mints holds the five stale",
      set(dead) == {"slow301", "slow45", "slow261", "nocreated",
                    "future60"}, str(sorted(dead)))
check("dead_mints reason carries select: slow_entry",
      dead["slow45"].get("reason") == "select: slow_entry",
      str(dead.get("slow45")))
check("dead_mints reason carries select: unknown_grad_age",
      dead["nocreated"].get("reason") == "select: unknown_grad_age",
      str(dead.get("nocreated")))
check("out select_rejected == 5", out.get("select_rejected") == 5,
      str(out))
check("out select_reasons match",
      out.get("select_reasons") == {"slow_entry": 3,
                                    "unknown_grad_age": 2}, str(out))

# No-op path: all fresh -> same list, no journal created.
ledger2 = {"watchlist": {"a": _cand("a", "pumpportal-migration",
                                     age_s=5)},
           "dead_mints": {}}
eng2 = FakeEngine(ledger2)
out2 = {"select_rejected": 0, "select_reasons": {}}
fresh = [ledger2["watchlist"]["a"]]
res2 = gs.recheck_entry_age(fresh, eng2, out2, entry_now=NOW)
check("all-fresh: list unchanged, no journal, no out counts",
      res2 == fresh and "select_journal" not in eng2._read()
      and out2 == {"select_rejected": 0, "select_reasons": {}},
      str(out2))

# Wiring guard: both lanes' _scan_once must call the re-check.
root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                    "daemon", "launch_scanner")
sel_src = open(os.path.join(root, "grad_select.py")).read()
raw_src = open(os.path.join(root, "grad_raw.py")).read()
check("wiring: grad_select _scan_once calls recheck_entry_age",
      "passed = recheck_entry_age(passed, engine, out)" in sel_src)
check("wiring: grad_raw _scan_once calls _select.recheck_entry_age",
      "passed = _select.recheck_entry_age(passed, engine, out)"
      in raw_src)

print()
if FAILURES:
    print("FAILED: %d check(s): %s" % (len(FAILURES), ", ".join(FAILURES)))
    sys.exit(1)
print("ALL ENTRY-AGE RECHECK TESTS PASSED")
