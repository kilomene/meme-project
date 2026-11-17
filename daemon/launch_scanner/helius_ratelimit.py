"""Shared Helius rate-limit guard for the launch scanner.

Both ``smartmoney`` and ``deployers`` hit the same Helius RPC endpoint with
the same API key, so they share one rate-limit bucket — and one cooldown.
Without coordination, each module retries blindly on HTTP 429 and the
combined hammering keeps the bucket empty (2026-10-07: 42k+ 429s in the
log, smart-money signal degraded to a limp).

Protocol (fail-soft, never raises):
- Before any Helius call: ``cooldown_remaining()`` — >0 means skip the
  call and return None, exactly like a failed request today.
- After a call: ``report_ratelimited()`` on HTTP 429, ``report_success()``
  on any successful response. Anything else (timeouts, 5xx, no key)
  leaves the cooldown untouched — only 429 engages the brake.

Backoff: 60s, doubling to a 600s cap, reset on first success. All state is
module-level (the daemons are single-process); stdlib only so tests can
import it freely.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from typing import Any, Dict, Optional

_BASE_BACKOFF_S = 60.0
_MAX_BACKOFF_S = 600.0


class RateGuard:
    """One rate-limit bucket: one guard per API key.

    The original module-level functions all shared a single bucket
    because ``smartmoney`` and ``deployers`` used one key. A second
    (discovery) key gets its own guard so research traffic never
    contends with the live signals' budget.
    """

    def __init__(self) -> None:
        self._cooldown_until = 0.0
        self._backoff_s = _BASE_BACKOFF_S

    def cooldown_remaining(self, now: float | None = None) -> float:
        """Seconds left on this guard's cooldown, 0 when clear."""
        t = time.time() if now is None else now
        return max(0.0, self._cooldown_until - t)

    def report_ratelimited(self, now: float | None = None) -> float:
        """Engage/extend the cooldown. Returns the seconds set."""
        t = time.time() if now is None else now
        self._cooldown_until = t + self._backoff_s
        set_for = self._backoff_s
        self._backoff_s = min(_MAX_BACKOFF_S, self._backoff_s * 2.0)
        return set_for

    def report_success(self) -> None:
        """A call got through — reset the backoff ladder."""
        self._backoff_s = _BASE_BACKOFF_S

    def reset(self) -> None:
        """Clear cooldown and backoff state."""
        self._cooldown_until = 0.0
        self._backoff_s = _BASE_BACKOFF_S


# The original shared bucket: smartmoney + deployers on the main key.
# Kept as module-level functions for backward compatibility.
_SHARED = RateGuard()


def cooldown_remaining(now: Optional[float] = None) -> float:
    """Seconds left on the shared cooldown, 0 when clear."""
    return _SHARED.cooldown_remaining(now)


def report_ratelimited(now: Optional[float] = None) -> float:
    """Engage/extend the cooldown. Returns the cooldown seconds set."""
    return _SHARED.report_ratelimited(now)


def report_success() -> None:
    """A call got through — reset the backoff ladder."""
    _SHARED.report_success()


def reset_for_tests() -> None:
    """Test hook: clear cooldown and backoff state."""
    _SHARED.reset()


def new_guard() -> RateGuard:
    """A fresh, independent rate-limit bucket (e.g. a second API key)."""
    return RateGuard()


# ------------------------------------------------- cross-process sharing
# 2026-11-16 (RPC-burn fix, Lever 2): the guard above is in-process
# only, so four trader processes plus the scanner each hammer the same
# two Helius keys with their own private cooldown — the fleet 429s
# itself. The shared guard below propagates one cooldown per KEY
# across processes via a small JSON state file, flock-protected for
# writers, atomically replaced (temp + os.replace, same pattern as
# killswitch.py). Readers need no lock: they always see a complete
# file. The file carries ONLY sha256 bucket ids + timestamps — never
# key material. Every operation is fail-soft: on any file/lock error
# the caller falls back to its in-process guard, never raises, never
# blocks (lock attempts are non-blocking with a bounded retry).

def bucket_id_for_key(key: str) -> str:
    """Stable, non-reversible bucket id for one Helius API key.

    sha256 hexdigest prefix — the key itself never enters the state
    file, a log line, or a test fixture."""
    try:
        return hashlib.sha256((key or "").encode("utf-8")).hexdigest()[:16]
    except Exception:
        return "unkeyed"


def _guard_home(home: Optional[str] = None) -> str:
    if home:
        return home
    return os.environ.get("FOREX_AGENT_HOME", "/home/hatch/.forex-agent")


