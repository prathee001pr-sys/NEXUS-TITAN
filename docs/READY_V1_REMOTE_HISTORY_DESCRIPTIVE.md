# Descriptive historical research — pinned public source sample

Previous combined head 5d9bb678f9c1231345db23de73b64958c934fb80:
hosted CI run 47055084394 passed all three Python versions, including
the expanded 68-case synthetic operator acceptance. Secret Scan passed.

This batch adds a descriptive, non-trading statistics module. Use the
existing pinned GitHub text source, explicit date and network opt-in:

```sh
python scripts/describe_remote_history_session.py --samples NIFTY BANKNIFTY NIFTY_F2 --date 2013-06-24 --allow-network
```

Requires exact byte count and Git blob verification, at most three unique
source partitions and 8 MiB aggregate expected payload. The underlying
HTTPS transport remains unchanged. Strict positive OHLC and chronological
source labels, at least three rows, no within-day gaps, and exactly equal
label arrays are required. No interpolation, timezone inference,
annualization, actual trades, strategy selection, or permanent data storage.
Pearson correlation is on paired consecutive log-close changes; it is
null when one series has zero variance. Volatility is sample standard
deviation of those changes in basis points, not an annualized measure.

## Observed sample calculations

Fetched the same three full source texts through GitHub's file contents
connector at revision 906fc2378b82e50de78f62844a3ecb3f9306a85d of
https://github.com/mlayek21/nifty-banknifty_data. Their reported blob
identities match the existing pins. Independently calculated from the
returned text, rather than claiming the new HTTPS CLI was run.

All three sets have 375 identical minute labels from 09:16 to 15:30
on 2013-06-24. There are 374 consecutive close changes per series.

| Label | First close | Last close | Observed high | Observed low | Close change % | Minute log change std (bps) |
|---|---:|---:|---:|---:|---:|---:|
| NIFTY_F1 | 5618.55 | 5599.70 | 5628.00 | 5556.60 | -0.335496 | 4.033090 |
| BANKNIFTY_F1 | 11247.40 | 11205.00 | 11287.00 | 11132.00 | -0.376976 | 5.438587 |
| NIFTY_F2 | 5637.00 | 5612.00 | 5669.90 | 5572.00 | -0.443498 | 3.929102 |

Observed NIFTY_F1/BANKNIFTY_F1 correlation 0.749787;
NIFTY_F1/NIFTY_F2 correlation 0.926387. These describe just one
unverified source date, not predictive signals or long-term correlation.
Volume field semantics, exact expiries, official contract identities,
timestamp meaning, source license and market authenticity are unverified.
No real F&O execution, bid/ask depth or return on capital inferred.
No raw source data committed. No paid access attempted.

Eight fabricated regression cases added; exact-head CI pending.
No change to main, live, or paper authorization. The same-session
licensed F&O dataset and real-data out-of-sample trial remain required.
