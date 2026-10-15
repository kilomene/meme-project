#!/usr/bin/env python3
"""Steady lane: consistent-result swing trader for Solana memecoins.

Design (from 2026-10-14 consistency research):
- Swing trade mean reversion, NOT launch snipe
- $50K-$10M mcap, 60-85% off 7-day high
- Smart money cluster confirmation (3+ wallets / 30 min)
- Exits: 50% @ 1.5x, 25% @ 2x, trail 25% on rest, -25% stop, 24h max
- Risk: 1% per trade, max 3 concurrent, 3% daily loss → halt
- Consistency gate: pause if last-20 WR <40% OR fail ex-top-3 profit test

This is the "boring" edge: Gake-style nadir buying with discipline.
"""
from typing import Dict, List, Optional
from dataclasses import dataclass, field
import time

CFG = {
    # Universe
    "mcap_min": 50_000,
    "mcap_max": 10_000_000,
    "liq_min": 15_000,
    "dd_min_pct": 60.0,   # 60% off high minimum
    "dd_max_pct": 85.0,   # 85% off high maximum
    # Entry
    "smart_wallets_needed": 3,  # cluster confirmation
    "smart_window_min": 30,
    "score_bar": 65,
    # Exits
    "tp1_mult": 1.5, "tp1_frac": 0.50,
    "tp2_mult": 2.0, "tp2_frac": 0.25,  # of original
    "trail_pct": 25.0,
    "hard_stop_pct": -25.0,
    "max_hold_h": 24,
    # Risk
    "risk_per_trade_pct": 1.0,
    "max_concurrent": 3,
    "daily_loss_limit_pct": 3.0,
    # Consistency gate
    "gate_window": 20,
    "gate_min_wr": 0.40,
}

def score_steady(t: Dict) -> Dict:
    """Score 0-100 for steady lane entry."""
    score = 0
    reasons = []

    # Drawdown zone (core signal): 60-85% off 7d high
    dd = t.get("drawdown_7d_pct", 0)
    if CFG["dd_min_pct"] <= dd <= CFG["dd_max_pct"]:
        # Sweet spot 70-80% gets more
        if 70 <= dd <= 80:
            score += 35
            reasons.append(f"+35 dd={dd:.0f}% sweet spot")
        else:
            score += 25
            reasons.append(f"+25 dd={dd:.0f}%")
    else:
        return {"score": 0, "pass": False,
                "reasons": [f"dd={dd:.0f}% outside 60-85%"]}

    # Smart money cluster
    sm = t.get("smart_buyers_30m", 0)
    if sm >= CFG["smart_wallets_needed"]:
        score += 25
        reasons.append(f"+25 sm_cluster={sm}")
    elif sm >= 1:
        score += 10
        reasons.append(f"+10 sm={sm}")

    # Volume confirmation: 24h vol > $50k
    vol = t.get("vol24h", 0)
    if vol >= 50_000:
        score += 15
        reasons.append(f"+15 vol=${vol:,.0f}")

    # Liquidity depth
    liq = t.get("liquidity", 0)
    if liq >= 50_000:
        score += 10
        reasons.append(f"+10 liq=${liq:,.0f}")
    elif liq < CFG["liq_min"]:
        return {"score": 0, "pass": False,
                "reasons": reasons + ["HARD BLOCK low liq"]}

    # Not in freefall: bounce off lows
    bounce = t.get("bounce_pct", 0)
    if bounce >= 10:
        score += 10
        reasons.append(f"+10 bounce={bounce:.0f}%")
    elif bounce < 0:
        score -= 15
        reasons.append(f"-15 still falling")

    # Catalyst: dev activity or social spike
    if t.get("has_catalyst"):
        score += 5
        reasons.append("+5 catalyst")

    score = max(0, min(100, score))
    return {"score": score, "reasons": reasons,
            "pass": score >= CFG["score_bar"]}


@dataclass
class SteadyPosition:
    mint: str
    symbol: str
    entry_ts: float
    entry_price: float
    size_usd: float
    tp1_done: bool = False
    tp2_done: bool = False
    peak_price: float = 0.0
    exit_ts: Optional[float] = None
    exit_reason: str = ""
    pnl: float = 0.0

    def __post_init__(self):
        self.peak_price = self.entry_price


