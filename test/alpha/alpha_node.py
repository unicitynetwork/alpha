#!/usr/bin/env python3
# Copyright (c) 2026 The Unicity developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Shared helpers for the Alpha wallet tests in this directory: a real alphad on
-chain=alpharegtest driven through alpha-cli, and PASS/FAIL reporting."""
import json
import os
import socket
import subprocess
import time
from decimal import Decimal

RESULTS = {"pass": 0, "fail": 0}


def check(name, ok, detail=""):
    RESULTS["pass" if ok else "fail"] += 1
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



def mine_with_mock_time(node, address, n=1, clock=[0]):
    """alpharegtest allows a minimum-difficulty block once more than two block spacings (4 min) have
    passed since the previous one, so step mock time 5 minutes per block."""
    if clock[0] == 0:
        clock[0] = int(time.time())
    for _ in range(n):
        clock[0] += 300
        node.cli("setmocktime", f"timestamp={clock[0]}")
        node.cli("generatetoaddress", "nblocks=1", f"address={address}")
