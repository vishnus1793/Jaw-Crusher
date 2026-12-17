"""Keeps the latest machine state, adds up runtime/production, raises alerts, stores history.

All methods take `now` (seconds since 1970) so that they can be tested without waiting.
"""
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

import config

STALE = {"plc": 15, "ai": 15, "camera": 15}  # seconds without data before "offline"
MAX_STEP = 10  # a longer gap (server or PLC down) is not counted as run or down time
MAX_TPH = 2000  # a faster totalizer jump is treated as a bad reading
FEEDER_STATES = {"EMPTY", "PARTIALLY FULL", "FULL", "BIG ROCK", "BLOCKED"}
DEFAULT_SETTINGS = {"amps_limit": 180, "hz_min": 25, "hz_max": 50, "hz_target": 37, "target_tonnes": 1200}

SCHEMA = """
CREATE TABLE IF NOT EXISTS hourly(day TEXT, hour INTEGER, tonnes REAL DEFAULT 0, run_s REAL DEFAULT 0,
  down_s REAL DEFAULT 0, PRIMARY KEY(day, hour));
CREATE TABLE IF NOT EXISTS daily(day TEXT PRIMARY KEY, stops INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reasons(day TEXT, reason TEXT, seconds REAL DEFAULT 0, PRIMARY KEY(day, reason));
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, ts REAL, day TEXT, name TEXT, type TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value REAL);
"""


