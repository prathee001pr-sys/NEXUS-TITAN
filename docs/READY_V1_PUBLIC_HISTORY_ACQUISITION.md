# Public historical-data acquisition evidence — 2026-12-03

Public source inspected using GitHub's file contents API, at immutable
revision 906fc2378b82e50de78f62844a3ecb3f9306a85d of
https://github.com/mlayek21/nifty-banknifty_data.

| Path under 2013/24JUN2013 | Reported text bytes | Git blob | Rows | Columns | Duplicate labels | Invalid OHLC |
|---|---:|---|---:|---:|---:|---:|
| NIFTY_F1.txt | 23251 | 25b0b900596d090b3d9d0689a7d9e121faf58e2a | 375 | 8 | 0 | 0 |
| BANKNIFTY_F1.txt | 25891 | 5bcdf36d1da88399d28ddc59bc200042795f34f0 | 375 | 8 | 0 | 0 |
| NIFTY_F2.txt | 23032 | 0e34f9f390fff663d7984d1c9cbc65d977265fea | 375 | 8 | 0 | 0 |

All observed labels span 2013-06-24 09:16–15:30. These are source
labels, not authenticated bar-open timestamps. No OI column, verified
expiry, lot size, option quote, depth, official calendar or license
evidence. F1/F2 cannot be equated with exact tradeable contracts.
BANKNIFTY_F2 at this path returned 404; attempted F1 paths for
25–28 June also returned 404. This is not proof those dates are absent
from the entire repository. No raw market rows committed.

```sh
python scripts/run_remote_history_batch_audit.py --samples NIFTY BANKNIFTY NIFTY_F2 --date 2013-06-24 --allow-network
```

The above command now accepts three pins; the tool's actual HTTPS byte
integrity check still needs a network-enabled runtime. API inspection
is not a run of that connector. Do not silently adjust source timestamps.

## Other reviewed sources

- https://huggingface.co/datasets/bsakash137/india-index-options-1m
  is a duplicate of thetrademarkk dataset; visible viewer rows show
  BANKNIFTY spot OHLC and zero volume. The dataset card reports
  376,513,147 rows, about 4 GB, partial option coverage and a
  CC BY-NC 4.0 license with educational-use-only notice. The viewer
  displays timestamp labels differently from the declared IST schema;
  independently inspect typed Parquet timestamps before use. The
  documented options schema includes expiry/strike/type and OI but
  not bid/ask prices or displayed quantities. Only preview inspected;
  dataset-server splits endpoint inaccessible in current environment.
  No full partition download, rights approval, or execution acceptance.
- https://betanseapi.nseindia.com/static/market-data/eod-historical-data-subscription
  documents paid historical F&O order/trade data; not acquired.
- https://help-sheets.truedata.in/help/sheets/script-historical
  documents tick fields Timestamp, LTP, TickVolume, OpenInterest,
  Bid, BidQty, Ask, AskQty. Actual licensed historical expired-option
  samples and source contract evidence not acquired. No credentials,
  subscription purchase, or account activation attempted.

## Integration regression

The prior exact head f937848e failed all three CI Python jobs because
the fabricated test used an 18.18% bid/ask spread against the existing
15% gate. Corrected only the valid test fixture; retain a separate wide
spread rejection test. No risk threshold or real quote is changed.
No full realistic market replay, strategy acceptance or paper execution
has been verified. Keep live disabled.
