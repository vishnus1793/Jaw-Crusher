"""
database.py — SQLite persistent storage
Crusher Monitor — Kannan Blue Metals

Uses a single persistent aiosqlite connection opened at startup (WAL mode).
All writes are serialised through _write_lock; reads run concurrently.
"""

import asyncio
import aiosqlite
import logging
import math
from datetime import datetime, timedelta
from typing import Optional

from config import (
    DB_PATH, IDEAL_CRUSHER_TPH, PLANNED_BREAK_MINUTES_PER_SHIFT,
    SHIFT_DURATION_MINUTES,
)
from oee_calculator import calculate_oee

log = logging.getLogger(__name__)

# ── Shared connection (opened by init_db, closed by close_db) ────────────
_db: Optional[aiosqlite.Connection] = None
_write_lock = asyncio.Lock()

def _state_window_is_complete(
    observed_secs: int,
    unique_secs: int,
    unknown_secs: int,
    max_gap_secs: Optional[int],
    first_seen: Optional[str],
    last_seen: Optional[str],
    window_start: datetime,
    window_end: datetime,
    tolerance_secs: int = 5,
) -> bool:
    if window_end <= window_start:
        return True
    if not first_seen or not last_seen or max_gap_secs is None:
        return False
    try:
        first = datetime.strptime(first_seen, "%Y-%m-%d %H:%M:%S")
        last = datetime.strptime(last_seen, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    elapsed_secs = (window_end - window_start).total_seconds()
    return (
        observed_secs == unique_secs
        and unique_secs >= elapsed_secs - tolerance_secs
        and unknown_secs == 0
        and max_gap_secs <= tolerance_secs
        and 0 <= (first - window_start).total_seconds() <= tolerance_secs
        and 0 <= (window_end - last).total_seconds() <= tolerance_secs
    )


# ── Insert counter for periodic jaw_states pruning ───────────────────────
_jaw_state_insert_count = 0


async def init_db():
    """Open the shared connection, enable WAL mode, create tables."""
    global _db
    _db = await aiosqlite.connect(DB_PATH)
    _db.row_factory = aiosqlite.Row   # set once — avoids race condition in read functions
    # WAL mode: readers never block writers and vice-versa
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.execute("PRAGMA synchronous=NORMAL")

    # ── Jaw state changes ─────────────────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS jaw_states (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp      TEXT    NOT NULL,
            jaw_label      TEXT    NOT NULL,
            confidence     REAL    NOT NULL,
            machine_status TEXT    NOT NULL,
            target_vfd_hz  INTEGER NOT NULL,
            partial_secs   INTEGER DEFAULT 0,
            empty_secs     INTEGER DEFAULT 0
        )
    """)

    # ── Alerts ────────────────────────────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_id    TEXT    NOT NULL,
            level       TEXT    NOT NULL,
            message     TEXT    NOT NULL,
            timestamp   TEXT    NOT NULL,
            resolved    INTEGER DEFAULT 0,
            resolved_at TEXT
        )
    """)

    # ── OEE history (per shift) ───────────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS oee_history (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp        TEXT    NOT NULL,
            shift            TEXT    NOT NULL,
            availability_pct REAL    NOT NULL,
            timer_run        TEXT    NOT NULL,
            timer_stuck      TEXT    NOT NULL,
            timer_no_feed    TEXT    NOT NULL,
            frames_running   INTEGER NOT NULL,
            frames_stuck     INTEGER NOT NULL,
            frames_no_feed   INTEGER NOT NULL,
            tonnage_actual   REAL    NOT NULL
        )
    """)

    # ── VFD Hz logs (every 5 seconds) ─────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS vfd_logs (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp      TEXT    NOT NULL,
            vfd_hz         INTEGER NOT NULL,
            jaw_label      TEXT    NOT NULL,
            machine_status TEXT    NOT NULL
        )
    """)

    # ── Shift reports ─────────────────────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS shift_reports (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp        TEXT    NOT NULL,
            shift_type       TEXT    NOT NULL,
            shift_start      TEXT    NOT NULL,
            first_run_at     TEXT,
            total_runtime    TEXT    NOT NULL,
            total_stuck      TEXT    NOT NULL,
            total_no_feed    TEXT    NOT NULL,
            availability_pct REAL    NOT NULL,
            tonnage_actual   REAL    NOT NULL,
            total_alerts     INTEGER NOT NULL
        )
    """)

    # ── Production measurement events ─────────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS production_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            total_tonnes REAL NOT NULL,
            good_tonnes REAL,
            quality_measured INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'api'
        )
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    # ── Audit log ──────────────────────────────────────────────
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            username TEXT NOT NULL,
            role TEXT NOT NULL,
            ip TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            prev TEXT NOT NULL DEFAULT '',
            next TEXT NOT NULL DEFAULT '',
            verified INTEGER NOT NULL DEFAULT 0
        )
    """)

    # Time-range indexes keep OEE analytics responsive as history grows.
    await _db.execute("CREATE INDEX IF NOT EXISTS idx_jaw_states_timestamp ON jaw_states(timestamp)")
    await _db.execute("CREATE INDEX IF NOT EXISTS idx_vfd_logs_timestamp ON vfd_logs(timestamp)")
    await _db.execute("CREATE INDEX IF NOT EXISTS idx_production_events_timestamp ON production_events(timestamp)")
    await _db.execute("CREATE INDEX IF NOT EXISTS idx_shift_reports_timestamp ON shift_reports(timestamp)")
    await _db.execute("CREATE INDEX IF NOT EXISTS idx_audit_logs_timestamp ON audit_logs(timestamp)")

    # Add OEE columns to existing installations without dropping historical data.
    migrations = {
        "oee_history": {
            "performance_pct": "REAL",
            "quality_pct": "REAL",
            "oee_pct": "REAL",
            "planned_production_secs": "REAL",
            "tonnage_good": "REAL NOT NULL DEFAULT 0",
        },
        "shift_reports": {
            "performance_pct": "REAL",
            "quality_pct": "REAL",
            "oee_pct": "REAL",
            "planned_production_secs": "REAL",
            "tonnage_good": "REAL NOT NULL DEFAULT 0",
        },
    }
    for table, columns in migrations.items():
        cur = await _db.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in await cur.fetchall()}
        for column, sql_type in columns.items():
            if column not in existing:
                await _db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")

    # ── Migration: add first_run_at to existing DBs ───────
    try:
        await _db.execute("ALTER TABLE shift_reports ADD COLUMN first_run_at TEXT")
        await _db.commit()
        log.info("DB migration: added first_run_at column to shift_reports")
    except Exception:
        pass  # column already exists — no action needed

    await _db.commit()
    log.info("Database initialised at %s (WAL mode)", DB_PATH)