class Engine:
    def __init__(self, db_path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.plc = {}
        self.ai = {}
        self.frame = None
        self.frame_seq = 0
        self.seen = {"plc": 0, "ai": 0, "camera": 0}
        self.was_online = {"plc": False, "camera": False}
        self.last_tick = None
        self.since = None
        self.was_running = None
        self.stop_reason = "Other"
        self.feeder_since = {}
        self.over_current = False

    # ---- small helpers -------------------------------------------------------
    def _get(self, key, default=None):
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return default if row is None else row[0]

    def _set(self, key, value):
        self.db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def settings(self):
        with self.lock:
            return {key: self._get(f"set:{key}", default) for key, default in DEFAULT_SETTINGS.items()}

    def save_settings(self, values):
        with self.lock:
            for key, value in values.items():
                self._set(f"set:{key}", value)
            self.db.commit()

    def online(self, name, now):
        return now - self.seen[name] <= STALE[name]

    def alert(self, name, kind, now):
        """Adds an alert, but not the same one again within a minute."""
        recent = self.db.execute("SELECT 1 FROM alerts WHERE name=? AND ts>?", (name, now - 60)).fetchone()
        if not recent:
            day = datetime.fromtimestamp(now, config.TZ).date().isoformat()
            self.db.execute("INSERT INTO alerts(ts, day, name, type) VALUES(?,?,?,?)", (now, day, name, kind))

    # ---- incoming data -------------------------------------------------------
    def update_plc(self, data, now=None):
        now = now or time.time()
        with self.lock:
            self.plc = data
            self.seen["plc"] = now

    def update_ai(self, feeder, confidence, detections, now=None):
        now = now or time.time()
        with self.lock:
            previous = self.ai.get("feeder") if self.online("ai", now) else None
            self.ai = {"feeder": feeder, "confidence": confidence, "detections": detections}
            self.seen["ai"] = now
            if feeder != previous:
                self.feeder_since = {feeder: now}
                if feeder == "BIG ROCK":
                    self.alert("Big rock at jaw mouth", "Alarm", now)
                elif feeder == "BLOCKED":
                    self.alert("Jaw blocked (bridging)", "Alarm", now)
                elif feeder == "FULL":
                    self.alert("Jaw nearly full", "Warning", now)
            if any(d["label"].lower() == "metal" for d in detections):
                self.alert("Metal detected", "Alarm", now)
            self.db.commit()

    def update_frame(self, jpeg, now=None):
        with self.lock:
            self.frame = jpeg
            self.frame_seq += 1
            self.seen["camera"] = now or time.time()

    # ---- regular processing --------------------------------------------------
    def tick(self, now=None):
        now = now or time.time()
        with self.lock:
            step = 0 if self.last_tick is None else min(max(now - self.last_tick, 0), MAX_STEP)
            self.last_tick = now
            self._connection_alerts(now)
            if self.online("plc", now):
                self._count(step, now)
            else:
                self.was_running = None
                self.since = None
            self.db.commit()

    def _connection_alerts(self, now):
        for name, label in (("plc", "PLC"), ("camera", "Camera")):
            online = self.online(name, now)
            if self.was_online[name] and not online:
                self.alert(f"{label} connection lost", "Alarm", now)
            elif online and not self.was_online[name] and self._get(f"lost:{name}", 0):
                self.alert(f"{label} connected again", "Warning", now)
            if self.was_online[name] != online:
                self._set(f"lost:{name}", 0 if online else 1)
            self.was_online[name] = online

    def _count(self, step, now):
        local = datetime.fromtimestamp(now, config.TZ)
        day, hour = local.date().isoformat(), local.hour
        running = bool(self.plc.get("running"))

        tonnes = 0.0
        total = self.plc.get("tonnes_total")
        if total is not None:
            last = self._get("last_total")
            last_at = self._get("last_total_at", now)
            if last is not None:
                delta = total - last
                if 0 < delta <= MAX_TPH * max(now - last_at, 1) / 3600 + 5:
                    tonnes = delta
            self._set("last_total", total)
            self._set("last_total_at", now)

        in_shift = config.SHIFT_START <= hour < config.SHIFT_END
        run_s = step if running else 0
        down_s = step if not running and in_shift else 0
        self.db.execute(
            "INSERT INTO hourly VALUES(?,?,?,?,?) ON CONFLICT(day, hour) DO UPDATE SET "
            "tonnes=tonnes+excluded.tonnes, run_s=run_s+excluded.run_s, down_s=down_s+excluded.down_s",
            (day, hour, tonnes, run_s, down_s))
        self.db.execute("INSERT OR IGNORE INTO daily(day) VALUES(?)", (day,))

        if running != self.was_running:
            self.since = now
            if self.was_running is True:
                self.db.execute("UPDATE daily SET stops=stops+1 WHERE day=?", (day,))
                self.stop_reason = self._reason(now)
        self.was_running = running
        if down_s:
            self.db.execute(
                "INSERT INTO reasons VALUES(?,?,?) ON CONFLICT(day, reason) DO UPDATE SET seconds=seconds+excluded.seconds",
                (day, self.stop_reason, down_s))

        limit = self.settings()["amps_limit"]
        over = (self.plc.get("amps") or 0) > limit
        if over and not self.over_current:
            self.alert("Motor current high", "Warning", now)
        self.over_current = over

        empty_since = self.feeder_since.get("EMPTY")
        if running and self.online("ai", now) and empty_since and now - empty_since >= 180:
            self.alert("No feed for 3 min", "Warning", now)
            self.feeder_since["EMPTY"] = now

    def _reason(self, now):
        feeder = self.ai.get("feeder") if self.online("ai", now) else None
        if feeder in ("BIG ROCK", "BLOCKED"):
            return "Big rock / blocked"
        if feeder == "EMPTY":
            return "No feed"
        if (self.plc.get("amps") or 0) > self.settings()["amps_limit"]:
            return "Electrical"
        return "Other"

    # ---- data for the app ----------------------------------------------------
    def _reason_shares(self, start, end):
        rows = self.db.execute(
            "SELECT reason, SUM(seconds) FROM reasons WHERE day BETWEEN ? AND ? GROUP BY reason ORDER BY 2 DESC",
            (start, end)).fetchall()
        total = sum(seconds for _, seconds in rows)
        return [[reason, round(seconds * 100 / total)] for reason, seconds in rows] if total else []

    def _alert_rows(self, day):
        rows = self.db.execute(
            "SELECT id, ts, name, type FROM alerts WHERE day=? ORDER BY ts DESC, id DESC LIMIT 200", (day,))
        return [{"id": i, "time": datetime.fromtimestamp(ts, config.TZ).strftime("%H:%M"), "name": name, "type": kind}
                for i, ts, name, kind in rows]

    def snapshot(self, now=None):
        now = now or time.time()
        with self.lock:
            local = datetime.fromtimestamp(now, config.TZ)
            day = local.date().isoformat()
            plc_ok, ai_ok = self.online("plc", now), self.online("ai", now)
            plc, ai = (self.plc if plc_ok else {}), (self.ai if ai_ok else {})
            tonnes, run_s, down_s = self.db.execute(
                "SELECT COALESCE(SUM(tonnes),0), COALESCE(SUM(run_s),0), COALESCE(SUM(down_s),0) FROM hourly WHERE day=?",
                (day,)).fetchone()
            stops = self.db.execute("SELECT stops FROM daily WHERE day=?", (day,)).fetchone()
            first = self.db.execute("SELECT MIN(day) FROM daily").fetchone()[0]
            settings = self.settings()
            clock = lambda ts: datetime.fromtimestamp(ts, config.TZ).strftime("%H:%M")
            span = lambda s: f"{int(s // 3600)}:{int(s % 3600 // 60):02d}"
            return {
                "machine": {"plant": config.PLANT, "name": config.MACHINE},
                "simulated": config.SOURCE == "sim",
                "today": day,
                "firstDay": first or day,
                "online": {"plc": plc_ok, "ai": ai_ok, "camera": self.online("camera", now)},
                "live": {
                    "running": plc.get("running"),
                    "since": clock(self.since) if plc_ok and self.since else "--:--",
                    "updated": clock(self.seen["plc"]) if self.seen["plc"] else "--:--",
                    "hz": plc.get("hz"),
                    "amps": plc.get("amps"),
                    "mode": plc.get("mode"),
                    "feeder": ai.get("feeder"),
                    "confidence": ai.get("confidence"),
                    "detections": ai.get("detections", []),
                    "hzTarget": settings["hz_target"],
                    "hzMin": settings["hz_min"],
                    "hzMax": settings["hz_max"],
                    "ampsLimit": settings["amps_limit"],
                    "target": settings["target_tonnes"],
                    "tonnes": round(tonnes),
                    "tph": round(tonnes * 3600 / run_s) if run_s >= 300 else None,
                    "runtime": span(run_s),
                    "downtime": span(down_s),
                    "stops": stops[0] if stops else 0,
                },
                "alerts": self._alert_rows(day),
                "reasons": self._reason_shares(day, day),
            }

    def report(self, mode, start, end):
        """start and end are dates; a Day report has one row per hour, others one row per day."""
        with self.lock:
            a, b = start.isoformat(), end.isoformat()
            target = self.settings()["target_tonnes"]
            if mode == "Day":
                per_hour = round(target / max(config.SHIFT_END - config.SHIFT_START, 1))
                rows = [{"key": f"{h:02d}:00", "tonnes": round(t), "down": round(d / 3600, 1), "target": per_hour}
                        for h, t, d in self.db.execute(
                            "SELECT hour, tonnes, down_s FROM hourly WHERE day=? AND (tonnes>0 OR run_s>0 OR down_s>0) "
                            "ORDER BY hour", (a,))]
            else:
                rows = [{"key": day, "tonnes": round(t), "down": round(d / 3600, 1), "target": target}
                        for day, t, d in self.db.execute(
                            "SELECT day, SUM(tonnes), SUM(down_s) FROM hourly WHERE day BETWEEN ? AND ? "
                            "GROUP BY day ORDER BY day", (a, b))]
            tonnes, run_s, down_s = self.db.execute(
                "SELECT COALESCE(SUM(tonnes),0), COALESCE(SUM(run_s),0), COALESCE(SUM(down_s),0) "
                "FROM hourly WHERE day BETWEEN ? AND ?", (a, b)).fetchone()
            return {
                "rows": rows,
                "totals": {"tonnes": round(tonnes), "run": round(run_s / 3600, 1), "down": round(down_s / 3600, 1)},
                "reasons": self._reason_shares(a, b),
            }


def parse_range(start, end):
    """Validates a report date range. Raises ValueError."""
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if a > b or b - a > timedelta(days=400):
        raise ValueError("bad range")
    return a, b
