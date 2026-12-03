# Discover candidate private historical replay observation windows

The existing audit-pair CLI (also in the offline portable runner) accepts
--discover-windows --window-limit 100. It reuses the bounded private
source pair audit and identifies two consecutive exact minute labels
with both CE and PE, matching declared contract metadata and causal
completed futures coverage. The output lists contract identity and time,
not price or P&L rankings. One displayed lot depth is counted separately
for each direction; it is not a fill guarantee. Missing legs, nonminute
labels and insufficient depth are never invented. A futures gap remains
a preparation blocker. All plan references, settings, fees, calendar,
license and authenticity verification remain necessary.

Official source discovery (2026-12-04): NSE paid historical data page
https://betanseapi.nseindia.com/static/market-data/eod-historical-data-subscription
lists an 8.8 MB F&O Order & Trade sample:
https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Sample_FOsegment.zip
The archive download could not be retrieved in this environment.
No sample contents, rights, fields or compatibility verified. Historical
order-event reconstruction is not implemented by the CSV window inventory.
Daily trade summaries alone cannot substitute for displayed depth.
No paid data acquired. Keep any licensed source bytes private.

Eight fabricated regression cases; exact-head CI required.
No automatic strategy selection, execution, paper or live permission.
