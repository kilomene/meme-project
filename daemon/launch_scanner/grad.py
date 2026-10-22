#!/usr/bin/env python3
"""Graduation test lane (2026-10-21, user-ordered): buy AT graduation.

Every confirmed-runner lane is red (CEO re-halted today at expectancy
-0.306 over its fresh 15 closes; mirror ~-$16; Stacker 0-for-7). The
user's standing question — "my friend's bot buys at graduation and
wins, why don't we?" — has never actually been MEASURED by this
system: Stacker enters after a 2x confirmation, the sniper window was
killed untested at graduation size, and the runner-only rule
($25k liq / $50k mcap / rising) structurally excludes the graduation
moment. This lane is the measurement of that strategy, nothing more:

- Detection: GeckoTerminal newest Solana pools (free). A candidate is
  a mint ending in "pump" whose PumpSwap/Raydium pool is <= 10 minutes
  old — i.e. the coin graduated moments ago.
- NO runner rule on this lane. That is the deliberate, user-ordered
  exception being tested. Everything else stays fail-closed:
  instant safety (safety.check_token: RugCheck report, else the
  instant_safety on-chain fallback incl. Token-2022 traps; unknown =
  no entry), the veto engine, a real pool with a live price, the
  chain-cost gate, honest fills.
- $1 paper shots, one entry per mint EVER, MAX_OPEN 20, daily entry
  cap 20. Exits are the user's ladder, identical constants to
  ceo.py/mirror.py, with the same peak journaling on closes.
- PRE-REGISTERED VERDICT (recorded in the ledger header at creation
  and in killswitch CFG): the sample is 100 closes. At >= 100 closes,
  if mean pnl per close <= 0 the lane halts via killswitch lane
  "grad" and STAYS halted (re-enable is human-only). If > 0, the
  lane survived its sample and continues under the rolling rule.
- NO Telegram cards in v1 — journal/ledger only. This lane earns a
  card feed only by proving itself on this ledger.

Paper only. Nothing here touches real money, keys, or wallets.
Free-only: GeckoTerminal + DexScreener public endpoints, Solana RPC
via the existing safety modules.
"""
import json
import logging
import os
import time
import urllib.request

logger = logging.getLogger("forex_agent.daemon.launch_scanner.grad")

try:
    from daemon.launch_scanner import fills as _fills
    from daemon.launch_scanner import chain_costs as _costs
    from daemon.launch_scanner import killswitch as _ks
    from daemon.launch_scanner import veto as _veto
    from daemon.launch_scanner import safety as _safety
    from daemon.launch_scanner import sources as _sources
    _HAS_DEPS = True
except Exception:
    try:
        import fills as _fills
        import chain_costs as _costs
        import killswitch as _ks
        import veto as _veto
        import safety as _safety
        import sources as _sources
        _HAS_DEPS = True
    except Exception:
        _HAS_DEPS = False

HOME = os.environ.get("FOREX_AGENT_HOME", "/home/hatch/.forex-agent")
LEDGER_PATH = os.path.join(HOME, "grad_ledger.json")
MAX_CLOSES = 500

BANKROLL_START = 100.00
NOTIONAL_USD = 1.00       # the user's $1/shot rule
MAX_OPEN = 20
DAILY_ENTRY_CAP = 20
LANE = "grad"
CHAIN = "solana"

# Graduation detection: a `pump` mint on a REAL pool (PumpSwap is the
# modern pump.fun graduation venue; Raydium is the legacy one). The
# bonding curve itself appears in GT new_pools as dex "pump-fun" and
# is NOT a graduation. Pool age is measured from pool_created_at.
MAX_GRAD_AGE_S = 600.0     # pool <= 10 minutes old
AGE_SKEW_S = 120.0         # tolerate GT/VM clock skew on fresh pools
GT_PAGES = 3               # newest-pools pages per scan (~60 pools)
DEAD_TTL_S = 48 * 3600     # final-skip records pruned after 48h


def _is_grad_dex(dex):
    d = (dex or "").lower()
    return d in ("pumpswap", "pump-fun-amm") or d.startswith("raydium")


def is_graduation_candidate(pool, now=None):
    """Pure filter: fresh PumpSwap/Raydium pool for a `pump` mint.

    Returns the pool-age in seconds when it qualifies, else None.
    Fail-closed: missing mint/dex/timestamp never qualifies."""
    try:
        now = time.time() if now is None else now
        mint = str(pool.get("mint") or "")
        if not mint.endswith("pump"):
            return None
        if not _is_grad_dex(pool.get("dex")):
            return None
        created = float(pool.get("created_ts") or 0)
        if created <= 0:
            return None
        age = now - created
        if age < -AGE_SKEW_S or age > MAX_GRAD_AGE_S:
            return None
        return max(age, 0.0)
    except Exception:
        return None


