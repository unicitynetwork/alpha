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
- Qt: "Use available balance" fills in the largest coin (or the one selected coin), not the
  whole balance. Coin control marks a selection of more than one coin in red.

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
- Regtest, real node: `test/alpha/wallet_single_input_sends.py --bindir=<dir with alphad and alpha-cli>`
