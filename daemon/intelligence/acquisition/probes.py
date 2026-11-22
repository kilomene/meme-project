"""Probes FIRST (Phase 2).

The audit's top probes, run before any shadow verdict is claimed:
  1. Chainstack getSignaturesForAddress serving (expect failure on
     Developer — archive; record the ACTUAL error code, do not assume
     -32002).
  2. Chainstack getProgramAccounts error code (expect paid-only;
     record the actual code).
  3. Public getTransaction 403 (repo comments claim the public
     endpoint 403s getTransaction(jsonParsed) — UNVERIFIED; this
     probe settles it with a real call).
  4. Alchemy 25-vs-15 RPS — RESOLVED from Alchemy's own docs
     2026-11-22: Free is 300 CU/s account-level over a 10s rolling
     window, which Alchemy puts at ~15 req/s; "25 RPS" is a
     secondary claim, not official. No live call needed; the
     scheduler's 5/s stays well under either figure.
  5. Alchemy per-method CU officially — RESOLVED from Alchemy's
     published Solana CU table (via the 2026-09-05 verification):
     account reads 10 CU, getSlot/getProgramAccounts/
     getMultipleAccounts/sendTransaction/simulateTransaction 20 CU,
     getTransaction/getBlock/getSignaturesForAddress 40 CU.
     getTokenLargestAccounts CU remains UNVERIFIED (not in the
     published table found).

Probes 1–2 need the Chainstack key (BLOCKED until it lands);
probe 3 needs no key and runs live here. The Alchemy health probe
needs the Alchemy key (BLOCKED — the key returns HTTP 401; the user
is re-entering it via secure entry).

Every probe result is a plain dict: {"probe": ..., "status":
"ok"|"failed"|"blocked", "detail": ..., "http_status": ...,
"error_code": ...}. Nothing here writes a key or logs key material.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from . import rpc_client as rpc_mod
from daemon import solana_ids as _solana_ids

# A real, well-known mainnet mint used only as a read probe target
# (SOL wrapped mint — public, stable, no user data). Canonical value
# lives in daemon/solana_ids.py (Phase 2).
PROBE_MINT = _solana_ids.WSOL_MINT
PUMP_PROGRAM = _solana_ids.PUMP_PROGRAM_ID


def _probe_call(url, method, params, timeout=12):
    """Raw JSON-RPC call returning a probe-shaped dict. Never raises."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode()
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = getattr(resp, "status", 200)
            parsed = json.loads(raw.decode("utf-8", "replace"))
            return {"http_status": status, "body": parsed,
                    "elapsed_s": round(time.monotonic() - start, 3)}
    except urllib.error.HTTPError as exc:
        raw = exc.read() if hasattr(exc, "read") else b""
        try:
            parsed = json.loads(raw.decode("utf-8", "replace")) if raw else {}
        except ValueError:
            parsed = {}
        return {"http_status": exc.code, "body": parsed,
                "elapsed_s": round(time.monotonic() - start, 3)}
    except Exception as exc:
        return {"http_status": None, "body": {},
                "elapsed_s": round(time.monotonic() - start, 3),
                "transport_error": str(exc)[:200]}


def probe_public_get_transaction():
    """Probe 3: does the public endpoint 403 getTransaction
    (jsonParsed)? Uses a real call against the public endpoint —
    no key needed. Returns status ok/failed with the observed
    HTTP status and JSON-RPC error code (or 'no-403' when it
    succeeds)."""
    # getSlot first (cheap liveness check), then getTransaction on a
    # signature that certainly exists is not available without a
    # known signature; use getSignaturesForAddress on the pump
    # program to obtain one, then fetch it.
    sigs = _probe_call(rpc_mod.PUBLIC_URL, "getSignaturesForAddress",
                       [PUMP_PROGRAM, {"limit": 1}])
    if sigs["http_status"] != 200 or not (sigs["body"] or {}).get("result"):
        return {"probe": "public_getTransaction_403",
                "status": "failed",
                "detail": "could not obtain a probe signature from "
                          "public getSignaturesForAddress",
                "http_status": sigs["http_status"],
                "error_code": ((sigs["body"] or {}).get("error") or {}).get("code")}
    sig = sigs["body"]["result"][0]["signature"]
    tx = _probe_call(rpc_mod.PUBLIC_URL, "getTransaction",
                     [sig, {"encoding": "jsonParsed",
                            "maxSupportedTransactionVersion": 0}])
    err = (tx["body"] or {}).get("error") or {}
    if tx["http_status"] == 200 and (tx["body"] or {}).get("result") is not None:
        return {"probe": "public_getTransaction_403", "status": "ok",
                "detail": "public getTransaction(jsonParsed) SUCCEEDED "
                          "— the 403 claim is FALSE for this call",
                "http_status": 200, "error_code": None,
                "elapsed_s": tx["elapsed_s"]}
    return {"probe": "public_getTransaction_403", "status": "failed",
            "detail": "public getTransaction did not return a result",
            "http_status": tx["http_status"],
            "error_code": err.get("code"),
            "error_message": str(err.get("message", ""))[:200],
            "elapsed_s": tx["elapsed_s"]}


