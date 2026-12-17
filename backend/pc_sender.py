"""Runs on the PLANT PC. Sends PLC readings, camera pictures and AI results to the server over ONE WebSocket.

    pip install -r requirements-sender.txt          (and opencv-python / ultralytics for the camera)
    backend/.env : SERVER_URL=https://<server>  INGEST_KEY=<same as the server>
                   PLC:    MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT and modbus_map.json (skipped if the file is missing)
                   Camera: CAMERA_URL (rtsp://... or 0 for a webcam), MODEL_PATH (optional YOLO model)
    python pc_sender.py

It only READS the PLC. Nothing is ever written to the machine. If the connection drops it reconnects by itself.
"""
import asyncio
import json
import logging
import os
import time
from pathlib import Path

import websockets

import config
import sources

log = logging.getLogger("sender")

# Class name of YOUR model -> feeder state shown in the app. The first one found in this order wins.
CLASS_TO_STATE = {
    "blocked": "BLOCKED",
    "big_rock": "BIG ROCK",
    "full": "FULL",
    "partial": "PARTIALLY FULL",
    "empty": "EMPTY",
}


def number(name, default):
    return float(config.env(name, default))


async def plc_loop(ws, mapping, rounds=None):
    from pymodbus.client import AsyncModbusTcpClient

    client = AsyncModbusTcpClient(config.MODBUS_HOST, port=config.MODBUS_PORT, timeout=2)
    try:
        while rounds is None or rounds > 0:
            try:
                if not client.connected:
                    await client.connect()
                reading = await sources.read_plc(client, mapping)
            except Exception as error:  # nothing is sent, so the app shows the PLC as offline
                log.warning("PLC: %s", error)
                client.close()
            else:
                await ws.send(json.dumps({"type": "plc", **reading}))
            if rounds is not None:
                rounds -= 1
            await asyncio.sleep(number("PLC_EVERY", 2))
    finally:
        client.close()


async def camera_loop(ws, rounds=None):
    import cv2

    address = config.env("CAMERA_URL")
    address = int(address) if address.isdigit() else address
    model = None
    if config.env("MODEL_PATH"):
        from ultralytics import YOLO
        model = YOLO(config.env("MODEL_PATH"))
    camera = cv2.VideoCapture(address)
    every, last, sent = number("FRAME_EVERY", 0.5), 0.0, 0
    while rounds is None or sent < rounds:
        ok, frame = await asyncio.to_thread(camera.read)
        if not ok:  # nothing is sent, so the app shows the camera as offline
            log.warning("Camera: no picture, trying again")
            camera.release()
            await asyncio.sleep(3)
            camera = cv2.VideoCapture(address)
            continue
        if time.time() - last < every:  # keep reading so the stream stays current
            continue
        last = time.time()

        state, found, picture = None, [], frame
        if model:
            result = (await asyncio.to_thread(model, frame, verbose=False))[0]
            found = [(result.names[int(b.cls)], float(b.conf) * 100) for b in result.boxes]
            state = next(((s, max(c for n, c in found if n == name)) for name, s in CLASS_TO_STATE.items()
                          if any(n == name for n, _ in found)), None)
            picture = result.plot()
        height, width = picture.shape[:2]
        if width > 640:
            picture = cv2.resize(picture, (640, int(height * 640 / width)))
        jpeg = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()

        await ws.send(jpeg)
        if state:  # no known class in view: send nothing rather than guess
            await ws.send(json.dumps({
                "type": "ai", "feeder": state[0], "confidence": round(state[1], 1),
                "detections": [{"label": n[:40], "confidence": round(c, 1)} for n, c in found[:50]]}))
        sent += 1


async def reader(ws):
    async for message in ws:  # the server only answers when it did not accept something
        log.warning("Server: %s", message)


async def forever(url, producers):
    delay = 3
    while True:
        try:
            async with websockets.connect(url, additional_headers={"X-Ingest-Key": config.INGEST_KEY},
                                          max_size=2 ** 20, ping_interval=20) as ws:
                log.info("Connected to %s", url)
                delay = 3
                tasks = [asyncio.create_task(p(ws)) for p in producers] + [asyncio.create_task(reader(ws))]
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
        except (OSError, websockets.WebSocketException) as error:
            log.warning("Connection: %s (wrong INGEST_KEY, or the server is on SOURCE=sim, shows as 403)", error)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = config.env("SERVER_URL").rstrip("/")
    if not server.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise SystemExit("SERVER_URL must start with https:// (the key must not travel unprotected)")
    if len(config.INGEST_KEY) < 16:
        raise SystemExit("Set INGEST_KEY in .env (same value as on the server)")
    producers = []
    if Path(config.MODBUS_MAP).exists():
        mapping = {k: v for k, v in json.loads(Path(config.MODBUS_MAP).read_text()).items() if not k.startswith("_")}
        missing = {"running", "hz", "amps", "auto", "tonnes_total"} - mapping.keys()
        if missing:
            raise SystemExit(f"modbus_map.json is missing: {', '.join(sorted(missing))}")
        producers.append(lambda ws: plc_loop(ws, mapping))
    if config.env("CAMERA_URL"):
        producers.append(camera_loop)
    if not producers:
        raise SystemExit("Nothing to send: add modbus_map.json (PLC) and/or CAMERA_URL (camera) to backend/.env")
    asyncio.run(forever(server.replace("http", "ws", 1) + "/ws/pc", producers))


if __name__ == "__main__":
    main()