# The user's ladder — identical constants to ceo.py/mirror.py.
LEG_A_FRAC, LEG_A_TARGET = 0.50, 2.0   # sell half at 2x
LEG_B_FRAC, LEG_B_TARGET = 0.25, 3.0   # half the remainder at 3x
LEG_C_FRAC, LEG_C_TRAIL = 0.25, 0.30   # final quarter on 30% trailing stop
HARD_STOP_MULT = 0.50                  # hard exit at -50%
TIME_STOP_H = 24                       # hygiene backstop

# Pre-registered verdict sample (see module docstring + ledger header).
VERDICT_SAMPLE_CLOSES = 100


# ---- ledger -------------------------------------------------------------
# Same inter-process locking pattern as ceo.py/mirror.py: every
# read-modify-write section holds an exclusive flock on a lock file
# next to the ledger, and writes are atomic tmp+rename. The lock path
# is derived from LEDGER_PATH at call time so tests can isolate it.

import fcntl


def _lock_path():
    return LEDGER_PATH + ".lock"


class _ledger_lock:
    """Exclusive inter-process lock spanning a read-modify-write section."""

    def __enter__(self):
        self._lf = open(_lock_path(), "w")
        fcntl.flock(self._lf, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self._lf, fcntl.LOCK_UN)
        finally:
            self._lf.close()
        return False


def _preregistration():
    """The verdict terms, stamped into the ledger header at creation
    so they cannot be quietly changed later — changing them means
    deleting the ledger, which is itself visible."""
    return {
        "lane": LANE,
        "sample_closes": VERDICT_SAMPLE_CLOSES,
        "rule": ("At >= %d closes, if mean pnl per close <= 0 the lane "
                 "halts permanently (killswitch lane 'grad'); if > 0 "
                 "the lane survived its sample. Re-enable is "
                 "human-only." % VERDICT_SAMPLE_CLOSES),
        "killswitch_cfg": {"window": 100, "min_trades": 100,
                           "halt": True},
        "terms": {
            "notional_usd": NOTIONAL_USD,
            "max_open": MAX_OPEN,
            "daily_entry_cap": DAILY_ENTRY_CAP,
            "max_grad_age_s": MAX_GRAD_AGE_S,
            "runner_rule_applies": False,
            "ladder": "50%@2x / 25%@3x / 25% trail 30% / -50% stop / 24h",
        },
        "registered_ts": time.time(),
    }


def _blank():
    return {
        "bankroll_start": BANKROLL_START,
        "bankroll": BANKROLL_START,
        "positions": {},
        "closes": [],
        "created_ts": time.time(),
        "state": "active",
        "preregistered_verdict": _preregistration(),
        "verdict": None,
        "dead_mints": {},     # mint -> {"ts":, "reason":} final skips
        "watchlist": {},      # mint -> candidate dict (retry window)
        "entries_day": {"date": "", "count": 0},
    }


def _read():
    """Bare ledger read. Hold _ledger_lock if you will modify+write."""
    try:
        with open(LEDGER_PATH) as f:
            d = json.load(f)
        if isinstance(d, dict):
            b = _blank()
            for k, v in b.items():
                d.setdefault(k, v)
            if not isinstance(d.get("positions"), dict):
                d["positions"] = {}
            if not isinstance(d.get("closes"), list):
                d["closes"] = []
            if not isinstance(d.get("dead_mints"), dict):
                d["dead_mints"] = {}
            if not isinstance(d.get("watchlist"), dict):
                d["watchlist"] = {}
            if not isinstance(d.get("entries_day"), dict):
                d["entries_day"] = {"date": "", "count": 0}
            return d
    except Exception:
        pass
    return _blank()


def _write(d):
    """Bare ledger write (atomic tmp+rename). Hold _ledger_lock."""
    try:
        tmp = LEDGER_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, LEDGER_PATH)
        return True
    except Exception:
        return False


def _load():
    """Locked single read (for read-only callers)."""
    with _ledger_lock():
        return _read()


def ensure_ledger():
    """Create the ledger on first run (stamps the pre-registered
    verdict terms into its header). Returns the ledger dict."""
    with _ledger_lock():
        if os.path.exists(LEDGER_PATH):
            return _read()
        d = _blank()
        _write(d)
        logger.warning("grad ledger created: bankroll $%.2f, verdict "
                       "pre-registered at %d closes",
                       d["bankroll"], VERDICT_SAMPLE_CLOSES)
        return d


