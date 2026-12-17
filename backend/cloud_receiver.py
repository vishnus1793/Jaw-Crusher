"""Single-plant authenticated snapshot ingest with idempotent ACK."""
import hmac
import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import config
from cloud_camera import update_camera_frame

router = APIRouter()
DB_PATH = Path(__file__).with_name("cloud_data.db")
FIELDS = {"live","analytics","oee","camera","vfd","alerts"}

def init_db():
    os.umask(0o077)
    with sqlite3.connect(DB_PATH, timeout=10) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS received_data(
            id TEXT PRIMARY KEY, plant_id TEXT NOT NULL, timestamp TEXT NOT NULL,
            received_at TEXT NOT NULL, payload TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS received_plant_time ON received_data(plant_id, timestamp DESC)")
    os.chmod(DB_PATH, 0o600)

def store(record_id, packet):
    payload = json.dumps(packet, allow_nan=False)
    with sqlite3.connect(DB_PATH, timeout=10) as db:
        cursor = db.execute("""INSERT INTO received_data(id,plant_id,timestamp,received_at,payload)
            VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
            (record_id,"plant-001",packet["timestamp"],datetime.now(timezone.utc).isoformat(),payload))
        if cursor.rowcount == 0:
            old = db.execute("SELECT payload FROM received_data WHERE id=?", (record_id,)).fetchone()
            if old and old[0] != payload: raise ValueError("Record conflict")

@router.websocket("/ws/sync")
async def sync_receiver(ws:WebSocket):
    key = ws.headers.get("x-ingest-key","")
    if len(config.INGEST_KEY)<16 or not hmac.compare_digest(key.encode(),config.INGEST_KEY.encode()):
        await ws.close(code=4403)
        return
    await ws.accept()
    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                try:
                    update_camera_frame("plant-001", message["bytes"])
                    await ws.send_json({"status": "camera_ack"})
                except ValueError:
                    await ws.send_json({"status": "camera_error"})
                continue
            raw = message.get("text")
            if not isinstance(raw, str):
                await ws.close(code=1003)
                return
            if len(raw.encode())>1_000_000:
                await ws.close(code=1009)
                return
            try:
                obj=json.loads(raw)
                record_id=str(uuid.UUID(obj["id"]))
                packet=obj["payload"]
                if packet["type"]!="snapshot": raise ValueError("Invalid packet")
                if datetime.fromisoformat(packet["timestamp"]).tzinfo is None: raise ValueError("Missing timezone")
                if not isinstance(packet["data"],dict) or set(packet["data"])!=FIELDS: raise ValueError("Invalid fields")
                store(record_id,packet)
            except (ValueError,KeyError,TypeError,AttributeError,sqlite3.Error):
                await ws.send_json({"status":"error","message":"Invalid packet or storage error"})
                continue
            await ws.send_json({"status":"ack","id":record_id})
    except WebSocketDisconnect:
        pass

init_db()
