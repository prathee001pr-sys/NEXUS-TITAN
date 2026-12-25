# Continuation 159 — exact accounting and offline paper evidence

Base: exact Continuation 158 commit `dd1dea9250d3caab35a463c076bd1d228ec49c13`; publication gated on all eight base checks green.

- Stage168 and Stage169 accept bounded canonical decimal strings (18 integer and 8 fractional digits), at most 5,000 fill/trade records, and use a private 40-digit decimal context for exact sums. Reject floats, booleans, exponents, whitespace, unbounded input and invalid collections. Negative gross P&L remains valid; negative fees do not.
- Stage170 rejects inconsistent accepted receipts, unresolved errors, missing/nonfinite monetary data and impossible quantities.
- Stage180 checks typed quote, liquidity, stop-risk and scorecard metrics, including expectancy consistency, before offline paper review. Caller-supplied receipts are not independently authenticated by these structural checks.
- Adds 48 targeted regression cases and one strict-warning group. No change to actual account ledger, broker margin, execution permissions, existing CI workflow or risk policy.

New CI required. No market-data licence, real fills, broker fees or independently verified risk certification is inferred. Main and live trading remain untouched.
