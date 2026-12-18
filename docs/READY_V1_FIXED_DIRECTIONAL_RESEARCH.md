# Extended historical source and fixed directional diagnostic

The prior combined checkpoint 4cc889310931cf635c591b340d63d215b10e2072
passed hosted regression on Python 3.11, 3.12 and 3.13 and Secret Scan.
Six new monthly futures-labelled partitions were fetched via GitHub contents
from the same pinned mlayek21/nifty-banknifty_data revision. 47,240 rows,
with no malformed numeric/OHLC rows or nonincreasing labels in the returned
texts. November 2012 guessed paths did not resolve. July 2013 has 22/23
matching source profiles (29 July excluded); August and September 20/20 each.
These are 62 observed matching dates, not independently verified trading days.
No raw data committed.

Fixed mathematical 5/10 SMA rule (baseline signal_engine default periods)
compares exact sums on the ten labels ending at each origin, and scores
the next label direction. No overnight target, no parameter training,
no optimization, no trade, no price or cost extrapolation. Flat target
is a miss for a directional forecast; exact SMA ties are neutral.
Persistence comparison uses the previous label direction at the same
nonneutral SMA opportunities, with flat persistence counted as a miss.
No independent holdout was reserved, so these are retrospective diagnostics.

Independent integer-scaled calculation on connector-returned source text:

| Month | Label | Predictions | Correct | SMA hit rate | Persistence correct |
|---|---|---:|---:|---:|---:|
| July | NIFTY_F1 | 8016 | 3793 | 47.32% | 3690 |
| July | BANKNIFTY_F1 | 8029 | 3851 | 47.96% | 3823 |
| August | NIFTY_F1 | 7293 | 3512 | 48.16% | 3495 |
| August | BANKNIFTY_F1 | 7299 | 3606 | 49.40% | 3539 |
| September | NIFTY_F1 | 7291 | 3536 | 48.50% | 3500 |
| September | BANKNIFTY_F1 | 7298 | 3481 | 47.70% | 3498 |

No promotional conclusion. No authenticated contract, source licensing,
calendar, timestamp semantics, spread/depth, costs or strategy acceptance.
The new HTTPS CLI has not been executed against the network here.
```sh
python scripts/diagnose_remote_history_direction.py --pair jul2013-futures --allow-network
```
Eight fabricated test cases cover known direction, neutral signals, daily
reset, incomplete profiles, causal input separation, exact decimal ties
and flat misses. Exact-head CI required. No main merge or live permission.
