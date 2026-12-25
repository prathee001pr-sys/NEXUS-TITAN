# Independent multi-session prepared replay verification

Use the existing preparation tool separately for each chosen source
session and retain its preparation evidence SHA-256. Put the private
bundles as direct child directories of a private root outside the
repository. Create batch.json in the root:

```json
{"schema":"titan.fo.independent-replay-batch.v1","cases":[
  {"folder":"case_a","session_date":"YYYY-MM-DD","underlying":"NIFTY",
   "evidence_sha256":"REPLACE_WITH_RETAINED_PREPARATION_DIGEST"}
]}
```

Retain the exact batch.json SHA-256 separately, then run:

```sh
python scripts/verify_fo_replay_batch.py --root /private/batch --manifest-sha256 EXPECTED_DIGEST
```

One to twelve independent cases in increasing (ISO date, underlying)
order; at most one case per date/underlying. Unique folders and evidence
digests. All manifest and case identities are preflighted before replay.
Every case uses the existing isolated eight-file digest-verified replay
and rechecks date, scope, integer cash/cost-basis and inventory conservation.
Any failure returns a blocked batch, not a partially successful receipt.
No inputs are changed. The CLI does not expose raw exceptions or paths.

Counts for closed/open/unfilled cases and independent closed-case net
P&L arithmetic sums are separated by market. These are selected case
economics, not a portfolio, compounding, forward paper trial, strategy
performance, combined balance or risk budget. Open inventory is never
silently treated as flat. Capital is independently initialized for each
case, so concurrent or cross-session account exposure is NOT simulated.
No price/quantity/cost evidence is invented and no broker or network
connection occurs. Independent market authenticity, legal entitlement,
global capital authority, actual fills and deployment remain unverified.

Ten fabricated regression scenarios include real local replay of
two distinct dates/markets, zero displayed depth, duplicated or malformed
manifest, altered bytes, scope/economics mismatch and sanitized failure.
Exact-head CI required. No main merge or live permission.
