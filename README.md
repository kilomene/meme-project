# meme-project — Solana memecoin paper-trading bot

Paper-only Solana memecoin trading bot. It hunts pump.fun graduations and
already-running memecoins, paper-trades them with honest fills, and journals
every decision. No real money moves.

> ⚠️ **Paper mode only.** Nothing here touches real funds. Live trading is
> gated behind four gates (sustained positive paper expectancy, a proven
> entry strategy, Top Picks winning more than losing on paper, hardened live
> safety) and an explicit go-ahead from the owner. Not financial advice.

## What it does

- **Graduation lanes** — `grad_select` and `grad_raw` trade pump.fun
  graduations. `grad_select` is the flagship lane: four evidence filters
  (serial deployer, fast curve, canonical pool, copycat ticker), a
  30-second entry-age rule, and an entry-age recheck before every entry.
  `grad_raw` runs the same filters over raw graduations.
- **Tranche lanes** — `tranche` and `tranche_protect` exit on a ladder:
  25% at 1.5x, 25% at 3x, the rest on a 30% trailing stop, with a −50%
  hard stop and a 24h time stop.
- **Momentum lane** — buys coins that are already running.
- **Demo account (Live10)** — a $10 paper demo account mirroring the live
  lanes, the closest thing to a real-money test.
- **Safety** — per-lane kill switches on rolling expectancy, a veto engine
  (wash-trade pattern, repeat-rug deployer, top-10 concentration), and
  honest fills: every fill is adverse to the quoted price, slippage scales
  with pool liquidity, and the 1.25% pump.fun curve fee is charged on
  every trade.

## Repository layout

```
.
├── agent/            # Agent interfaces: MCP server, event bus, notifications, tools
├── backtesting/      # Offline strategy backtesting engine
├── broker/           # Execution layer, incl. the mainnet executor (built, not deployed)
├── config/           # Configuration loading + defaults
├── core/             # Signals, strategies, indicators, risk, execution, reconciliation
├── daemon/           # Background monitors + launch scanner (the trading lanes) + supervisor
├── docs/             # Deep-dive docs (architecture, install, security, operations…)
├── installer/        # Idempotent Linux installer
├── intelligence/     # Correlation, economic calendar, experience learning
├── ops/              # Operations helpers
├── scripts/          # CLI, daemon control, local API
├── storage/          # Journal + state persistence
├── tests/            # Test suite
└── worker/           # Cloudflare Worker: control-plane API, D1 schema
```

Start with the docs: [ARCHITECTURE](docs/ARCHITECTURE.md) · [INSTALL](docs/INSTALL.md) · [CONFIGURATION](docs/CONFIGURATION.md) · [OPERATIONS](docs/OPERATIONS.md) · [SECURITY](docs/SECURITY.md) · [TELEGRAM_SETUP](docs/TELEGRAM_SETUP.md)

## Requirements

- **Linux**, **Python 3.12+**
- **Node 18+** — only for the Worker contract tests.

Paper mode needs no broker account and no private keys. Market data comes
from Helius (free tier) with a keyless public-RPC fallback, plus DexScreener
and GeckoTerminal quotes.

## Install

```bash
git clone https://github.com/olamoreA/meme-project
cd meme-project
./installer/install.sh --agent --non-interactive --prefix ~/.forex-agent
```

Then start the daemons:

```bash
./scripts/forex-daemons start
./scripts/forex-daemons status
```

## Using it

```bash
./scripts/forex status
./scripts/forex health
./scripts/forex broker-status
./scripts/forex signals --json
./scripts/forex positions
```

## 🔔 Telegram alerts

Trade opens/closes and lane alerts go to Telegram, with a control bot for
status, halts, and per-coin lookups. Setup: [docs/TELEGRAM_SETUP.md](docs/TELEGRAM_SETUP.md).

## Tests

Most suites are plain scripts run directly with Python 3.12:

```bash
python3 tests/test_<name>.py
```

## Safety model

- **Paper default.** Paper mode moves no real money.
- **Live fails closed.** The live executor is built but not deployed; no
  mainnet key exists and no real trade can run through it.
- **Keyless by design.** No private keys are requested, received, stored,
  or handled anywhere.
- **Kill switch.** A lane halts on negative rolling expectancy; only a
  human can re-enable it.
- **Full journaling.** Every signal, decision, fill, and close is
  timestamped and persisted — nothing trades silently.

Read [docs/SECURITY.md](docs/SECURITY.md) before going further.

## Name

The repo grew out of a forex-agent scaffold — hence the `Forex-agent`
directory and `~/.forex-agent` paths. The trading system itself is Solana
memecoins, not forex.

## License

No license file is committed yet — add a `LICENSE` to set the terms (e.g. MIT, Apache-2.0). Demo/research software; not financial advice.
