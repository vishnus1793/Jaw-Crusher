"""Read the existing factory web application's APIs without modifying that app.

This is the MOBILE sync gateway, run separately on a Windows PC on the factory LAN.
Only successful source snapshots enter the persistent offline queue.
"""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import config
from sync_storage import init_db, save_data, pending_count

SOURCE_URL = config.env("SOURCE_URL", "http://127.0.0.1:8000").rstrip("/")
INTERVAL = max(5.0, float(config.env("SYNC_INTERVAL", "10")))
# Set this only if the original localhost API requires a Bearer token.
SOURCE_AUTH_TOKEN = config.env("SOURCE_AUTH_TOKEN", "")
ENDPOINTS = {
    "live": "/api/v1/live",
    "analytics": "/api/v1/analytics",
    "oee": "/api/oee",
    "camera": "/api/camera/status",
    "vfd": "/api/vfd/status",
    "alerts": "/api/v1/alerts",
}
SNAPSHOT_PATH = Path(__file__).with_name("latest_data.json")


async def get(client, name, path):
    try:
        response = await client.get(SOURCE_URL + path)
        response.raise_for_status()
        result = response.json()
        return name, {"success": True, "data": result}
    except (httpx.HTTPError, ValueError) as exc:
        return name, {"success": False, "error": type(exc).__name__}


async def main():
    parts = urlsplit(SOURCE_URL)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SystemExit("SOURCE_URL must be a valid http(s) URL")
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1") and config.env("ALLOW_HTTP_LAN", "false").lower() != "true":
        raise SystemExit("Non-local HTTP requires ALLOW_HTTP_LAN=true (trusted factory LAN only)")
    init_db()
    headers = {"Authorization": f"Bearer {SOURCE_AUTH_TOKEN}"} if SOURCE_AUTH_TOKEN else {}
    async with httpx.AsyncClient(timeout=10, headers=headers, follow_redirects=False) as client:
        while True:
            pairs = await asyncio.gather(*(get(client, name, path) for name, path in ENDPOINTS.items()))
            source = dict(pairs)
            # A broken source must not create a fake/stale machine snapshot.
            # Partial outages are represented explicitly; do not fabricate values.
            if source["live"]["success"] and isinstance(source["live"]["data"], dict):
                packet = {
                    "type": "snapshot",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "data": source,
                }
                save_data(packet)  # durable SQLite commit before sender attempts upload
                SNAPSHOT_PATH.write_text(json.dumps(packet, indent=2), encoding="utf-8")
                print("Mobile sync snapshot queued; pending:", pending_count())
            else:
                print("Source /api/v1/live unavailable; no snapshot queued; pending:", pending_count())
            await asyncio.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Mobile sync gateway stopped")