async def close_db():
    """Close the shared connection — called from lifespan shutdown."""
    global _db
    if _db:
        await _db.close()
        _db = None
        log.info("Database connection closed.")


# ── Write helpers ─────────────────────────────────────────────────────────

async def save_jaw_state(jaw_label: str, confidence: float,
                         machine_status: str, target_vfd_rpm: int,
                         partial_secs: int = 0, empty_secs: int = 0):
    """Save jaw state every second; prunes rows older than 7 days every 1 000 inserts."""
    global _jaw_state_insert_count
    try:
        async with _write_lock:
            await _db.execute("""
                INSERT INTO jaw_states
                    (timestamp, jaw_label, confidence, machine_status,
                     target_vfd_hz, partial_secs, empty_secs)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                jaw_label, round(confidence, 3), machine_status,
                target_vfd_rpm, partial_secs, empty_secs,
            ))
            _jaw_state_insert_count += 1
            if _jaw_state_insert_count % 1000 == 0:
                await _db.execute("""
                    DELETE FROM jaw_states
                    WHERE timestamp < datetime('now', 'localtime', '-7 days')
                """)
                log.debug("jaw_states pruned — rows older than 7 days removed")
            await _db.commit()
    except Exception as e:
        log.error("save_jaw_state error: %s", e)


async def save_alert(alert_id: str, level: str, message: str):
    """Save a new alert (no-op if already unresolved in DB)."""
    try:
        async with _write_lock:
            cur = await _db.execute(
                "SELECT id FROM alerts WHERE alert_id=? AND resolved=0", (alert_id,)
            )
            if await cur.fetchone():
                return
            await _db.execute("""
                INSERT INTO alerts (alert_id, level, message, timestamp)
                VALUES (?, ?, ?, ?)
            """, (
                alert_id, level, message,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ))
            await _db.commit()
    except Exception as e:
        log.error("save_alert error: %s", e)


async def resolve_alert(alert_id: str):
    """Mark alert as resolved."""
    try:
        async with _write_lock:
            await _db.execute("""
                UPDATE alerts SET resolved=1, resolved_at=?
                WHERE alert_id=? AND resolved=0
            """, (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                alert_id,
            ))
            await _db.commit()
    except Exception as e:
        log.error("resolve_alert error: %s", e)


async def save_audit_record(
    username: str,
    role: str,
    ip: str,
    action: str,
    details: str = "",
    prev: str = "",
    next: str = "",
    verified: bool = False,
) -> dict:
    """Persist an audit event with server-generated time and database ID."""
    async with _write_lock:
        cur = await _db.execute("""
            INSERT INTO audit_logs
                (timestamp, username, role, ip, action, details, prev, next, verified)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().astimezone().isoformat(timespec="seconds"),
            username, role, ip, action, details, prev, next, int(verified),
        ))
        await _db.commit()
        record = await _db.execute(
            "SELECT * FROM audit_logs WHERE id=?", (cur.lastrowid,)
        )
        return dict(await record.fetchone())


