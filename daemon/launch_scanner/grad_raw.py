#!/usr/bin/env python3
"""Graduation RAW lane (2026-10-23, user-ordered): the friend's exact
game, measured head-to-head against the gated grad lane.

The user's words: "Build the every-graduation lane now — his coins
can't be missed." His friend's bot buys at graduation with NO safety
gate and has produced the wins the user keeps bringing (KIMCHI,
KWH). The gated grad lane (grad.py) can never answer whether the
gate helps or hurts, because it never buys what the gate blocks.
This lane is the other half of the experiment:

- Buys EVERY pump.fun graduation — no safety check, no veto, no
  runner rule, no score. His coins are a subset of all graduations,
  so by construction none of his coins can be missed.
- Detection is the LIVE PumpPortal migration stream (the same feed
  the main scanner receives graduations on in real time), NOT
  GeckoTerminal polling — GT indexed KWH's pool ~10 minutes after
  graduation, which is how the gated lane's window expired on it.
  A GT newest-pools backfill (30-min age window) covers stream gaps
  (reboots); dedupe-ever makes the overlap harmless, and every entry
  is stamped with its detection source so the ledger separates
  stream-fresh entries from backfilled ones.
- Everything else is the SAME machinery as the gated lane, so the
  two ledgers differ ONLY in the gate: $1 paper shots, honest
  (adverse) fills, the user's exit ladder, one entry per mint ever,
  $100 paper bankroll as the only volume limit (NO daily entry cap).
  Positions in unsellable traps close at 0 — that is the true price
  of his game, and measuring it honestly is the point.
- PRE-REGISTERED VERDICT (stamped into the ledger header): at 100
  closes, mean pnl per close <= 0 halts the lane permanently
  (killswitch lane "grad_raw", human-only re-enable); > 0 survives.

Implementation: grad.py's engine (ledger, fills, ladder, verdict)
loaded as an ISOLATED module instance via importlib, with lane
policy overridden on that instance only. The gated lane's module,
daemon, and ledger are untouched — the two lanes run in separate
processes with separate state. Exits run in this lane's own daemon
loop (~5s cycle); rt_sync is deliberately NOT shared, because
rt_sync hosts the gated engine instance.

Paper only. Nothing here touches real money, keys, or wallets.
Free-only: PumpPortal public stream + GeckoTerminal/DexScreener.
"""
import importlib.util
import logging
import os
import time

logger = logging.getLogger("forex_agent.daemon.launch_scanner.grad_raw")

try:
    import rt_sync as _rt_journal  # P7 reconciliation journal (fail-soft)
except Exception:  # pragma: no cover
    _rt_journal = None

# P7: stream-consumer freshness for the migration feed.
_FEED_STATE = {"healthy": None, "down_since": None}


def _note_feed_health(feed, now):
    """Track the PumpPortal feed's LIVE/STALE transitions; on
    recovery, journal the gap (positions' >20% moves during the gap
    are covered by the armed watcher / tape reconciliation)."""
    if feed is None:
        return
    try:
        healthy = bool(getattr(feed, "healthy", True))
    except Exception:
        return
    prev = _FEED_STATE["healthy"]
    if prev is None:
        _FEED_STATE["healthy"] = healthy
        if not healthy:
            _FEED_STATE["down_since"] = now
        return
    if healthy == prev:
        return
    _FEED_STATE["healthy"] = healthy
    if not healthy:
        _FEED_STATE["down_since"] = now
        logger.warning("grad_raw feed STALE (stream down)")
        return
    down = _FEED_STATE["down_since"]
    _FEED_STATE["down_since"] = None
    logger.warning("grad_raw feed LIVE again")
    if down is not None and _rt_journal is not None:
        try:
            _rt_journal.journal_reconciliation({
                "ts": now, "source": "grad-raw-feed",
                "gap_s": round(now - down, 1),
                "note": "migration stream reconnected; GT backfill "
                        "covers the gap window"})
        except Exception:
            pass

HOME = os.environ.get("FOREX_AGENT_HOME", "/home/hatch/.forex-agent")
LEDGER_PATH = os.path.join(HOME, "grad_raw_ledger.json")
LANE = "grad_raw"
CHAIN = "solana"

