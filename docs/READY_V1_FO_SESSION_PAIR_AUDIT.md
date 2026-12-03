# Private futures/options session pair audit

Additive research-only follow-up to the vendor row screen. The pair tool
uses the existing strict normal-session CSV profile and both explicit
column mappings, plus a bounded local operator-declared contract master.
No actual provider metadata is bundled or authenticated.

Master schema: titan.fo.sample-contract-master.v1; top-level keys schema,
source_reference and contracts. Each contract has symbol, role (futures
or options), underlying (NIFTY or BANKNIFTY), expiry_date, lot_size
(integer), tick_size (positive decimal string), effective_from and
effective_to (inclusive ISO dates). Options also require strike (decimal
string) and option_type (CE/PE). Use actual dated source metadata; never
infer these values from prices. Only one underlying per pair. A maximum
of 512 master records and 256 KiB master bytes is allowed.

```sh
python scripts/audit_fo_session_pair.py --futures /private/futures.csv --options /private/options.csv --master /private/contracts.json --futures-map /private/futures-map.json --options-map /private/options-map.json --date YYYY-MM-DD --underlying NIFTY
```

The tool holds at most two 8 MiB CSV payloads plus bounded validation
structures. Both files are row-screened before aligning. The declared
minute-open futures bar becomes usable only at open + 60 seconds.
Each option observation must have a completed prior bar no older than
60 seconds by default (configurable 0–300 seconds). This diagnostic age
limit is not a trading risk policy. Off-tick prices, mismatched metadata,
ambiguous aliases, future leakage and stale bars block the report.
No missing bars are filled. Hashes identify exact bytes. Exit 0 means
declared consistency and causal shape only, not actual market acceptance.
No license, exchange calendar, tick or lot authenticity, quote freshness,
complete session coverage, fees, margin, realistic fills or strategy
performance is certified. Existing PR #185 replay still needs separately
verified input; this tool does not produce its manifests or place orders.
All tests use fabricated data.
