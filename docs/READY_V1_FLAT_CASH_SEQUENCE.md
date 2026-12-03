# Flat-only sequential F&O research cash projection

Existing independent batch.json remains unchanged. Add sequence.json with
schema titan.fo.flat-cash-sequence.v1, batch_manifest_sha256,
initial_cash_paise, max_filled_entry_debit_bps, closed_drawdown_stop_bps,
consecutive_loss_stop. All values explicitly chosen by operator; no
changes to owner risk policy. Retain the exact sequence.json digest.

Run:
    python scripts/verify_fo_cash_sequence.py --root /private/batch --policy-sha256 DIGEST

One case per distinct chronological date, max 12 from existing batch.
Source plans remain pinned. Only the starting cash in an isolated derived
plan is replaced; original and derived digests and cash values are
returned. Reuse the real quote replay and integer cash/inventory checks.
All cases must finish flat or unfilled. An unresolved open position,
invalid source or projected filled entry debit above the specified cap
rejects the batch. After a closed loss/drawdown stop or cash exhaustion,
no later case is simulated; report STOPPED_RESEARCH_LIMIT (CLI exit 3).
No-fill does not reset the consecutive closed loss count. Drawdown is
only flat closing cash drawdown, not intratrade equity drawdown.
No submitted-notional cap, position carry, overlapping exposure, broker
margin, live state, durable account, independent veto or global ledger
authority is implemented. This is a preselected offline scenario
sequence, not a trading strategy evaluation. No source data written
to GitHub and no change to main or live permissions.
Twelve fabricated regression scenarios, exact-head CI required.