async def get_audit_records(
    limit: int = 1000,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    user: Optional[str] = None,
    role: Optional[str] = None,
    action: Optional[str] = None,
    ip: Optional[str] = None,
) -> list:
    """Return audit events newest-first, with optional report filters."""
    query = "SELECT * FROM audit_logs WHERE 1=1"
    params = []
    if from_date:
        query += " AND timestamp >= ?"
        params.append(f"{from_date}T00:00:00")
    if to_date:
        query += " AND timestamp <= ?"
        params.append(f"{to_date}T23:59:59.999999")
    for column, value in (("username", user), ("role", role), ("action", action)):
        if value:
            query += f" AND {column} = ?"
            params.append(value)
    if ip:
        query += " AND ip LIKE ?"
        params.append(f"%{ip}%")
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    cur = await _db.execute(query, params)
    return [dict(row) for row in await cur.fetchall()]


async def save_vfd_log(vfd_rpm: int, jaw_label: str, machine_status: str):
    """Save VFD reading every 5 seconds."""
    try:
        async with _write_lock:
            await _db.execute("""
                INSERT INTO vfd_logs (timestamp, vfd_hz, jaw_label, machine_status)
                VALUES (?, ?, ?, ?)
            """, (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                vfd_rpm, jaw_label, machine_status,
            ))
            await _db.commit()
    except Exception as e:
        log.error("save_vfd_log error: %s", e)


async def save_production_event(total_tonnes: float, good_tonnes: Optional[float] = None,
                                source: str = "api"):
    """Persist one measured production increment (not a cumulative counter)."""
    total_tonnes = float(total_tonnes)
    if not math.isfinite(total_tonnes) or total_tonnes < 0:
        raise ValueError("total_tonnes must be a finite, non-negative number")
    if good_tonnes is not None:
        good_tonnes = float(good_tonnes)
        if not math.isfinite(good_tonnes) or good_tonnes < 0 or good_tonnes > total_tonnes:
            raise ValueError("good_tonnes must be between 0 and total_tonnes")
    async with _write_lock:
        await _db.execute("""
            INSERT INTO production_events
                (timestamp, total_tonnes, good_tonnes, quality_measured, source)
            VALUES (?, ?, ?, ?, ?)
        """, (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            total_tonnes, good_tonnes, 1 if good_tonnes is not None else 0, source,
        ))
        await _db.commit()


async def get_ideal_crusher_tph() -> float:
    """Return the persisted plant rate, falling back to the environment setting."""
    cur = await _db.execute(
        "SELECT value FROM app_settings WHERE key = 'ideal_crusher_tph'"
    )
    row = await cur.fetchone()
    return max(0.0, float(row["value"])) if row else max(0.0, float(IDEAL_CRUSHER_TPH))


