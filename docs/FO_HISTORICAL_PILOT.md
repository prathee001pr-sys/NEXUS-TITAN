# Reproduce the Indian F&O historical pilot

Use Python 3.11–3.13 in a private working directory. The source archive contains code and fabricated test fixtures. The research command reads separate private files. Downloads occur only with the explicit fetch flag. It checks the published sample against the pinned SHA-256 before processing or caching it. A changed file stops the run. The public NSE sample is used for local evaluation, and the two TradeMarkk partitions are publisher-labelled CC BY-NC 4.0 for educational use. Commercial rights have not been established. Keep the data, database and output reports private.

From the checkout, build the offline runner and, for Parquet, install the optional dependency. The no-dependency NSE route accepts an attached private ZIP.

```sh
python -m pip install '.[parquet]'
python scripts/build_fo_runner.py --output /tmp/titan.pyz --notebook /tmp/titan.ipynb
mkdir -p ~/titan-private
cd ~/titan-private
python /tmp/titan.pyz contract-minutes --profile nse-trades --input official-trades.zip --fetch --memory observations.sqlite > nse.json
python /tmp/titan.pyz contract-minutes --profile NIFTY --input NIFTY.parquet --daily-dir eod --fetch --memory observations.sqlite > nifty.json
python /tmp/titan.pyz contract-minutes --profile BANKNIFTY --input BANKNIFTY.parquet --daily-dir eod --fetch --memory observations.sqlite > banknifty.json
```

Subsequent runs can omit `--fetch`. A committed source change requires a new review before accepting a new data hash. CSV input uses the same bar schema as the published Parquet, explicit `--csv-sha256`, and the same pilot dates and contracts. Required columns are timestamp (offset-aware), open, high, low, close, volume, open_interest, trading_day (ISO date), symbol, strike, option_type and expiry. Any file meeting this schema remains operator-supplied evidence. The collector covers the fixed pilot universe only. No contract roll, missing-minute interpolation or automatic date expansion occurs.

On Kaggle, import the notebook, set RUN_HISTORY to True in the last cell, enable Internet for initial downloads or supply the files privately. For mounted input set data_dir to that folder and FETCH to False. The synthetic demo in the preceding cells is separately labelled. Optional daily comparison is available through the runner commands above.

## How to read the results

The published NSE trade archive contains an unordered sample for 30 December 2024. The pilot selects NIFTY January 30 and BANKNIFTY January 29 futures, and both sides of NIFTY January 2 strike 24,000 and BANKNIFTY January 29 strike 52,000. OHLC uses exchange seconds. If different trades at the earliest or latest second make the open or close ambiguous, that minute is excluded. The snapshot files and the following day's master are outside the strategy inputs.

The publisher Parquet profiles select January 25, 2023 calls and puts at 18,000 NIFTY and 42,000 BANKNIFTY on eight dates from January 16 to 25. Every selected bar is keyed by contract and IST minute. Exact duplicates collapse, while conflicting values block evaluation. Study labels are 09:15 through 15:29. The daily source comparison also inspects the publisher's 15:30 label. An end-of-day range match cannot authenticate the intraday path. End-of-day volume and OI differences remain visible in the report.

The fixed Stage60 3/5 moving-average rule sees past closes. Each continuous run starts with 12 bars and uses a two-bar embargo and up to three eight-bar holdouts. The option bar model calls the existing backtester, sizes long premiums with the independent risk engine, models a 5% stop and fills at next-open or stop assumptions. Each fold starts with a separate ₹50,000 model account. Costs assume ₹20 per executed option leg, 18% GST on applicable modeled services, ₹10/crore SEBI fees, 0.003% buy stamp. For January 2023 the model uses 0.05% sell STT and 0.053% exchange fees, with lots 50/25. For December 2024 it uses 0.1% and 0.03503%, with selected option lots 75/15. The 2023 lots are historical assumptions cross-checked against a March circular. The 2024 lots are supported by an October circular and retrospectively checked against the December master. Other levies, broker-specific rounding, executable depth, queue and latency remain unverified.

Fold cash reconciles to starting cash plus simulated net P&L. Fee stress doubles charges on the same transactions. Fast MA 2 versus 3 tests one parameter on the same windows. One thousand fixed-seed draws resample whole days when eight days scored, preserving within-day clustering. These scenarios share the sample. The sum of separate accounts does not yield a portfolio return or annualized Sharpe/Sortino series.

