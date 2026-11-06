#!/usr/bin/env python3
"""Step 1 tests for versioned-transaction support (plain script):

    ~/workspace/Forex-agent/.venv/bin/python tests/test_live_vtx.py

Covers: a canned Jupiter-format v0 transaction round-trips
(deserialize -> sign -> serialize -> signature verifies, no network),
and check_swap_tx passes clean txs and refuses wrong-payer /
unknown-program / missing-mint txs. No real network calls.
"""

import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from broker import BrokerError
from broker.memecoin.execution import tx as tx_mod

_PASSED = 0


def check(name, cond):
    global _PASSED
    if not cond:
        raise AssertionError("FAIL: %s" % name)
    _PASSED += 1
    print("PASS: %s" % name)


def _b58encode(raw: bytes) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    out = ""
    while n > 0:
        n, r = divmod(n, 58)
        out = alphabet[r] + out
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * pad + (out or "")


def _fake_blockhash() -> str:
    return _b58encode(bytes(range(32)))


def _build_canned_vtx(kp, payer=None, program_id=None,
                      extra_mints=()):
    """A v0 tx shaped like a Jupiter swap: one dummy instruction
    under program_id touching payer + the given mints."""
    from solders.hash import Hash
    from solders.instruction import AccountMeta, Instruction
    from solders.message import MessageV0
    from solders.pubkey import Pubkey
    from solders.transaction import VersionedTransaction
    payer = payer or str(kp.pubkey())
    program_id = program_id or tx_mod.JUPITER_AGGREGATOR_PROGRAM_ID
    accounts = [AccountMeta(Pubkey.from_string(payer), True, True)]
    for m in extra_mints:
        accounts.append(AccountMeta(Pubkey.from_string(m), False, True))
    ix = Instruction(Pubkey.from_string(program_id), b"\x00\x01\x02",
                     accounts)
    msg = MessageV0.try_compile(
        Pubkey.from_string(payer), [ix], [],
        Hash.from_string(_fake_blockhash()))
    return VersionedTransaction(msg, [kp])


def main():
    from solders.keypair import Keypair
    kp = Keypair()
    payer = str(kp.pubkey())
    sol_mint = "So11111111111111111111111111111111111111112"
    tok_mint = _b58encode(bytes(range(1, 33)))

    # -- round-trip: build -> base64 -> deserialize -> sign ---------
    vtx = _build_canned_vtx(kp, extra_mints=(sol_mint, tok_mint))
    b64 = base64.b64encode(bytes(vtx)).decode("ascii")
    vtx2 = tx_mod.deserialize_versioned_tx(b64)
    check("v0 deserialize returns a versioned tx",
          bytes(vtx2) == bytes(vtx))
    signed, sig = tx_mod.sign_versioned_tx(vtx2, kp)
    check("v0 sign returns 64-byte signature", len(sig) == 64)
    check("v0 signature verifies locally",
          all(signed.verify_with_results()))
    check("v0 signed bytes equal constructor-signed bytes",
          bytes(signed) == bytes(vtx))
    b64_signed = tx_mod.versioned_tx_to_base64(signed)
    vtx3 = tx_mod.deserialize_versioned_tx(b64_signed)
    check("signed v0 re-deserializes with same signature",
          tx_mod.versioned_signature_str(vtx3)
          == tx_mod.versioned_signature_str(signed))
    check("unsigned v0 has no signature string",
          _unsigned_has_no_sig(kp))

    # -- garbage refuses --------------------------------------------
    for bad in ("", "not-base64!!!",
                base64.b64encode(b"hello world").decode()):
        try:
            tx_mod.deserialize_versioned_tx(bad)
            raise AssertionError("deserialized garbage %r" % bad[:20])
        except BrokerError:
            pass
    check("deserialize refuses garbage", True)

    # -- check_swap_tx: clean passes ---------------------------------
    clean = _build_canned_vtx(kp, extra_mints=(sol_mint, tok_mint))
    # _build_canned_vtx already signs at construction.
    tx_mod.check_swap_tx(clean, payer, sol_mint, tok_mint)
    check("check_swap_tx passes a clean tx", True)
    pids = tx_mod.versioned_tx_program_ids(clean)
    check("program ids list the Jupiter aggregator",
          tx_mod.JUPITER_AGGREGATOR_PROGRAM_ID in pids)
    keys = tx_mod.versioned_tx_account_keys(clean)
    check("first account key is the payer", keys[0] == payer)

    # -- check_swap_tx: refusals -------------------------------------
    wrong_payer_tx = _build_canned_vtx(kp, extra_mints=(sol_mint,
                                                        tok_mint))
    try:
        tx_mod.check_swap_tx(wrong_payer_tx,
                             _b58encode(bytes(range(2, 34))),
                             sol_mint, tok_mint)
        raise AssertionError("accepted wrong payer")
    except BrokerError:
        pass
    check("check_swap_tx refuses wrong payer", True)

    bad_prog = _build_canned_vtx(
        kp, program_id="TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        extra_mints=(sol_mint, tok_mint))
    # Token program IS allowed; use a truly unknown program id.
    bad_prog = _build_canned_vtx(
        kp, program_id=_b58encode(bytes(range(3, 35))),
        extra_mints=(sol_mint, tok_mint))
    try:
        tx_mod.check_swap_tx(bad_prog, payer, sol_mint, tok_mint)
        raise AssertionError("accepted unknown program")
    except BrokerError:
        pass
    check("check_swap_tx refuses unknown program", True)

    missing_mint = _build_canned_vtx(kp, extra_mints=(sol_mint,))
    try:
        tx_mod.check_swap_tx(missing_mint, payer, sol_mint, tok_mint)
        raise AssertionError("accepted missing output mint")
    except BrokerError:
        pass
    check("check_swap_tx refuses missing mint", True)

    print("ALL %d CHECKS PASSED" % _PASSED)
    return 0


def _unsigned_has_no_sig(kp):
    from solders.transaction import VersionedTransaction
    vtx = VersionedTransaction.default()
    try:
        tx_mod.versioned_signature_str(vtx)
        return False
    except BrokerError:
        return True


if __name__ == "__main__":
    raise SystemExit(main())
