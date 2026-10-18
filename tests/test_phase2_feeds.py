#!/usr/bin/env python3
"""Phase 2 tests (pure functions, synthetic data, no network).

Covers scripts/eth-runner-feed (ETH-retuned six-stage funnel) and
scripts/hl-listing-watch (spotMeta diff, listing cards).
"""
ETH = "/home/hatch/workspace/Forex-agent/Forex-agent-main/scripts/eth-runner-feed"
HL = "/home/hatch/workspace/Forex-agent/Forex-agent-main/scripts/hl-listing-watch"


def load(path, modname):
    src = open(path).read()
    ns = {"__name__": modname, "__file__": path}
    exec(compile(src.split('if __name__ == "__main__":')[0], modname, "exec"),
         ns)
    return ns


eth = load(ETH, "eth_runner_test")
hl = load(HL, "hl_watch_test")

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# ---------------- ETH runner ----------------
MINT = "0x" + "b" * 40


def txw(buys=0, sells=0, buyers=0, sellers=0):
    return {"buys": buys, "sells": sells, "buyers": buyers, "sellers": sellers}


def pool(**kw):
    p = {"mint": MINT, "name": "ETHRUN", "age_min": 40.0, "dex": "uniswap_v3",
         "mcap": 800_000.0, "fdv": 800_000.0, "liq": 120_000.0,
         "price_usd": 0.01,
         "tx": {"m5": txw(50, 20, 35, 12), "m15": txw(150, 60, 55, 30),
                "m30": txw(), "h1": txw()},
         "vol": {"m5": 8000.0, "m15": 18000.0, "m30": 0.0, "h1": 60000.0},
         "chg": {"m5": 5.0, "m15": 15.0, "h1": 40.0}}
    for k, v in kw.items():
        p[k] = v
    return p


ok, _ = eth["passes_prefilter"](pool())
check("eth: good runner passes pre-filter", ok)
check("eth: window is 10-90m (wider than Base)",
      not eth["passes_prefilter"](pool(age_min=5))[0]
      and eth["passes_prefilter"](pool(age_min=80))[0]
      and not eth["passes_prefilter"](pool(age_min=100))[0])
check("eth: liq floor is $20k (not Base's $10k)",
      not eth["passes_prefilter"](pool(liq=19_000))[0]
      and eth["passes_prefilter"](pool(liq=20_001))[0])
check("eth: mcap floor $100k / cap $10M",
      not eth["passes_prefilter"](pool(mcap=90_000))[0]
      and not eth["passes_prefilter"](pool(mcap=11_000_000))[0])
check("eth: buyers floor 10 (gas makes buyers real)",
      not eth["passes_prefilter"](pool(tx={"m5": txw(50, 20, 35, 12),
                                           "m15": txw(150, 60, 8, 5),
                                           "m30": txw(), "h1": txw()}))[0])
check("eth: h1 vol floor $10k",
      not eth["passes_prefilter"](pool(vol={"m5": 8000.0, "m15": 18000.0,
                                            "m30": 0.0, "h1": 9000.0}))[0])

ok, _ = eth["passes_manipulation"](pool())
check("eth: good runner passes manipulation", ok)
check("eth: wash rejected",
      not eth["passes_manipulation"](pool(tx={"m5": txw(50, 20, 35, 12),
                                              "m15": txw(300, 60, 20, 30),
                                              "m30": txw(), "h1": txw()}))[0])
check("eth: zero sells = manufactured",
      not eth["passes_manipulation"](pool(tx={"m5": txw(50, 0, 35, 0),
                                              "m15": txw(150, 0, 55, 0),
                                              "m30": txw(), "h1": txw()}))[0])

check("eth: positive evidence found",
      len(eth["positive_evidence"](pool())) >= 1)

ok, _ = eth["continuation_ok"](pool())
check("eth: continuation ok at 55% buy share", ok)
# 54% < 55%: Base would need 60 — ETH breathes
soft = pool(tx={"m5": txw(54, 46, 35, 30), "m15": txw(150, 60, 55, 30),
                "m30": txw(), "h1": txw()})
check("eth: 54% buy share rejected (< 55%)",
      not eth["continuation_ok"](soft)[0])
base_tight = pool(tx={"m5": txw(58, 42, 35, 30), "m15": txw(150, 60, 55, 30),
                      "m30": txw(), "h1": txw()})
check("eth: 58% passes where Base's 60% would fail",
      eth["continuation_ok"](base_tight)[0])

score, _ = eth["score_pool"](pool(), ["volume accelerating"])
check("eth: strong runner scores >= 55", score >= 55.0)
weak = pool(mcap=120_000.0,
            tx={"m5": txw(30, 22, 18, 14), "m15": txw(80, 60, 25, 20),
                "m30": txw(), "h1": txw()},
            vol={"m5": 3000.0, "m15": 12000.0, "m30": 0.0, "h1": 48000.0})