January discovery uses the first four dates and reuses the existing EVOLVE one-regime-abstention policy against the last four dates. Dates share a publisher file. No independent preregistration, training, authenticated review or promotion is claimed. Memory stores source versions and per-contract/day aggregate evidence atomically. Replays add zero identical records. A changed session in the same namespace is rejected, and the transaction rolls back. Rerun the interrupted command with the last good input and retain the SQLite database. For changed research inputs start a separate versioned study database. Acquisition is cached per complete file; an interrupted file restarts from its beginning. Evaluation recomputes the bounded input before checkpointing. No broker entry point is called.

## Source documents

- [NSE historical data and published samples](https://www.nseindia.com/static/market-data/eod-historical-data-subscription) and [trade file specification](https://archives.nseindia.com/content/press/Data_Details_F_n_O.pdf).
- [NSE data for research](https://www.nseindia.com/static/research/initiatives-data-for-research) and [derivatives archives](https://www.nseindia.com/all-reports-derivatives).
- [TradeMarkk dataset and terms](https://huggingface.co/datasets/thetrademarkk/india-index-options-1m/tree/0f4800e43e6f96cec0794369d78eb4d3c4211ef5).
- [March 2023 lot circular](https://archives.nseindia.com/content/circulars/FAOP56233.pdf) and [October 2024 lot circular](https://archives.nseindia.com/content/circulars/FAOP64625.pdf).
- [2023 rates](https://zerodha.com/marketintel/bulletin/347967/revision-in-transaction-charges-and-stt-from-1st-april-2023), [2024 rates](https://zerodha.com/marketintel/bulletin/391488/revision-in-transactions-charges-from-1st-october-2024), [levies](https://www.nseindia.com/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies) and [broker tariff reference](https://zerodha.com/charges/).

## Quantity-convention diagnostics and hypothetical spread sensitivity

The existing optional daily comparison now retains the raw exchange contracts and
open interest, assumed lot, regular-minute versus optional 15:30 label totals,
and exact deltas for alternative volume and OI unit conventions. A zero delta
under one or several conventions is not evidence of the actual vendor convention.
No automatic conversion, source correction or liquidity claim is made. All existing
range and original discrepancy counts remain unchanged. Obtain publisher field
specifications and exchange point-in-time metadata before accepting any convention.

Add --spread-stress to the existing contract-minutes invocation to rerun the
same option holdout windows at hypothetical full bid-ask spreads of 10 and 50
basis points, using the existing next-open/stop engine and independent modeled
risk sizing. Each scenario applies half the specified spread adversely per
side, relative to modeled prices. Trades, sizes and exits may differ from the
zero-spread baseline. These are arbitrary stress assumptions, not observed
quotes, verified slippage, executable depth or a shared portfolio. Stress
summaries are separate report-level diagnostics; the default output and existing
session-memory identity remain unchanged. The source study's underlying prices
and daily comparison gaps are not repaired by these scenarios.

## Serial carried-cash sensitivity (research only)

Add --serial-capital to contract-minutes for a separate retrospective model
account starting at INR 50,000. Existing holdout windows are sorted by first
decision label, then contract name and ending label. Overlapping windows are
skipped (even if the earlier model had no trades). At the end of each selected
window the existing backtester closes the position; its modeled net cash is
carried in integer paise into the next window. The existing independent
risk engine and dated fees remain active. New boundary-only checks skip
remaining windows on a day after 3% realized cash loss, and latch a 10% peak
window-close cash drawdown block. This does not enforce continuous global
portfolio limits or track cross-window intrabar equity, streaks or margin.
The scheduler knows historical complete-window availability, so it is not a
verified live causal selection algorithm. Separate CLI profiles are separate
accounts; the January profiles do not establish a combined two-market return.
The serial report is opt-in, distinct from isolated fold metrics, and excluded
from existing session-memory identity. The spread stress remains a separate
isolated-fold sensitivity; it is not combined with the serial account. No
real order, observed fill, liquidity, paper permission or promotion is implied.

## Hypothetical completed-bar entry-volume sensitivity

Add --volume-stress to contract-minutes to rerun the same isolated option
windows at entry-size caps of 1% and 5% of raw volume in the previously
completed signal bar, rounded down to a whole lot. The existing independent
risk engine sizes first. A cap cannot increase its approved quantity or
turn a denial into an approval. A zero-lot cap blocks entry; reduced-size
entries are modeled as a smaller order, not a partially filled order.
Exit prices and quantities retain the unconstrained base model. The raw
volume unit assumption is unverified, especially for the vendor partitions
with unresolved daily quantity discrepancies. Never treat these diagnostic
caps as actual executable depth, fill probability, real liquidity evidence
or validated participation limits. Observed-depth partial fills still use
the existing separate quote replay with explicit depth evidence. The optional
report does not modify baseline observations or EVOLVE memory identities.
No promotion or paper/live permission is granted.

## Independent quote-replay receipt integrity

The separate prepared replay batch and flat cash sequence now independently
check requested = filled + unfilled in whole lots for each executed leg,
strict integer quantities, snapshot digest shape, session identity and causal
ordering of futures close, depth and observation timestamps. An exit must
use a distinct snapshot and later depth and observation than entry. These
checks complement existing cash, fee, cost-basis and inventory reconciliation;
they neither authenticate exchange depth nor establish actual fills. No new
market data, broker permission or portfolio performance assertion is added.

## Forward trial evidence continuity (offline inspection only)

To compare successive private forward-progress inspections, retain the exact
prior index bytes as forward-previous-index.json in the same private root.
Pass --previous-index-sha256 and --previous-as-of together, alongside the
existing current plan/index pins and --as-of. The same plan and unchanged
previous records must be a strict prefix (an identical index is permitted
when time advances and no sessions are added). Newly appended claims must
have a declared observation later than the previous claimed inspection.
Removed or rewritten records and retroactive insertions block this mode.
Both inspections revalidate the pinned claim documents and cash continuity.
Missing sessions and unsafe claims remain review-required. This comparison
is not an authenticated clock, append-only storage service, signature,
calendar or broker receipt; preserve external timestamp evidence separately.
It grants no paper/live order authority or strategy promotion.

## Market Analyst calibration and supervised simulation

Build the portable runner with Python 3.11 or later. The January option profiles require PyArrow. Use a private working directory, keep the pinned source files there and run the phases in order. The same commands resume after interruption. The audit JSON opens locally in the existing Stage63 operator dashboard.

```bash
python scripts/build_fo_runner.py --output /tmp/titan.pyz --notebook /tmp/titan.ipynb
cd ~/titan-private
for market in NIFTY BANKNIFTY; do
  for phase in fit validate audit; do
    python /tmp/titan.pyz agent-study --profile "$market" --input "$market.parquet" \
      --memory experience.sqlite --phase "$phase" > "$market-$phase.json" || exit 1
  done
done
```

The analyst observes the previous 20 contiguous completed bars of a single option contract. Each label compares the origin close with the next minute close. Flat targets count as misses for directional calls. Discovery fits Laplace-smoothed correctness probabilities in direction and volatility buckets with at least 30 predictions. The first four dates select at most one below-half regime for abstention. The next two dates validate the locked choice. The last two audit it. Each later phase retrieves earlier records and reproduces them from pinned bytes before using their parameters. Brier comparisons include only supported buckets and report their denominator. A challenger needs at least 30 removed and retained predictions, at least half the calls retained, and higher hit rate on both later cohorts. Every date in these partitions was previously inspected. No test on unseen data or deployment follows from a favorable score.

Use the same private SQLite store throughout an experiment. Its cohort ledger counts scored uses across differently encoded files with equivalent observed contract-minute inputs. A different or restored store has its own history. For a consistent backup, use SQLite's online backup API, preserve its SHA-256 independently, and restore to a fresh private filename. Rerun the audit against the restored copy and compare record digests. Repeated reads of a prerequisite and runs in other stores are outside the counter.

The optional `contract-minutes --excursions` diagnostic reports adverse and favorable long-premium price movement in basis points from modeled entry. It uses modeled endpoints and fully held bars. Stop and next-open exits exclude their exit bar's subsequent extremes. Use `--spread-stress --serial-capital --volume-stress` for the pre-existing model scenarios.

To reproduce the signed synthetic order workflow from the checkout, install the dev extras and run:

```bash
python -m pytest -q tests/test_stage95_fo_closed_trade_pipeline.py
python scripts/run_fo_offline_acceptance.py
```

The supervised test supplies fabricated inputs, a distinct confirmation, and per-operation permits. It opens one simulated order, performs two fills and two closes, reconciles cash and fees, reopens the selected book, and retrieves one closed-order experience from EVOLVE memory. In a host that already owns a selected pipeline, call `pipeline.record_closed_experience(store)` after closing or after restart. Its learning IDs identify individual finalized orders. The account remains the source of balances. On Kaggle the bundled notebook also offers a separate one-click fabricated quote replay and optional historical research cells.
