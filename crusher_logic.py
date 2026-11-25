"""
crusher_logic.py — Crusher State Machine + Timers + VFD + OEE
Device  : Raspberry Pi 4
Plant   : Kannan Blue Metals
"""

import time
import math
import threading
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional

from oee_calculator import calculate_oee

from config import (
    VFD_SPEEDS,
    PARTIAL_STUCK_TIME,
    EMPTY_NO_FEED_TIME,
    SHIFT_START_MINUTES,
    SHIFT_DURATION_MINUTES,
    IDEAL_CRUSHER_TPH,
    PLANNED_BREAK_MINUTES_PER_SHIFT,
)

log = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════
# ENUMS
# ═══════════════════════════════════════════════════════════

class MachineStatus(str, Enum):
    NORMAL          = "NORMAL"
    STONE_STUCK     = "STONE STUCK"
    NO_RAW_MATERIAL = "NO RAW MATERIAL"
    FAULT           = "FAULT"
    STOPPED         = "STOPPED"


class AlertLevel(str, Enum):
    INFO     = "info"
    WARNING  = "warning"
    CRITICAL = "critical"


# ═══════════════════════════════════════════════════════════
# DATA CLASSES
# ═══════════════════════════════════════════════════════════

@dataclass
class Alert:
    id        : str
    level     : AlertLevel
    message   : str
    timestamp : datetime = field(default_factory=datetime.now)
    resolved  : bool     = False

    def to_dict(self):
        return {
            "id"        : self.id,
            "level"     : self.level.value,
            "message"   : self.message,
            "timestamp" : self.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            "resolved"  : self.resolved,
        }


@dataclass
class ShiftInfo:
    shift_type  : str
    start_time  : datetime

    @property
    def elapsed_minutes(self) -> float:
        return (datetime.now() - self.start_time).total_seconds() / 60

    def to_dict(self):
        return {
            "shift"           : self.shift_type,
            "start"           : self.start_time.strftime("%H:%M"),
            "elapsed_minutes" : round(self.elapsed_minutes, 1),
        }


# ═══════════════════════════════════════════════════════════
# ELAPSED TIMER
# ═══════════════════════════════════════════════════════════

class ElapsedTimer:
    """Accumulated timer — start/stop/reset"""

    def __init__(self, name: str):
        self.name     = name
        self._total   = 0.0
        self._start   = None
        self._running = False

    def start(self):
        if not self._running:
            self._start   = time.time()
            self._running = True

    def stop(self):
        if self._running:
            self._total  += time.time() - self._start
            self._running = False

    def reset(self):
        self._total   = 0.0
        self._start   = None
        self._running = False

    @property
    def seconds(self) -> float:
        if self._running:
            return self._total + (time.time() - self._start)
        return self._total

    @property
    def minutes(self) -> float:
        return self.seconds / 60.0

    @property
    def hms(self) -> str:
        s   = int(self.seconds)
        h   = s // 3600
        m   = (s % 3600) // 60
        sec = s % 60
        return f"{h:02d}:{m:02d}:{sec:02d}"


# ═══════════════════════════════════════════════════════════
# CRUSHER LOGIC — MAIN CLASS
# ═══════════════════════════════════════════════════════════

