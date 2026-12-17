"""Run:  python test_backend.py"""
import asyncio
import os
import tempfile
from datetime import datetime

os.environ.update(SECRET_KEY="k" * 40, INGEST_KEY="i" * 20, ADMIN_USER="admin", ADMIN_PASSWORD="admin-pass-1",
                  OPERATOR_USER="op", OPERATOR_PASSWORD="op-pass-123", SOURCE="push",
                  DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"))

from fastapi.testclient import TestClient

import app as api
import config
import sources
from engine import Engine


def test_counting_and_alerts():
    engine = Engine(":memory:")
    start = datetime(2026, 12, 15, 10, 0, tzinfo=config.TZ).timestamp()
    total = 500.0
    for i in range(0, 602, 2):  # 10 minutes: runs 8 minutes, then stops with a big rock
        now = start + i
        running = i < 480
        total += 0.4 if running and i else 0
        engine.update_ai("PARTIALLY FULL" if running else "BIG ROCK", 95, [], now)
        engine.update_plc({"running": running, "hz": 38, "amps": 200 if i == 100 else 150,
                           "mode": "MANUAL", "tonnes_total": total}, now)
        engine.tick(now)
    live = engine.snapshot(start + 600)["live"]
    assert live["tonnes"] == 96, live
    assert (live["runtime"], live["downtime"], live["stops"]) == ("0:07", "0:02", 1), live
    names = [a["name"] for a in engine.snapshot(start + 600)["alerts"]]
    assert "Motor current high" in names and "Big rock at jaw mouth" in names, names
    assert engine.snapshot(start + 600)["reasons"] == [["Big rock / blocked", 100]]
    stale = engine.snapshot(start + 700)
    assert stale["live"]["running"] is None and stale["live"]["hz"] is None, "old data shown as live"
    engine.tick(start + 700)
    assert engine.snapshot(start + 700)["alerts"][0]["name"] == "PLC connection lost"
    day = datetime.fromtimestamp(start, config.TZ).date()
    report = engine.report("Day", day, day)
    assert report["totals"]["tonnes"] == 96 and report["rows"][0]["key"] == "10:00"
    # A totalizer reset or a wild jump must not add production.
    for now, value in ((start + 702, 0), (start + 704, 90000)):
        engine.update_plc({"running": True, "tonnes_total": value}, now)
        engine.tick(now)
    assert engine.snapshot(start + 704)["live"]["tonnes"] == 96


def test_api():
    with TestClient(api.app) as client:
        assert client.get("/api/live").status_code == 401
        assert client.get("/api/live", headers={"Authorization": "Bearer é.é".encode("latin-1")}).status_code == 401
        assert client.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401
        auth = {}
        for name, password in (("admin", "admin-pass-1"), ("op", "op-pass-123")):
            reply = client.post("/api/auth/login", json={"username": name, "password": password})
            auth[name] = {"Authorization": f"Bearer {reply.json()['token']}"}
        assert client.get("/api/live", headers=auth["op"]).json()["role"] == "operator"
        limits = {"amps_limit": 170, "hz_min": 20, "hz_max": 50, "hz_target": 35, "target_tonnes": 1000}
        assert client.put("/api/settings", json=limits, headers=auth["op"]).status_code == 403
        assert client.put("/api/settings", json={**limits, "hz_min": 60}, headers=auth["admin"]).status_code == 400
        assert client.put("/api/settings", json=limits, headers=auth["admin"]).status_code == 200
        assert client.get("/api/live", headers=auth["op"]).json()["live"]["ampsLimit"] == 170
        ai = {"feeder": "FULL", "confidence": 90}
        assert client.post("/api/ingest/ai", json=ai).status_code == 401
        key = {"X-Ingest-Key": "i" * 20}
        assert client.post("/api/ingest/ai", json=ai, headers=key).status_code == 200
        assert client.post("/api/ingest/frame", content=b"not a picture", headers=key).status_code == 400
        assert client.get("/api/camera/frame", headers=auth["op"]).status_code == 404
        assert client.post("/api/ingest/frame", content=b"\xff\xd8abc", headers=key).status_code == 200
        assert client.get("/api/camera/frame", headers=auth["op"]).content == b"\xff\xd8abc"
        url = "/api/reports?mode=Custom&start=2026-12-15&end=2026-12-01"
        assert client.get(url, headers=auth["op"]).status_code == 400


def test_modbus():
    """Reads from a real Modbus TCP server started on this computer."""
    from pymodbus.client import AsyncModbusTcpClient
    from pymodbus.server import ModbusTcpServer
    from pymodbus.simulator import DataType, SimData, SimDevice

    async def run():
        values = [1, 385, 1420, 0, 1, 2345]
        device = SimDevice(1, [SimData(0, values=values, datatype=DataType.REGISTERS)])
        server = ModbusTcpServer(device, address=("127.0.0.1", 15020))
        task = asyncio.create_task(server.serve_forever())
        await asyncio.sleep(0.3)
        client = AsyncModbusTcpClient("127.0.0.1", port=15020)
        await client.connect()
        mapping = {"running": {"address": 0}, "hz": {"address": 1, "scale": 0.1}, "amps": {"address": 2, "scale": 0.1},
                   "auto": {"address": 3}, "tonnes_total": {"address": 4, "words": 2, "scale": 0.1}}
        data = await sources.read_plc(client, mapping)
        client.close()
        await server.shutdown()
        task.cancel()
        assert data == {"running": True, "hz": 38.5, "amps": 142.0, "mode": "MANUAL",
                        "tonnes_total": (65536 + 2345) * 0.1}, data

    asyncio.run(run())


def test_websockets():
    """PC -> server -> app, through the two WebSockets."""
    import json

    from starlette.websockets import WebSocketDisconnect

    key = {"X-Ingest-Key": "i" * 20}
    with TestClient(api.app) as client:
        token = client.post("/api/auth/login", json={"username": "admin", "password": "admin-pass-1"}).json()["token"]
        for headers in ({}, {"X-Ingest-Key": "x" * 20}):  # the PC link needs the key
            try:
                with client.websocket_connect("/ws/pc", headers=headers):
                    raise AssertionError("PC link opened without the right key")
            except WebSocketDisconnect:
                pass
        with client.websocket_connect("/ws/app") as app_ws:  # the app link needs a valid token
            app_ws.send_text(json.dumps({"token": "wrong"}))
            try:
                app_ws.receive_text()
                raise AssertionError("app link opened with a bad token")
            except WebSocketDisconnect as closed:
                assert closed.code == 4401
        with client.websocket_connect("/ws/pc", headers=key) as pc:
            pc.send_text(json.dumps({"type": "plc", "running": True, "hz": 38.5, "amps": 142, "mode": "AUTO",
                                     "tonnes_total": 10}))
            pc.send_text(json.dumps({"type": "ai", "feeder": "BIG ROCK", "confidence": 91,
                                     "detections": [{"label": "rock", "confidence": 91}]}))
            pc.send_bytes(b"\xff\xd8picture")
            pc.send_text(json.dumps({"type": "ai", "feeder": "MAYBE", "confidence": 5}))  # refused, link stays open
            assert "error" in json.loads(pc.receive_text())
            pc.send_bytes(b"not a picture")
            assert "error" in json.loads(pc.receive_text())
            with client.websocket_connect("/ws/app") as app_ws:
                app_ws.send_text(json.dumps({"token": token}))
                data = json.loads(app_ws.receive_text())
                assert (data["live"]["hz"], data["live"]["mode"], data["live"]["feeder"], data["role"]) == (
                    38.5, "AUTO", "BIG ROCK", "admin"), data
                assert data["online"] == {"plc": True, "ai": True, "camera": True}, data["online"]
                assert app_ws.receive_bytes() == b"\xff\xd8picture"


def test_sender():
    """The real pc_sender code: test Modbus PLC -> WebSocket -> real server."""
    import threading
    import time

    import uvicorn
    import websockets
    from pymodbus.server import ModbusTcpServer
    from pymodbus.simulator import DataType, SimData, SimDevice

    import pc_sender

    web = uvicorn.Server(uvicorn.Config(api.app, port=15021, log_level="error"))
    thread = threading.Thread(target=web.run, daemon=True)
    thread.start()
    while not web.started:
        time.sleep(0.05)
    config.MODBUS_HOST, config.MODBUS_PORT = "127.0.0.1", 15022

    async def run():
        device = SimDevice(1, [SimData(0, values=[1, 385, 1420, 1, 0, 2345], datatype=DataType.REGISTERS)])
        server = ModbusTcpServer(device, address=("127.0.0.1", 15022))
        task = asyncio.create_task(server.serve_forever())
        await asyncio.sleep(0.3)
        mapping = {"running": {"address": 0}, "hz": {"address": 1, "scale": 0.1}, "amps": {"address": 2, "scale": 0.1},
                   "auto": {"address": 3}, "tonnes_total": {"address": 4, "words": 2, "scale": 0.1}}
        async with websockets.connect("ws://127.0.0.1:15021/ws/pc", additional_headers={"X-Ingest-Key": "i" * 20}) as ws:
            await pc_sender.plc_loop(ws, mapping, rounds=1)
            if os.path.exists("/tmp/test.avi"):  # camera: a short test video
                os.environ["CAMERA_URL"] = "/tmp/test.avi"
                await pc_sender.camera_loop(ws, rounds=1)
            await asyncio.sleep(0.3)
        await server.shutdown()
        task.cancel()

    asyncio.run(run())
    live = api.engine.snapshot()["live"]
    frame = api.engine.frame
    web.should_exit = True
    thread.join(5)
    assert (live["running"], live["hz"], live["amps"], live["mode"]) == (True, 38.5, 142.0, "AUTO"), live
    if os.path.exists("/tmp/test.avi"):
        assert frame.startswith(b"\xff\xd8") and len(frame) > 500, "camera picture was not sent"


if __name__ == "__main__":
    for test in (test_counting_and_alerts, test_api, test_modbus, test_websockets, test_sender):
        test()
        print("passed:", test.__name__)
