"""Run:  python test_lambda.py  (no AWS needed; the table is replaced by a dictionary)"""
import base64
import json
import os
from datetime import datetime

os.environ.update(SECRET_KEY="k" * 40, INGEST_KEY="i" * 20, ADMIN_USER="admin", ADMIN_PASSWORD="admin-pass-1",
                  EXTRA_USERS="ravi:ravi-pass-1", SOURCE="push")

import lambda_function as fn


class Memory(dict):
    def put(self, key, value):
        self[key] = value if isinstance(value, bytes) else json.loads(json.dumps(value))


def call(method, path, body=None, token=None, key=None, query=None):
    headers = {**({"authorization": f"Bearer {token}"} if token else {}), **({"x-ingest-key": key} if key else {})}
    event = {"requestContext": {"http": {"method": method, "sourceIp": "1.2.3.4"}}, "rawPath": path,
             "headers": headers, "queryStringParameters": query}
    if isinstance(body, bytes):
        event.update(body=base64.b64encode(body).decode(), isBase64Encoded=True)
    elif body is not None:
        event["body"] = json.dumps(body)
    reply = fn.lambda_handler(event)
    data = reply["body"]
    return reply["statusCode"], base64.b64decode(data) if reply.get("isBase64Encoded") else json.loads(data)


def test_counting():
    fn.store = Memory()
    start = datetime(2026, 12, 15, 10, 0, tzinfo=fn.IST).timestamp()
    total = 500.0
    for i in range(0, 601, 5):
        running = i < 480
        total += 1.0 if running and i else 0
        fn.on_ai("PARTIALLY FULL" if running else "BIG ROCK", 95, [], start + i)
        fn.on_plc({"running": running, "hz": 38, "amps": 200 if i == 100 else 150, "mode": "MANUAL",
                   "tonnes_total": total}, start + i)
    data = fn.snapshot("admin", start + 600)
    live = data["live"]
    assert (live["tonnes"], live["runtime"], live["downtime"], live["stops"]) == (95, "0:07", "0:02", 1), live
    names = [a["name"] for a in data["alerts"]]
    assert "Motor current high" in names and "Big rock at jaw mouth" in names, names
    assert data["reasons"] == [["Big rock / blocked", 100]], data["reasons"]
    assert fn.snapshot("admin", start + 700)["live"]["hz"] is None, "old data shown as live"
    fn.on_plc({"running": True, "hz": 38, "amps": 150, "mode": "AUTO", "tonnes_total": 0}, start + 900)
    names = [a["name"] for a in fn.snapshot("admin", start + 900)["alerts"]]
    assert "PLC connection lost" in names and "PLC connected again" in names, names
    report = fn.report("Day", "2026-12-15", "2026-12-15")
    assert report["totals"]["tonnes"] == 95 and report["rows"][0]["key"] == "10:00", report
    assert fn.report("Custom", "2026-11-01", "2026-12-15")["rows"][0]["key"] == "2026-12-15"


def test_api():
    fn.store = Memory()
    assert call("GET", "/api/live")[0] == 401
    assert call("POST", "/api/auth/login", {"username": "admin", "password": "no"})[0] == 401
    admin = call("POST", "/api/auth/login", {"username": "admin", "password": "admin-pass-1"})[1]["token"]
    ravi = call("POST", "/api/auth/login", {"username": "ravi", "password": "ravi-pass-1"})[1]["token"]
    assert call("GET", "/api/live", token=ravi)[1]["role"] == "operator"
    assert call("GET", "/api/live", token=ravi + "x")[0] == 401
    limits = {"amps_limit": 170, "hz_min": 20, "hz_max": 50, "hz_target": 35, "target_tonnes": 1000}
    assert call("PUT", "/api/settings", limits, token=ravi)[0] == 403
    assert call("PUT", "/api/settings", limits, token=admin)[0] == 200
    assert call("GET", "/api/live", token=ravi)[1]["live"]["ampsLimit"] == 170
    assert call("POST", "/api/ingest/ai", {"feeder": "FULL", "confidence": 90})[0] == 401
    assert call("POST", "/api/ingest/ai", {"feeder": "FULL", "confidence": 90}, key="i" * 20)[0] == 200
    assert call("GET", "/api/camera/frame", token=ravi)[0] == 404
    assert call("POST", "/api/ingest/frame", b"\xff\xd8abc", key="i" * 20)[0] == 200
    assert call("GET", "/api/camera/frame", token=ravi)[1] == b"\xff\xd8abc"
    for _ in range(5):
        call("POST", "/api/auth/login", {"username": "admin", "password": "no"})
    assert call("POST", "/api/auth/login", {"username": "admin", "password": "admin-pass-1"})[0] == 429


if __name__ == "__main__":
    for test in (test_counting, test_api):
        test()
        print("passed:", test.__name__)
