# Ready-to-use v1.0 — Indian F&O local data intake

This operational integration reuses Stage59 futures data QA,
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

The futures declaration also accepts a flat `.parquet` file with the same
column names and its own SHA-256. Install `.[parquet]` in the Python
environment you use to run intake. Parquet timestamps must carry an explicit
offset, and the same minute-grid, contract, tick, and lot validation applies.
Options quote snapshots continue to use the normalized CSV format below.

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


## Replay one long option against quoted depth

Run the bundled, fabricated NIFTY call example from the repository root.

```sh
python scripts/run_fo_local_intake.py --root examples/fo_quote_replay --quote-replay replay.json
```

The example buys 50 units at ₹5.50 and sells 50 at ₹5.00. Its deliberately fabricated rates produce ₹5.39 in fees and a ₹30.39 simulated loss. Starting cash of ₹10,000 ends at ₹9,969.61. The example is also an editable template for a private input folder. Both CE and PE on NIFTY and BANKNIFTY follow the same command. The starting cash, lot size, fees and expiry in the example apply only to the fixture.

Keep the regular intake manifest and add two files. Their names in the example are `replay.json` and `depth.json`.

| File | Inputs used by the replay |
| --- | --- |
| Replay plan | Option dataset ID, strike, CE or PE, lots, initial cash in integer paise, and two distinct snapshot times in the same trading session. Set the depth filename and the SHA-256 digest of its exact bytes. |
| Cost schedule inside the plan | Version, source reference, inclusive validity dates, brokerage rate and cap, GST, SEBI per crore, sell-side options STT, exchange rate and buy-side stamp duty. Percentage fields use percentage points. Supply the rates for the session. |
| Depth file | Identify the same dataset, underlying, symbol, expiry, strike and option type. Supply an explicit source declaration and two ordered rows, entry then exit. Each row binds the source snapshot digest, exact quote timestamp, bid and ask prices and both displayed quantities in units. |

The replay joins each row to the inspected option CSV and completed futures bar. Entry uses a single buy attempt. The exit can sell up to the quantity acquired. The simulator applies its participation limit, tick rounding, impact and latency model. A partial exit retains unallocated entry cost, including fees, with the open inventory. Both attempts use the supplied effective-dated fees. Source files and manifests are rechecked before the command returns.

Read `quote_replay.status` along with the cash and inventory fields.

| Status | Interpretation |
| --- | --- |
| `NO_ENTRY_FILL` | Entry filled zero units. The exit and net P&L are null. |
| `OPEN_POSITION` | Units remain. Realized P&L covers units actually sold. Remaining cost basis accompanies the open units. |
| `POSITION_CLOSED` | The exit closed every purchased unit. Closed-trade net P&L equals ending cash minus starting cash. |

All monetary receipt fields ending in `_paise` use integer paise. Prices already include simulated spread and impact. Execution shortfall is reported separately for inspection. The fee schedule and depth source are operator declarations. A preselected pair measures one scenario. Licensed data acceptance, account risk controls, broker-note reconciliation and strategy evaluation each require separate evidence.

An invalid replay exits with status 2. The JSON includes a reason code when the failure occurs in the replay. `REPLAY_INPUT_FILES` and `REPLAY_DEPTH_DIGEST` identify file or checksum failures. `REPLAY_QUOTE_TIME_OR_HASH` and `REPLAY_DEPTH_PRICE_LEVEL` identify a mismatch with an inspected quote. `REPLAY_COST_SCHEDULE` covers invalid rates or dates, and `REPLAY_ACCOUNT_RECONCILIATION` includes insufficient simulated cash.

### Public workbook checked on 3 December 2026

