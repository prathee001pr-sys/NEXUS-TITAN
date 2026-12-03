# First real F&O session: acquisition and header preflight

Independent research work on PR #184; compatible target is the private local
intake documented in PR #185 at d494df5f. No paid service or data acquisition
has been authorized. No vendor credentials or datasets belong in GitHub.

Candidate sources reviewed 2026-12-03:
- NSE official historical order/trade subscription:
  https://betanseapi.nseindia.com/static/market-data/eod-historical-data-subscription
  Official order/trade data may require reconstruction of the book; sample
  availability is not a license grant or proof of the required session.
- TrueData historical API documentation:
  https://feedback.truedata.in/knowledge-base/article/getting-started-with-truedata-market-data-api
  https://help-sheets.truedata.in/script-historical
  Historical tick column examples include Timestamp, LTP, TickVolume,
  OpenInterest, Bid, BidQty, Ask and AskQty. Confirm expired options access,
  session coverage, quantity units, trade versus quote timestamps, rights,
  and exact prices with provider before any purchase.
- NSE derivative reports:
  https://www.nseindia.in/all-reports-derivatives
  Contract and daily files may help verify contract metadata; they do not
  supply historical displayed depth by themselves.

Request one completed, ordinary NSE session: same-day NIFTY futures
minute bars, CE/PE observations with bid/ask and displayed quantities,
underlying spot, OI, dated contract master (expiry, lot, tick and freeze
quantity), calendar and dated broker/exchange/tax schedule. Add margin
evidence if required for the proposed order type. BANKNIFTY follows as an
independent session. Ask for sample and private research usage permission
before ordering larger history. Do not infer expiry or sizes from candles.

## Header screening (before conversion)

Save a private vendor CSV and a small explicit JSON mapping of TITAN
semantic name to exact vendor header. Example partial mapping for options:
```json
{"timestamp":"Timestamp","bid":"Bid","ask":"Ask","bid_quantity":"BidQty","ask_quantity":"AskQty","ltp":"LTP","open_interest":"OpenInterest"}
```
```sh
python scripts/screen_fo_vendor_sample.py --role options --csv /private/sample.csv --mapping /private/mapping.json
```
Use role futures for a contract-specific futures file. Exit 2 means malformed
or missing required columns; exit 0 means header coverage only. The strict
single-file screen intentionally reports fields absent from a raw vendor
file even when a later independently verified contract/spot join could
supply them. TickVolume is not automatically mapped to cumulative volume.
No market rows are read or printed. A complete header does not verify units,
values, rights, source authenticity, exchange session or execution evidence.
After verified normalization, use PR #185's existing private intake and
quote replay; do not invent missing fields. Keep all release gates closed.
