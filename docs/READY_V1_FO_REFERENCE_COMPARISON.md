# Independent closed-case F&O reference comparison (offline)

Save the existing verified prepared replay JSON privately and independently
transcribe one closed, same-session, single-contract long-option roundtrip
from a separately retained reference. The comparison does not access a
broker, parse or authenticate a contract note, prove an actual fill, or
certify licensing. Never upload private inputs, contract notes, account
identifiers, or output to a public repository.

Reference JSON example (fabricated, replace contract identity and hashes):

```json
{
  "schema": "titan.fo.closed-reference.v1",
  "underlying": "NIFTY",
  "expiry_date": "2026-11-12",
  "option_type": "CE",
  "strike": 100,
  "lot_size": 25,
  "session_date": "2026-11-02",
  "source_document_sha256": "REPLACE_WITH_SHA256_OF_SEPARATE_ORIGINAL_DOCUMENT",
  "buy": {"filled_units": 50, "notional_paise": 27500, "fees_paise": 152},
  "sell": {"filled_units": 50, "notional_paise": 25000, "fees_paise": 387}
}
```

All amounts are integer INR paise. Fees must be attributable to each leg;
if the statement only provides aggregate charges, do not invent allocation.
Quantities must be whole lots and buy and sell quantities must agree. Retain
the original document and both file hashes separately; hashes alone do not
prove independence, completeness, or authenticity.

```sh
python scripts/compare_fo_reference.py --replay report.json --reference reference.json --replay-sha256 REPLAY_SHA --reference-sha256 REFERENCE_SHA
python dist/nexus_titan_fo.pyz compare-reference --replay report.json --reference reference.json --replay-sha256 REPLAY_SHA --reference-sha256 REFERENCE_SHA
```

Rebuild the portable runner from this candidate. Exit codes: 0 =
ARITHMETIC_MATCH_ONLY; 3 = REFERENCE_DIFFERENCES; 2 = BLOCKED.
Differences are reference minus model for each leg quantity, notional,
fees and closed net P&L. Offsetting discrepancies do not pass. A match
never changes evidence, risk, promotion, or order permission. The original
note and reviewer remain necessary, as do licensed data, forward paper
acceptance, and deployment verification. This comparison accepts operator-
pinned JSON, not a cryptographically authenticated receipt or replay provenance.

```sh
python -m pytest -q tests/test_fo_reference_comparison.py
```