The published Bhav workbook at commit `562dc214` had SHA-256 `0598e0d5555be999af8b91ce9a4b117be4522c686355a0c492113712778b0b90`. A read-only scan constructed a TITAN `OHLCVCandle` for every nonempty data row, using Asia/Kolkata for the spot date and time. The duplicate key was instrument plus timestamp, including expiry, strike and CE/PE for options. [Source workbook](https://github.com/rajmaurya0904/bhav/blob/562dc214416fd974eb41082b05e131c523e49023/sample_data/nifty_1y_1min.xlsx)

| Sheet | First and last observed date | Observed dates | Rows passing OHLCV checks | Duplicate keys |
| --- | --- | ---: | ---: | ---: |
| NIFTY spot | 2025-07-03 to 2026-07-02 | 244 | 91,185 / 91,185 | 0 |
| NIFTY option candles | 2025-07-03 to 2026-06-30 | 242 | 243,495 / 243,495 | 0 |

These checks cover row shape, prices, volume and duplicate keys. The workbook contains two sheets. Its options columns include volume and open interest. The replay additionally needs contract-specific futures and timestamped bid/ask prices and displayed sizes, which this workbook lacks. Minute-grid coverage, official source identity, historical fees and usage rights remain unverified.

## Portable runner

Build both files with `python scripts/build_fo_runner.py --notebook dist/NEXUS_TITAN_FO.ipynb`.
The builder prints the runner's SHA-256. The notebook contains those exact bytes
and checks the digest before use. Import the notebook into Kaggle or Jupyter
and choose **Run All**. It creates a temporary runner for the current kernel.
Alternatively, copy just `dist/nexus_titan_fo.pyz` to a Python 3.11+ environment with
the Asia/Kolkata time zone available. The demo uses only bundled fabricated data.

| Command | Inputs and result |
| --- | --- |
| `python nexus_titan_fo.pyz demo` | Bundled trade, estimated fees and closing cash in INR. Add `--json` for the full evidence. |
| `python nexus_titan_fo.pyz prepare --help` | Existing vendor CSV pair, contract master, mappings and plan. Use a new private output directory. Add `--verify-replay` to check the prepared result. |
| `python nexus_titan_fo.pyz intake --root /private/session --quote-replay replay.json` | A local session in the intake format. Existing directional OOS arguments also work. |
| `python nexus_titan_fo.pyz verify --root /private/session --evidence-sha256 DIGEST` | Recheck the eight prepared inputs against retained preparation evidence. |
| `python nexus_titan_fo.pyz batch --root /private/batch --manifest-sha256 DIGEST` | Independent starting balance per selected case. |
| `python nexus_titan_fo.pyz sequence --root /private/batch --policy-sha256 DIGEST` | Carry closing cash between flat cases and apply the research stop policy. |

Exit 0 indicates command success. A blocked input returns 2. The sequence
returns 3 when a research limit is reached and reports how many cases were
processed. A scored case is a preselected historical scenario. Real market
acceptance still needs independently verified historical data and costs.

### Read a multi-session scorecard

The sequence returns statistics overall and by underlying. The independent
batch returns statistics by underlying. Counts include only processed cases.
`closed_case_profit_factor` divides total winning net P&L by the absolute sum
of losing net P&L. It is null when there are no losses.
`mean_closed_case_net_pnl_paise` is the after-fee arithmetic mean per closed
case, including break-even closes. Open and unfilled cases are excluded.
`entry_fill_pct` uses total filled entry units over all requested entry units.
An unfilled request counts in its denominator. With no requests the value is null.
Ratios are decimal strings rounded to four places. Money totals and unit
counts retain integer precision. Fees across all processed cases include any
open positions. Sequence drawdown is measured on flat closing cash only.

See the [batch manifest](READY_V1_INDEPENDENT_REPLAY_BATCH.md) and
[sequence policy](READY_V1_FLAT_CASH_SEQUENCE.md) formats.

### Portable private-data screening

The portable runner exposes `screen-header`, `screen-rows`, and
`audit-pair` before preparation. Use COMMAND --help for exact arguments.
The screen commands reject linked/nonregular inputs and bound reads
(8 MiB header-screen file cap; row screen uses the declared bounded budget).
Header coverage alone is not row validation or source authenticity.
Notebook helper `titan_result(*args)` returns (exit code, stdout),
with a 120-second per-command timeout. `titan(*args)` returns a valid
sequence stop report (exit 3) without treating it as successful acceptance;
other nonzero exit codes raise a generic error. Neither helper authorizes
paper/live orders. No market network or private data upload is added.
