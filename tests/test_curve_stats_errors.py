#!/usr/bin/env python3
"""Curve-stat failure reporting (2026-10-31).

The 2026-10-30 unknown_curve burst journaled curve_stats_error "None"
for 58/58 failures: reserves.rpc swallowed every failure class into a
bare None, and _rpc_err_text rendered None as the string "None". The
fail-closed decision is untouched by these tests; only the diagnostic
path is exercised: failures must now carry their class, and a bare
None must never again masquerade as an error string. No network.
"""
import logging
import os
import sys
import urllib.error
from unittest.mock import patch

REPO = "/home/hatch/workspace/Forex-agent/Forex-agent-main"
sys.path.insert(0, os.path.join(REPO, "daemon", "launch_scanner"))
sys.path.insert(0, REPO)

from daemon.launch_scanner import grad_select as GS
from daemon.launch_scanner import reserves as R

FAILURES = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILURES.append(name)


# 1. bare None renders distinctly, never as the string "None"
check("err: None -> rpc_returned_none",
      GS._rpc_err_text(None) == "rpc_returned_none")
check("err: dict error keeps code",
      "-32602" in GS._rpc_err_text({"error": {"code": -32602,
                                               "message": "Invalid params"}}))
check("err: plain string unchanged",
      GS._rpc_err_text("foo") == "foo")

# 2. reserves.rpc logs failures (host + type) and never the api key,
#    while keeping its None-on-failure contract
records = []


class _Cap(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


_h = _Cap()
R.logger.addHandler(_h)
_old_level = R.logger.level
R.logger.setLevel(logging.DEBUG)
try:
    with patch.object(R, "rpc_urls",
                      return_value=["https://example.invalid/?api-key=SECRET123"]):
        with patch("urllib.request.urlopen",
                   side_effect=urllib.error.URLError("boom")):
            res = R.rpc("getSignaturesForAddress", ["addr", {}])
finally:
    R.logger.removeHandler(_h)
    R.logger.setLevel(_old_level)
check("rpc: failure still returns None", res is None)
check("rpc: failure logged with host + type",
      any("example.invalid" in m and "URLError" in m for m in records))
check("rpc: no api key in any log record",
      all("SECRET123" not in m for m in records))


class _FakeReserves:
    def __init__(self, behavior):
        self._behavior = behavior

    def rpc(self, method, params):
        if self._behavior == "raise":
            raise RuntimeError("boom")
        return None


# 3. _curve_stats exception path propagates the exception type
_orig = GS._reserves
try:
    GS._reserves = _FakeReserves("raise")
    out = GS._curve_stats("SomeCurveAddr111111111111111111111111111")
finally:
    GS._reserves = _orig
check("curve: exception path keeps reason",
      out.get("reason") == "exception")
check("curve: exception path carries type",
      out.get("rpc_error") == "RuntimeError")
check("curve: exception path trades unknown",
      out.get("trades") is None)

# 4. _curve_stats None reply journals the distinct marker
try:
    GS._reserves = _FakeReserves("none")
    out2 = GS._curve_stats("SomeCurveAddr111111111111111111111111111")
finally:
    GS._reserves = _orig
check("curve: None reply -> non_list_result",
      out2.get("reason") == "non_list_result")
check("curve: None reply -> rpc_returned_none marker",
      out2.get("rpc_error") == "rpc_returned_none")

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("ALL CURVE STATS ERROR TESTS PASSED")