class CrusherLogic:
    """
    Core crusher brain.

    Call update(label, conf) every frame from camera.py.
    Call get_state() to get full state dict for WebSocket/API.
    """

    def __init__(self):
        self._lock = threading.Lock()

        # ── Jaw / Machine state ────────────────────────────────
        self.jaw_label      : str            = "unknown"
        self.jaw_conf       : float          = 0.0
        self.machine_status : MachineStatus  = MachineStatus.STOPPED
        self.prev_status    : MachineStatus  = MachineStatus.STOPPED
        self.status_since   : datetime       = datetime.now()

        # ── Session start / last activity (for daily report) ───
        self.session_start  : datetime       = datetime.now()
        self.last_active    : datetime       = datetime.now()
        self.first_run_at   : Optional[datetime] = None  # first NORMAL status today

        # ── VFD ────────────────────────────────────────────────
        self.target_vfd_rpm  : int   = 0      # RPM to send to VFD controller

        # ── Partial / Empty timers ─────────────────────────────
        self._partial_start : Optional[float] = None
        self._empty_start   : Optional[float] = None

        # ── Shift-change detection cache (checked every 30 s) ──
        self._last_shift_check : float = 0.0

        # ── Auto-saved shift report, picked up by the DB background task ──
        self._pending_shift_snapshot : Optional[dict] = None

        # Shift is detected before timers so elapsed shift time is anchored to
        # the configured shift boundary, not application startup.
        self.shift = self._detect_shift()
        self._state_data_complete = (
            0 <= (datetime.now() - self.shift.start_time).total_seconds() <= 5
        )

        # ── Shift timers (accumulated) ─────────────────────────
        self.timer_run      = ElapsedTimer("run")
        self.timer_idle     = ElapsedTimer("idle")
        self.timer_stuck    = ElapsedTimer("stuck")
        self.timer_no_feed  = ElapsedTimer("no_feed")
        self.timer_shift    = ElapsedTimer("shift")
        self.timer_shift._total = max(
            0.0, (datetime.now() - self.shift.start_time).total_seconds()
        )
        self.timer_shift.start()

        # ── OEE production counters ────────────────────────────
        self.frame_count        : int   = 0
        self.frames_running     : int   = 0
        self.frames_stuck       : int   = 0
        self.frames_no_feed     : int   = 0
        self.tonnage_actual     : float = 0.0
        self.tonnage_good       : float = 0.0
        self.production_event_count: int = 0
        self.quality_unknown_events: int = 0
        self.ideal_crusher_tph = IDEAL_CRUSHER_TPH

        # ── Alerts ─────────────────────────────────────────────
        self.alerts         : list[Alert] = []
        self._alert_ids     : set         = set()

        # ── State history (last 100) ───────────────────────────
        self.history        : list[dict]  = []

        log.info("CrusherLogic initialized.")

    # ═══════════════════════════════════════════════════════
    # PUBLIC — Called every frame from camera.py
    # ═══════════════════════════════════════════════════════

    def update(self, label: str, conf: float):
        """
        Main entry point. Call once per YOLO inference frame.

        label : e.g. "jaw filled", "jaw partially filled", "jaw empty"
        conf  : confidence 0.0–1.0
        """
        with self._lock:
            self.jaw_label  = label
            self.jaw_conf   = conf
            self.frame_count += 1
            self.last_active = datetime.now()

            now = time.time()

            # ── VFD target speed ──────────────────────────────
            self.target_vfd_rpm = VFD_SPEEDS.get(label, 0)

            # ── Timer logic (your original logic, production-safe) ──
            if label == "jaw partially filled":
                if self._partial_start is None:
                    self._partial_start = now
                self._empty_start = None

            elif label == "jaw empty":
                if self._empty_start is None:
                    self._empty_start = now
                self._partial_start = None

            elif label == "jaw filled":
                self._partial_start = None
                self._empty_start   = None

            else:
                # Unknown label — reset both
                self._partial_start = None
                self._empty_start   = None

            # ── Elapsed durations ─────────────────────────────
            partial_secs = int(now - self._partial_start) if self._partial_start else 0
            empty_secs   = int(now - self._empty_start)   if self._empty_start   else 0

            # ── Status evaluation ─────────────────────────────
            prev = self.machine_status

            if partial_secs >= PARTIAL_STUCK_TIME:
                self.machine_status = MachineStatus.STONE_STUCK
            elif empty_secs >= EMPTY_NO_FEED_TIME:
                self.machine_status = MachineStatus.NO_RAW_MATERIAL
            elif label in VFD_SPEEDS:
                self.machine_status = MachineStatus.NORMAL
            else:
                self.machine_status = MachineStatus.STOPPED

            # ── State change tracking ─────────────────────────
            if self.machine_status != prev:
                self.prev_status  = prev
                self.status_since = datetime.now()
                self._add_history(prev.value, self.machine_status.value)
                log.info(
                    f"Status change: {prev.value} → {self.machine_status.value}"
                )

            # ── Accumulated shift timers ──────────────────────
            if self.machine_status == MachineStatus.NORMAL:
                # Record first time machine ever went NORMAL this session
                if self.first_run_at is None:
                    self.first_run_at = datetime.now()
                self.timer_run.start()
                self.timer_stuck.stop()
                self.timer_no_feed.stop()
                self.timer_idle.stop()
                self.frames_running += 1
            elif self.machine_status == MachineStatus.STONE_STUCK:
                self.timer_stuck.start()
                self.timer_run.stop()
                self.timer_no_feed.stop()
                self.timer_idle.stop()
                self.frames_stuck += 1
            elif self.machine_status == MachineStatus.NO_RAW_MATERIAL:
                self.timer_no_feed.start()
                self.timer_run.stop()
                self.timer_stuck.stop()
                self.timer_idle.stop()
                self.frames_no_feed += 1
            else:
                self.timer_idle.start()
                self.timer_run.stop()
                self.timer_stuck.stop()
                self.timer_no_feed.stop()

            # ── Alerts ────────────────────────────────────────
            if self.machine_status == MachineStatus.STONE_STUCK:
                self._raise_alert(
                    "stone_stuck",
                    AlertLevel.CRITICAL,
                    f"Stone stuck — jaw partially filled for {partial_secs}s"
                )
            elif self.machine_status == MachineStatus.NO_RAW_MATERIAL:
                self._raise_alert(
                    "no_raw_material",
                    AlertLevel.WARNING,
                    f"No raw material — jaw empty for {empty_secs}s"
                )
            else:
                self._resolve_alert("stone_stuck")
                self._resolve_alert("no_raw_material")

            # ── Shift check (throttled to once every 30 s) ───────
            if now - self._last_shift_check >= 30:
                self._last_shift_check = now
                new_shift = self._detect_shift()
                if new_shift.start_time != self.shift.start_time:
                    log.info(
                        "Shift change: %s → %s",
                        self.shift.shift_type, new_shift.shift_type,
                    )
                    # Snapshot the outgoing shift's state so the DB background
                    # task can persist it to shift_reports before it's lost.
                    self._pending_shift_snapshot = self._snapshot_locked()
                    self.shift = new_shift
                    self._reset_shift_timers()
                    self.timer_shift._total = max(
                        0.0, (datetime.now() - new_shift.start_time).total_seconds()
                    )
                    self.tonnage_actual = 0.0
                    self.tonnage_good = 0.0
                    self.production_event_count = 0
                    self.quality_unknown_events = 0
                    self._state_data_complete = (
                        0 <= (datetime.now() - new_shift.start_time).total_seconds() <= 5
                    )

            # ── Per-frame debug log (use DEBUG level to avoid log bloat) ─
            log.debug(
                f"Label: {label} | Conf: {conf:.2f} | "
                f"VFD: {self.target_vfd_rpm} RPM | "
                f"Status: {self.machine_status.value} | "
                f"partial_secs: {partial_secs} | empty_secs: {empty_secs}"
            )

    def restore_shift_metrics(self, summary: dict):
        """Restore accumulated shift counters from persisted one-second samples."""
        with self._lock:
            effective_start = summary.get("effective_start")
            if effective_start:
                try:
                    reset_dt = datetime.strptime(effective_start, "%Y-%m-%d %H:%M:%S")
                    self.shift = ShiftInfo(self.shift.shift_type, reset_dt)
                    self.timer_shift.reset()
                    self.timer_shift._total = max(0.0, (datetime.now() - reset_dt).total_seconds())
                    self.timer_shift.start()
                except ValueError:
                    log.warning("Could not parse restored shift baseline: %s", effective_start)
            self.timer_run._total = float(summary.get("run_secs", 0) or 0)
            self.timer_stuck._total = float(summary.get("stuck_secs", 0) or 0)
            self.timer_no_feed._total = float(summary.get("no_feed_secs", 0) or 0)
            self.timer_idle._total = float(summary.get("idle_secs", 0) or 0)
            self.tonnage_actual = float(summary.get("total_tonnes", 0) or 0)
            self.tonnage_good = float(summary.get("good_tonnes", 0) or 0)
            self.production_event_count = int(summary.get("event_count", 0) or 0)
            self.quality_unknown_events = int(summary.get("quality_unknown_events", 0) or 0)
            self._state_data_complete = bool(summary.get("state_data_complete", False))
            log.info(
                "Restored shift OEE data: run=%ss stuck=%ss no_feed=%ss total=%.3ft good=%.3ft",
                self.timer_run._total, self.timer_stuck._total,
                self.timer_no_feed._total, self.tonnage_actual, self.tonnage_good,
            )

    def restore_production_metrics(self, summary: dict):
        """Refresh production counters without changing machine timers."""
        with self._lock:
            self.tonnage_actual = float(summary.get("total_tonnes", 0) or 0)
            self.tonnage_good = float(summary.get("good_tonnes", 0) or 0)
            self.production_event_count = int(summary.get("event_count", 0) or 0)
            self.quality_unknown_events = int(
                summary.get("quality_unknown_events", 0) or 0
            )

    def update_tonnage(self, tonnes: float, good_tonnes: Optional[float] = None):
        """Add a measured production increment.

        `tonnes` is total processed output for this event. `good_tonnes` must
        come from a quality measurement/grade decision; it is never inferred
        from the camera's jaw-fill classification.
        """
        tonnes = float(tonnes)
        if not math.isfinite(tonnes) or tonnes < 0:
            raise ValueError("tonnes must be a finite, non-negative number")
        if good_tonnes is not None:
            good_tonnes = float(good_tonnes)
            if not math.isfinite(good_tonnes) or good_tonnes < 0 or good_tonnes > tonnes:
                raise ValueError("good_tonnes must be between 0 and total tonnes")
        with self._lock:
            self.tonnage_actual += tonnes
            self.production_event_count += 1
            if good_tonnes is None:
                self.quality_unknown_events += 1
            else:
                self.tonnage_good += good_tonnes

    def set_ideal_crusher_tph(self, ideal_tph: float):
        ideal_tph = float(ideal_tph)
        if not math.isfinite(ideal_tph) or ideal_tph < 0:
            raise ValueError("ideal_tph must be a finite, non-negative number")
        with self._lock:
            self.ideal_crusher_tph = ideal_tph

    # ═══════════════════════════════════════════════════════
    # PUBLIC — State output
    # ═══════════════════════════════════════════════════════

    def get_state(self) -> dict:
        """Full state dict — sent via WebSocket each frame"""
        with self._lock:
            run_secs = self.timer_run.seconds
            shift_secs = self.timer_shift.seconds
            # Prorate configured breaks over the selected shift duration.
            # For exact break accounting, integrate actual scheduled break windows.
            break_allowance = max(0.0, PLANNED_BREAK_MINUTES_PER_SHIFT * 60.0)
            planned_break_secs = min(
                break_allowance,
                shift_secs * break_allowance / (SHIFT_DURATION_MINUTES * 60.0),
            )
            planned_secs = max(0.0, shift_secs - planned_break_secs)
            oee = calculate_oee(
                run_secs=run_secs,
                planned_production_secs=planned_secs,
                total_tonnes=self.tonnage_actual,
                good_tonnes=self.tonnage_good,
                ideal_tph=self.ideal_crusher_tph,
                quality_data_complete=(
                    self.production_event_count > 0
                    and self.quality_unknown_events == 0
                ),
                production_data_available=self.production_event_count > 0,
                availability_data_complete=self._state_data_complete,
            )

            return {
                # Jaw & detection
                "jaw_label"       : self.jaw_label,
                "jaw_conf"        : round(self.jaw_conf, 3),

                # Machine status
                "machine_status"  : self.machine_status.value,
                "status_since"    : self.status_since.strftime("%H:%M:%S"),

                # VFD
                "target_vfd_rpm"   : self.target_vfd_rpm,

                # Timers
                "timer_run"       : self.timer_run.hms,
                "timer_stuck"     : self.timer_stuck.hms,
                "timer_no_feed"   : self.timer_no_feed.hms,
                "timer_idle"      : self.timer_idle.hms,
                "timer_shift"     : self.timer_shift.hms,

                # OEE
                "availability_pct": oee["availability_pct"],
                "availability_raw_pct": oee["availability_raw_pct"],
                "performance_pct": oee["performance_pct"],
                "performance_raw_pct": oee["performance_raw_pct"],
                "quality_pct": oee["quality_pct"],
                "oee_pct": oee["oee_pct"],
                "ideal_crusher_tph": max(0.0, float(self.ideal_crusher_tph)),
                "planned_production_secs": round(planned_secs, 2),
                "theoretical_tonnage": oee["theoretical_tonnage"],
                "tonnage_good": round(self.tonnage_good, 3),
                "quality_data_complete": (
                    self.production_event_count > 0
                    and self.quality_unknown_events == 0
                ),
                "production_event_count": self.production_event_count,
                "data_quality": oee["data_quality"],
                "calculation_mode": "live",
                "shift_id": self.shift.start_time.strftime("%Y-%m-%dT%H:%M:%S"),
                "quality_unknown_events": self.quality_unknown_events,
                "frames_running"  : self.frames_running,
                "frames_stuck"    : self.frames_stuck,
                "frames_no_feed"  : self.frames_no_feed,
                "frame_count"     : self.frame_count,
                "tonnage_actual"  : round(self.tonnage_actual, 2),

                # Alerts
                "active_alerts"   : [
                    a.to_dict() for a in self.alerts if not a.resolved
                ],
                "alert_count"     : sum(1 for a in self.alerts if not a.resolved),

                # Partial / empty elapsed durations (seconds)
                "partial_secs"    : int(time.time() - self._partial_start) if self._partial_start else 0,
                "empty_secs"      : int(time.time() - self._empty_start)   if self._empty_start   else 0,

                # Model session (for daily report)
                "session_start"   : self.session_start.strftime("%Y-%m-%d %H:%M:%S"),
                "last_active"     : self.last_active.strftime("%Y-%m-%d %H:%M:%S"),
                "first_run_at"    : self.first_run_at.strftime("%Y-%m-%d %H:%M:%S") if self.first_run_at else None,

                # Shift
                "shift"           : self.shift.to_dict(),
            }

    def take_pending_shift_snapshot(self) -> Optional[dict]:
        """Atomically consume an automatically generated outgoing-shift snapshot."""
        with self._lock:
            snapshot = self._pending_shift_snapshot
            self._pending_shift_snapshot = None
            return snapshot

    def get_history(self) -> list:
        with self._lock:
            return list(self.history)

    def reset_shift(self):
        with self._lock:
            self._reset_shift_timers()
            # Manual reset starts a fresh OEE accumulation window within the same shift.
            self.shift = ShiftInfo(self.shift.shift_type, datetime.now())
            self.tonnage_actual = 0.0
            self.tonnage_good = 0.0
            self.production_event_count = 0
            self.quality_unknown_events = 0
            self.first_run_at   = None   # reset production start for new shift
            log.info("Shift reset by user.")

    # ═══════════════════════════════════════════════════════
    # PRIVATE HELPERS
    # ═══════════════════════════════════════════════════════

    def _snapshot_locked(self) -> dict:
        """Build a compact shift snapshot while the caller holds _lock."""
        run_secs = self.timer_run.seconds
        shift_secs = self.timer_shift.seconds
        break_allowance = max(0.0, PLANNED_BREAK_MINUTES_PER_SHIFT * 60.0)
        planned_break_secs = min(
            break_allowance,
            shift_secs * break_allowance / (SHIFT_DURATION_MINUTES * 60.0),
        )
        planned_secs = max(0.0, shift_secs - planned_break_secs)
        oee = calculate_oee(
            run_secs=run_secs,
            planned_production_secs=planned_secs,
            total_tonnes=self.tonnage_actual,
            good_tonnes=self.tonnage_good,
            ideal_tph=self.ideal_crusher_tph,
            quality_data_complete=(
                self.production_event_count > 0
                and self.quality_unknown_events == 0
            ),
            production_data_available=self.production_event_count > 0,
            availability_data_complete=self._state_data_complete,
        )
        return {
            "shift": self.shift.to_dict(),
            "timer_run": self.timer_run.hms,
            "timer_stuck": self.timer_stuck.hms,
            "timer_no_feed": self.timer_no_feed.hms,
            "timer_idle": self.timer_idle.hms,
            "timer_shift": self.timer_shift.hms,
            "availability_pct": oee["availability_pct"],
            "performance_pct": oee["performance_pct"],
            "quality_pct": oee["quality_pct"],
            "oee_pct": oee["oee_pct"],
            "first_run_at": self.first_run_at.strftime("%Y-%m-%d %H:%M:%S") if self.first_run_at else None,
            "tonnage_actual": round(self.tonnage_actual, 3),
            "tonnage_good": round(self.tonnage_good, 3),
            "alert_count": sum(1 for a in self.alerts if not a.resolved),
        }

    def _detect_shift(self, now: Optional[datetime] = None) -> ShiftInfo:
        now = now or datetime.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        candidates = [
            midnight + timedelta(days=day_offset, minutes=start_minute)
            for day_offset in (-1, 0)
            for start_minute in SHIFT_START_MINUTES
        ]
        start = max(candidate for candidate in candidates if candidate <= now)
        index = SHIFT_START_MINUTES.index(start.hour * 60 + start.minute)
        names = ("day", "evening", "night")
        shift_name = names[index] if len(SHIFT_START_MINUTES) == 3 else f"shift_{index + 1}"
        if (now - start).total_seconds() >= SHIFT_DURATION_MINUTES * 60:
            raise RuntimeError("Configured shift starts do not cover the current time")
        return ShiftInfo(shift_type=shift_name, start_time=start)

    def _reset_shift_timers(self):
        for t in [
            self.timer_run, self.timer_idle,
            self.timer_stuck, self.timer_no_feed, self.timer_shift
        ]:
            t.reset()
        self.timer_shift.start()
        self.frames_running = 0
        self.frames_stuck   = 0
        self.frames_no_feed = 0

    def _raise_alert(self, alert_id: str, level: AlertLevel, message: str):
        if alert_id not in self._alert_ids:
            alert = Alert(id=alert_id, level=level, message=message)
            self.alerts.append(alert)
            self._alert_ids.add(alert_id)
            log.warning(f"ALERT [{level.value}]: {message}")

    def _resolve_alert(self, alert_id: str):
        if alert_id in self._alert_ids:
            for a in self.alerts:
                if a.id == alert_id and not a.resolved:
                    a.resolved = True
            self._alert_ids.discard(alert_id)
            # Prune resolved alerts — keep list bounded to avoid memory leak
            if len(self.alerts) > 200:
                self.alerts = self.alerts[-200:]

    def _add_history(self, from_status: str, to_status: str):
        entry = {
            "from"     : from_status,
            "to"       : to_status,
            "at"       : datetime.now().strftime("%H:%M:%S"),
            "jaw"      : self.jaw_label,
            "vfd_hz"   : self.target_vfd_rpm,
        }
        self.history.append(entry)
        if len(self.history) > 100:
            self.history = self.history[-100:]


# Global singleton
crusher_logic = CrusherLogic()