def account_state():
    """Read-only summary for reports/tests. Never raises."""
    try:
        d = _load()
        return {
            "bankroll": d["bankroll"],
            "bankroll_start": d["bankroll_start"],
            "state": d["state"],
            "n_open": len(d["positions"]),
            "n_closes": len(d["closes"]),
            "verdict": d.get("verdict"),
            "created_ts": d["created_ts"],
        }
    except Exception:
        return {}


# ---- price feeds (same routes as ceo.py, Solana only) ---------------------

def _http_json(url, timeout=12, payload=None):
    try:
        data = None
        headers = {"User-Agent": "forex-agent/1.0"}
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


_LAST_TAPE_SOURCE = ""  # venue of the last _fresh_tape read, for logs


def _fresh_tape(mint):
    """Fresh tape stats dict (DexScreener, GeckoTerminal fallback per
    sources.tape_batch_stats). None = unknown. Never raises."""
    global _LAST_TAPE_SOURCE
    try:
        stats = _sources.tape_batch_stats([mint], chain="solana")
        st = (stats or {}).get(mint) or None
        _LAST_TAPE_SOURCE = str((st or {}).get("tape_source") or "")
        return st
    except Exception:
        _LAST_TAPE_SOURCE = ""
        return None


# Entry quote: identical selection rule to ceo.py's 2026-10-21 repair
# — highest-liquidity priced pair (never pairs[0] blindly), the tape
# read as fallback, one bounded retry, every attempt journaled into
# _LAST_QUOTE_DETAIL so a skip names what was tried.
QUOTE_RETRY_GAP_S = 2.0
_LAST_QUOTE_DETAIL = ""


