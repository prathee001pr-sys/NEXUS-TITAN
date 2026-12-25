# Remote historical data — independent research branch

This is deliberately separate from the Work integration effort. Parent PR #183
at 041b6a0d85abc0791f332d528e9173d38a81227f. No edits to existing modules,
workflows, PR #183, or main. Reconcile and review independently before merging.

## First two inspected public candidates

Upstream: https://github.com/mlayek21/nifty-banknifty_data
Commit: 906fc2378b82e50de78f62844a3ecb3f9306a85d

| File | Bytes | Rows | Label range | Columns |
|---|---:|---:|---|---:|
| 2013/24JUN2013/NIFTY_F1.txt | 23251 | 375 | 09:16–15:30 | 8 |
| 2013/24JUN2013/BANKNIFTY_F1.txt | 25891 | 375 | 09:16–15:30 | 8 |

Both were inspected through GitHub. Neither file contains OI, exact expiry,
lot size, or bid/ask. Their labels are not authenticated candle-open times;
09:16–15:30 must not automatically be relabelled to 09:15–15:29. The
README describes MIT but the LICENSE path was not found and GitHub reports
no recognized license. Exchange/vendor usage and redistribution rights
must be resolved before research adoption. No dataset bytes are committed.

## Run the isolated inspector

```sh
python scripts/run_remote_history_audit.py --sample NIFTY --allow-network --date 2013-06-24
python scripts/run_remote_history_audit.py --sample BANKNIFTY --allow-network --date 2013-06-24
```

This is a read-only structural audit, not authorization to use the dataset
for trading. The fixed HTTPS host, immutable commit, byte count and Git
blob SHA-1 are checked; SHA-256 is recorded for the actual inspected bytes.
Data stays in runtime memory. Whole selected files are transferred; date
filtering is local, not server-side. No redirects, credentials or automatic
network calls during CI. A request has socket timeouts and a read-deadline
check, not a guaranteed process-wide wall-clock deadline. Missing metadata
is never invented. No connector for Hugging Face Parquet yet: large remote
partitions need separately reviewed selective read, rights and schema checks.
No automatic paid service, strategy promotion, paper orders or live orders.


## Parallel integration checkpoint and next-source screening

PR #185 (Work) at d494df5ff40fa3593eb48657b91022e274262e5f changes 21
files, none overlapping this branch's four additive files at 6a95da20.
This is a point-in-time comparison, not a guarantee against future conflicts.

A second direct GitHub content inspection on both pinned legacy files found
375 rows each, 8 columns each, zero duplicate minute labels, zero internal
minute-label gaps, and no invalid positive OHLC ordering in the 750 rows.
No OI rows exist in either sample. These are local structural observations
of the public files only, not the remote HTTP connector acceptance result.

Additional candidate:
https://huggingface.co/datasets/bsakash137/india-index-options-1m
The dataset card reports 376,513,147 rows and about 4 GB, with spot and
partial option coverage (~2021–2026). It declares CC BY-NC 4.0 and educational
use only. Actual options partitions/schema, timestamp semantics, quote depth,
vendor rights and coverage must be checked independently. OHLC bars cannot
be substituted for historical bid/ask or available depth in PR #185.
No full dataset fetched, no commercial or paper authorization, no dependency
installation or paid account. Keep the source remote; a future optional
Parquet reader must enforce bounded partition/date/column selections and
separate OHLC research from executable quote evidence.