async def save_oee_inputs(
    *,
    total_tonnes: Optional[float] = None,
    good_tonnes: Optional[float] = None,
    production_date: Optional[str] = None,
    ideal_tph: Optional[float] = None,
) -> None:
    """Persist operator-entered measurements and/or the approved crusher rate."""
    if total_tonnes is not None:
        total_tonnes = float(total_tonnes)
        if not math.isfinite(total_tonnes) or not 0 <= total_tonnes <= 1000:
            raise ValueError("total_tonnes must be between 0 and 1000")
    if good_tonnes is not None:
        good_tonnes = float(good_tonnes)
        if total_tonnes is None or not math.isfinite(good_tonnes) or not 0 <= good_tonnes <= total_tonnes:
            raise ValueError("good_tonnes must be between 0 and total_tonnes")
    if ideal_tph is not None:
        ideal_tph = float(ideal_tph)
        if not math.isfinite(ideal_tph) or ideal_tph < 0:
            raise ValueError("ideal_tph must be a finite, non-negative number")
    if total_tonnes is None and ideal_tph is None:
        raise ValueError("Enter measured production or the plant-approved ideal rate")

    timestamp = None
    if total_tonnes is not None:
        try:
            day = datetime.strptime(production_date or "", "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("production_date must use YYYY-MM-DD format") from exc
        if day > datetime.now().date():
            raise ValueError("production_date cannot be in the future")
        timestamp = (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if day == datetime.now().date()
            else f"{day.isoformat()} 12:00:00"
        )

    async with _write_lock:
        try:
            if ideal_tph is not None:
                await _db.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('ideal_crusher_tph', ?)",
                    (str(ideal_tph),),
                )
            if total_tonnes is not None:
                await _db.execute("""
                    INSERT INTO production_events
                        (timestamp, total_tonnes, good_tonnes, quality_measured, source)
                    VALUES (?, ?, ?, ?, 'manual_ui')
                """, (
                    timestamp, total_tonnes, good_tonnes,
                    1 if good_tonnes is not None else 0,
                ))
            await _db.commit()
        except Exception:
            await _db.rollback()
            raise


async def reset_oee_inputs(production_date: str, shift_start: str) -> dict:
    """Remove only manual measurements for one date and restore configured rate."""
    try:
        day = datetime.strptime(production_date, "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise ValueError("production_date must use YYYY-MM-DD format") from exc
    if day.isoformat() != production_date:
        raise ValueError("production_date must use YYYY-MM-DD format")
    if day > datetime.now().date():
        raise ValueError("production_date cannot be in the future")

    start = f"{day.isoformat()} 00:00:00"
    end = f"{(day + timedelta(days=1)).isoformat()} 00:00:00"
    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    async with _write_lock:
        try:
            cur = await _db.execute("""
                DELETE FROM production_events
                WHERE source = 'manual_ui' AND timestamp >= ? AND timestamp < ?
            """, (start, end))
            deleted_events = cur.rowcount
            await _db.execute(
                "DELETE FROM app_settings WHERE key = 'ideal_crusher_tph'"
            )
            cur = await _db.execute("""
                SELECT
                    COALESCE(SUM(total_tonnes), 0) AS total_tonnes,
                    COALESCE(SUM(CASE WHEN quality_measured=1 THEN good_tonnes ELSE 0 END), 0) AS good_tonnes,
                    SUM(CASE WHEN quality_measured=0 OR good_tonnes IS NULL THEN 1 ELSE 0 END) AS quality_unknown_events,
                    COUNT(*) AS event_count
                FROM production_events
                WHERE timestamp >= ? AND timestamp <= ?
            """, (shift_start, current_time))
            shift_metrics = dict(await cur.fetchone() or {})
            ideal_tph = max(0.0, float(IDEAL_CRUSHER_TPH))
            await _db.commit()
        except Exception:
            await _db.rollback()
            raise

    return {
        "deleted_events": max(0, deleted_events),
        "ideal_tph": ideal_tph,
        "shift_metrics": shift_metrics,
    }


async def save_oee_snapshot(state: dict):
    """Save OEE snapshot every minute."""
    try:
        async with _write_lock:
            await _db.execute("""
                INSERT INTO oee_history
                    (timestamp, shift, availability_pct, timer_run,
                     timer_stuck, timer_no_feed, frames_running,
                     frames_stuck, frames_no_feed, tonnage_actual,
                     performance_pct, quality_pct, oee_pct,
                     planned_production_secs, tonnage_good)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                state.get("shift", {}).get("shift", "day"),
                state.get("availability_pct") if state.get("availability_pct") is not None else 0,
                state.get("timer_run", "00:00:00"),
                state.get("timer_stuck", "00:00:00"),
                state.get("timer_no_feed", "00:00:00"),
                state.get("frames_running", 0),
                state.get("frames_stuck", 0),
                state.get("frames_no_feed", 0),
                state.get("tonnage_actual", 0),
                state.get("performance_pct"), state.get("quality_pct"),
                state.get("oee_pct"), state.get("planned_production_secs", 0),
                state.get("tonnage_good", 0),
            ))
            await _db.commit()
    except Exception as e:
        log.error("save_oee_snapshot error: %s", e)


async def save_shift_report(state: dict):
    """Save shift report on shift change / manual reset."""
    try:
        async with _write_lock:
            await _db.execute("""
                INSERT INTO shift_reports
                    (timestamp, shift_type, shift_start, first_run_at,
                     total_runtime, total_stuck, total_no_feed,
                     availability_pct, tonnage_actual, total_alerts,
                     performance_pct, quality_pct, oee_pct,
                     planned_production_secs, tonnage_good)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                state.get("shift", {}).get("shift", "day"),
                state.get("shift", {}).get("start", ""),
                state.get("first_run_at"),
                state.get("timer_run", "00:00:00"),
                state.get("timer_stuck", "00:00:00"),
                state.get("timer_no_feed", "00:00:00"),
                state.get("availability_pct") if state.get("availability_pct") is not None else 0,
                state.get("tonnage_actual", 0),
                state.get("alert_count", 0),
                state.get("performance_pct"), state.get("quality_pct"),
                state.get("oee_pct"), state.get("planned_production_secs", 0),
                state.get("tonnage_good", 0),
            ))
            await _db.commit()
    except Exception as e:
        log.error("save_shift_report error: %s", e)


