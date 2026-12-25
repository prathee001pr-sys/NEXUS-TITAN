"""Offline integration fixtures. No vendor data or broker connections."""
import csv
import hashlib
import io
import json
import math
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from scripts import research_worker_once as runner
from scripts.run_contract_batch import COLUMNS, evaluate
from scripts.run_research_contract import evaluate_bytes
from nexus_titan.research_control import application


def sample(path):
    stream = io.StringIO()
    out = csv.writer(stream)
    out.writerow(COLUMNS)
    for day in (2, 3):
        for minute in range(80):
            stamp = datetime(2026, 6, day, 9, 15) + timedelta(minutes=minute)
            price = 100 + 8 * math.sin(minute/5)
            for market, side in (("NIFTY", "CE"), ("BANKNIFTY", "PE"), ("NIFTY", "FUT")):
                value = price + (22000 if side == "FUT" else 0)
                out.writerow([stamp.isoformat(), value, value+1, value-1, value,
                              100000, market, "2026-06-30", side, 0 if side=="FUT" else 22000,
                              10, 3000000, 2, 0.05])
    path.write_bytes(stream.getvalue().encode())
    return path


@pytest.fixture
def setup(tmp_path):
    data = sample(tmp_path/"bars.csv")
    worker = runner.ResearchWorker(runner.ResearchQueue(tmp_path/"queue"),
        {"sample": data}, runner.HANDLERS, runner.ResearchReportStore(tmp_path/"reports"))
    secret = secrets.token_urlsafe(32)
    app = application(worker, {"sample": ("contract_batch", worker._digest(data))}, secret)

    def request(path="/jobs", data=None, **overrides):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        env = {"REQUEST_METHOD": "GET" if data is None else "POST", "PATH_INFO": path,
               "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)),
               "wsgi.input": io.BytesIO(raw), "HTTP_AUTHORIZATION": "Bearer " + secret}
        result = []
        payload = b"".join(app(env | overrides, lambda s, h: result.extend([int(s[:3]), dict(h)])))
        code, headers = result
        assert headers["Cache-Control"] == "no-store" and secret.encode() not in payload
        if "X-Report-SHA256" in headers:
            assert headers["X-Report-SHA256"] == hashlib.sha256(payload).hexdigest()
        return code, json.loads(payload)
    return worker, request, data


def test_submit_and_read_batch(setup):
    worker, request, data = setup
    req = dict(dataset="sample", request_key="first")
    code, queued = request(data=req)
    assert code == 202 and queued == request(data=req)[1]
    path = "/jobs/" + queued["id"]
    assert request(path+"/report")[0] == 409
    assert worker.run_once(matching_only=True)["result_committed"]
    assert request(path)[1]["state"] == "succeeded"
    assert request(path+"/cancel", {})[0] == 409
    code, report = request(path+"/report")
    assert code == 200 and report["sessions"] == 2 and report["contracts"] == 3
    assert report["bars"] == 480 and len(report["trials"]) == 6
    assert all(case["trials"] == 6 for v in report["summary"].values() for case in v.values())
    rows = data.read_text().splitlines()
    for part in report["trials"]:
        selected = [line for line in rows[1:] if line.startswith(part["session"])
                    and "," + part["contract"]["side"] + "," in line]
        direct = evaluate_bytes(("\n".join([rows[0]] + selected)).encode())
        for strategy, cases in direct["scores"].items():
            for case, scores in cases.items():
                scores.pop("trade_log")
                assert scores == part["scores"][strategy][case]
    digest = request(path)[1]["result"]["report_sha256"]
    (worker.report_store.root/(digest+".json")).write_text("{}")
    assert request(path+"/report")[0] == 503


@pytest.mark.parametrize("headers,code", [
    ({"HTTP_AUTHORIZATION": ""}, 401), ({"HTTP_AUTHORIZATION":"Bearer wrong"}, 401),
    ({"HTTP_ORIGIN":"https://example.org"}, 403), ({"QUERY_STRING":"file=x"}, 403),
    ({"CONTENT_LENGTH":"10000"}, 400), ({"CONTENT_TYPE":"text/plain"}, 400)])
def test_deny(setup, headers, code):
    worker, request, _ = setup
    assert request(data={"dataset":"sample", "request_key":"x"}, **headers)[0] == code
    assert worker.queue.claim() is None


