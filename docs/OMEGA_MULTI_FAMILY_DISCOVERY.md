# TITAN EVOLVE multi-family discovery

`strategy_discovery` is an isolated offline Experimentation Agent operation. It
advances the existing two-generation mutation campaigns for a fixed set of up to
eight built-in F&O strategy families. Each family uses its own default baseline.
The operation does not create new agents or route orders.

- Omit `families` to research all eight families; choose a unique subset otherwise.
- Set `max_new_trials_per_family` from 1 to 4, with family count times budget at
  most 8. Baseline evaluations are additional. The budget is per invocation,
  not a wall-clock deadline or cross-process concurrency limit.
- Supply the same candle digest, contract, economic settings and database for
  durable resume. Changing the budget or family ordering does not invalidate
  existing trial IDs. Do not run concurrent writers to the same research archive.
- `PARTIAL` exposes progress but no top-level candidate shortlist. `COMPLETE`
  returns family-local Pareto candidates or `NO_ELIGIBLE_CANDIDATE`. No cross-family
  winner is inferred from gains against different baselines.
- Use the existing `freeze_holdout` and `frozen_holdout` operations separately for
  a chosen family; their existing selection policy freezes its first Pareto
  candidate. A later, untouched dataset and independent evidence review are still
  required. The local archive is not an authenticated exchange feed.

Example offline JSON plan (replace the digest with the actual canonical digest
returned by `campaign_data_sha256(load_candles(path))`):

```json
{"strategy_discovery":{"data_sha256":"REPLACE_WITH_CANONICAL_DIGEST","contract_id":"RESEARCH-CONTRACT","instrument_type":"OPTIONS","instrument_lot_size":25,"starting_capital":100000,"stop_loss_pct":2,"families":["ema","rsi"],"max_new_trials_per_family":1}}
```

```sh
python scripts/run_evolve_agents.py --csv candles.csv --fo-research-plan plan.json --db research.sqlite --json-out report.json
```

The lot size and cost assumptions in this example are illustrative only; use
verified point-in-time contract details. Repeat the command to advance the same
campaign. No network, LLM, strategy promotion, paper orders, live orders or
production changes are authorized by this research operation.
