# One input per transaction: wallet sends

Alpha consensus accepts only transactions with exactly one input (`src/consensus/tx_check.cpp`).
The wallet (Alpha Qt and `alpha-cli`) now builds every transaction from a single coin:

- A send uses the smallest coin that covers the amount plus the fee on its own.
- If no single coin covers it, the send is refused before anything is created:
  `No single coin covers the amount plus fee ... the largest available coin provides X ALPHA after
  its input fee`. Send at most that amount per transaction, or send in several transactions.
- Manually selected coins (Qt coin control, or `inputs` in `send`, `fundrawtransaction`,
  `walletcreatefundedpsbt`, `sendall`) must be exactly one coin, and it must cover the amount.
  A selected coin is never topped up with another.
- A send to several recipients at once is one transaction, so it must fit in one coin; Qt's
  "Use available balance" then offers the largest coin (or the one selected coin).

## Sends no single coin covers: one transaction per coin

A send to one address that no single coin covers goes out as several one-input transactions,
the fewest possible: coins are spent whole, largest first, and the last transaction uses the
smallest coin that covers what is left (with change). Each pays its own fee. A batch uses only confirmed
coins, so its transactions never chain onto unconfirmed ones (a send one coin covers is the usual
single transaction, which may spend unconfirmed change). All are created and checked
to pay exactly the amount before any is broadcast.

- **Qt:** press Send as usual. If the amount needs more than one coin (or several coins are selected
  in coin control), the send goes as in the web wallet:
  1. **Planning**: a progress dialog shows how far the plan is (and how many transactions so far);
     Cancel stops it. The window stays responsive.
  2. **Review and sign**: recipient, amount, number of transactions, and one row per transaction
     (coin spent, to recipient, change back to you, fee), with the total fee. Nothing is signed yet.
     "Back to edit" returns to the form with your values, to change and plan again.
  3. **Sign & broadcast**: the passphrase is asked now, and exactly the reviewed transactions are
     signed (if a coin was spent or locked meanwhile, nothing is signed: plan again).
  4. **Result**: a notice when all are sent; if the node refused some, a warning lists them and
     offers to abandon them, which frees their coins.

  "Use available balance" with "Subtract fee from amount" sends every coin (each less its fee). A send
  one coin covers, and a send to several recipients at once, keep the usual single-transaction flow.
- **alpha-cli:** `sendbatch`:

```
alpha-cli -rpcwallet=<wallet> sendbatch <address> <amount>
alpha-cli -rpcwallet=<wallet> -named sendbatch address=<address> amount=250 dry_run=true   # plan only
alpha-cli -rpcwallet=<wallet> -named sendbatch address=<address> send_max=true             # everything
```

Options: `subtractfeefromamount` (the coins give up the amount; the recipient gets it less all
fees), `send_max`, `inputs` (only these coins), `max_transactions` (default 500), `dry_run`,
`conf_target`, `estimate_mode`, `fee_rate`, `comment`, `comment_to`. The result lists every
transaction: its coin, what it pays, its fee and change; `complete` is false and `not_in_mempool`
lists any transaction the mempool did not accept (abandon it to free its coin). A send one coin
covers gives a single transaction, as `sendtoaddress` would. `sendbatch` exists only on Alpha chains.

With `subtractfeefromamount` the coins give up the amount and the recipient gets it less all
fees. Where a transaction's change would be too small to keep, the wallet adds it to the
recipient's output (as `sendtoaddress` does), so the coins can give up a few satoshis more.

Qt notes: watch-only and external-signer wallets keep the usual single-transaction flow. The batch
review has no "Create Unsigned" (PSBT) option.

## Transactions stuck from older versions

Wallets before this change built multi-input transactions when no single coin covered a send.
The node rejected them (`bad-txns-too-many-inputs`), but the wallet kept them as unconfirmed and
treated their coins as spent. They can never confirm. Free their coins with:

```
alpha-cli -rpcwallet=<wallet> abandontransaction <txid>
```

or in Qt: Transactions, right-click the unconfirmed transaction, "Abandon transaction".

## Tests

- Unit: `src/test/test_bitcoin --run_test=coinselector_tests`
- Qt: `src/qt/test/test_bitcoin-qt` (WalletTests, Alpha single-coin section)
- Regtest, real node: `test/alpha/wallet_single_input_sends.py` and `test/alpha/wallet_batch_sends.py`
  (`--bindir=<dir with alphad and alpha-cli>`)
