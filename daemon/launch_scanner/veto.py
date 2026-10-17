"""Exclusion-first veto engine: hard vetoes applied BEFORE any paper entry.

From the 2026-10-16 deep research (MELT, Georgia Tech, 41,470 launches):
- The only approach with measured loss reduction (60% -> 30% simulated loss)
  was exclusion-first: veto the worst candidates instead of picking winners.
- Raw holder concentration is nearly useless (ablation drop 0.0036).
- Entity-adjusted (bundle) concentration is the #2 signal family (drop 0.0278).
- Market-activity / wash-trade features are #1 (drop 0.0360).
- 36.5% of supply sits in coordinated/bundled wallets invisible to raw data.
- 21.4% of pre-migration transactions are wash trades.

This module unifies the existing fragmented checks into ONE hard-veto layer:
  1. bundle.analyze()          -> entity-adjusted concentration (HARD veto)
  2. holder_tracker.wash_detected() -> bump-bot wash pattern (HARD veto)
  3. deployer_tracker          -> repeat-rug / factory deployers (HARD veto)
  4. safety.check_token()      -> RugCheck hard fails (already hard, kept)

veto_check(mint, chain, context) -> dict(passed, vetoes, flags, details)
  passed=False -> DO NOT ENTER, drop silently. No score can override a veto.
  Never raises; unknown -> fail-open with flag (veto only on positive evidence).

Vetoes are logged to ~/.forex-agent/veto_log.jsonl for measurement:
which vetoes fire, on what, and whether vetoed coins later ran (counterfactual).
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("forex_agent.daemon.launch_scanner.veto")

_HOME = Path(os.environ.get("FOREX_AGENT_HOME", Path.home() / ".forex-agent"))
_VETO_LOG = _HOME / "veto_log.jsonl"

# Thresholds (from research + existing code)
BUNDLE_MAX_CLUSTER_PCT = 30.0   # entity-adjusted cluster share of supply
WASH_TX_FLOOR = 50               # txns/5min with flat holders = wash
DEPLOYER_MIN_LAUNCHES_VETO = 3  # >=3 launches, 0 survivors = near-veto -> veto
TOP10_MAX_PCT = 40.0            # RugCheck top-10 concentration veto


def _log_veto(mint: str, symbol: str, chain: str, vetoes: List[str],
              details: Dict[str, Any]) -> None:
    """Append a veto record for counterfactual measurement."""
    try:
        rec = {
            "ts": time.time(),
            "mint": mint,
            "symbol": symbol,
            "chain": chain,
            "vetoes": vetoes,
            "details": details,
        }
        with open(_VETO_LOG, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass  # logging never blocks trading


def _check_bundle(mint: str) -> tuple[bool, str, Dict]:
    """Entity-adjusted concentration veto via funding-graph clustering."""
    try:
        from . import bundle
        deep = bundle.analyze(mint, max_cluster_pct=BUNDLE_MAX_CLUSTER_PCT)
        if not deep.get("passed"):
            fails = "; ".join(deep.get("fails", ["bundled supply"]))
            return False, f"bundle:{fails}", deep
        return True, "", deep
    except Exception as e:
        # Fail-open on infrastructure error, but flag it
        return True, "", {"unknown": True, "error": str(e)[:100]}


def _check_wash(mint: str, tx_count_5m: Optional[int]) -> tuple[bool, str, Dict]:
    """Bump-bot wash pattern: high txns + flat holder velocity."""
    if tx_count_5m is None:
        return True, "", {"unknown": True, "reason": "no txn data"}
    try:
        from . import holder_tracker
        if holder_tracker.wash_detected(mint, tx_count_5m):
            return False, "wash:bump-bot pattern (txns up, holders flat)", {
                "tx_count_5m": tx_count_5m}
        return True, "", {"tx_count_5m": tx_count_5m}
    except Exception as e:
        return True, "", {"unknown": True, "error": str(e)[:100]}


def _check_deployer(mint: str, chain: str) -> tuple[bool, str, Dict]:
    """Repeat-rug / factory deployer hard veto (was score penalty, now veto)."""
    if chain.lower() != "solana":
        return True, "", {"skipped": "non-solana"}
    try:
        from . import deployers as deployer_mod
        from . import deployer_tracker
        dep = deployer_mod.resolve_deployer(mint, "solana")
        if not dep:
            return True, "", {"unknown": True, "reason": "deployer unresolvable"}
        ds = deployer_tracker.deployer_score(dep)
        if ds.get("is_factory"):
            return False, "deployer:fee-farming factory", ds
        # Repeat launcher with zero survivors -> veto (research: near-veto)
        detail = ds.get("detail", {}) if isinstance(ds, dict) else {}
        launches = detail.get("launches", ds.get("launches", 0))
        runners = detail.get("runners", ds.get("runners", 0))
        if isinstance(launches, int) and launches >= DEPLOYER_MIN_LAUNCHES_VETO \
                and runners == 0:
            return False, (
                f"deployer:repeat-rug ({launches} launches, 0 runners)"), ds
        return True, "", ds
    except Exception as e:
        return True, "", {"unknown": True, "error": str(e)[:100]}


def _check_concentration(report: Optional[Dict]) -> tuple[bool, str, Dict]:
    """RugCheck top-holder concentration veto (fast, no extra RPC)."""
    if not report:
        return True, "", {"unknown": True, "reason": "no safety report"}
    try:
        top10 = None
        for h in (report.get("topHolders") or [])[:10]:
            pass
        holders = report.get("topHolders") or []
        if holders:
            top10 = sum(float(h.get("pct", 0) or 0) for h in holders[:10])
        if top10 is not None and top10 > TOP10_MAX_PCT:
            return False, f"concentration:top10 {top10:.1f}% > {TOP10_MAX_PCT}%", {
                "top10_pct": round(top10, 1)}
        return True, "", {"top10_pct": round(top10, 1) if top10 else None}
    except Exception as e:
        return True, "", {"unknown": True, "error": str(e)[:100]}


def veto_check(mint: str, chain: str = "solana", symbol: str = "",
               safety_report: Optional[Dict] = None,
               tx_count_5m: Optional[int] = None,
               run_bundle: bool = True) -> Dict[str, Any]:
    """Run all hard vetoes. Returns dict(passed, vetoes, flags, details).

    passed=False means DO NOT ENTER under any circumstances — no score,
    no bonus, no lane can override a veto.
    """
    vetoes: List[str] = []
    flags: List[str] = []
    details: Dict[str, Any] = {}

    # 1. Concentration (cheap, from existing RugCheck report)
    ok, reason, det = _check_concentration(safety_report)
    details["concentration"] = det
    if not ok:
        vetoes.append(reason)
    elif det.get("unknown"):
        flags.append("concentration:unknown")

    # 2. Wash-trade pattern (cheap, in-memory holder velocity)
    ok, reason, det = _check_wash(mint, tx_count_5m)
    details["wash"] = det
    if not ok:
        vetoes.append(reason)
    elif det.get("unknown"):
        flags.append("wash:unknown")

    # 3. Deployer (local registry lookup, cheap)
    ok, reason, det = _check_deployer(mint, chain)
    details["deployer"] = det
    if not ok:
        vetoes.append(reason)
    elif det.get("unknown"):
        flags.append("deployer:unknown")

    # 4. Bundle / entity-adjusted concentration (expensive RPC walk — last)
    if run_bundle and chain.lower() == "solana":
        ok, reason, det = _check_bundle(mint)
        details["bundle"] = {
            k: v for k, v in det.items()
            if k in ("passed", "cluster_pct", "fails", "flags", "unknown",
                     "error")}
        if not ok:
            vetoes.append(reason)
        elif det.get("unknown"):
            flags.append("bundle:unknown")
    else:
        details["bundle"] = {"skipped": True}

    passed = not vetoes
    if not passed:
        _log_veto(mint, symbol, chain, vetoes, details)
        logger.warning("VETO %s %s: %s", symbol, mint[:8], "; ".join(vetoes))

    return {
        "passed": passed,
        "vetoes": vetoes,
        "flags": flags,
        "details": details,
    }