BANKROLL_START = 100.00
NOTIONAL_USD = 1.00
MAX_OPEN = 150            # headroom only — the $100 bankroll binds first
DAILY_ENTRY_CAP = 100000  # NO daily cap by design; bankroll is the limit
MAX_GRAD_AGE_S = 1800.0   # 30-min window (backfill must survive GT lag)
VERDICT_SAMPLE_CLOSES = 100

_GRAD_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "grad.py")


# ---- engine (isolated grad.py instance with raw policy) -----------------

def _no_safety_gate(mint):
    """The defining policy of this lane: there is NO safety gate.
    Signature matches grad._safety_ok. Returns a pass with no report
    — the entry snapshot therefore honestly shows no safety data."""
    return True, "", None, False


def _no_veto(mint, symbol, safety_report):
    """No veto engine on this lane. Signature matches grad._veto_ok."""
    return True, ""


def _preregistration():
    """Verdict terms for the RAW lane, stamped into its ledger header
    at creation (same anti-quiet-change rule as grad.py)."""
    return {
        "lane": LANE,
        "sample_closes": VERDICT_SAMPLE_CLOSES,
        "rule": ("At >= %d closes, if mean pnl per close <= 0 the lane "
                 "halts permanently (killswitch lane 'grad_raw'); "
                 "if > 0 the lane survived its sample. Re-enable is "
                 "human-only." % VERDICT_SAMPLE_CLOSES),
        "killswitch_cfg": {"window": 100, "min_trades": 100,
                           "halt": True},
        "terms": {
            "notional_usd": NOTIONAL_USD,
            "max_open": MAX_OPEN,
            "daily_entry_cap": None,  # none — bankroll-bound by design
            "max_grad_age_s": MAX_GRAD_AGE_S,
            "runner_rule_applies": False,
            "safety_gate": "NONE (user-ordered exact copy of the "
                           "friend's no-gate graduation game)",
            "veto": "NONE",
            "detection": "PumpPortal migration stream (live) + "
                         "GeckoTerminal backfill (30-min window)",
            "ladder": "50%@2x / 25%@3x / 25% trail 30% / -50% stop / 24h",
        },
        "registered_ts": time.time(),
    }


def make_engine():
    """Load grad.py as a fresh, isolated module and override its lane
    policy for the RAW lane. The gated lane's own module instance is
    never touched. Never raises on import shape — grad.py's deps are
    resolved by its own import block."""
    spec = importlib.util.spec_from_file_location("grad_raw_engine",
                                                  _GRAD_PY)
    eng = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eng)
    eng.LEDGER_PATH = LEDGER_PATH
    eng.LANE = LANE
    eng.MAX_OPEN = MAX_OPEN
    eng.DAILY_ENTRY_CAP = DAILY_ENTRY_CAP
    eng.MAX_GRAD_AGE_S = MAX_GRAD_AGE_S
    eng._safety_ok = _no_safety_gate
    eng._veto_ok = _no_veto
    eng._preregistration = _preregistration
    return eng


# ---- detection ------------------------------------------------------------

def migration_to_candidate(item, now=None):
    """Convert one PumpPortalFeed migration dict into a grad-engine
    candidate row. None for anything that is not a pump.fun
    graduation to PumpSwap/Raydium. Never raises."""
    try:
        if not isinstance(item, dict):
            return None
        if item.get("source") != "pumpportal-migration":
            return None
        mint = str(item.get("mint") or "")
        if not mint.endswith("pump"):
            return None
        extra = item.get("extra") or {}
        dex = str(extra.get("migration_pool") or "").lower()
        # Venue aliases (2026-10-23 repair): live PumpPortal payloads
        # say "pump-amm" for PumpSwap — normalize here too so a raw
        # (unparsed-by-pumpportal.py) item still folds. Fail closed on
        # anything genuinely unknown.
        if dex in ("pump-amm", "pump-fun-amm"):
            dex = "pumpswap"
        elif dex.startswith("raydium"):
            dex = "raydium"
        if dex not in ("pumpswap", "raydium"):
            return None
        now = time.time() if now is None else now
        created = float(item.get("created_ts") or 0) or now
        return {
            "mint": mint,
            "symbol": str(item.get("symbol") or "?")[:32],
            "created_ts": created,
            "dex": dex,
            "pool_address": str(extra.get("market_id") or ""),
            "reserve_usd": 0.0,
            "fdv_usd": 0.0,
            "source": "pumpportal-migration",
        }
    except Exception:
        return None


