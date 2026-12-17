"""SQLite queue. Unacknowledged records survive reconnects and restarts."""
import json, sqlite3, uuid
from datetime import datetime, timezone
from pathlib import Path
DB_PATH=Path(__file__).with_name("sync_queue.db")
def connect(): return sqlite3.connect(DB_PATH,timeout=10)
def init_db():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS sync_queue(id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL, payload TEXT NOT NULL, synced INTEGER DEFAULT 0)""")
def save_data(packet):
    record_id=str(uuid.uuid4())
    with connect() as db:
        db.execute("INSERT INTO sync_queue(id,timestamp,payload,synced) VALUES(?,?,?,0)",
                   (record_id,datetime.now(timezone.utc).isoformat(),json.dumps(packet)))
    return record_id
def pending_data(limit=100):
    with connect() as db:
        return db.execute("SELECT id,timestamp,payload FROM sync_queue WHERE synced=0 ORDER BY timestamp LIMIT ?",(limit,)).fetchall()
def mark_synced(record_id):
    with connect() as db:
        db.execute("UPDATE sync_queue SET synced=1 WHERE id=?",(record_id,))
def pending_count():
    with connect() as db: return db.execute("SELECT COUNT(*) FROM sync_queue WHERE synced=0").fetchone()[0]