def probe_chainstack_methods(home=None):
    """Probes 1–2: Chainstack getSignaturesForAddress serving and
    getProgramAccounts error code. BLOCKED until the Chainstack
    endpoint is configured."""
    endpoint = rpc_mod.chainstack_endpoint(home=home)
    if not endpoint:
        return [
            {"probe": "chainstack_getSignaturesForAddress",
             "status": "blocked",
             "detail": "no Chainstack endpoint configured "
                       "(CHAINSTACK_ENDPOINT / file); key outstanding"},
            {"probe": "chainstack_getProgramAccounts",
             "status": "blocked",
             "detail": "no Chainstack endpoint configured "
                       "(CHAINSTACK_ENDPOINT / file); key outstanding"},
        ]
    out = []
    sigs = _probe_call(endpoint, "getSignaturesForAddress",
                       [PUMP_PROGRAM, {"limit": 1}])
    err = (sigs["body"] or {}).get("error") or {}
    out.append({
        "probe": "chainstack_getSignaturesForAddress",
        "status": "ok" if sigs["http_status"] == 200 and
        (sigs["body"] or {}).get("result") is not None else "failed",
        "detail": "served" if sigs["http_status"] == 200 else
        "not served on Developer (record the actual error code)",
        "http_status": sigs["http_status"],
        "error_code": err.get("code"),
        "error_message": str(err.get("message", ""))[:200],
        "elapsed_s": sigs["elapsed_s"]})
    prog = _probe_call(
        endpoint, "getProgramAccounts",
        [PUMP_PROGRAM, {"encoding": "base64", "filters": [
            {"dataSize": 100}]}])
    err2 = (prog["body"] or {}).get("error") or {}
    out.append({
        "probe": "chainstack_getProgramAccounts",
        "status": "ok" if prog["http_status"] == 200 else "failed",
        "detail": "served" if prog["http_status"] == 200 else
        "paid-only on Developer (record the actual error code)",
        "http_status": prog["http_status"],
        "error_code": err2.get("code"),
        "error_message": str(err2.get("message", ""))[:200],
        "elapsed_s": prog["elapsed_s"]})
    return out


def probe_alchemy_health(home=None):
    """Alchemy health probe. BLOCKED until a valid key exists — the
    current key returns HTTP 401 and the user is re-entering it via
    secure entry. Do NOT treat Alchemy as verified until this probe
    returns ok."""
    url = rpc_mod.alchemy_url(home=home)
    if not url:
        return {"probe": "alchemy_health", "status": "blocked",
                "detail": "no Alchemy key configured "
                          "(ALCHEMY_API_KEY / $HOME/alchemy/api_key)"}
    res = rpc_mod.rpc("alchemy", "getHealth", [], timeout=12, home=home)
    if res["kind"] == "ok":
        return {"probe": "alchemy_health", "status": "ok",
                "detail": "Alchemy getHealth returned ok",
                "elapsed_s": round(res["elapsed"], 3)}
    if res["kind"] == "rate_limited":
        return {"probe": "alchemy_health", "status": "failed",
                "detail": "Alchemy rate-limited the health probe",
                "http_status": res.get("http_status"),
                "rate_limit_kind": res.get("rate_limit_kind")}
    if res.get("http_status") == 401:
        return {"probe": "alchemy_health", "status": "failed",
                "detail": "Alchemy returned HTTP 401 — key value "
                          "rejected, not the setup; re-enter just the "
                          "key (not the full endpoint URL)",
                "http_status": 401}
    return {"probe": "alchemy_health", "status": "failed",
            "detail": "Alchemy health probe kind=%s" % res["kind"],
            "http_status": res.get("http_status")}


def run_probes(home=None):
    """Run every probe that can run; blocked ones report blocked.
    Returns a list of probe dicts (never raises)."""
    results = [probe_public_get_transaction(),
               probe_alchemy_health(home=home)]
    results.extend(probe_chainstack_methods(home=home))
    results.append({
        "probe": "alchemy_rps_25_vs_15",
        "status": "ok",
        "detail": "RESOLVED from Alchemy's own docs 2026-11-22: Free "
                  "is 300 CU/s account-level (10s rolling window), "
                  "~15 req/s; '25 RPS' is a secondary claim, not "
                  "official. Scheduler's 5/s is under either figure.",
    })
    results.append({
        "probe": "alchemy_per_method_cu",
        "status": "ok",
        "detail": "RESOLVED from Alchemy's published Solana CU "
                  "table: account reads 10 CU; getSlot/"
                  "getProgramAccounts/getMultipleAccounts/"
                  "sendTransaction/simulateTransaction 20 CU; "
                  "getTransaction/getBlock/getSignaturesForAddress "
                  "40 CU. getTokenLargestAccounts CU remains "
                  "UNVERIFIED (not in the published table found).",
    })
    return results


if __name__ == "__main__":
    for probe in run_probes():
        print(json.dumps(probe))
