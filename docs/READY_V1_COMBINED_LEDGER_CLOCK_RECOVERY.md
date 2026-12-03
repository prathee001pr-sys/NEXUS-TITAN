# Combined candidate: bounded ledger replay and clock integrity

This follow-up preserves the existing selected synthetic F&O signed
boundary, capital thresholds and owner permissions. No global cutover
is claimed. It changes only the existing Stage55 ledger implementation
and adds dedicated fabricated regression tests.

- Journal queries now request at most the existing 500 event limit plus
  one row, so over-limit ledgers are rejected before unbounded row
  materialization. Risk proof count and text size/type are screened;
  the existing per-permit decoders retain their stricter validation.
  This is not a general SQLite resource or adversarial file sandbox.
- OPEN/FILL/CLOSE and selected-account valuation use a validated numeric
  clock. Ordinary fractional wall-clock seconds remain accepted and
  truncated as before. Strings, booleans, nonfinite, out-of-range or
  failed clock calls are rejected. This does not authenticate time.
- Protective cancellation does not depend on market data freshness or
  a valid market clock. The stop and original authorization semantics
  are unchanged.
- Regression injects a SQLite failure immediately after event insertion,
  verifies the prior snapshot after reopen, retries the same signed
  operation, and checks duplicate acknowledgement without another debit.
  This is transaction fault injection, not a real power-loss test.

```sh
python -m pytest -q tests/test_fo_clock_transaction_hardening.py
```

18 added cases, pending exact-head CI at publication. Existing Stage56/78
inventory still reports callable legacy surfaces; the selected signed
SQLite account is not a global capital authority. Real same-session
historical data, independent process/credential isolation, multi-ledger
cutover, actual host crash recovery and PWA acceptance remain blockers.
No broker order, main merge, paper authorization or live trading.
