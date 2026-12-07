#!/usr/bin/env python3
# Copyright (c) 2026 The Unicity developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""sendbatch: a send no single coin covers, split into one-input transactions.

On a real alphad (-chain=alpharegtest): broadcast batches confirm and pay exactly the amount;
dry runs change nothing; subtractfeefromamount, send_max, inputs and max_transactions behave as
documented; and a sweep of amounts (including ones that leave a near-dust remainder) always gives
a plan with one input per transaction, no coin twice, no dust output, the exact amount and the
fewest transactions possible.

    test/alpha/wallet_batch_sends.py --bindir=src
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from decimal import Decimal

from alpha_node import Node, RESULTS, check, mine_with_mock_time

SAT = Decimal("0.00000001")
DUST = Decimal("0.00000294")  # dust limit of a P2WPKH output at the default dust relay fee rate (3 sat/vB)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bindir", default="src")
    ap.add_argument("--keep", action="store_true")
    opts = ap.parse_args()
    datadir = tempfile.mkdtemp(prefix="alpha-batch-")
    node = Node(os.path.abspath(opts.bindir), datadir)
    try:
        node.start()
        run(node)
    finally:
        node.stop()
        if not opts.keep:
            shutil.rmtree(datadir, ignore_errors=True)
    print(f"\n{RESULTS['pass']} passed, {RESULTS['fail']} failed")
    sys.exit(1 if RESULTS["fail"] else 0)


