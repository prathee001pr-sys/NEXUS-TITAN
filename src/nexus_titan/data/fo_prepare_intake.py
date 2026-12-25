"""Prepare an in-memory, narrow private F&O intake bundle; no execution."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import io
import json
import math
from pathlib import Path

from nexus_titan.cost.charges import IndianCostConfig, validate_indian_cost_config
from nexus_titan.data.fo_manifest import iso_date, parse_manifest_bytes
from nexus_titan.data.fo_session_pair_audit import audit_fo_session_pair, _parse_master
from nexus_titan.data.fo_vendor_sample_screen import REQUIRED, VendorSampleBlocked

COST_KEYS = {"version", "effective_from", "effective_to", "source_reference",
             "brokerage_pct", "brokerage_flat_cap", "gst_pct", "sebi_per_crore",
             "stt_options_sell_pct", "exchange_turnover_options_pct", "stamp_duty_options_pct"}
REF_KEYS = {"provider_reference", "licence_reference", "calendar_reference", "contract_reference"}
PLAN_KEYS = {"future_symbol", "option_symbol", "entry_at", "exit_at", "lots",
             "starting_cash_paise", "references", "future_settings", "option_settings",
             "contract_source_declared_verified", "depth_source_declared_verified",
             "depth_source_reference", "cost_schedule", "declared_holidays", "chain_symbol"}
DECLARED_SOURCE_CLASSES = ("FABRICATED_QA", "OPERATOR_DECLARED_PAPER")


def _require(ok, message):
    if not ok:
        raise VendorSampleBlocked(message)


def _ref(x):
    return type(x) is str and 1 <= len(x) <= 512 and bool(x.strip()) and x.isprintable()


def _json(x):
    return (json.dumps(x, sort_keys=True, indent=2, allow_nan=False)+"\n").encode()


def _sha(x):
    return hashlib.sha256(x).hexdigest()


def _rows(raw, mapping):
    return [{k:r[v] for k,v in mapping.items()}
            for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")),strict=True)]


def _csv(fields, rows):
    out=io.StringIO(newline="")
    writer=csv.writer(out,lineterminator="\n")
    writer.writerow(fields)
    writer.writerows([r[f] for f in fields] for r in rows)
    return out.getvalue().encode("utf-8")


def _number(s):
    n=float(s)
    _require(math.isfinite(n) and Decimal(str(n)) == Decimal(str(s)),
             "Numeric conversion loses declared precision")
    return n


def _contract(c, settings, ref):
    _require(type(settings) is dict and set(settings)=={"freeze_quantity","strike_step","max_lots_per_trade"},
             "Explicit contract settings required")
    freeze, step, maxlots=(settings[k] for k in ("freeze_quantity","strike_step","max_lots_per_trade"))
    _require(type(freeze) is int and c["lot_size"]<=freeze<=10**12
             and type(maxlots) is int and 1<=maxlots<=10**6
             and type(step) in (int,float) and 0<step<=10**9 and math.isfinite(step),
             "Invalid declared contract settings")
    return {k:c[k] for k in ("symbol","underlying","lot_size","expiry_date","effective_from","effective_to")} | {
        "exchange":"NSE","segment":c["role"].upper(),"tick_size":_number(c["tick_size"]),
        **settings,"source_reference":ref,"source_verified":True}


def prepare_fo_intake(futures, options, master, *, futures_mapping, options_mapping,
                      session_date, underlying, plan):
    """Return fixed relative names and bytes for Stage59/26 intake and PR185 replay.

    Only one explicitly selected CE/PE pair, exactly two consecutive minute
    snapshots, and one continuous futures window are supported. No missing
    rows are synthesized. Operator attestations are carried as declarations,
    not authenticated evidence. The dataset claim remains unverified.
    """
    _require(type(session_date) is date and type(underlying) is str
             and underlying in ("NIFTY","BANKNIFTY"), "Explicit session date and underlying required")
    _require(type(plan) is dict and PLAN_KEYS <= plan.keys()
             and not plan.keys() - (PLAN_KEYS | {"source_class"}), "Invalid preparation plan")
    if "source_class" in plan:
        _require(plan["source_class"] in DECLARED_SOURCE_CLASSES, "Unsupported declared preparation source class")
    refs=plan["references"]
    _require(type(refs) is dict and set(refs)==REF_KEYS and all(_ref(x) for x in refs.values()),
             "Explicit evidence references required")
    _require(plan["contract_source_declared_verified"] is True
             and plan["depth_source_declared_verified"] is True
             and _ref(plan["depth_source_reference"]),"Explicit operator declarations required")
    _require(type(plan["lots"]) is int and 1<=plan["lots"]<=10**6
             and type(plan["starting_cash_paise"]) is int and 1<=plan["starting_cash_paise"]<=10**15,
             "Invalid replay sizing")
    costs=plan["cost_schedule"]
    _require(type(costs) is dict and set(costs)==COST_KEYS
             and _ref(costs["version"]) and _ref(costs["source_reference"]),
             "Explicit cost schedule required")
    try:
        cost_start=iso_date(costs["effective_from"])
        cost_end=iso_date(costs["effective_to"])
        validate_indian_cost_config(IndianCostConfig(
            version=costs["version"], effective_date=costs["effective_from"],
            **{k: costs[k] for k in COST_KEYS - {"version", "source_reference", "effective_from", "effective_to"}}))
    except (ValueError,TypeError) as exc:
        raise VendorSampleBlocked("Invalid indicative cost schedule") from exc
    _require(cost_start<=session_date<=cost_end,"Cost schedule not effective")
    _require(all(type(costs[k]) in (int,float) and 0<=costs[k]<=10**9
                 and math.isfinite(costs[k]) for k in COST_KEYS-{"version","source_reference","effective_from","effective_to"}),
             "Invalid cost values")
    holidays=plan["declared_holidays"]
    _require(type(holidays) is list and len(holidays)<=3660
             and all(type(x) is str for x in holidays),"Explicit calendar declaration required")
    try:
        holiday_days=[iso_date(x) for x in holidays]
    except ValueError as exc:
        raise VendorSampleBlocked("Invalid holiday date") from exc
    _require(session_date.weekday()<5 and session_date not in holiday_days,"Declared session closed")
    audit=audit_fo_session_pair(futures,options,master,futures_mapping=futures_mapping,
        options_mapping=options_mapping,session_date=session_date,underlying=underlying)
    _require(audit["futures"]["within_window_missing_minutes"]==0,"Futures grid has missing minutes")
    specs=_parse_master(master,session_date,underlying)
    fs,os=plan["future_symbol"],plan["option_symbol"]
    _require(type(fs) is str and type(os) is str and fs in specs and os in specs and fs!=os,
             "Unknown selected contract")
    fc,oc=specs[fs][0],specs[os][0]
    _require(fc["role"]=="futures" and oc["role"]=="options","Contract role mismatch")
    frows=_rows(futures,futures_mapping)
    orows=_rows(options,options_mapping)
    _require(all(r["symbol"]==fs for r in frows),"Selected futures symbol mismatch")
    try:
        entry,exit_at=(datetime.fromisoformat(plan[k]) for k in ("entry_at","exit_at"))
    except (TypeError,ValueError) as exc:
        raise VendorSampleBlocked("Invalid replay observation time") from exc
    _require(entry.utcoffset()==timedelta(hours=5,minutes=30)
             and exit_at.utcoffset()==entry.utcoffset() and not entry.second and not entry.microsecond
             and exit_at-entry==timedelta(minutes=1),"Two consecutive IST minute observations required")
    chain=plan["chain_symbol"]
    from nexus_titan.data.fo_vendor_row_screen import SYMBOL
    _require(type(chain) is str and SYMBOL.fullmatch(chain) is not None and chain not in specs,
             "Distinct explicit chain alias required")
    companions=[s for s,(v,_,_) in specs.items() if v["role"]=="options"
                and v["option_type"]!=oc["option_type"]
                and Decimal(v["strike"])==Decimal(oc["strike"])
                and all(v[k]==oc[k] for k in ("underlying","expiry_date","lot_size","effective_from","effective_to"))
                and Decimal(v["tick_size"])==Decimal(oc["tick_size"])]
    _require(len(companions)==1,"Matching opposite option contract required")
    companion=companions[0]
    selected=[]
    paired=[]
    for t in (entry,exit_at):
        matches=[r for r in orows if r["symbol"]==os and datetime.fromisoformat(r["timestamp"])==t]
        _require(len(matches)==1,"Selected quote unavailable")
        opposite=[r for r in orows if r["symbol"]==companion and datetime.fromisoformat(r["timestamp"])==t]
        _require(len(opposite)==1,"Opposite option quote unavailable")
        selected.append(matches[0])
        paired.append(opposite[0])
    fcontract=_contract(fc,plan["future_settings"],refs["contract_reference"])
    ocontract=_contract(oc,plan["option_settings"],refs["contract_reference"])
    ocontract["symbol"]=chain
    _require(plan["lots"]<=ocontract["max_lots_per_trade"]
             and plan["lots"]*ocontract["lot_size"]<=ocontract["freeze_quantity"],
             "Declared replay sizing exceeds contract bounds")
    files={"future/future.csv":_csv(REQUIRED["futures"],frows)}
    _require(len(files["future/future.csv"])<=2_000_000,"Normalized futures file too large")
    snapshots=[]
    depth_rows=[]
    for i,row in enumerate(selected):
        name=f"chain_{i}.csv"
        payload=_csv(REQUIRED["options"][:-2],[dict(row,symbol=chain),dict(paired[i],symbol=chain)])
        files["options/"+name]=payload
        digest=_sha(payload)
        snapshots.append({"filename":name,"observed_at":row["timestamp"],"sha256":digest})
        depth_rows.append({"snapshot_sha256":digest,"as_of":row["timestamp"],
                           "bid_price":_number(row["bid"]),"ask_price":_number(row["ask"]),
                           "bid_quantity":int(row["bid_quantity"]),"ask_quantity":int(row["ask_quantity"])})
    _require(all(0<=x[k]<=10**9 for x in depth_rows for k in ("bid_quantity","ask_quantity")),
             "Depth exceeds downstream quantity budget")
    claim="UNVERIFIED_RESEARCH_SAMPLE"
    files["future.json"]=_json({"contract":fcontract,"declared_holidays":holidays,
        "declaration":{"dataset_id":"prepared-futures","filename":"future.csv",
            "expected_sha256":_sha(files["future/future.csv"]),**refs,
            "expected_first":frows[0]["timestamp"],"expected_last":frows[-1]["timestamp"],
            "interval_minutes":1,"dataset_class_claim":claim}})
    files["options.json"]=_json({"contract":ocontract,"declared_holidays":holidays,
        "dataset_id":"prepared-options","underlying":underlying,**refs,
        "declared_start":selected[0]["timestamp"],"declared_end":selected[1]["timestamp"],
        "snapshots":snapshots,"dataset_class_claim":claim})
    strike=_number(oc["strike"])
    files["depth.json"]=_json({"schema":"titan.fo.displayed-depth.v1","dataset_id":"prepared-options",
        "underlying":underlying,"symbol":chain,"expiry_date":oc["expiry_date"],"strike":strike,
        "option_type":oc["option_type"],"source_reference":plan["depth_source_reference"],
        "source_declared_verified":plan["depth_source_declared_verified"],"observations":depth_rows})
    files["replay.json"]=_json({"schema":"titan.fo.quote-replay.v1","dataset_id":"prepared-options",
        "strike":strike,"option_type":oc["option_type"],"lots":plan["lots"],
        "starting_cash_paise":plan["starting_cash_paise"],"entry_at":selected[0]["timestamp"],
        "exit_at":selected[1]["timestamp"],"depth_file":"depth.json",
        "depth_sha256":_sha(files["depth.json"]),"cost_schedule":costs})
    files["intake.json"]=_json({"schema":"titan.fo.local-intake.v1",
        "futures":{"directory":"future","manifest":"future.json"},
        "options":[{"directory":"options","manifest":"options.json"}]})
    files["preparation-evidence.json"]=_json({"schema":"titan.fo.preparation-evidence.v1",
        "status":"PREPARED_UNVERIFIED_RESEARCH_ONLY","source_audit":audit,
        **({"source_class": plan["source_class"], "source_class_authenticated": False}
           if "source_class" in plan else {}),
        "plan_sha256":_sha(_json(plan)),"generated_sha256":{k:_sha(v) for k,v in files.items()},
        "selected_option_rows":4,"excluded_option_rows":len(orows)-4,
        "chain_symbol":chain,"selected_source_symbol":os,"companion_source_symbol":companion,
        "depth_independently_authenticated":False,"official_contract_metadata_verified":False,
        "license_verified":False,"real_replay_verified":False,"paper_order_authorized":False,
        "live_trading_authorized":False,"broker_orders_transmitted":0})
    return files


PREPARED_FILE_BUDGETS = {
    "future/future.csv": 2_000_000,
    "options/chain_0.csv": 8 * 1024 * 1024,
    "options/chain_1.csv": 8 * 1024 * 1024,
    **{name: 128 * 1024 for name in ("future.json", "options.json", "depth.json", "replay.json", "intake.json")},
}
_PREPARED_NAMES = frozenset((*PREPARED_FILE_BUDGETS, "preparation-evidence.json"))
UNCLASSIFIED = "UNCLASSIFIED_LOCAL_REPLAY"


def preparation_source_class(evidence):
    source_class = evidence.get("source_class", UNCLASSIFIED)
    if (type(source_class) is not str or source_class not in (*DECLARED_SOURCE_CLASSES, UNCLASSIFIED)
            or evidence.get("source_class_authenticated", False) is not False):
        raise ValueError("Invalid replay preparation source class")
    return source_class


def validate_preparation_evidence(evidence):
    """Shared offline scope and fixed inventory gate. Hashes do not authenticate source."""
    if (type(evidence) is not dict or evidence.get("schema") != "titan.fo.preparation-evidence.v1"
            or evidence.get("status") != "PREPARED_UNVERIFIED_RESEARCH_ONLY"
            or any(evidence.get(k) is not False for k in (
                "depth_independently_authenticated", "official_contract_metadata_verified",
                "license_verified", "real_replay_verified", "paper_order_authorized", "live_trading_authorized"))
            or type(evidence.get("broker_orders_transmitted")) is not int
            or evidence["broker_orders_transmitted"] != 0):
        raise ValueError("Preparation evidence scope mismatch")
    preparation_source_class(evidence)
    hashes = evidence.get("generated_sha256")
    if (type(hashes) is not dict or set(hashes) != set(PREPARED_FILE_BUDGETS)
            or any(type(v) is not str or len(v) != 64 or any(c not in "0123456789abcdef" for c in v)
                   for v in hashes.values())):
        raise ValueError("Unexpected generated file inventory")
    return hashes


def write_prepared_bundle(output, files):
    """Write an exclusive new private directory, committing intake.json last.

    Controlled write failures remove only files/directories this call created.
    A process crash before the final entrypoint leaves an incomplete directory.
    This is not a durability guarantee against power loss or hostile filesystem
    races; use the separately retained evidence digest before replay.
    """
    _require(type(files) is dict and set(files)==_PREPARED_NAMES
             and all(type(v) is bytes and v for v in files.values()),
             "Unexpected prepared bundle inventory")
    _require(isinstance(output,Path) and not output.exists() and not output.is_symlink()
             and not any(p.is_symlink() for p in output.parents),
             "New private output directory required")
    # Snapshot the mapping before validation and writes (payload bytes are immutable).
    files = dict(files)
    try:
        hashes = validate_preparation_evidence(parse_manifest_bytes(files["preparation-evidence.json"]))
        for name, budget in PREPARED_FILE_BUDGETS.items():
            if len(files[name]) > budget or _sha(files[name]) != hashes[name]:
                raise ValueError("Prepared input budget or digest mismatch")
    except (ValueError, TypeError, KeyError) as exc:
        raise VendorSampleBlocked("Invalid prepared bundle evidence or payload") from exc
    created_files=[]
    created_dirs=[]
    output.mkdir(mode=0o700)
    created_dirs.append(output)
    try:
        ordered=[name for name in files if name!="intake.json"]+["intake.json"]
        for name in ordered:
            target=output/name
            if target.parent!=output and not target.parent.exists():
                target.parent.mkdir(mode=0o700)
                created_dirs.append(target.parent)
            with target.open("xb") as handle:
                created_files.append(target)
                if handle.write(files[name])!=len(files[name]):
                    raise OSError("Short prepared bundle write")
        return _sha(files["preparation-evidence.json"])
    except (OSError,ValueError,TypeError):
        for target in reversed(created_files):
            try:
                target.unlink()
            except OSError:
                pass
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
