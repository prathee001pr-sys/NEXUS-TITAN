# Bounded remote historical batch audit

Separate additive extension of PR #184. No market data stored or published.
No changes to Work's F&O replay, execution, capital, or existing workflows.

Run from repository root, with explicit network opt-in:

```sh
python scripts/run_remote_history_batch_audit.py --samples NIFTY BANKNIFTY --date 2013-06-24 --allow-network
```

Without opt-in, or with a duplicate identity, invalid date, unsupported pin,
or aggregate payload exceeding the budget, inspection is blocked. Default
aggregate expected payload is 16 MiB with at most eight partitions and the
existing 8 MiB per-file limit. A single partition is inspected at a time.
A failed partition stops the run; no partial success report is produced.
These are expected payload bounds, not a global elapsed-time guarantee.
Date selection occurs after transfer of each complete selected file.
The reports do not certify cross-file continuity, expiry, exchange rights,
timestamp semantics or executable bid/ask depth. Research shape only;
not approved for Stage59, realistic backtest, paper execution or live trading.

Tests: `python -m pytest tests/test_remote_history_batch.py -q` with the
repository's normal source import setup. No live network during tests.