def run(node):
    node.cli("createwallet", "wallet_name=miner")
    node.cli("createwallet", "wallet_name=user")
    mine_to = node.cli("getnewaddress", wallet="miner")
    mine = lambda n=1: mine_with_mock_time(node, mine_to, n)
    mine(130)

    def batch(*args, **named):
        a = [f"address={named.pop('address')}"] + ([f"amount={named.pop('amount')}"] if "amount" in named else [])
        a += [f"{k}={json.dumps(v) if isinstance(v, (list, dict, bool)) else v}" for k, v in named.items()]
        return node.cli("sendbatch", *a, wallet="user")

    def fails(name, fn, expect):
        try:
            fn()
            check(name, False, "succeeded")
        except RuntimeError as e:
            check(name, expect in str(e), str(e))

    def in_mempool(txid):
        try:
            node.cli("getmempoolentry", f"txid={txid}")
            return True
        except RuntimeError:
            return False

    def fund(values):
        for v in values:
            node.cli("sendtoaddress", f"address={node.cli('getnewaddress', wallet='user')}", f"amount={v}", wallet="miner")
        mine()

    def plan_ok(name, res, dest, expect_paid, coins=None, min_txs=None):
        """Decode every transaction of a result and check the batch invariants."""
        bad, seen, paid, fees = [], set(), Decimal(0), Decimal(0)
        for d in res["details"]:
            if d["input"] in seen:
                bad.append(f"coin {d['input']} used twice")
            seen.add(d["input"])
            if coins is not None and d["input"] not in coins:
                bad.append(f"coin {d['input']} not allowed")
            if d["paid"] < DUST or (d["change"] and d["change"] < DUST):
                bad.append(f"dust output in {d['txid']}")
            if d["coin"] != d["paid"] + d["fee"] + d["change"]:
                bad.append(f"{d['txid']} does not balance")
            paid += d["paid"]
            fees += d["fee"]
        if paid != expect_paid or res["amount"] != expect_paid:
            bad.append(f"pays {paid} (reported {res['amount']}), expected {expect_paid}")
        if fees != res["fee"]:
            bad.append(f"fees {fees} vs reported {res['fee']}")
        if min_txs is not None and res["transactions"] != min_txs:
            bad.append(f"{res['transactions']} transactions, fewest possible {min_txs}")
        check(name, not bad, "; ".join(bad))

    def decoded_ok(name, res, dest, wallet="user"):
        bad, change_addrs = [], set()
        for txid in res["txids"]:
            tx = node.cli("gettransaction", f"txid={txid}", "verbose=true", wallet=wallet)["decoded"]
            if len(tx["vin"]) != 1:
                bad.append(f"{txid}: {len(tx['vin'])} inputs")
            if not in_mempool(txid):
                bad.append(f"{txid}: not in the mempool")
            for o in tx["vout"]:
                a = o["scriptPubKey"].get("address")
                if a and a != dest:
                    if a in change_addrs:
                        bad.append(f"change address {a} used twice")
                    change_addrs.add(a)
        check(name, not bad, "; ".join(bad))

    dest = node.cli("getnewaddress", wallet="miner")
    fund(["3", "7", "9", "9", "9"])  # 37 ALPHA; the block reward is 10, so no coin is larger than 9

    # One coin covers: a single transaction, like sendtoaddress.
    res = batch(address=dest, amount=5)
    check("sendbatch 5: one transaction", res["transactions"] == 1 and res["complete"])
    plan_ok("sendbatch 5: pays exactly 5", res, dest, Decimal(5))
    decoded_ok("sendbatch 5: one input, in the mempool", res, dest)
    mine()

    # A dry run changes nothing.
    before = len(node.cli("listtransactions", "count=1000", wallet="user"))
    res = batch(address=dest, amount=20, dry_run=True)
    after = len(node.cli("listtransactions", "count=1000", wallet="user"))
    check("dry run: planned, nothing created", not res["complete"] and res["transactions"] >= 2 and before == after
          and not any(in_mempool(t) for t in res["txids"]))

    # No single coin covers: several transactions, the fewest, paying exactly the amount.
    res = batch(address=dest, amount=20)
    plan_ok("sendbatch 20: exact amount, no dust, no coin twice", res, dest, Decimal(20))
    check("sendbatch 20: three transactions (two coins cannot carry 20)", res["transactions"] == 3, str(res["transactions"]))
    decoded_ok("sendbatch 20: every transaction has one input and is in the mempool", res, dest)
    mine()
    stuck = [t["txid"] for t in node.cli("listtransactions", "count=1000", wallet="user") if t.get("confirmations", 0) < 1]
    check("sendbatch 20: all confirmed", not stuck, ", ".join(stuck))

    # Errors: more than the coins can send, more transactions than allowed.
    fund(["9", "9", "9", "9", "9", "9"])
    total = node.cli("getbalance", wallet="user")
    fails("more than the coins can send: refused", lambda: batch(address=dest, amount=total), "can send")
    fails("needs more than max_transactions: refused", lambda: batch(address=dest, amount=30, max_transactions=2), "more than 2 transactions")

    # Fee from the amount: the coins give up the amount, the recipient gets it less all fees.
    res = batch(address=dest, amount=25, subtractfeefromamount=True)
    plan_ok("subtractfeefromamount 25: recipient gets 25 less all fees", res, dest, Decimal(25) - res["fee"])
    decoded_ok("subtractfeefromamount 25: one input each, in the mempool", res, dest)
    mine()

    # Only the chosen coins.
    unspent = sorted(node.cli("listunspent", wallet="user"), key=lambda u: -u["amount"])
    chosen = unspent[:2]
    ins = [{"txid": u["txid"], "vout": u["vout"]} for u in chosen]
    names = {f"{u['txid']}:{u['vout']}" for u in chosen}
    amt = chosen[0]["amount"] + chosen[1]["amount"] - Decimal("1")
    res = batch(address=dest, amount=amt, inputs=ins, dry_run=True)
    plan_ok("inputs: only the chosen coins", res, dest, amt, coins=names, min_txs=2)

    # Sweep: many amounts, including ones that leave a near-dust remainder after whole coins.
    full = batch(address=dest, send_max=True, dry_run=True)
    payouts = sorted((d["paid"] for d in full["details"]), reverse=True)

    def fewest(amount):
        cap = Decimal(0)
        for k, p in enumerate(payouts, 1):
            cap += p
            if cap >= amount:
                return k
        return None

    amounts = [Decimal(x) for x in ("0.5", "1", "8.5", "9", "12.3", "17.99", "26", "33.33333333")]
    edge = payouts[0] + payouts[1]
    amounts += [edge, edge + SAT, edge + 300 * SAT, edge + 545 * SAT, edge + 546 * SAT, edge + 1000 * SAT, edge - SAT, payouts[0] + 100 * SAT]
    for amount in amounts:
        k = fewest(amount)
        try:
            res = batch(address=dest, amount=amount, dry_run=True)
        except RuntimeError as e:
            check(f"sweep {amount}: planned", False, str(e))
            continue
        plan_ok(f"sweep {amount}: exact, no dust, no coin twice", res, dest, amount)
        # Fewest: k coins can carry it. (A partly spent coin pays a little more fee for its change
        # output, so at the exact capacity edge one more transaction can be unavoidable.)
        check(f"sweep {amount}: {res['transactions']} transactions, fewest possible {k}",
              k is not None and k <= res["transactions"] <= k + 1 and (res["transactions"] == k or amount > edge - 1000 * SAT),
              f"{res['transactions']} vs {k}")

    def gross_ok(name, res, amount, txs=None):
        """subtractfeefromamount: the coins give up the amount (a dropped change output more at most),
        the recipient gets that less all fees, nothing is dust, no coin twice."""
        bad, seen = [], set()
        taken = sum(d["paid"] + d["fee"] for d in res["details"])
        for d in res["details"]:
            if d["input"] in seen:
                bad.append(f"coin {d['input']} used twice")
            seen.add(d["input"])
            if d["paid"] < DUST or (d["change"] and d["change"] < DUST):
                bad.append(f"dust output in {d['txid']}")
        if taken < amount or taken - amount > len(res["details"]) * Decimal("0.0001"):
            bad.append(f"coins give up {taken} for {amount}")
        if res["amount"] != taken - res["fee"]:
            bad.append(f"recipient gets {res['amount']}, expected {taken - res['fee']}")
        if txs is not None and res["transactions"] != txs:
            bad.append(f"{res['transactions']} transactions, expected {txs}")
        check(name, not bad, "; ".join(bad))

    for amount in amounts:
        try:
            res = batch(address=dest, amount=amount, subtractfeefromamount=True, dry_run=True)
        except RuntimeError as e:
            check(f"sweep, fee from amount {amount}: planned", False, str(e))
            continue
        gross_ok(f"sweep, fee from amount {amount}: coins give up the amount, recipient gets it less fees", res, amount)

    # Dry runs do not use up change addresses.
    before = node.cli("getwalletinfo", wallet="user")["keypoolsize_hd_internal"]
    for _ in range(3):
        batch(address=dest, amount=20, dry_run=True)
    check("dry runs leave the change keypool as it was",
          node.cli("getwalletinfo", wallet="user")["keypoolsize_hd_internal"] == before)

    # Locked and unconfirmed coins cannot be chosen as inputs.
    unspent = node.cli("listunspent", wallet="user")
    lock = {"txid": unspent[0]["txid"], "vout": unspent[0]["vout"]}
    node.cli("lockunspent", "unlock=false", f"transactions={json.dumps([lock])}", wallet="user")
    fails("a locked coin as input: refused", lambda: batch(address=dest, amount=1, inputs=[lock]), "not a confirmed, unlocked")
    node.cli("lockunspent", "unlock=true", f"transactions={json.dumps([lock])}", wallet="user")
    txid = node.cli("sendtoaddress", f"address={dest}", "amount=1", wallet="user")
    tx = node.cli("gettransaction", f"txid={txid}", "verbose=true", wallet="user")["decoded"]
    change_n = next(o["n"] for o in tx["vout"] if Decimal(str(o["value"])) != Decimal(1))
    fails("an unconfirmed coin as input: refused", lambda: batch(address=dest, amount=0.5, inputs=[{"txid": txid, "vout": change_n}]),
          "not a confirmed, unlocked")
    mine()

    # Fee from the amount near a dust remainder (a wallet with exactly two 5 ALPHA coins).
    node.cli("createwallet", "wallet_name=two")
    for _ in range(2):
        node.cli("sendtoaddress", f"address={node.cli('getnewaddress', wallet='two')}", "amount=5", wallet="miner")
    mine()
    two = lambda **n: node.cli("sendbatch", *[f"{k}={json.dumps(v) if isinstance(v, bool) else v}" for k, v in n.items()], wallet="two")
    amt = Decimal(5) + 300 * SAT
    res = two(address=dest, amount=amt, subtractfeefromamount=True, dry_run=True)
    gross_ok("fee from amount, 5 + 300 sat from coins 5 and 5: two transactions", res, amt, txs=2)
    amt = Decimal(5) - 100 * SAT
    res = two(address=dest, amount=amt, subtractfeefromamount=True, dry_run=True)
    gross_ok("fee from amount, one coin just above the amount: one transaction", res, amt, txs=1)
    res = two(address=dest, amount=Decimal(5) + 300 * SAT, subtractfeefromamount=True)
    gross_ok("fee from amount, 5 + 300 sat: broadcast", res, Decimal(5) + 300 * SAT, txs=2)
    check("fee from amount, 5 + 300 sat: complete, all in the mempool", res["complete"] and all(in_mempool(t) for t in res["txids"]))
    mine()

    # A batch with two change outputs (a coin spent partly to avoid a dust remainder, then the last
    # one) gives each its own change address.
    node.cli("createwallet", "wallet_name=four")
    for _ in range(3):
        node.cli("sendtoaddress", f"address={node.cli('getnewaddress', wallet='four')}", "amount=5", wallet="miner")
    mine()
    four = lambda **n: node.cli("sendbatch", *[f"{k}={json.dumps(v) if isinstance(v, bool) else v}" for k, v in n.items()], wallet="four")
    pay = sorted((d["paid"] for d in four(address=dest, send_max=True, dry_run=True)["details"]), reverse=True)
    amt = pay[0] + pay[1] + 100 * SAT
    res = four(address=dest, amount=amt)
    plan_ok("two change outputs: exact amount", res, dest, amt)
    check("two change outputs: the plan has them", sum(1 for d in res["details"] if d["change"]) >= 2, str(res["details"]))
    decoded_ok("two change outputs: separate change addresses, in the mempool", res, dest, wallet="four")
    mine()

    # Amounts below dust, and misspelled options, are refused up front.
    fails("an amount below dust: refused", lambda: four(address=dest, amount=f"{SAT:f}"), "dust limit")
    fails("a misspelled option: refused", lambda: node.cli("sendbatch", f"address={dest}", "amount=1", "options=" + json.dumps({"subtractfeefromamout": True}), wallet="four"),
          "Unexpected key")

    # A send one coin covers may spend trusted unconfirmed change, as sendtoaddress would.
    node.cli("createwallet", "wallet_name=three")
    for v in ("9", "1"):
        node.cli("sendtoaddress", f"address={node.cli('getnewaddress', wallet='three')}", f"amount={v}", wallet="miner")
    mine()
    node.cli("sendtoaddress", f"address={dest}", "amount=2", wallet="three")  # spends the 9: about 7 unconfirmed change
    res = node.cli("sendbatch", f"address={dest}", "amount=3", wallet="three")
    check("one coin covers, unconfirmed change only: one transaction, in the mempool",
          res["transactions"] == 1 and res["complete"] and res["amount"] == Decimal(3), str(res))
    mine()

    # Everything: every coin whole, the wallet ends empty but for coins too small to pay their fee.
    full = batch(address=dest, send_max=True, dry_run=True)
    res = batch(address=dest, send_max=True)
    plan_ok("send_max: pays every coin less its fee", res, dest, full["amount"])
    decoded_ok("send_max: one input each, in the mempool", res, dest)
    mine()
    check("send_max: the wallet is empty afterwards", node.cli("getbalance", wallet="user") == res["skipped_value"],
          f"balance {node.cli('getbalance', wallet='user')}, skipped {res['skipped_value']}")
    stuck = [t["txid"] for t in node.cli("listtransactions", "count=1000", wallet="user") if t.get("confirmations", 0) < 1]
    check("every user transaction confirmed, none stuck", not stuck, ", ".join(stuck))


if __name__ == "__main__":
    main()