@dataclass
class SteadyLedger:
    positions: List[SteadyPosition] = field(default_factory=list)
    closed: List[SteadyPosition] = field(default_factory=list)
    daily_pnl: Dict[str, float] = field(default_factory=dict)

    def _today(self, ts: float) -> str:
        import datetime
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

    def can_enter(self, ts: float) -> tuple:
        # Max concurrent
        open_n = sum(1 for p in self.positions if p.exit_ts is None)
        if open_n >= CFG["max_concurrent"]:
            return False, "max concurrent"
        # Daily loss limit
        today = self._today(ts)
        if self.daily_pnl.get(today, 0) <= -CFG["daily_loss_limit_pct"]:
            return False, "daily loss limit"
        # Kill switch
        try:
            import killswitch
            if not killswitch.gate("steady"):
                return False, "killswitch halted"
        except Exception:
            pass
        return True, "ok"

    def enter(self, mint: str, symbol: str, ts: float,
              price: float, portfolio_usd: float = 100.0) -> Optional[SteadyPosition]:
        ok, reason = self.can_enter(ts)
        if not ok:
            return None
        if any(p.mint == mint and p.exit_ts is None for p in self.positions):
            return None
        size = portfolio_usd * CFG["risk_per_trade_pct"] / 100.0
        pos = SteadyPosition(mint=mint, symbol=symbol, entry_ts=ts,
                             entry_price=price, size_usd=size)
        self.positions.append(pos)
        return pos

    def _close_frac(self, pos: SteadyPosition, ts: float, price: float,
                    reason: str, frac: float):
        gross = (price / pos.entry_price - 1.0) * pos.size_usd * frac
        # Cost: 4% round-trip (from research), allocated by fraction
        cost = pos.size_usd * 0.04 * frac
        pos.pnl += gross - cost
        if frac >= 0.999:
            pos.exit_ts = ts
            pos.exit_reason = reason
            self.closed.append(pos)
            today = self._today(ts)
            # Daily P&L as % of notional for limit check
            self.daily_pnl[today] = self.daily_pnl.get(today, 0) + (
                pos.pnl / pos.size_usd * 100)

    def on_price(self, mint: str, ts: float, price: float) -> List[str]:
        events = []
        for pos in self.positions:
            if pos.exit_ts is not None or pos.mint != mint:
                continue
            if price > pos.peak_price:
                pos.peak_price = price
            ret = 100.0 * (price / pos.entry_price - 1.0)
            age_h = (ts - pos.entry_ts) / 3600

            # Hard stop
            if ret <= CFG["hard_stop_pct"]:
                self._close_frac(pos, ts, price, "hard_stop", 1.0)
                events.append(f"{pos.symbol} STOP {ret:.1f}%")
                continue
            # TP1: 50% at 1.5x
            if not pos.tp1_done and price >= pos.entry_price * CFG["tp1_mult"]:
                self._close_frac(pos, ts, price, "tp1", CFG["tp1_frac"])
                pos.tp1_done = True
                events.append(f"{pos.symbol} TP1 1.5x (half)")
                continue
            # TP2: 25% of original at 2x
            if pos.tp1_done and not pos.tp2_done and price >= pos.entry_price * CFG["tp2_mult"]:
                self._close_frac(pos, ts, price, "tp2", 0.5)  # half of remaining
                pos.tp2_done = True
                events.append(f"{pos.symbol} TP2 2x (quarter)")
                continue
            # Trail 25% on remainder
            if pos.tp1_done:
                dd = 100.0 * (1.0 - price / pos.peak_price)
                if dd >= CFG["trail_pct"]:
                    self._close_frac(pos, ts, price, "trail", 1.0)
                    events.append(f"{pos.symbol} TRAIL -{dd:.0f}%")
                    continue
            # Time exit 24h
            if age_h >= CFG["max_hold_h"]:
                self._close_frac(pos, ts, price, "time_exit", 1.0)
                events.append(f"{pos.symbol} TIME EXIT")
        return events

    def consistency_check(self) -> Dict:
        """The consistency gate: WR >=40% AND profitable ex-top-3."""
        w = CFG["gate_window"]
        recent = self.closed[-w:]
        if len(recent) < w:
            return {"pass": True, "reason": "warming up",
                    "n": len(recent)}
        pnls = sorted([p.pnl for p in recent])
        wins = sum(1 for p in pnls if p > 0)
        wr = wins / len(pnls)
        # Ex-top-3: remove 3 best
        ex3 = pnls[:-3] if len(pnls) > 3 else pnls
        ex3_profit = sum(ex3) > 0
        ok = wr >= CFG["gate_min_wr"] and ex3_profit
        return {
            "pass": ok,
            "n": len(recent),
            "win_rate": round(wr, 3),
            "ex_top3_profitable": ex3_profit,
            "reason": "ok" if ok else (
                f"WR {wr:.1%} < 40%" if wr < CFG["gate_min_wr"]
                else "fails ex-top-3 profit test"),
        }
