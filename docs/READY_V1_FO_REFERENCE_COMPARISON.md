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

## Fresh prepared replay with original document bytes

The stronger local comparison does not accept a saved replay report. It
runs the existing eight-file digest-pinned verifier again and compares its
fresh closed-case accounting with the same reference schema above. Supply
a separate original document (any nonempty regular file up to 8 MiB) whose
SHA-256 matches the reference transcription. Keep both files outside the
prepared bundle. A copied generated input is rejected by digest. Private
reference, document, and preparation evidence are rechecked after replay.

```sh
python scripts/compare_prepared_fo_reference.py --root PRIVATE_BUNDLE --reference reference.json --document original.pdf --evidence-sha256 EVIDENCE_SHA --reference-sha256 REFERENCE_SHA
python dist/nexus_titan_fo.pyz compare-prepared-reference --root PRIVATE_BUNDLE --reference reference.json --document original.pdf --evidence-sha256 EVIDENCE_SHA --reference-sha256 REFERENCE_SHA
```

Rebuild the zipapp and notebook from this candidate. The exit codes remain
0 (arithmetic match only), 3 (differences), and 2 (blocked). The replay hash
is the SHA-256 of sorted compact JSON encoded as UTF-8, not the hash of a
previous pretty-printed CLI report. The document is hashed, never parsed or
uploaded. A matching document digest does not establish its author,
authenticity, accuracy, independence, or the accuracy of the transcription.
No broker fills, charges, licensing, strategy performance, or live permission
are certified. Independent review and actual external evidence remain required.

```sh
python -m pytest -q tests/test_fo_prepared_reference_comparison.py
```

## Multi-session reference comparison

Use a private parent directory containing `reference-batch.json` and one
unique direct child per case. Each child contains `bundle/` (the eight
prepared inputs and preparation evidence), `reference.json` (the previous
reference schema), and `original.bin` (unchanged original document bytes;
the name is fixed regardless of the document format).

Manifest schema: `titan.fo.reference-batch.v1`, with a `cases` array of 1–12
objects. Each object has exactly `folder`, `session_date` (YYYY-MM-DD),
`underlying` (NIFTY/BANKNIFTY), `evidence_sha256` and `reference_sha256`.
Sort by date, then underlying (BANKNIFTY before NIFTY on the same date).
At most one case per market/date; use separately retained pins and documents.
Repeated document digests, repeated evidence, identity mismatches and linked
inputs block the batch. This intentionally excludes multiple cases sourced
from the same contract note. No automatic case selection or capital carry.

```sh
python scripts/compare_fo_reference_batch.py --root PRIVATE_ROOT --manifest-sha256 MANIFEST_SHA
python dist/nexus_titan_fo.pyz compare-reference-batch --root PRIVATE_ROOT --manifest-sha256 MANIFEST_SHA
```

Rebuild the portable runner first. 0 means all arithmetic comparisons match;
3 means at least one differs; 2 means blocked (no partial success receipt).
The report retains separate NIFTY/BANKNIFTY counts and sums of absolute
fee, notional, unit and net P&L differences; opposing errors cannot cancel.
All case reference pins and document hashes are rechecked after the last
replay. Prepared replay uses verified private snapshots, not a continuous
filesystem lock. No document or transcription authentication, licensed data,
portfolio results, forward paper acceptance, risk authority or live permission
is certified. Never upload private evidence to the public repository.