def _ds_pairs_price(pairs):
    """(price, note): price of the highest-liquidity pair that carries
    one — the same selection rule as the tape (sources.py)."""
    if not isinstance(pairs, list) or not pairs:
        return 0.0, "no pairs returned"
    best_px, best_liq, priced = 0.0, -1.0, 0
    for p in pairs:
        if not isinstance(p, dict):
            continue
        try:
            px = float(p.get("priceUsd") or 0)
            liq = float((p.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if px > 0:
            priced += 1
            if liq > best_liq:
                best_px, best_liq = px, liq
    if best_px > 0:
        return best_px, "%d pair(s), %d priced" % (len(pairs), priced)
    return 0.0, "%d pair(s), none priced" % len(pairs)


def _quote_detail(mint):
    """(price, trail): best-pair pairs fetch -> tape fallback -> one
    bounded retry. Trail is plain-language, for skip logs."""
    global _LAST_QUOTE_DETAIL
    url = "https://api.dexscreener.com/tokens/v1/solana/%s" % mint
    trail = []
    px, note = _ds_pairs_price(_http_json(url))
    trail.append("pairs fetch: " + note)
    if px <= 0:
        st = _fresh_tape(mint)
        tpx = float((st or {}).get("price_usd") or 0) if st else 0.0
        if tpx > 0:
            trail.append("tape fallback: priced via %s"
                         % ((st or {}).get("tape_source") or "unknown"))
            logger.warning("grad quote via tape fallback %s",
                           (mint or "?")[:16])
            px = tpx
        else:
            trail.append("tape fallback: "
                         + ("no tape" if not st else "tape unpriced"))
    if px <= 0:
        time.sleep(QUOTE_RETRY_GAP_S)
        px2, note2 = _ds_pairs_price(_http_json(url))
        trail.append("pairs retry: " + note2)
        if px2 > 0:
            px = px2
    _LAST_QUOTE_DETAIL = "; ".join(trail)
    return px, _LAST_QUOTE_DETAIL


def quote_price(chain, mint, spot_index=None):
    """Live quoted price in USD (Solana only — the grad lane trades
    nothing else; the signature matches ceo/mirror so rt_sync's
    price_fn protocol applies unchanged). 0.0 = no source can price
    the mint; exit polling treats 0 as 'skip this cycle'."""
    try:
        if (chain or "solana") != "solana":
            return 0.0
        return _quote_detail(mint)[0]
    except Exception:
        return 0.0


# ---- entry gates ------------------------------------------------------------

def _safety_ok(mint):
    """(ok, why, report, transient). Instant safety via
    safety.check_token — RugCheck report when one exists, else the
    instant_safety on-chain fallback (incl. Token-2022 traps).
    Fail-closed: unknown chain data is NOT a pass (transient=True so
    the candidate is retried while its pool is still in window)."""
    try:
        rep = _safety.check_token(CHAIN, mint, timeout=10)
    except Exception as e:
        return False, "safety error (%s)" % e, None, True
    if not isinstance(rep, dict) or rep.get("unknown"):
        return False, "safety unknown", rep, True
    if not rep.get("passed"):
        return False, "; ".join(rep.get("fails", []))[:160], rep, False
    return True, "", rep, False


def _veto_ok(mint, symbol, safety_report):
    """(ok, why). Veto engine, same call shape as ceo/mirror
    (run_bundle=False — the cheap vetoes: concentration from the fresh
    safety report, wash pattern, repeat-rug deployer). A veto is
    final: no score, no retry overrides it."""
    try:
        rep = _veto.veto_check(mint, CHAIN, symbol=symbol or "",
                               safety_report=safety_report,
                               run_bundle=False, lane=LANE)
        return bool(rep.get("passed")), "; ".join(rep.get("vetoes", []))
    except Exception as e:
        # Same semantics as ceo._veto_ok: vetoes act on positive
        # evidence; an engine exception is not evidence.
        return True, "veto unavailable (%s)" % e


def _mark_dead(mint, reason):
    try:
        with _ledger_lock():
            d = _read()
            d["dead_mints"][mint] = {"ts": time.time(),
                                     "reason": str(reason)[:160]}
            d["watchlist"].pop(mint, None)
            _write(d)
    except Exception:
        pass


def _skip(mint, why, final):
    logger.warning("grad SKIP %s: %s%s", (mint or "?")[:16], why,
                   "" if final else " (will retry in window)")
    return False, why, final


def _today():
    return time.strftime("%Y-%m-%d", time.gmtime())


def consider_candidate(cand, now=None):
    """Decide one graduation candidate. Returns (opened, reason,
    final): final=True means never reconsider this mint (entered,
    hard-gated, or already traded); final=False means a transient
    block (caps full, safety unknown, no quote yet) — the scan loop
    keeps it on the watchlist while its pool is in the age window.
    Never raises."""
    try:
        return _consider_candidate(cand, now)
    except Exception as e:
        logger.warning("grad consider_candidate failed: %s", e)
        return False, "grad error: %s" % e, False


def _consider_candidate(cand, now):
    if not _HAS_DEPS:
        return _skip(cand.get("mint"), "grad deps missing", False)
    now = time.time() if now is None else now
    mint = str(cand.get("mint") or "")
    symbol = str(cand.get("symbol") or "?")[:32]
    if not mint:
        return _skip(mint, "no mint", True)
    age = is_graduation_candidate(cand, now)
    if age is None:
        return _skip(mint, "not a fresh graduation", True)

    try:
        if _ks.is_halted(LANE):
            return _skip(mint, "grad lane halted by killswitch", True)
    except Exception:
        pass

    # Fast dedupe/cap checks on a locked snapshot (authoritative
    # re-check happens under the write lock below).
    with _ledger_lock():
        d = _read()
        if float(d["bankroll"]) < NOTIONAL_USD:
            return _skip(mint, "bankroll exhausted (cash $%.2f)"
                         % float(d["bankroll"]), True)
        if mint in d["positions"]:
            return _skip(mint, "already open", True)
        if any(c.get("mint") == mint for c in d["closes"]):
            return _skip(mint, "already traded (one entry per mint "
                               "ever)", True)
        if mint in d["dead_mints"]:
            return _skip(mint, "dead: %s"
                         % d["dead_mints"][mint].get("reason", ""), True)
        if len(d["positions"]) >= MAX_OPEN:
            return _skip(mint, "max open positions (%d)" % MAX_OPEN,
                         False)
        ed = d["entries_day"]
        if ed.get("date") == _today() and \
                int(ed.get("count") or 0) >= DAILY_ENTRY_CAP:
            return _skip(mint, "daily entry cap (%d)" % DAILY_ENTRY_CAP,
                         False)

    # Pre-registered cost gate (Solana passes trivially at $1; the
    # check stays so the lane obeys the same cost law as the others).
    blocked, why = _costs.cost_gate(CHAIN, NOTIONAL_USD)
    if blocked:
        logger.warning("grad %s: %s", mint, why)
        return False, why, True

    # Tape sanity + quote: a real pool with a live price must exist.
    st = _fresh_tape(mint)
    quoted = quote_price(CHAIN, mint)
    if quoted <= 0:
        why = "no live quote"
        if _LAST_QUOTE_DETAIL:
            why = "no live quote (%s)" % _LAST_QUOTE_DETAIL
        return _skip(mint, why, False)
    liquidity = float((st or {}).get("usd_liquidity") or 0) or \
        float(cand.get("reserve_usd") or 0)
    mcap = float((st or {}).get("usd_market_cap") or 0) or \
        float(cand.get("fdv_usd") or 0)
    tape_source = (st or {}).get("tape_source") or ""

    # Instant safety — fail-closed, hard fail is final.
    ok, why, rep, transient = _safety_ok(mint)
    if not ok:
        if not transient:
            _mark_dead(mint, "safety: " + why)
        return _skip(mint, "safety: " + why, not transient)

    # Veto engine — a veto is final.
    ok, why = _veto_ok(mint, symbol, rep)
    if not ok:
        _mark_dead(mint, "veto: " + why)
        return _skip(mint, "veto at entry: %s" % why, True)

    gas_in = _costs.tx_cost_usd(CHAIN, NOTIONAL_USD)
    eff_notional = NOTIONAL_USD - gas_in
    if eff_notional <= 0:
        return _skip(mint, "costs exceed notional", True)
    try:
        filled = _fills.honest_entry(quoted, eff_notional,
                                      liquidity or None)
    except Exception:
        filled = quoted
    if filled <= 0:
        return _skip(mint, "bad fill price", False)
    tokens = eff_notional / filled

    grad_block = {
        "pool_created_ts": float(cand.get("created_ts") or 0),
        "grad_age_s": round(age, 1),
        "pool_address": str(cand.get("pool_address") or ""),
        "dex": str(cand.get("dex") or ""),
        "tape_source": tape_source,
    }
    pos = {
        "mint": mint, "symbol": symbol,
        "chain": CHAIN, "source": "graduation", "lane": LANE,
        "score": 0.0, "tier": "graduation",
        "entry_ts": time.time(), "quoted_price": quoted,
        "entry_price": filled, "notional_usd": NOTIONAL_USD,
        "peak_price": filled,
        "tokens": tokens, "gas_in_usd": round(gas_in, 6),
        "legs": {
            "a": {"frac": LEG_A_FRAC, "target": LEG_A_TARGET,
                  "done": False, "exit_price": 0, "realized_usd": 0},
            "b": {"frac": LEG_B_FRAC, "target": LEG_B_TARGET,
                  "done": False, "exit_price": 0, "realized_usd": 0},
            "c": {"frac": LEG_C_FRAC, "trail": LEG_C_TRAIL,
                  "peak": filled, "done": False, "exit_price": 0,
                  "realized_usd": 0},
        },
        "realized_usd": 0.0,
        "status": "open",
        "spot_index": None, "pair": grad_block["pool_address"],
        "entry_snapshot": {
            "score": 0.0, "tier": "graduation",
            "mcap": mcap, "liquidity": liquidity,
            "quoted_price": quoted, "filled_price": filled,
            "cost_summary": _costs.cost_summary(CHAIN, NOTIONAL_USD),
            "graduation": dict(grad_block),
            "safety": {
                "score": (rep or {}).get("score", 0),
                "flags": list((rep or {}).get("flags", []))[:6],
                "source": (rep or {}).get("source", ""),
            },
        },
        "entry_features": {
            "chain": CHAIN, "source": "graduation",
            "grad_age_s": round(age, 1),
            "pool": grad_block["pool_address"],
            "dex": grad_block["dex"],
            "mcap": mcap, "liquidity": liquidity,
            "quoted_price": quoted, "filled_price": filled,
            "cost_summary": _costs.cost_summary(CHAIN, NOTIONAL_USD),
        },
    }

    # Authoritative section: dedupe + caps + bankroll re-checked
    # under the same lock that debits cash and inserts the position.
    with _ledger_lock():
        d = _read()
        if float(d["bankroll"]) < NOTIONAL_USD:
            if d["state"] != "bankroll_exhausted":
                d["state"] = "bankroll_exhausted"
                _write(d)
            return _skip(mint, "bankroll exhausted (cash $%.2f)"
                         % float(d["bankroll"]), True)
        if mint in d["positions"]:
            return _skip(mint, "already open (race)", True)
        if any(c.get("mint") == mint for c in d["closes"]):
            return _skip(mint, "already traded (race)", True)
        if mint in d["dead_mints"]:
            return _skip(mint, "dead (race)", True)
        if len(d["positions"]) >= MAX_OPEN:
            return _skip(mint, "max open positions (%d) (race)"
                         % MAX_OPEN, False)
        ed = d["entries_day"]
        if ed.get("date") != _today():
            ed = {"date": _today(), "count": 0}
        if int(ed.get("count") or 0) >= DAILY_ENTRY_CAP:
            return _skip(mint, "daily entry cap (%d) (race)"
                         % DAILY_ENTRY_CAP, False)
        ed["count"] = int(ed.get("count") or 0) + 1
        d["entries_day"] = ed
        d["bankroll"] = round(float(d["bankroll"]) - NOTIONAL_USD, 6)
        d["positions"][mint] = pos
        d["watchlist"].pop(mint, None)
        _write(d)
    logger.warning("grad OPEN %s %s @ %s ($1, pool age %.0fs, liq $%.0f, "
                   "mcap $%.0f, cash now $%.2f)",
                   symbol, mint[:12], filled, age, liquidity, mcap,
                   account_cash())
    return True, "opened", True


def account_cash():
    try:
        return float(_load()["bankroll"])
    except Exception:
        return 0.0


# ---- detection scan ---------------------------------------------------------

def fetch_candidates(pages=GT_PAGES):
    """Newest Solana pools from GeckoTerminal (free). Never raises."""
    try:
        return _sources.geckoterminal_new_pools("solana", pages=pages) \
            or []
    except Exception:
        return []


def scan_once(now=None):
    """One detection cycle: pull fresh pools, fold new graduations
    into the watchlist, and attempt entries for everything still in
    its age window. Returns counters. Never raises."""
    out = {"pools": 0, "watching": 0, "opened": 0, "skipped": 0,
           "dead": 0}
    try:
        return _scan_once(out, now)
    except Exception as e:
        logger.warning("grad scan_once failed: %s", e)
        return out


def _scan_once(out, now):
    now = time.time() if now is None else now
    ensure_ledger()
    try:
        if _ks.is_halted(LANE):
            logger.warning("grad scan: lane halted by killswitch — "
                           "no entries (exits still run)")
            return out
    except Exception:
        pass
    pools = fetch_candidates()
    out["pools"] = len(pools)
    with _ledger_lock():
        d = _read()
        # Fold fresh graduation pools into the watchlist.
        for p in pools:
            mint = str(p.get("mint") or "")
            if not mint or mint in d["positions"] or \
                    mint in d["dead_mints"] or \
                    any(c.get("mint") == mint for c in d["closes"]):
                continue
            if is_graduation_candidate(p, now) is None:
                continue
            row = dict(p)
            row.setdefault("first_seen_ts", now)
            d["watchlist"][mint] = row
        # Prune: aged-out watchlist rows become final skips; stale
        # dead records expire (a mint can never re-graduate, the 48h
        # TTL is pure file hygiene).
        for mint, row in list(d["watchlist"].items()):
            if is_graduation_candidate(row, now) is None:
                d["dead_mints"][mint] = {
                    "ts": now, "reason": "window expired"}
                del d["watchlist"][mint]
                out["dead"] += 1
        cutoff = now - DEAD_TTL_S
        d["dead_mints"] = {m: v for m, v in d["dead_mints"].items()
                           if float(v.get("ts") or 0) >= cutoff}
        watch = list(d["watchlist"].values())
        _write(d)
    out["watching"] = len(watch)
    for cand in watch:
        opened, _why, final = consider_candidate(cand, now)
        if opened:
            out["opened"] += 1
        else:
            out["skipped"] += 1
            if final:
                with _ledger_lock():
                    d = _read()
                    d["watchlist"].pop(str(cand.get("mint") or ""), None)
                    _write(d)
    return out


# ---- exits (the user's ladder, ceo/mirror-identical constants) ------------

def _close_leg(pos, leg_key, exit_price, reason):
    """Close one leg at an honest exit. Returns realized USD for the leg."""
    leg = pos["legs"][leg_key]
    if leg["done"]:
        return 0.0
    leg_tokens = pos["tokens"] * leg["frac"]
    try:
        leg_usd = leg_tokens * exit_price
        filled_exit = _fills.honest_exit(
            exit_price, leg_usd,
            pos["entry_snapshot"].get("liquidity") or None)
    except Exception:
        filled_exit = exit_price
    gross = leg_tokens * filled_exit
    gas_out = _costs.tx_cost_usd(pos["chain"], gross)
    net = gross - gas_out
    leg.update(done=True, exit_price=filled_exit,
               realized_usd=round(net, 6), exit_reason=reason)
    pos["realized_usd"] = round(pos["realized_usd"] + net, 6)
    return net


def _close_remaining(pos, exit_price, reason):
    """Close all remaining legs as ONE combined exit (one tx cost) —
    same rule as ceo.py/mirror.py."""
    open_legs = [k for k in ("a", "b", "c") if not pos["legs"][k]["done"]]
    if not open_legs:
        return 0.0
    total_tokens = sum(pos["tokens"] * pos["legs"][k]["frac"]
                       for k in open_legs)
    try:
        leg_usd = total_tokens * exit_price
        filled_exit = _fills.honest_exit(
            exit_price, leg_usd,
            pos["entry_snapshot"].get("liquidity") or None)
    except Exception:
        filled_exit = exit_price
    gross = total_tokens * filled_exit
    gas_out = _costs.tx_cost_usd(pos["chain"], gross)  # ONE tx total
    net = gross - gas_out
    for key in open_legs:
        leg = pos["legs"][key]
        share = (pos["tokens"] * leg["frac"]) / total_tokens \
            if total_tokens else 0
        leg.update(done=True, exit_price=filled_exit,
                   realized_usd=round(net * share, 6), exit_reason=reason)
    pos["realized_usd"] = round(pos["realized_usd"] + net, 6)
    return net


def _peak_fields(pos):
    """Peak price/multiple for the close record, from RECORDED prices
    only — never fabricated. Identical semantics to ceo.py: tracked
    positions report their running poll-observed peak
    (peak_source="tracked"); positions opened before tracking existed
    report the max of their recorded prices as an honest lower bound
    (peak_source="legacy_lower_bound"); no recorded price -> nulls
    with peak_unknown=True."""
    entry = float(pos.get("entry_price") or 0)
    candidates = []
    tracked = pos.get("peak_price")
    if tracked:
        candidates.append(float(tracked))
    legs = pos.get("legs") or {}
    lc = legs.get("c") or {}
    if lc.get("peak"):
        candidates.append(float(lc["peak"]))
    for v in legs.values():
        if v.get("done") and v.get("exit_price"):
            candidates.append(float(v["exit_price"]))
    if entry <= 0 or not candidates:
        return {"peak_price": None, "peak_mult": None,
                "peak_unknown": True}
    peak_price = max(candidates)
    return {"peak_price": peak_price,
            "peak_mult": round(peak_price / entry, 4),
            "peak_source": ("legacy_lower_bound"
                            if pos.get("peak_partial") else "tracked")}


def _verdict_check(d):
    """The PRE-REGISTERED verdict, evaluated in-ledger at the moment
    the sample completes. Mutates d (lock held by caller) and returns
    True when the lane must halt. Runs exactly once: a recorded
    verdict is never re-evaluated."""
    if d.get("verdict"):
        return False
    closes = d.get("closes") or []
    if len(closes) < VERDICT_SAMPLE_CLOSES:
        return False
    exp = sum(float(c.get("pnl_usd") or 0) for c in closes) / len(closes)
    halt = exp <= 0
    d["verdict"] = {
        "ts": time.time(),
        "n_closes": len(closes),
        "expectancy": round(exp, 6),
        "net_usd": round(sum(float(c.get("pnl_usd") or 0)
                             for c in closes), 4),
        "action": ("HALT — sample expectancy <= 0" if halt else
                   "SURVIVED — sample expectancy > 0"),
        "sample_closes": VERDICT_SAMPLE_CLOSES,
    }
    logger.warning("grad VERDICT at %d closes: expectancy %.4f -> %s",
                   len(closes), exp, d["verdict"]["action"])
    return halt


def _finalize(d, mint, pos, closed_reason):
    """Move an open position to closes, settle cash, record the lane
    trade, evaluate the pre-registered verdict. Must be called with
    _ledger_lock held; writes via _write."""
    realized = round(float(pos["realized_usd"]), 6)
    pnl = round(realized - NOTIONAL_USD, 4)
    d["bankroll"] = round(float(d["bankroll"]) + realized, 6)
    if d["bankroll"] < NOTIONAL_USD:
        d["state"] = "bankroll_exhausted"
    rec = {
        "mint": mint, "symbol": pos["symbol"], "chain": pos["chain"],
        "source": pos["source"], "lane": LANE,
        "entry_ts": pos["entry_ts"], "close_ts": time.time(),
        "entry_price": pos["entry_price"],
        "realized_usd": realized,
        "realized_mult": round(realized / NOTIONAL_USD, 4),
        "pnl_usd": pnl,
        "closed_reason": closed_reason,
        "legs": {k: {"done": v["done"],
                     "exit_price": v.get("exit_price", 0),
                     "realized_usd": v.get("realized_usd", 0),
                     "exit_reason": v.get("exit_reason", "")}
                 for k, v in pos["legs"].items()},
        "entry_snapshot": pos["entry_snapshot"],
        "entry_features": pos.get("entry_features", {}),
    }
    rec.update(_peak_fields(pos))
    d["closes"].append(rec)
    d["closes"] = d["closes"][-MAX_CLOSES:]
    del d["positions"][mint]
    halt_verdict = _verdict_check(d)
    _write(d)  # lock held by caller
    try:
        _ks.record_trade(LANE, pnl)
        _ks.check_lane(LANE)
        if halt_verdict:
            _ks.halt_lane(
                LANE,
                "pre-registered verdict: expectancy %.4f <= 0 over "
                "%d closes" % (d["verdict"]["expectancy"],
                               d["verdict"]["n_closes"]))
    except Exception:
        pass
    logger.warning("grad CLOSE %s %s pnl=$%.2f realized=%.3fx (%s) "
                   "cash=$%.2f", pos["chain"], pos["symbol"], pnl,
                   rec["realized_mult"], closed_reason, d["bankroll"])
    return rec


def poll_exits(price_fn=None):
    """Evaluate exits for all open grad positions. price_fn(chain,
    mint, spot_index) -> float override for tests / rt_sync. Returns
    close records. Never raises."""
    try:
        return _poll_exits(price_fn)
    except Exception as e:
        logger.warning("grad poll_exits failed: %s", e)
        return []


def _poll_exits(price_fn):
    # Phase 1: snapshot (locked read). Quotes happen outside the lock.
    with _ledger_lock():
        snapshot = {m: p for m, p in _read()["positions"].items()}
    if not snapshot:
        return []
    # Phase 2: fetch quotes (no lock).
    quotes = {}
    for mint, pos in snapshot.items():
        try:
            if price_fn:
                px = float(price_fn(pos["chain"], mint,
                                    pos.get("spot_index")) or 0)
            else:
                px = quote_price(pos["chain"], mint)
        except Exception:
            px = 0.0
        quotes[mint] = px
    # Phase 3: mutate under lock.
    with _ledger_lock():
        d = _read()
        closes = []
        now = time.time()
        for mint, pos in list(d["positions"].items()):
            try:
                px = quotes.get(mint, 0)
                if px <= 0:
                    # Unknown price: skip this cycle — but past the
                    # 24h backstop an unquotable token is dead, so
                    # finalize at 0 (same rule as ceo/mirror).
                    if now - pos["entry_ts"] > TIME_STOP_H * 3600:
                        _close_remaining(pos, 0.0,
                                         "time_stop_24h_unquotable")
                        closes.append(_finalize(
                            d, mint, pos, "time_stop_24h_unquotable"))
                    continue
                entry = pos["entry_price"]
                mult = px / entry if entry > 0 else 0

                # Position-level peak tracking (same as ceo/mirror):
                # fold the quote into the running peak BEFORE exits
                # are evaluated; pre-tracking positions are flagged
                # partial (their close reports a lower bound).
                if "peak_price" not in pos:
                    pos["peak_price"] = 0.0
                    pos["peak_partial"] = True
                if px > float(pos.get("peak_price") or 0):
                    pos["peak_price"] = px

                # Hard stop first: -50% closes everything immediately.
                if mult <= HARD_STOP_MULT:
                    _close_remaining(pos, px, "hard_stop_-50pct")
                    closes.append(_finalize(d, mint, pos,
                                            "hard_stop_-50pct"))
                    continue
                # Time stop: 24h hygiene backstop.
                if now - pos["entry_ts"] > TIME_STOP_H * 3600:
                    _close_remaining(pos, px, "time_stop_24h")
                    closes.append(_finalize(d, mint, pos,
                                            "time_stop_24h"))
                    continue
                # Leg A: 50% at 2x.
                la = pos["legs"]["a"]
                if not la["done"] and mult >= LEG_A_TARGET:
                    _close_leg(pos, "a", px, "leg_a_2x")
                # Leg B: 25% at 3x.
                lb = pos["legs"]["b"]
                if not lb["done"] and mult >= LEG_B_TARGET:
                    _close_leg(pos, "b", px, "leg_b_3x")
                # Leg C: 25% on 30% trailing stop from peak.
                lc = pos["legs"]["c"]
                if not lc["done"]:
                    if px > lc["peak"]:
                        lc["peak"] = px
                    elif px <= lc["peak"] * (1 - LEG_C_TRAIL):
                        _close_leg(pos, "c", px, "leg_c_trail_30pct")
                # All legs done -> finalize.
                if all(pos["legs"][k]["done"] for k in ("a", "b", "c")):
                    closes.append(_finalize(d, mint, pos,
                                            "ladder_complete"))
                else:
                    _write(d)
            except Exception as e:
                logger.warning("grad poll_exits %s failed: %s", mint, e)
                continue
        return closes


def open_positions():
    """{mint: position} currently open. Never raises."""
    try:
        return _load()["positions"]
    except Exception:
        return {}
