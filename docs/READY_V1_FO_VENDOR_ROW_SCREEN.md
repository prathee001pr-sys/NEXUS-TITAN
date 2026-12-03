# Private vendor sample row-quality screen

This additive PR #184 tool follows the header screen. It reads local
CSV samples only, not entire provider archives. No provider data or
credentials are committed and no orders or strategy promotion occur.

```sh
python scripts/screen_fo_vendor_rows.py --role futures --csv /private/futures.csv --mapping /private/futures-map.json --date 2026-11-02
python scripts/screen_fo_vendor_rows.py --role options --csv /private/options.csv --mapping /private/options-map.json --date 2026-11-02
```

The date is an illustrative input, not a verified market session.
Use explicit mappings as in READY_V1_REAL_FO_SOURCE_SCREEN.md. The CSV
must already have complete required fields and explicit +05:30 timestamps.
This first strict profile assumes a declared normal 09:15–15:30 session,
chronological records, one futures contract with minute-open labels, and
positive two-sided options prices. Special sessions, multiple events
for one symbol at an identical timestamp, zero-price missing quotes and
raw vendor files requiring metadata joins need a separately reviewed
adapter; never invent data to satisfy the profile. Zero displayed
quantity is counted, not treated as available liquidity.

The screen enforces bounded 8 MiB and 50,000 row defaults, physical line
limits, exact SHA-256, expiry and contract consistency, integer quantities,
OHLC ordering, no crossed quotes or duplicate symbol/timestamp keys.
Futures internal missing minutes are reported, not repaired. Reports do
not establish full coverage, official trading calendar, tick size, actual
source authenticity, quote freshness, quantity units, data rights, or
realistic fills. No conversion to Stage59 or PR #185 input is performed.
Exit 0 is structural sample success only; exit 2 is blocked. Data must
still undergo independently verified normalization and real-session
replay. Tests use fabricated inputs only.
