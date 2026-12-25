# Monthly pinned public source research

Eight additional file contents were fetched through GitHub's connector from
https://github.com/mlayek21/nifty-banknifty_data at revision
906fc2378b82e50de78f62844a3ecb3f9306a85d. Their reported blob identities
and exact text lengths are pinned in scripts/run_remote_history_audit.py.
Total fetched rows: 45,746 across these eight files. Some dates overlap
earlier daily samples, so this is not a unique cumulative record count.

| Source | Rows | Observed dates | Columns |
|---|---:|---:|---:|
| Dec 2012 NIFTY spot | 7500 | 20 | 7 |
| Dec 2012 BANKNIFTY spot | 7500 | 20 | 7 |
| Dec 2012 NIFTY F1 | 7499 | 20 | 8 |
| Dec 2012 BANKNIFTY F1 | 7497 | 20 | 8 |
| Jun 2013 NIFTY F1 | 7500 | 20 | 8 |
| Jun 2013 BANKNIFTY F1 | 7500 | 20 | 8 |
| 24 Jun 2013 NIFTY spot | 375 | 1 | 8 |
| 24 Jun 2013 BANKNIFTY spot | 375 | 1 | 8 |

The connector-returned text had no invalid OHLC ranges or nonincreasing
timestamp labels in these files. Monthly futures format also matched the
existing numeric regex. December 2012 futures had incomplete labels on
13 Dec (both) and 31 Dec (BANKNIFTY); 18 of 20 observed dates match the
declared 09:16–15:30 source grid. June 2013 futures match 20 of 20.
Independently calculated pooled within-day minute-log-close correlation:
December 0.715103 (6732 paired changes); June 0.787736 (7480).
No overnight changes or excluded dates contribute to these statistics.
These are source-label observations, not verified trading sessions or
long-term correlation. No raw source bytes committed.

Run from the source checkout with explicit network opt-in:
```sh
python scripts/describe_remote_history_month.py --pair dec2012-futures --allow-network
python scripts/describe_remote_history_month.py --pair jun2013-futures --allow-network
python scripts/describe_remote_history_month.py --pair dec2012-spot --allow-network
```
The module audits byte pins, profile completeness and observed-date union
with explicit missing and outside-profile label counts. It does not infer
missing dates in both sources, exchange time semantics, contract rolls,
OI, volume units or licensed usage. Seven-column spot data records missing
volume as absent, not zero; futures still require the volume field.
Correlation is undefined for constant/insufficient series. No annualized
returns, strategy selection, trades, live/paper permission or performance
certification. The connector calculations above are not a run of the new
HTTPS CLI. Exact-head hosted regression and independently verified market
data remain required.
