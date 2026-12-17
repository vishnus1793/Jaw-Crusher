"""Relay durable telemetry and an ephemeral low-FPS camera preview to AWS.

JPEG images are NEVER stored in the offline telemetry queue. They are sent only
while the gateway and AWS link are online, using the same authenticated WSS.
"""
import asyncio
import json
import time
from urllib.parse import urlparse, urlsplit

import httpx
import websockets
import config
from sync_storage import init_db, pending_data, mark_synced, pending_count

SERVER = config.env("SERVER_URL", "").rstrip("/")
if not SERVER.startswith("https://"):
    raise SystemExit("SERVER_URL must be HTTPS")
URL = "wss://" + urlparse(SERVER).netloc + "/ws/sync"

SOURCE_URL = config.env("SOURCE_URL", "http://127.0.0.1:8000").rstrip("/")
CAMERA_INTERVAL = max(0.5, float(config.env("CAMERA_INTERVAL", "1.0")))
CAMERA_ENABLED = config.env("CAMERA_RELAY", "true").lower() == "true"
MAX_FRAME = 350_000


async def send_camera(ws, client):
    try:
        # Never relay a stale cached JPEG if the original camera is no longer live.
        camera = await client.get(SOURCE_URL + "/api/camera/status")
        camera.raise_for_status()
        meta = camera.json()
        if not isinstance(meta, dict) or meta.get("cam_status") != "live":
            return
        age = meta.get("live_frame_age_s", meta.get("frame_age_s"))
        if isinstance(age, (int, float)) and not (0 <= age <= 5):
            return
        response = await client.get(SOURCE_URL + "/api/snapshot")
        response.raise_for_status()
        jpeg = response.content
        if not (4 <= len(jpeg) <= MAX_FRAME and
                jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")):
            return
        await ws.send(jpeg)
        ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        if ack.get("status") != "camera_ack":
            raise RuntimeError("Camera frame rejected")
    except (httpx.HTTPError, ValueError):
        # Source camera offline is independent of durable telemetry delivery.
        return


async def main():
    init_db()
    if len(config.INGEST_KEY) < 16:
        raise SystemExit("Invalid INGEST_KEY")
    parts = urlsplit(SOURCE_URL)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SystemExit("SOURCE_URL must be a valid URL")
    if (CAMERA_ENABLED and parts.scheme == "http" and
            parts.hostname not in ("localhost", "127.0.0.1", "::1") and
            config.env("ALLOW_HTTP_LAN", "false").lower() != "true"):
        raise SystemExit("Camera LAN HTTP requires ALLOW_HTTP_LAN=true")
    headers = {"Authorization": "Bearer " + config.env("SOURCE_AUTH_TOKEN")} if config.env("SOURCE_AUTH_TOKEN") else {}
    delay = 3
    async with httpx.AsyncClient(timeout=5, headers=headers) as client:
        while True:
            try:
                async with websockets.connect(
                    URL, additional_headers={"X-Ingest-Key": config.INGEST_KEY},
                    open_timeout=10, ping_interval=20, max_size=2_000_000
                ) as ws:
                    delay = 3
                    print("Cloud sender connected")
                    last_camera = 0.0
                    while True:
                        rows = pending_data(20)
                        for record_id, _, payload in rows:
                            await ws.send(json.dumps({"id": record_id, "payload": json.loads(payload)}))
                            reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                            if reply.get("status") != "ack" or reply.get("id") != record_id:
                                raise RuntimeError("Telemetry ACK missing")
                            mark_synced(record_id)
                            print("Synced", record_id, "pending", pending_count())
                        if CAMERA_ENABLED and time.monotonic() - last_camera >= CAMERA_INTERVAL:
                            last_camera = time.monotonic()
                            await send_camera(ws, client)
                        if not rows:
                            await asyncio.sleep(0.5)
            except (OSError, RuntimeError, ValueError, asyncio.TimeoutError,
                    websockets.exceptions.WebSocketException) as exc:
                print("Disconnected", type(exc).__name__, "retry in", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped")