score_w, _ = eth["score_pool"](weak, [])
check("eth: weak runner scores < 55", score_w < 55.0)

check("eth: tap callback carries chain+short code",
      eth["tap_callback"](MINT) == "track:ethereum:er:" + MINT)
check("eth: tap callback fits Telegram's 64-byte cap",
      len(eth["tap_callback"]("0x" + "b" * 40).encode("utf-8")) <= 64)

eth["_HAS_BUS"] = True
eth["feed_enabled"] = lambda c: False
check("eth: paused feed -> feed_live False", eth["feed_live"]() is False)
asked = []
eth["feed_enabled"] = lambda c: asked.append(c) or True
eth["feed_live"]()
check("eth: kill switch only queries ethereum", asked == ["ethereum"])

from signal_bus import make_signal, validate
sig = make_signal("ethereum", "eth-runner", MINT, symbol="ETHRUN",
                  score=66.0, tier="runner-pick", age_min=40,
                  mcap=800_000, liquidity=120_000, buys=50, sells=20,
                  evidence={"safety": "ok"})
ok, errs = validate(sig)
check("eth: runner signal validates on bus", ok and not errs)

# ETH card renders with provenance + ETH exit hint
from card_design import build_card
c = build_card(symbol="ETHRUN", score=66.0, mint=MINT, mcap=800_000,
               liquidity=120_000, buyers=35, age_min=40, buys_5m=50,
               sells_5m=20, safety="ok", is_runner=True,
               chain="ethereum", source="eth-runner")
check("eth: card shows Ethereum provenance",
      "⛓ Ethereum · eth-runner" in c)
check("eth: card shows ETH exit hint (let the runner breathe)",
      "let the runner portion breathe" in c)
check("eth: card under line cap", len(c.splitlines()) <= 12)

# ---------------- HL listing watch ----------------
check("hl: listing_id is colon-free and alphanumeric",
      ":" not in hl["listing_id"]("PURR/USDC")
      and hl["listing_id"]("PURR/USDC").isalnum())
check("hl: listing_id keeps pair readable",
      hl["listing_id"]("PURR/USDC") == "HLPURRUSDC")

seen = {"0": "PURR/USDC", "5": "XYZ/USDC"}
universe = [{"index": 0, "name": "PURR/USDC", "tokens": [1, 0]},
            {"index": 5, "name": "XYZ/USDC", "tokens": [7, 0]},
            {"index": 9, "name": "NEW/USDC", "tokens": [12, 0]}]
new = hl["detect_new"](universe, seen)
check("hl: diff finds exactly the new listing",
      len(new) == 1 and new[0]["name"] == "NEW/USDC")
check("hl: no false positives on full overlap",
      hl["detect_new"](universe[:2], seen) == [])

listing = {"pair": "NEW/USDC", "spot_index": 9, "token_id": "0xabc",
           "mark_px": 1.25}
cb = hl["tap_callback"](listing)
check("hl: tap callback carries chain+short code",
      cb == "track:hyperliquid:hl:HLNEWUSDC")
parts = cb.split(":")
check("hl: tap callback parses to 4 parts", len(parts) == 4
      and parts[1] == "hyperliquid" and parts[2] == "hl")
check("hl: tap callback fits Telegram's 64-byte cap",
      len(cb.encode("utf-8")) <= 64)

hl["_HAS_BUS"] = True
hl["feed_enabled"] = lambda c: False
check("hl: paused feed -> feed_live False", hl["feed_live"]() is False)
asked = []
hl["feed_enabled"] = lambda c: asked.append(c) or True
hl["feed_live"]()
check("hl: kill switch only queries hyperliquid", asked == ["hyperliquid"])

sig = make_signal("hyperliquid", "hl-listing", hl["listing_id"]("NEW/USDC"),
                  symbol="NEW", score=70.0, tier="listing",
                  evidence={"pair": "NEW/USDC", "spot_index": 9})
ok, errs = validate(sig)
check("hl: listing signal validates on bus", ok and not errs)

text = hl["build_text"](listing)
check("hl: listing card names the pair", "NEW/USDC" in text)
check("hl: listing card carries auction context", "1.25" in text)
check("hl: listing card is honest about safety coverage",
      "GoPlus/Honeypot.is do not cover" in text)
check("hl: listing card shows HL provenance",
      "⛓ Hyperliquid · hl-listing" in text)
check("hl: listing card shows listing-event hint",
      "trade the listing" in text)
check("hl: listing card under line cap", len(text.splitlines()) <= 12)

print()
if fails:
    print("FAILURES: %d" % len(fails))
    raise SystemExit(1)
print("ALL PHASE 2 TESTS PASSED")