class SharedGuard:
    """One rate-limit bucket per Helius key, shared across processes.

    Each process keeps an in-process RateGuard per bucket (fast path
    and fallback). The shared file propagates cooldowns fleet-wide:
    a 429 seen by ANY process engages the cooldown for EVERY process
    using that key, and a success clears it. The backoff ladder is
    adopted upward from the file; the cooldown itself is re-read from
    the file on every check (never copied into the local guard, so a
    fleet clear unblocks at once instead of sticking). Monotonic merge:
    a write never lowers another process's cooldown (except an
    explicit success-clear, which is the original "reset on first
    success" semantic).
    """

    def __init__(self, home: Optional[str] = None) -> None:
        self._home = _guard_home(home)
        self._state_file = os.path.join(self._home, "helius_guard.json")
        self._lock_file = os.path.join(self._home, "helius_guard.lock")
        self._local: Dict[str, RateGuard] = {}

    # -- file layer (fail-soft) -------------------------------------
    def _read_shared(self) -> Dict[str, Any]:
        try:
            with open(self._state_file, "r") as fh:
                data = json.load(fh)
            buckets = (data or {}).get("buckets") or {}
            return buckets if isinstance(buckets, dict) else {}
        except Exception:
            return {}

    def _write_shared(self, updates: Dict[str, Dict[str, float]],
                      clear: bool = False) -> bool:
        """Merge `updates` into the shared file (or replace on clear).

        Writers serialize on the lock file (non-blocking, bounded
        retries); the file itself is replaced atomically. Returns
        False when the shared write was skipped — the caller's local
        guard is still updated, so protection degrades to in-process
        only, never to nothing. Never raises.
        """
        try:
            os.makedirs(self._home, exist_ok=True)
            lock_fh = open(self._lock_file, "a+")
        except Exception:
            return False
        try:
            locked = False
            for _ in range(5):
                try:
                    fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except Exception:
                    time.sleep(0.01)
            if not locked:
                return False
            try:
                current = self._read_shared()
                for bucket, vals in updates.items():
                    if clear:
                        current[bucket] = dict(vals)
                    else:
                        prev = current.get(bucket) or {}
                        current[bucket] = {
                            "until": max(float(prev.get("until", 0.0)),
                                         float(vals.get("until", 0.0))),
                            "backoff": max(float(prev.get("backoff", 0.0)),
                                           float(vals.get("backoff", 0.0))),
                        }
                tmp = "%s.tmp.%d" % (self._state_file, os.getpid())
                with open(tmp, "w") as fh:
                    json.dump({"buckets": current}, fh)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self._state_file)
                return True
            finally:
                try:
                    fcntl.flock(lock_fh, fcntl.LOCK_UN)
                except Exception:
                    pass
        except Exception:
            return False
        finally:
            try:
                lock_fh.close()
            except Exception:
                pass

    # -- per-bucket API ----------------------------------------------
    def _local_guard(self, bucket: str) -> RateGuard:
        g = self._local.get(bucket)
        if g is None:
            g = RateGuard()
            self._local[bucket] = g
        return g

    def _adopt_shared(self, bucket: str) -> float:
        """Shared `until` for this bucket (0 when clear/absent).

        Also adopts the shared backoff upward into the local ladder so
        a process that reports without checking first still escalates
        correctly. Never raises; the local guard is the fallback."""
        try:
            shared = self._read_shared().get(bucket) or {}
            until = float(shared.get("until", 0.0) or 0.0)
            backoff = float(shared.get("backoff", 0.0) or 0.0)
            if backoff > 0:
                local = self._local_guard(bucket)
                local._backoff_s = max(local._backoff_s, backoff)
            return until
        except Exception:
            return 0.0

    def cooldown_remaining(self, bucket: str,
                           now: Optional[float] = None) -> float:
        """Seconds left on this key's fleet-wide cooldown, 0 when clear."""
        if not bucket:
            return 0.0
        t = time.time() if now is None else now
        local = self._local_guard(bucket)
        remaining = local.cooldown_remaining(t)
        # The shared file is the fleet truth and is re-read on every
        # check: a clear (until 0) unblocks at once. The local guard
        # is NEVER mutated here — adopting the shared `until` into it
        # made clears sticky (the local value survived the fleet
        # clear). Only the backoff ladder is adopted upward, which is
        # safe: it affects future report durations, never whether a
        # call may proceed.
        remaining = max(remaining, self._adopt_shared(bucket) - t)
        return max(0.0, remaining)

    def report_ratelimited(self, bucket: str,
                           now: Optional[float] = None) -> float:
        """Engage/extend this key's fleet-wide cooldown. Returns seconds."""
        if not bucket:
            return 0.0
        t = time.time() if now is None else now
        self._adopt_shared(bucket)
        local = self._local_guard(bucket)
        set_for = local.report_ratelimited(t)
        self._write_shared({bucket: {
            "until": t + set_for, "backoff": local._backoff_s}})
        return set_for

    def report_success(self, bucket: str) -> None:
        """A call got through — reset this key's ladder, fleet-wide.

        Deliberate divergence from the legacy in-process guard (whose
        report_success resets only the backoff ladder): a demonstrated
        success also clears the fleet-wide cooldown, so entries resume
        at once instead of waiting out the window. Self-correcting —
        if the bucket is still exhausted the next call 429s and the
        cooldown re-engages."""
        if not bucket:
            return
        local = self._local_guard(bucket)
        local.report_success()
        local._cooldown_until = 0.0
        self._write_shared({bucket: {"until": 0.0,
                                     "backoff": _BASE_BACKOFF_S}},
                           clear=True)

    def reset(self) -> None:
        """Clear local + shared state (tests only). Best-effort."""
        self._local = {}
        try:
            os.remove(self._state_file)
        except Exception:
            pass


_SHARED_GUARD: Optional["SharedGuard"] = None


def shared_guard() -> "SharedGuard":
    """The fleet-wide guard singleton (lazy; home from the env)."""
    global _SHARED_GUARD
    if _SHARED_GUARD is None:
        _SHARED_GUARD = SharedGuard()
    return _SHARED_GUARD


def cooldown_remaining_for(bucket: str,
                           now: Optional[float] = None) -> float:
    """Fleet-wide cooldown seconds left for one key bucket, 0 when clear."""
    return shared_guard().cooldown_remaining(bucket, now)


def report_ratelimited_for(bucket: str,
                           now: Optional[float] = None) -> float:
    """Engage/extend one key bucket's fleet-wide cooldown. Returns seconds."""
    return shared_guard().report_ratelimited(bucket, now)


def report_success_for(bucket: str) -> None:
    """A call on this key got through — reset its fleet-wide ladder."""
    shared_guard().report_success(bucket)
