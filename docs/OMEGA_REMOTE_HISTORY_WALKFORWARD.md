# OMEGA: prior-session futures label research

This is an exploratory walk-forward comparison on the existing pinned public
legacy NIFTY_F1/BANKNIFTY_F1 monthly source pairs. It is not authenticated NSE
contract history, a trading backtest, or a promotion test. Keep any licensed
files private. No data bytes are written by the program or committed here.

```sh
python scripts/run_remote_history_walkforward.py --pair dec2012-futures --allow-network
python scripts/run_remote_history_walkforward.py --pair dec2012-futures --local-files /private/NIFTY_F1.txt /private/BANKNIFTY_F1.txt
```

Both modes verify the existing exact source size and Git blob pins before
parsing. The earlier 09:16–15:30 label profile is retained; missing or
incomplete dates in either market are excluded, with no fabricated rows.
Exact scale-invariant duplicate price paths are excluded sequentially (not
by looking ahead). This cannot establish a verified exchange calendar,
contract rolls, time semantics, provenance or licensing.

The fixed candidates are SMA 5/10 (baseline), SMA 3/8, SMA 10/20 and last
price-direction persistence. Every method scores the same next-label
opportunities starting at origin 19, using only closes available at origin.
An abstention or flat target earns no correctness credit. Three distinct
complete paired sessions are warmup. On each later eligible session the
rule is chosen independently per market by the greatest total correct count
in up to five preceding eligible sessions. Ties use the fixed listed order.
No current-day score participates in its selection; previous evaluation days
can enter later rolling windows. This is retrospective prequential evaluation,
not independently sequestered holdout or prospective training evidence.

Reports retain daily training dates, selected rule, candidate training counts,
and matched selected/baseline/persistence scores. The primary comparison is
correctness per common opportunity; directional hit rate and coverage are
secondary. No trades, P&L, margin, fills or option-chain signals are inferred.
Exit 0 indicates at least one scored evaluation day, 3 insufficient prior
sessions, 2 blocked input. Exit 0 is not a strategy acceptance decision.
All order, live-trading and strategy-promotion flags remain false.
