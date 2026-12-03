# Ready-to-use v1.0 — Indian F&O local data intake

This first operational integration batch reuses Stage59 futures CSV QA,
Stage44 options catalog, Stage201 inventory, Stage202 point-in-time contract
review and Stage71 causal alignment. It does not replace any risk policy,
enable orders, or introduce a market-data subscription.

## Private local input

Keep licensed data and provider credentials outside GitHub. One run accepts one
underlying (NIFTY or BANKNIFTY), one bounded futures session, and 1–32 matching
options partitions. Run independently for each underlying and session.
Do not upload data or tokens to the repository.

Example folder layout (names only; no invented historical prices):

```text
private-fo/
  intake.json
  future.json
  options.json
  future/future.csv
  options/chain_000.csv
  options/chain_001.csv
```

`intake.json`:
```json
{"schema":"titan.fo.local-intake.v1",
 "futures":{"directory":"future","manifest":"future.json"},
 "options":[{"directory":"options","manifest":"options.json"}]}
```

Futures manifest `future.json` must contain:
- `contract`: symbol, underlying, exchange (NSE), segment (FUTURES), lot_size,
  tick_size, freeze_quantity, effective_from, effective_to, expiry_date,
  source_reference, source_verified; optional strike_step, max_lots_per_trade.
  Dates must be YYYY-MM-DD. Values must come from the actual historical
  contract metadata, not this document. source_verified=true is an operator
  declaration only; it does not authenticate the official exchange source.
- `declaration`: dataset_id, filename, expected_sha256, provider_reference,
  licence_reference, calendar_reference, contract_reference, expected_first,
  expected_last; optional interval_minutes (1,5,15,30), coverage_mode
  (DECLARED_WINDOW or FULL_SESSION), dataset_class_claim.
  expected_first/last are candle opening timestamps with explicit UTC offsets.
- optional `declared_holidays`: list of ISO dates.

Futures normalized CSV header (exact order):
```text
timestamp,symbol,exchange,segment,expiry_date,lot_size,open,high,low,close,volume,open_interest
```

Options manifest `options.json` uses the existing Stage26 schema: dataset_id,
underlying, provider_reference, licence_reference, calendar_reference,
contract_reference, declared_start, declared_end, snapshots (filename,
observed_at, sha256 per file), contract (same fields, OPTIONS segment and
explicit strike_step and max_lots_per_trade), optional declared_holidays,
source_review_reference and dataset_class_claim. Each options snapshot has
this normalized header:
```text
timestamp,symbol,underlying,expiry_date,strike,option_type,bid,ask,ltp,volume,open_interest,underlying_spot,lot_size
```
Use the existing importer as authoritative header definition. All snapshots
must match the declared expiry and observation window. Only completed futures
candles on the same market day may be aligned; an option snapshot at session
open without a prior completed futures bar is rejected. Do not fake a prior
bar or silently remove observations to make QA pass.

## Run

From installed source checkout:
```sh
python scripts/run_fo_local_intake.py --root /path/to/private-fo
```

Exit 0 = STRUCTURAL_QA_PASSED_ONLY. Exit 2 = BLOCKED. The JSON includes observed
counts, time boundaries and byte/manifest/alignment fingerprints. No raw prices,
data writes, credentials, network connections, orders or strategy promotion.
Hash integrity is not provider authentication. Manifest and source validation
is cooperative local QA, not protection against an adversarial filesystem.

The existing tests use fabricated NIFTY/BANKNIFTY input. Licensed actual data,
verified contract/cost/margin references, real out-of-sample evaluation,
forward paper observations, independent security/risk and deployed private
PWA remain outstanding. This is not the full 15-year universe or a backtest.


## Optional initial directional research

```sh
python scripts/run_fo_local_intake.py --root /path/to/private-fo --directional-oos
```

This invokes the existing fixed moving-average Stage60 diagnostic on the exact
inspected futures candles. Default configuration uses 12 initial bars, 2-bar
embargo, 8-bar holdout and at most three folds. At least 22 bars are required
for one complete fold. The default 30 directional-prediction threshold cannot
be reached with the default three 8-bar holdouts (maximum 21 labels); the
report therefore remains insufficient for sample acceptance. No changes to
those existing research defaults are made here. The output explicitly
distinguishes directional correctness from P&L and executable fills.
The independently aligned options catalog is not fed into the futures-only
directional scoring function: opening-minute option observations without
a prior completed futures bar cannot be treated as causally aligned.
No real data or strategy performance has been independently verified.


## Explicit session profile and evidence replay

```sh
python scripts/run_fo_local_intake.py --root /path/to/private-fo --directional-oos --oos-profile session
```

The existing default diagnostic remains unchanged. The optional session
profile requires a complete declared 375-bar one-minute session; it uses a
fixed 60-bar initial history, 5-bar embargo, 30-bar holdout, up to eight
folds and at least 100 non-neutral directional predictions for local
exploratory sample sufficiency. Maximum candidate labels are 232. These are
predeclared research settings, not optimized parameters, trading risk caps
or statistical proof. Passing a sample floor never certifies a strategy.
Stage61 replays the same futures evidence and reports mandatory external
release blockers. The options alignment is separate from the futures-only
scorecard; missing option-execution linkage remains explicit. The original
CSV files and manifests are rehashed after the downstream checks. This
does not authenticate the provider or protect against every concurrent
filesystem attack. No execution permit is issued.
