#!/usr/bin/env python3
# Copyright (c) 2026 The Unicity developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Alpha wallet sends: every transaction the wallet creates has exactly one input.

Alpha consensus allows one input per transaction (src/consensus/tx_check.cpp). This drives a
real alphad on -chain=alpharegtest through alpha-cli and checks every wallet send path:
sendtoaddress, sendmany, send, fundrawtransaction, walletcreatefundedpsbt, sendall, and
manually selected inputs. A send no single coin can cover must fail with a clear error and
leave nothing behind in the wallet; every created transaction must be accepted by the mempool
and mined.

    test/alpha/wallet_single_input_sends.py --bindir=src
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from decimal import Decimal

PASS = 0
FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"\n        {detail}" if not ok and detail else ""), flush=True)


class Node:
    def __init__(self, bindir, datadir, extra_args=()):
        self.bindir, self.datadir = bindir, datadir
        with socket.socket() as sock:  # a free port, so runs never collide
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.args = [f"-datadir={datadir}", "-chain=alpharegtest", "-rpcuser=u", "-rpcpassword=p", f"-rpcport={port}"]
        self.proc = None
        self.extra_args = list(extra_args)

    def start(self):
        self.proc = subprocess.Popen([os.path.join(self.bindir, "alphad"), *self.args, "-server", "-listen=0", "-connect=0",
                          "-fallbackfee=0.0001", "-txindex=1", "-printtoconsole=0", *self.extra_args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            if self.proc.poll() is not None:
                raise RuntimeError(f"alphad exited during startup (code {self.proc.returncode})")
            try:
                self.cli("getblockchaininfo")
                return
            except RuntimeError:
                time.sleep(0.5)
        raise RuntimeError("alphad did not start")

    def stop(self):
        try:
            self.cli("stop")
        except RuntimeError:
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def cli(self, *args, wallet=None):
        cmd = [os.path.join(self.bindir, "alpha-cli"), *self.args] + ([f"-rpcwallet={wallet}"] if wallet else []) + ["-named", *map(str, args)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(p.stderr.strip())
        out = p.stdout.strip()
        try:
            return json.loads(out, parse_float=Decimal)
        except ValueError:
            return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bindir", default="src")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--avoidpartialspends", action="store_true", help="run with coins grouped by address")
    opts = ap.parse_args()
    datadir = tempfile.mkdtemp(prefix="alpha-single-input-")
    node = Node(os.path.abspath(opts.bindir), datadir, ["-avoidpartialspends=1"] if opts.avoidpartialspends else [])
    try:
        node.start()
        run(node)
    finally:
        node.stop()
        if not opts.keep:
            shutil.rmtree(datadir, ignore_errors=True)
    print(f"\n{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)


def run(node):
    node.cli("createwallet", "wallet_name=miner")
    node.cli("createwallet", "wallet_name=user")
    mine_to = node.cli("getnewaddress", wallet="miner")
    clock = [int(time.time())]

    def mine(n=1):
        # alpharegtest allows a minimum-difficulty block once more than two block spacings (4 min)
        # have passed since the previous block, so step mock time 5 minutes per block.
        for _ in range(n):
            clock[0] += 300
            node.cli("setmocktime", f"timestamp={clock[0]}")
            node.cli("generatetoaddress", "nblocks=1", f"address={mine_to}")

    mine(110)  # mature coinbases for the miner (10 ALPHA each)

    def inputs_of(txid, wallet="user"):
        tx = node.cli("gettransaction", f"txid={txid}", "verbose=true", wallet=wallet)
        return len(tx["decoded"]["vin"])

    def rejection_in_log(txid):
        with open(os.path.join(node.datadir, "alpharegtest", "debug.log"), errors="replace") as f:
            lines = [l.strip() for l in f if txid in l or "too-many-inputs" in l]
        return lines[-1] if lines else "(nothing)"

    def in_mempool(txid):
        try:
            node.cli("getmempoolentry", f"txid={txid}")
            return True
        except RuntimeError:
            return False

    def fails(name, fn, expect):
        try:
            out = fn()
            detail = "succeeded"
            if isinstance(out, str) and len(out) == 64:  # a txid: say what the wallet created
                detail = (f"succeeded with txid {out}: {inputs_of(out)} inputs, in the mempool: {in_mempool(out)}; "
                          f"node log: {rejection_in_log(out)}")
            check(name, False, detail)
        except RuntimeError as e:
            check(name, expect in str(e), str(e))

    # The miner funds the user with known coins (each funding send is itself a one-input tx).
    user_coins = [Decimal(v) for v in ("3", "7", "9", "9", "9")]  # block reward is 10 ALPHA
    for v in user_coins:
        txid = node.cli("sendtoaddress", f"address={node.cli('getnewaddress', wallet='user')}", f"amount={v}", wallet="miner")
        check(f"miner funding {v} ALPHA: one input, in the mempool", inputs_of(txid, "miner") == 1 and in_mempool(txid))
    mine()
    check("user holds 37 ALPHA in 5 coins", len(node.cli("listunspent", wallet="user")) == 5 and
          node.cli("getbalance", wallet="user") == Decimal("37"))

    dest = node.cli("getnewaddress", wallet="miner")
    txcount = lambda: len(node.cli("listtransactions", "count=1000", wallet="user"))

    # sendtoaddress: the smallest coin that covers, alone.
    txid = node.cli("sendtoaddress", f"address={dest}", "amount=5", wallet="user")
    tx = node.cli("gettransaction", f"txid={txid}", "verbose=true", wallet="user")
    spent = node.cli("gettxout", f"txid={tx['decoded']['vin'][0]['txid']}", f"n={tx['decoded']['vin'][0]['vout']}", "include_mempool=false")
    check("sendtoaddress 5: one input, the 7 ALPHA coin, in the mempool",
          inputs_of(txid) == 1 and spent and spent["value"] == Decimal("7") and in_mempool(txid), json.dumps(spent, default=str))

    # More than any single coin, less than the balance: refused before anything is created.
    before = txcount()
    fails("sendtoaddress 25 (no single coin covers): clear error",
          lambda: node.cli("sendtoaddress", f"address={dest}", "amount=25", wallet="user"), "No single coin covers")
    check("the refused send left nothing in the wallet", txcount() == before)

    # sendmany, send, fundrawtransaction, walletcreatefundedpsbt.
    txid = node.cli("sendmany", f"amounts={json.dumps({dest: 4, node.cli('getnewaddress', wallet='miner'): 4})}", wallet="user")
    check("sendmany 4+4: one input, in the mempool", inputs_of(txid) == 1 and in_mempool(txid))
    fails("sendmany 6+6 (balance enough, no single coin): clear error",
          lambda: node.cli("sendmany", f"amounts={json.dumps({dest: 6, node.cli('getnewaddress', wallet='miner'): 6})}", wallet="user"),
          "No single coin covers")
    res = node.cli("send", f"outputs={json.dumps({dest: 2})}", wallet="user")
    check("send 2: one input, in the mempool", inputs_of(res["txid"]) == 1 and in_mempool(res["txid"]))
    raw = node.cli("createrawtransaction", "inputs=[]", f"outputs={json.dumps({dest: 1})}")
    funded = node.cli("fundrawtransaction", f"hexstring={raw}", wallet="user")
    check("fundrawtransaction 1: one input", len(node.cli("decoderawtransaction", f"hexstring={funded['hex']}")["vin"]) == 1)
    raw12 = node.cli("createrawtransaction", "inputs=[]", f"outputs={json.dumps({dest: 12})}")
    fails("fundrawtransaction 12 (balance enough, no single coin): clear error", lambda: node.cli("fundrawtransaction", f"hexstring={raw12}", wallet="user"),
          "No single coin covers")
    psbt = node.cli("walletcreatefundedpsbt", "inputs=[]", f"outputs={json.dumps({dest: 1})}", wallet="user")
    check("walletcreatefundedpsbt 1: one input", len(node.cli("decodepsbt", f"psbt={psbt['psbt']}")["tx"]["vin"]) == 1)

    # Manually selected inputs (coin control).
    unspent = sorted(node.cli("listunspent", "minconf=0", wallet="user"), key=lambda u: u["amount"])
    two = [{"txid": u["txid"], "vout": u["vout"]} for u in unspent[:2]]
    fails("walletcreatefundedpsbt with 2 chosen inputs: refused",
          lambda: node.cli("walletcreatefundedpsbt", f"inputs={json.dumps(two)}", f"outputs={json.dumps({dest: 1})}", wallet="user"),
          "exactly one coin")
    small = unspent[0]
    fails("send with one chosen coin that does not cover: refused, no coin added",
          lambda: node.cli("send", f"outputs={json.dumps({dest: float(small['amount']) + 1})}",
                           f"options={json.dumps({'inputs': [{'txid': small['txid'], 'vout': small['vout']}], 'add_inputs': True})}", wallet="user"),
          "does not cover")
    big = unspent[-1]
    res = node.cli("send", f"outputs={json.dumps({dest: 1})}",
                   f"options={json.dumps({'inputs': [{'txid': big['txid'], 'vout': big['vout']}]})}", wallet="user")
    check("send with one chosen coin that covers: one input, in the mempool", inputs_of(res["txid"]) == 1 and in_mempool(res["txid"]))

    # sendall: one coin at a time only.
    fails("sendall over several coins: refused", lambda: node.cli("sendall", f"recipients={json.dumps([dest])}", wallet="user"),
          "exactly one coin")
    mine()
    one = sorted(node.cli("listunspent", wallet="user"), key=lambda u: u["amount"])[-1]
    res = node.cli("sendall", f"recipients={json.dumps([dest])}",
                   f"options={json.dumps({'inputs': [{'txid': one['txid'], 'vout': one['vout']}]})}", wallet="user")
    check("sendall with one chosen coin: one input, in the mempool", inputs_of(res["txid"]) == 1 and in_mempool(res["txid"]))

    # Fee taken from the amount: the whole of one coin, no change.
    mine()
    coin = sorted(node.cli("listunspent", wallet="user"), key=lambda u: u["amount"])[-1]
    txid = node.cli("sendtoaddress", f"address={dest}", f"amount={coin['amount']}", "subtractfeefromamount=true", wallet="user")
    tx = node.cli("gettransaction", f"txid={txid}", "verbose=true", wallet="user")
    check("fee from amount, a whole coin: one input, one output, in the mempool",
          len(tx["decoded"]["vin"]) == 1 and len(tx["decoded"]["vout"]) == 1 and in_mempool(txid))

    # (No fee-bump case: Alpha does not support RBF, so bumpfee is refused before any selection.)

    # A locked coin is never used, even when it is the only one that covers.
    mine()
    unspent = sorted(node.cli("listunspent", wallet="user"), key=lambda u: u["amount"])
    big = unspent[-1]
    node.cli("lockunspent", "unlock=false", f"transactions={json.dumps([{'txid': big['txid'], 'vout': big['vout']}])}", wallet="user")
    check("locked-coin case has a covering coin to lock", len(unspent) > 1 and unspent[-2]["amount"] + Decimal("0.01") < big["amount"],
          f"coins: {[u['amount'] for u in unspent]}")
    if len(unspent) > 1 and unspent[-2]["amount"] + Decimal("0.01") < big["amount"]:
        fails("the only covering coin is locked: refused", lambda: node.cli("sendtoaddress", f"address={dest}",
              f"amount={unspent[-2]['amount'] + Decimal('0.005')}", wallet="user"), "No single coin covers")
    node.cli("lockunspent", "unlock=true", f"transactions={json.dumps([{'txid': big['txid'], 'vout': big['vout']}])}", wallet="user")

    # Everything the wallet created was accepted and gets mined; nothing is left stuck.
    mine()
    stuck = [t["txid"] for t in node.cli("listtransactions", "count=1000", wallet="user") if t.get("confirmations", 0) < 1]
    check("every user transaction confirmed, none stuck", not stuck, ", ".join(stuck))
    check("mempool is empty", node.cli("getmempoolinfo")["size"] == 0)


if __name__ == "__main__":
    main()
