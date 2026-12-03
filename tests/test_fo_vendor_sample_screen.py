"""Offline supplier-header screening; fabricated inputs only."""
import io

import pytest

from nexus_titan.data.fo_vendor_sample_screen import (
    MAX_HEADER_BYTES, REQUIRED, VendorSampleBlocked, inspect_vendor_header, read_header,
)


def test_complete_mapping_is_not_acceptance():
    fields = REQUIRED["options"]
    stream = io.BytesIO((",".join(fields)+"\nDO NOT READ\n").encode())
    result = inspect_vendor_header(stream, role="options", mapping={f:f for f in fields})
    assert result["status"] == "HEADER_COVERAGE_ONLY"
    assert result["matched_count"] == 15
    assert stream.readline() == b"DO NOT READ\n"
    assert result["rows_validated"] == 0
    for key in ("license_verified", "execution_depth_verified", "real_replay_verified",
                "paper_order_authorized", "live_trading_authorized"):
        assert result[key] is False


def test_candles_cannot_supply_depth():
    fields = ("timestamp", "symbol", "open", "high", "low", "close", "volume")
    result = inspect_vendor_header(io.BytesIO(",".join(fields).encode()),
                                   role="options", mapping={f:f for f in
                                   ("timestamp","symbol","volume")})
    assert result["status"] == "MISSING_REQUIRED_COLUMNS"
    assert {"bid","ask","bid_quantity","ask_quantity"} <= set(result["missing_fields"])


def test_explicit_vendor_names_case_sensitive():
    result = inspect_vendor_header(io.BytesIO(b"Timestamp,Bid,Ask,BidQty,AskQty\n"),
        role="options", mapping={"timestamp":"Timestamp","bid":"Bid","ask":"Ask",
                                 "bid_quantity":"BidQty","ask_quantity":"askqty"})
    assert result["matched_count"] == 4
    assert "ask_quantity" in result["missing_fields"]


@pytest.mark.parametrize("raw", [
    b"", b"a,a\n", b"a,A\n", b"a, b\n", b"a,\n", b'"a\n',
    b"\xff\n", b"a"* (MAX_HEADER_BYTES+1), b"a,\x00\n",
    ",".join("x"+str(i) for i in range(129)).encode(),
])
def test_bad_headers_block(raw):
    with pytest.raises(VendorSampleBlocked):
        read_header(io.BytesIO(raw))


@pytest.mark.parametrize("role,mapping", [
    ("unknown",{}), ("options",[]), ("options",{"bid":"x","ask":"x"}),
    ("options",{"bid":"X","ask":"x"}), ("options",{"unrecognized":"x"}),
    ("options",{"bid":None}), ("options",{"bid":""}),
])
def test_invalid_mapping_blocks(role,mapping):
    with pytest.raises(VendorSampleBlocked):
        inspect_vendor_header(io.BytesIO(b"x\n"),role=role,mapping=mapping)


def test_utf8_bom_supported():
    assert read_header(io.BytesIO(b"\xef\xbb\xbftimestamp,volume\r\n")) == ("timestamp","volume")


def test_futures_complete():
    fields = REQUIRED["futures"]
    r = inspect_vendor_header(io.BytesIO(",".join(fields).encode()),role="futures",
                              mapping={f:f for f in fields})
    assert r["matched_count"] == 12
    assert r["status"] == "HEADER_COVERAGE_ONLY"