def _stamp_detection(engine, mint, source):
    """Record HOW this entry was detected (stream vs backfill) and
    that no gate applied, on the open position — so the two entry
    classes can be scored separately at verdict time."""
    try:
        with engine._ledger_lock():
            d = engine._read()
            pos = d["positions"].get(mint)
            if pos is not None:
                pos["source"] = "graduation-raw"
                ef = pos.setdefault("entry_features", {})
                ef["detection"] = source
                ef["gate"] = "none"
                engine._write(d)
    except Exception:
        pass


def scan_once(engine, feed=None, gt_rows=None, now=None,
              on_items=None):
    """One detection cycle for the RAW lane: drain the migration
    stream, merge stream + GT-backfill candidates into the engine
    watchlist, and attempt a no-gate entry for everything still in
    its age window. `on_items` (P8) receives the raw drained stream
    items (births + migrations) for observers like the dossier
    builder. Returns counters. Never raises."""
    out = {"stream": 0, "pools": 0, "watching": 0, "opened": 0,
           "skipped": 0, "dead": 0}
    try:
        return _scan_once(engine, feed, gt_rows, out, now, on_items)
    except Exception as e:
        logger.warning("grad_raw scan_once failed: %s", e)
        return out


def _scan_once(engine, feed, gt_rows, out, now, on_items=None):
    now = time.time() if now is None else now
    engine.ensure_ledger()
    try:
        if engine._ks.is_halted(LANE):
            logger.warning("grad_raw scan: lane halted by killswitch "
                           "— no entries (exits still run)")
            return out
    except Exception:
        pass

    _note_feed_health(feed, now)
    rows = []
    if feed is not None:
        try:
            items = feed.drain() or []
            if on_items is not None:
                try:
                    on_items(items)
                except Exception:
                    pass
            for item in items:
                cand = migration_to_candidate(item, now)
                if cand is not None:
                    rows.append(cand)
                    out["stream"] += 1
        except Exception:
            pass
    if gt_rows:
        out["pools"] = len(gt_rows)
        for p in gt_rows:
            row = dict(p)
            row.setdefault("source", "geckoterminal-backfill")
            rows.append(row)

    with engine._ledger_lock():
        d = engine._read()
        for row in rows:
            mint = str(row.get("mint") or "")
            if not mint or mint in d["positions"] or \
                    mint in d["dead_mints"] or \
                    any(c.get("mint") == mint for c in d["closes"]):
                continue
            if mint in d["watchlist"]:
                continue  # first detection source wins the stamp
            if engine.is_graduation_candidate(row, now) is None:
                continue
            row = dict(row)
            row.setdefault("first_seen_ts", now)
            d["watchlist"][mint] = row
        for mint, row in list(d["watchlist"].items()):
            if engine.is_graduation_candidate(row, now) is None:
                d["dead_mints"][mint] = {
                    "ts": now, "reason": "window expired"}
                del d["watchlist"][mint]
                out["dead"] += 1
        cutoff = now - engine.DEAD_TTL_S
        d["dead_mints"] = {m: v for m, v in d["dead_mints"].items()
                           if float(v.get("ts") or 0) >= cutoff}
        watch = list(d["watchlist"].values())
        engine._write(d)
    out["watching"] = len(watch)

    for cand in watch:
        opened, _why, final = engine.consider_candidate(cand, now)
        if opened:
            out["opened"] += 1
            _stamp_detection(engine, str(cand.get("mint") or ""),
                             str(cand.get("source") or "watchlist"))
        else:
            out["skipped"] += 1
            if final:
                with engine._ledger_lock():
                    d = engine._read()
                    d["watchlist"].pop(str(cand.get("mint") or ""),
                                       None)
                    engine._write(d)
    return out


def account_state(engine):
    """Read-only summary via the engine. Never raises."""
    try:
        return engine.account_state()
    except Exception:
        return {}
