# Existing dashboard: selected Indian F&O read-only backend attachment

This change adds one optional projection to the existing
DashboardBackendService. It does not create a new PWA, network listener,
account, broker adapter, or approval endpoint. The installed owner-only
Android PWA and its host authentication have not been inspected or
deployed by this change.

The host that already owns the explicit Stage55 selected signed
synthetic F&O book may attach the existing instance:

```python
from nexus_titan.dashboard.api_service import DashboardBackendService
from nexus_titan.dashboard.selected_fo_read_model import SelectedFOReadModel

# legacy_account and selected_book are EXISTING host-owned objects.
service = DashboardBackendService(
    account=legacy_account,
    selected_fo_dashboard=SelectedFOReadModel(selected_book),
)
view = service.get_selected_fo_status()
# Also available under service.get_system_telemetry()["selected_fo"].
```

The existing legacy account remains independent; no combined balance is
computed. The selected projection uses a single replay-checked journal
snapshot and the existing Stage96 accounting reconciliation. The JSON
schema titan.dashboard.selected-fo.v1 contains integer-paise cash,
reservation, available funds, gross entry commitment, cost basis, fees,
realized net P&L, position counts and local kill-switch status. No order
IDs, signing keys, paths, raw exceptions or caller-supplied prices are
returned. Open positions without marks have null equity and unrealized
P&L. An unattached source has null account and risk values. Any local
integrity/reconciliation failure replaces all balances with null values
rather than returning stale evidence.

Consumer mapping for the existing PWA:
- NOT_ATTACHED: no selected F&O account; hide balances.
- BLOCKED_LOCAL_EVIDENCE: local evidence failed; hide balances.
- LOCAL_SYNTHETIC_STOPPED: display local stop; no order action.
- LOCAL_SYNTHETIC_REVIEW_ONLY: display synthetic accounting only.

No status represents paper execution authorization or real market
readiness. All permission and global authority flags remain false.
The host must separately enforce owner authentication and authorization,
TLS, no-store responses, logout/revocation and private caching policy;
these are not implemented by a Python data projection. Never serialize
the actual book, its boundary or credential objects. Do not expose
the legacy research/mutation methods as public API routes.

Run the 13 fabricated regression scenarios:

```sh
python -m pytest -q tests/test_selected_fo_dashboard_read_model.py
```

Exact-head CI, existing deployed PWA route integration, phone verification,
real data, global risk and cross-ledger authority remain outstanding.
No main merge or live order permission.
