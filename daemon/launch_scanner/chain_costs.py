#!/usr/bin/env python3
"""Per-chain transaction cost models for paper trading (2026-10-17).

The honest-cost layer the multichain paper mirror stands on. fills.py
models PRICE IMPACT (adverse fills, liquidity-scaled slippage) — this
module models what fills.py doesn't: the per-transaction costs that
dominate small-size trading on some chains.

The critical case is Ethereum: a $1 paper position paying ~$5 gas per
swap starts ~500% underwater before price moves. Modeling that honestly
— instead of pretending it away — is what makes the ETH paper lane
productive: it proves with math why $1 ETH strategies can't work, which
is exactly what the user needs to know before gambling real money.

Cost assumptions (documented, knob-tunable, visible in every ledger):
- solana:     $0.001/tx (negligible; fills.py slippage dominates)
- base:       $0.03/tx  (L2 gas, ~$0.01-0.05 per swap in practice)
- ethereum:   $5.00/tx  (conservative static estimate; gas is volatile —
              150k gas @ ~20 gwei @ ~$3000 ETH ≈ $9. The estimate is
              deliberately conservative; the gate below uses it)
- hyperliquid: 0.035% taker fee per tx, no gas (exchange-settled spot)

2026-10-17 RECALIBRATION: the original $5.00 ETH estimate was stale
2024-era thinking (20 gwei). October 2026 reality: ~0.7 gwei average,
~$0.30-0.40 per swap. The model now uses $1.00 (~3x current, headroom
for spikes). The conclusion is unchanged — 4 txs x $1.00 = $4.00 =
400% cost drag on a $1 position, still far above the 25% gate — but
the math is now honest instead of 15x overstated.

COST_GATE_PCT: pre-registered entry gate. If the modeled worst-case
round-trip cost (entry + all exit legs) exceeds this fraction of the
$1 notional, the mirror does NOT open — it logs COST-BLOCKED with the
math. This is not refusing to measure; it IS the measurement for
chains where costs exceed any plausible edge room. 25% default.

Free-only: pure math, no network. Never raises.
"""

# Gas per transaction in USD (one swap = one tx).
# Calibrated 2026-10-17: Ethereum L1 gas collapsed in 2026 (block gas
# limit doubled in 2025, Fusaka Dec 2025). Oct 2026: avg ~0.7 gwei,
# base fee as low as 0.067 gwei; a 150k-gas swap at 1 gwei @ $2,500 ETH
# is ~$0.38. $1.00 below = ~3x headroom for gas spikes (spikes still
# happen when the network gets busy). Re-calibrate if regime changes.
GAS_USD = {
    "solana": 0.001,
    "base": 0.03,       # L2 gas, ~$0.01-0.05 per swap in practice
    "ethereum": 1.00,   # see calibration note above
    "hyperliquid": 0.0,
}

# Hyperliquid spot taker fee (percent).
HL_TAKER_FEE_PCT = 0.035

# Worst-case tx count for the user ladder: entry + 3 exit legs
# (50% @2x, 25% @3x, 25% trailing). Hard stop / time stop close the
# remainder in a single tx, so they never add beyond this.
WORST_CASE_TXS = 4

# Pre-registered cost gate: block entry when modeled round-trip costs
# exceed this % of notional. Knob-tunable; 25% default.
COST_GATE_PCT = 25.0

SUPPORTED = ("solana", "base", "ethereum", "hyperliquid")


def tx_cost_usd(chain, notional_usd=1.0):
    """Cost of ONE transaction on this chain, in USD. Never raises."""
    try:
        chain = (chain or "").lower()
        if chain == "hyperliquid":
            return float(notional_usd or 0) * HL_TAKER_FEE_PCT / 100.0
        return float(GAS_USD.get(chain, 0.0))
    except Exception:
        return 0.0


def round_trip_cost_usd(chain, notional_usd=1.0, n_txs=WORST_CASE_TXS):
    """Worst-case modeled round-trip tx costs in USD (gas/fees only;
    slippage is modeled separately by fills.py). Never raises."""
    try:
        chain = (chain or "").lower()
        if chain == "hyperliquid":
            # Fee scales with traded value; approximate on full notional
            # per tx (conservative — legs are fractions).
            return float(notional_usd or 0) * HL_TAKER_FEE_PCT / 100.0 * n_txs
        return float(GAS_USD.get(chain, 0.0)) * int(n_txs or 0)
    except Exception:
        return 0.0


def round_trip_cost_pct(chain, notional_usd=1.0, n_txs=WORST_CASE_TXS):
    """Worst-case round-trip tx costs as % of notional. Never raises."""
    try:
        n = float(notional_usd or 0)
        if n <= 0:
            return 100.0
        return round_trip_cost_usd(chain, n, n_txs) / n * 100.0
    except Exception:
        return 100.0


def cost_gate(chain, notional_usd=1.0, gate_pct=COST_GATE_PCT):
    """(blocked: bool, reason: str). Pre-registered entry gate.

    Blocked when modeled worst-case round-trip tx costs exceed gate_pct
    of notional. The reason carries the math so the ledger — and the
    user — can see exactly why.
    """
    try:
        pct = round_trip_cost_pct(chain, notional_usd)
        usd = round_trip_cost_usd(chain, notional_usd)
        if pct > float(gate_pct):
            return True, (
                "COST-BLOCKED: modeled round-trip ~$%.2f on $%.2f "
                "notional (%.0f%%) exceeds the %.0f%% cost gate — "
                "no edge room survives these costs"
                % (usd, float(notional_usd or 0), pct, float(gate_pct)))
        return False, ""
    except Exception:
        return False, ""


def cost_summary(chain, notional_usd=1.0):
    """Human-readable one-liner for ledgers and reports."""
    try:
        return "%s: ~$%.2f round-trip on $%.2f (%.1f%%)" % (
            (chain or "?"), round_trip_cost_usd(chain, notional_usd),
            float(notional_usd or 0), round_trip_cost_pct(chain, notional_usd))
    except Exception:
        return "%s: cost unknown" % (chain or "?")
