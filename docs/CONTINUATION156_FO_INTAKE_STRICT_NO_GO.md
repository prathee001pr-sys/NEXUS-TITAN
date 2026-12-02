# Continuation 156 — F&O bounded intake and strict offline regression

Base: Stage155 exact commit `ee7fa431015157ab5e5fd52d33a4305b9acf11ca`. All 8 baseline checks green.
This continuation is separate from the historical Stage156 snapshot module.

## Changes
- Stage203 hashes no more than the declared bytes plus one EOF probe; growth or truncation denies. Directory resolution errors return a negative receipt.
- Stage205 validates count and collection shapes before comparisons, restricts underlying identities, and bounds timeline counts and window text. Malformed receipts cannot produce a positive internal review by triggering a type error or silent mapping collapse.
- Add 19 regression cases and 3 isolated strict-warning groups covering existing F&O gateway, recovery and F&O data intake suites. Existing workflow blobs remain unchanged; nested pytest tests use bounded subprocesses. A strict failure blocks CI; no warning is suppressed.

## Limits
These are source-level corrections and regression candidates, not an authenticated data vendor or proof of the original #144 warning root cause. File hashing is a point-in-time check, not an immutable external snapshot. Representative load recovery (#131), all-path risk, licensed F&O history and actual broker margin/costs (#137), deployed PWA authentication (#135), and merge authorization (#136) remain open. No live or production permission, broker call, or main merge.

CI and Secret Scan pending for this candidate.
