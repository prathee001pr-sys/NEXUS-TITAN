# Combined offline replay verification and additional public sample audit

The exact previous combined head 0588ee980e832fa7b194a1361afc0ba807326dd1
passed all three Python hosted CI jobs (3.11, 3.12, 3.13; run 47039169659).
This follow-up adds an isolated prepared-bundle verifier. The original
PRs #184 and #185 and main are untouched.

## Prepared replay

Retain the preparation-evidence.json SHA-256 separately when producing
a private bundle with scripts/prepare_fo_intake.py. Then run:

```sh
python scripts/verify_prepared_fo_replay.py --root /private/new-intake --evidence-sha256 EXPECTED_64_HEX_DIGEST
```

The runner requires the original expected evidence digest, checks the
exact eight-file generated inventory and byte digests, copies the
verified bytes to a temporary private directory, and invokes the existing
quote replay there. It removes the temporary copy on exit. No files in the
original input folder are changed. Linked paths, missing or changed files,
invalid evidence status and unexpected inventory entries block replay.
This is cooperative local integrity checking, not protection against
every adversarial filesystem or authentication of the data provider.
A digest retained after tampering is not an independent anchor.
No strategy selection, paper execution, broker connection, live trading
or real-market performance certification occurs. All added tests use
fabricated inputs.

## Additional source inspected on 2026-12-03

https://github.com/QuantDev-stack/OptionVault

README describes evaluation samples and full licensed data access.
Four complete sample CSV contents were fetched via GitHub's contents
API and screened. Raw market values have not been committed.

| Sample path (under samples/) | Blob SHA-1 | Rows | Observed date |
|---|---|---:|---|
| derivatives/futures/NIFTY25JAN18FUT.csv | c573fd64e2f251a5cb2ff01a81a61c1ab2ff6630 | 50 | 2026-07-17 |
| derivatives/options/NIFTY23JUN2214000CE.csv | a9c53d30827cc6b270559fa1c328916963d05239 | 50 | 2026-07-17 |
| market_depth/level2/NIFTY_level2.csv | fa12b359b39d285776227dd494165d00ca81b972 | 50 | 2026-07-22 |
| market_depth/tick_data/NIFTY_tick.csv | 6983993becc3f063aec37d256b8193df88a038b3 | 50 | 2026-07-22 |

All four have 50 data rows and consistent CSV row widths. Each has
strictly increasing timestamp labels within its file. The level-2
sample has best bid/ask prices and sizes, with no crossed top-of-book
rows in this limited sample. But the samples do not form a coherent
session: the dates differ, timestamps are naive, the tick header has
duplicate volume columns, and the same option label is associated with
different declared strikes (24000 and 26000) and expiries (2027-12-28
and 2026-08-04). Futures sample naming and expiry also need clarification.
Do not join these files, infer missing fields, or rewrite the timestamps.
No exchange authenticity, usage rights or quote depth units established.

Further candidates reviewed:
- https://github.com/djjain21/NSE-Futures-Options-F-O-Historical-Dataset-1minute-from-2015-2026
  advertises paid historical tick depth and an external options sample;
  not acquired or independently verified.
- https://github.com/JATINDHURVE/Indian-market-data-pipeline
  documents an ICICI Breeze authenticated downloader for long futures
  and shorter options candle history. Pipeline claims do not mean
  the datasets or credentials are available. No authenticated API call.

The current real replay blocker remains a coherent same-session
futures, paired CE/PE, timestamped depth, dated metadata, costs and
usage evidence package. No paid acquisition or live orders authorized.