# ── Read helpers (no write lock needed — WAL allows concurrent reads) ────

async def get_alerts_history(limit: int = 100):
    """Get last N alerts from DB."""
    try:
        cur = await _db.execute(
            "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.error("get_alerts_history error: %s", e)
        return []


async def get_oee_history(hours: int = 24):
    """Get OEE history for the last N hours."""
    try:
        cur = await _db.execute("""
            SELECT * FROM oee_history
            WHERE timestamp >= datetime('now', 'localtime', ?)
            ORDER BY id DESC
        """, (f"-{hours} hours",))
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.error("get_oee_history error: %s", e)
        return []


async def get_vfd_history_range(from_timestamp: str, to_timestamp: str):
    """Get VFD samples for an explicit historical datetime range."""
    try:
        cur = await _db.execute("""
            SELECT * FROM vfd_logs
            WHERE timestamp >= ? AND timestamp <= ?
            ORDER BY id DESC
        """, (from_timestamp, to_timestamp))
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.error("get_vfd_history_range error: %s", e)
        return []


async def get_vfd_history(minutes: int = 60):
    """Get VFD history for the last N minutes."""
    try:
        cur = await _db.execute("""
            SELECT * FROM vfd_logs
            WHERE timestamp >= datetime('now', 'localtime', ?)
            ORDER BY id DESC
        """, (f"-{minutes} minutes",))
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.error("get_vfd_history error: %s", e)
        return []


async def get_shift_reports(limit: int = 30):
    """Get last N shift reports."""
    try:
        cur = await _db.execute(
            "SELECT * FROM shift_reports ORDER BY id DESC LIMIT ?", (limit,)
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.error("get_shift_reports error: %s", e)
        return []


async def get_state_summary_today():
    """Summary of today's jaw states."""
    try:
        cur = await _db.execute("""
            SELECT machine_status, COUNT(*) as count
            FROM jaw_states
            WHERE timestamp >= date('now', 'localtime')
            GROUP BY machine_status
        """)
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.error("get_state_summary_today error: %s", e)
        return []


async def get_shift_runtime_summary(start_timestamp: str, end_timestamp: str) -> dict:
    """Recover current-shift state durations and production after a backend restart."""
    try:
        cur = await _db.execute("""
            SELECT MAX(timestamp) AS reset_at
            FROM shift_reports
            WHERE timestamp >= ? AND timestamp <= ?
        """, (start_timestamp, end_timestamp))
        reset_row = await cur.fetchone()
        reset_at = reset_row["reset_at"] if reset_row else None
        effective_start = max(start_timestamp, reset_at) if reset_at else start_timestamp

        cur = await _db.execute("""
            WITH samples AS (
                SELECT timestamp, machine_status,
                       LAG(timestamp) OVER (ORDER BY timestamp) AS previous_timestamp
                FROM jaw_states
                WHERE timestamp >= ? AND timestamp <= ?
            )
            SELECT
                COUNT(CASE WHEN machine_status='NORMAL' THEN 1 END) AS run_secs,
                COUNT(CASE WHEN machine_status='STONE STUCK' THEN 1 END) AS stuck_secs,
                COUNT(CASE WHEN machine_status='NO RAW MATERIAL' THEN 1 END) AS no_feed_secs,
                COUNT(CASE WHEN machine_status IN ('STOPPED','FAULT') THEN 1 END) AS idle_secs,
                COUNT(*) AS observed_secs,
                COUNT(DISTINCT timestamp) AS unique_secs,
                COUNT(CASE WHEN COALESCE(machine_status, '') NOT IN
                    ('NORMAL','STONE STUCK','NO RAW MATERIAL','STOPPED','FAULT')
                    THEN 1 END) AS unknown_secs,
                MIN(timestamp) AS first_seen, MAX(timestamp) AS last_seen,
                MAX(strftime('%s', timestamp) - strftime('%s', previous_timestamp)) AS max_gap_secs
            FROM samples
        """, (effective_start, end_timestamp))
        states = dict(await cur.fetchone() or {})
        cur = await _db.execute("""
            SELECT
                COALESCE(SUM(total_tonnes),0) AS total_tonnes,
                COALESCE(SUM(CASE WHEN quality_measured=1 THEN good_tonnes ELSE 0 END),0) AS good_tonnes,
                COALESCE(SUM(CASE WHEN quality_measured=0 OR good_tonnes IS NULL THEN 1 ELSE 0 END),0) AS quality_unknown_events,
                COUNT(*) AS event_count
            FROM production_events
            WHERE timestamp >= ? AND timestamp <= ?
        """, (effective_start, end_timestamp))
        production = dict(await cur.fetchone() or {})
        window_start = datetime.strptime(effective_start, "%Y-%m-%d %H:%M:%S")
        window_end = datetime.strptime(end_timestamp, "%Y-%m-%d %H:%M:%S")
        elapsed_secs = max(0.0, (window_end - window_start).total_seconds())
        state_complete = _state_window_is_complete(
            int(states["observed_secs"] or 0),
            int(states["unique_secs"] or 0),
            int(states["unknown_secs"] or 0),
            states["max_gap_secs"],
            states["first_seen"], states["last_seen"],
            window_start, window_end,
        )
        if state_complete and states["observed_secs"]:
            sample_scale = elapsed_secs / states["observed_secs"]
            for key in ("run_secs", "stuck_secs", "no_feed_secs", "idle_secs"):
                states[key] = float(states[key] or 0) * sample_scale
        shift_break_secs = PLANNED_BREAK_MINUTES_PER_SHIFT * 60.0
        planned_secs = max(
            0.0,
            elapsed_secs * (
                1 - shift_break_secs / (SHIFT_DURATION_MINUTES * 60.0)
            ),
        )
        production_available = int(production["event_count"] or 0) > 0
        quality_data_complete = (
            production_available
            and int(production["quality_unknown_events"] or 0) == 0
        )
        oee = calculate_oee(
            run_secs=float(states["run_secs"] or 0),
            planned_production_secs=planned_secs,
            total_tonnes=float(production["total_tonnes"] or 0),
            good_tonnes=float(production["good_tonnes"] or 0),
            ideal_tph=await get_ideal_crusher_tph(),
            quality_data_complete=(
                production_available
                and int(production["quality_unknown_events"] or 0) == 0
            ),
            production_data_available=production_available,
            availability_data_complete=state_complete,
            availability_observed_secs=sum(
                float(states[key] or 0)
                for key in ("run_secs", "stuck_secs", "no_feed_secs", "idle_secs")
            ),
        )
        return {
            **states, **production, "effective_start": effective_start,
            "state_data_complete": state_complete,
            "runtime_data_available": int(states.get("observed_secs", 0) or 0) > 0,
            "runtime_data_complete": state_complete,
            "availability_observed_secs": sum(
                float(states.get(key, 0) or 0)
                for key in ("run_secs", "stuck_secs", "no_feed_secs", "idle_secs")
            ),
            "production_data_available": production_available,
            "quality_data_complete": quality_data_complete,
            "planned_production_secs": planned_secs,
            **oee,
        }
    except Exception as e:
        log.error("get_shift_runtime_summary error: %s", e)
        return {}


async def get_period_summary(from_date: str, to_date: str) -> dict:
    """Aggregate machine-state and production-event data for a date range.

    jaw_states are sampled approximately once per second. The planned-time
    denominator is the configured calendar window less configured break
    allowance; missing telemetry therefore does not silently improve OEE.
    """
    try:
        from datetime import date, datetime, time as datetime_time
        start_date = date.fromisoformat(from_date)
        end_date = date.fromisoformat(to_date)
        if end_date < start_date:
            raise ValueError("to_date must be on or after from_date")
        days = (end_date - start_date).days + 1

        # Do not count future hours when analytics includes the current date.
        period_start = datetime.combine(start_date, datetime_time.min)
        requested_end = datetime.combine(end_date, datetime_time.max)
        period_end = min(requested_end, datetime.now()).replace(microsecond=0)
        elapsed_window_secs = max(0.0, (period_end - period_start).total_seconds())
        from_dt = period_start.strftime("%Y-%m-%d %H:%M:%S")
        to_dt = period_end.strftime("%Y-%m-%d %H:%M:%S")

        break_allowance_secs = max(0.0, PLANNED_BREAK_MINUTES_PER_SHIFT * 60.0)
        planned_secs = max(
            0.0,
            elapsed_window_secs
            * (1 - break_allowance_secs / (SHIFT_DURATION_MINUTES * 60.0)),
        )

        cur = await _db.execute("""
            WITH samples AS (
                SELECT timestamp, machine_status,
                       LAG(timestamp) OVER (ORDER BY timestamp) AS previous_timestamp
                FROM jaw_states
                WHERE timestamp >= ? AND timestamp <= ?
            )
            SELECT
                COUNT(CASE WHEN machine_status = 'NORMAL' THEN 1 END) AS run_secs,
                COUNT(CASE WHEN machine_status = 'STONE STUCK' THEN 1 END) AS stuck_secs,
                COUNT(CASE WHEN machine_status = 'NO RAW MATERIAL' THEN 1 END) AS no_feed_secs,
                COUNT(CASE WHEN machine_status IN ('STOPPED','FAULT') THEN 1 END) AS idle_secs,
                COUNT(*) AS observed_secs,
                COUNT(DISTINCT timestamp) AS unique_secs,
                COUNT(CASE WHEN COALESCE(machine_status, '') NOT IN
                    ('NORMAL','STONE STUCK','NO RAW MATERIAL','STOPPED','FAULT')
                    THEN 1 END) AS unknown_secs,
                MIN(CASE WHEN machine_status = 'NORMAL' THEN timestamp END) AS first_run_at,
                MIN(timestamp) AS first_seen,
                MAX(timestamp) AS last_seen,
                MAX(strftime('%s', timestamp) - strftime('%s', previous_timestamp)) AS max_gap_secs
            FROM samples
        """, (from_dt, to_dt))
        jaw = dict(await cur.fetchone() or {})

        cur = await _db.execute("""
            SELECT
                COALESCE(SUM(total_tonnes), 0) AS total_tonnes,
                COALESCE(SUM(CASE WHEN quality_measured=1 THEN good_tonnes ELSE 0 END), 0) AS good_tonnes,
                COUNT(*) AS event_count,
                SUM(CASE WHEN quality_measured=0 OR good_tonnes IS NULL THEN 1 ELSE 0 END) AS quality_unknown_events
            FROM production_events
            WHERE timestamp >= ? AND timestamp <= ?
        """, (from_dt, to_dt))
        production = dict(await cur.fetchone() or {})

        cur = await _db.execute("""
            SELECT COUNT(*) AS total_alerts FROM alerts
            WHERE timestamp >= ? AND timestamp <= ?
        """, (from_dt, to_dt))
        alert_row = await cur.fetchone()
        total_alerts = int(alert_row[0]) if alert_row else 0

        cur = await _db.execute("""
            SELECT MAX(vfd_hz) AS peak_vfd, AVG(vfd_hz) AS avg_vfd,
                   AVG(CASE WHEN machine_status = 'NORMAL' THEN vfd_hz END)
                       AS avg_running_vfd,
                   COUNT(CASE WHEN machine_status = 'NORMAL' THEN 1 END)
                       AS running_vfd_samples
            FROM vfd_logs
            WHERE timestamp >= ? AND timestamp <= ?
              AND machine_status != 'STOPPED'
        """, (from_dt, to_dt))
        vfd_row = dict(await cur.fetchone() or {})

        run_secs = int(jaw.get("run_secs", 0) or 0)
        stuck_secs = int(jaw.get("stuck_secs", 0) or 0)
        no_feed_secs = int(jaw.get("no_feed_secs", 0) or 0)
        idle_secs = int(jaw.get("idle_secs", 0) or 0)
        total_tonnes = float(production.get("total_tonnes", 0) or 0)
        good_tonnes = float(production.get("good_tonnes", 0) or 0)
        quality_unknown = int(production.get("quality_unknown_events", 0) or 0)
        ideal_tph = await get_ideal_crusher_tph()

        state_complete = _state_window_is_complete(
            int(jaw.get("observed_secs", 0) or 0),
            int(jaw.get("unique_secs", 0) or 0),
            int(jaw.get("unknown_secs", 0) or 0),
            jaw.get("max_gap_secs"),
            jaw.get("first_seen"), jaw.get("last_seen"),
            period_start, period_end,
        )
        if state_complete and jaw.get("observed_secs"):
            sample_scale = elapsed_window_secs / jaw["observed_secs"]
            run_secs *= sample_scale
            stuck_secs *= sample_scale
            no_feed_secs *= sample_scale
            idle_secs *= sample_scale

        oee = calculate_oee(
            run_secs=run_secs,
            planned_production_secs=planned_secs,
            total_tonnes=total_tonnes,
            good_tonnes=good_tonnes,
            ideal_tph=ideal_tph,
            quality_data_complete=quality_unknown == 0 and int(production.get("event_count", 0) or 0) > 0,
            production_data_available=int(production.get("event_count", 0) or 0) > 0,
            availability_data_complete=state_complete,
            availability_observed_secs=(
                run_secs + stuck_secs + no_feed_secs + idle_secs
            ),
        )

        event_count = int(production.get("event_count", 0) or 0)
        quality_data_complete = event_count > 0 and quality_unknown == 0
        return {
            "from_date": from_date, "to_date": to_date, "days": days,
            "period_start": from_dt, "period_end": to_dt,
            "calculation_mode": "live" if period_end.date() == datetime.now().date() else "completed",
            "shift_id": f"{from_date}:{to_date}",
            "calculated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "run_secs": run_secs, "stuck_secs": stuck_secs,
            "no_feed_secs": no_feed_secs, "idle_secs": idle_secs,
            "total_secs": int(jaw.get("observed_secs", 0) or 0),
            "observed_secs": int(jaw.get("observed_secs", 0) or 0),
            "state_data_complete": state_complete,
            "data_quality": oee["data_quality"],
            "availability_basis": oee["availability_basis"],
            "planned_production_secs": round(planned_secs, 2),
            "first_run_at": jaw.get("first_run_at"),
            "last_seen": jaw.get("last_seen"),
            "availability_pct": oee["availability_pct"],
            "availability_raw_pct": oee["availability_raw_pct"],
            "availability_status": oee["availability_status"],
            "performance_pct": oee["performance_pct"],
            "performance_raw_pct": oee["performance_raw_pct"],
            "performance_status": oee["performance_status"],
            "quality_pct": oee["quality_pct"],
            "quality_status": oee["quality_status"],
            "oee_pct": oee["oee_pct"],
            "overall_status": oee["overall_status"],
            "ideal_crusher_tph": ideal_tph,
            "theoretical_tonnage": oee["theoretical_tonnage"],
            "tonnage_actual": round(total_tonnes, 3) if event_count else None,
            "tonnage_good": (
                round(good_tonnes, 3) if quality_data_complete else None
            ),
            "quality_data_complete": quality_data_complete,
            "quality_unknown_events": quality_unknown,
            "production_event_count": event_count,
            "production_data_available": event_count > 0,
            "runtime_data_available": int(jaw.get("observed_secs", 0) or 0) > 0,
            "runtime_data_complete": state_complete,
            "availability_observed_secs": (
                run_secs + stuck_secs + no_feed_secs + idle_secs
            ),
            "total_alerts": total_alerts,
            "peak_vfd_hz": int(vfd_row.get("peak_vfd") or 0),
            "avg_vfd_hz": round(float(vfd_row.get("avg_vfd") or 0), 1),
            "avg_running_vfd_hz": (
                round(float(vfd_row["avg_running_vfd"]), 1)
                if vfd_row.get("avg_running_vfd") is not None else None
            ),
            "running_vfd_samples": int(vfd_row.get("running_vfd_samples") or 0),
        }
    except Exception as e:
        log.error("get_period_summary error: %s", e)
        return {}
