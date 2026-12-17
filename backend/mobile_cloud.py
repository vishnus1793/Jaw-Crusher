"""Read the latest source snapshot from the cloud database."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from cloud_camera import latest_camera_frame
DB_PATH=Path(__file__).with_name("cloud_data.db")

def latest_cloud_data(plant_id):
    with closing(sqlite3.connect(DB_PATH,timeout=5)) as db:
        row=db.execute("SELECT timestamp,received_at,payload FROM received_data WHERE plant_id=? ORDER BY timestamp DESC LIMIT 1",(plant_id,)).fetchone()
    if not row: return {"available":False,"gateway_online":False,"camera_online":False,"data":{}}
    timestamp,received_at,payload=row
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(timestamp)).total_seconds()
    return {"available":True,"plant_id":plant_id,"gateway_online":0<=age<=30,"last_synced":timestamp,
            "received_at":received_at,"age_seconds":round(age,1),
            "camera_online":0<=age<=30 and latest_camera_frame(plant_id) is not None,
            "data":json.loads(payload)["data"]}