@pytest.mark.parametrize("raw", [b'{"dataset":"sample","dataset":"x","request_key":"x"}',
    b'{"dataset":"sample","request_key":"x","live":true}', b'{"dataset":"../csv","request_key":"x"}',
    b'{"dataset":"sample","request_key":"x","due":true}', b'{"dataset":"sample","request_key":"x","kind":"live"}'])
def test_invalid_request(setup, raw):
    worker, request, _ = setup
    assert request(data=raw)[0] == 400
    assert not worker.queue.claim()


def test_quota_replay_and_cancellation(setup):
    worker, request, _ = setup
    def submit(i):
        return request(data=dict(dataset="sample", request_key=str(i)))
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(submit, range(35)))
    accepted = [i for i, r in enumerate(results) if r[0] == 202]
    assert len(accepted) == 32 and sum(r[0] == 429 for r in results) == 3
    i = accepted[0]
    assert submit(i) == results[i]
    assert request("/jobs/"+results[i][1]["id"]+"/cancel", {})[0] == 200
    assert submit(100)[0] == 202


def test_invalid_partition_no_publication(setup):
    worker, request, data = setup
    rows = data.read_text().splitlines()
    data.write_text("\n".join(rows + [rows[-1]]))
    with pytest.raises(ValueError, match="duplicate"):
        evaluate(data)
    job = request(data=dict(dataset="sample", request_key="x"))[1]["id"]
    worker.run_once()
    assert worker.queue.status(job)["state"] == "failed"
    assert not list(worker.report_store.root.iterdir())


def test_gateway_roundtrip(setup):
    from http.client import HTTPConnection
    from threading import Thread
    from wsgiref.simple_server import make_server

    worker, _, data = setup
    secret = secrets.token_urlsafe(32)
    app = application(worker, {"sample": ("contract_batch", worker._digest(data))}, secret)
    with make_server("127.0.0.1", 0, app) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = HTTPConnection(*server.server_address, timeout=5)
        try:
            headers = {"Authorization": "Bearer " + secret, "Content-Type": "application/json"}
            client.request("POST", "/jobs", json.dumps(dict(dataset="sample", request_key="http")), headers)
            response = client.getresponse()
            assert response.status == 202
            path = "/jobs/" + json.load(response)["id"]
            assert worker.run_once()["result_committed"]
            client.request("GET", path, headers=headers)
            status = json.load(client.getresponse())
            assert status["state"] == "succeeded"
            client.request("GET", path + "/report", headers=headers)
            response = client.getresponse()
            raw = response.read()
            assert response.status == 200 and json.loads(raw)["bars"] == 480
            assert response.getheader("X-Report-SHA256") == status["result"]["report_sha256"]
            assert hashlib.sha256(raw).hexdigest() == response.getheader("X-Report-SHA256")
        finally:
            client.close()
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("fault", ["checksum", "permission", "net", "evidence", None])
def test_archive(tmp_path, fault):
    import zipfile
    from scripts.review_research_archive import review

    path = tmp_path/"archive.zip"
    ranking = io.StringIO()
    writer = csv.writer(ranking)
    writer.writerow("split minutes strategy capital gross cost net trades evidence".split())
    for split in ("development", "terminal"):
        writer.writerow([split, 15, "example", 100, 3, 2, 4 if fault == "net" else 1, 1,
                         "REAL" if fault == "evidence" else "EXPLORATORY_SPOT_PROXY"])
    audit = dict(shared_sessions=2, aligned_index_candles_each=750)
    files = {"TITAN-v4-STRATEGY-RANKING.csv": ranking.getvalue().encode(),
             "TITAN-v4-DATA-AUDIT.json": json.dumps(audit).encode()}
    outputs = {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    if fault == "checksum":
        files["TITAN-v4-DATA-AUDIT.json"] += b" "
    manifest = dict(outputs=outputs, paper=False, live=fault == "permission", promotion=False)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("TITAN-v4-MANIFEST.json", json.dumps(manifest))
        for key, value in files.items():
            archive.writestr(key, value)
    if fault:
        with pytest.raises(ValueError):
            review(path)
        return
    worker = runner.ResearchWorker(runner.ResearchQueue(tmp_path/"queue"),
        {"archive": path}, runner.HANDLERS, runner.ResearchReportStore(tmp_path/"reports"))
    job = worker.queue.submit("archive_review", "archive", "review", pin=worker._digest(path))
    assert worker.run_once()["result_committed"]
    result = worker.report_for(job)
    assert result["by_minutes"]["15"]["profitable_both"] == 1
    assert not result["derivatives_verified"] and not result["weight_change_authorized"]
    assert result["reported_counts"] == audit
