"""
tests/test_database.py
Integration tests for database.py using an in-memory SQLite DB.
No file system side effects — safe to run anywhere.
"""

import asyncio
from datetime import datetime, timedelta
import pytest
import database


# ── Async test helper ─────────────────────────────────────────────────────

@pytest.fixture
def event_loop():
    """Create a new event loop for each test."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
async def db(tmp_path, monkeypatch):
    """
    Set up a fresh in-memory database for each test.
    Monkeypatches DB_PATH to a temp file so init_db() uses it.
    """
    db_file = str(tmp_path / "test_crusher.db")
    monkeypatch.setattr("database.DB_PATH", db_file)
    monkeypatch.setattr("config.DB_PATH", db_file)

    await database.init_db()
    yield database._db
    await database.close_db()


# ── init_db tests ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_init_db_creates_tables(db):
    """All application tables must exist after init_db."""
    tables = [
        "jaw_states", "alerts", "oee_history", "vfd_logs",
        "shift_reports", "audit_logs", "app_settings",
    ]
    for table in tables:
        cur = await db.execute(
            f"SELECT name FROM sqlite_master WHERE type='table' AND name='{table}'"
        )
        row = await cur.fetchone()
        assert row is not None, f"Table '{table}' not created"


@pytest.mark.asyncio
async def test_init_db_wal_mode(db):
    cur = await db.execute("PRAGMA journal_mode")
    row = await cur.fetchone()
    assert row[0] == "wal"


# ── save_jaw_state tests ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_jaw_state_inserts_row(db):
    await database.save_jaw_state("jaw filled", 0.95, "NORMAL", 20, 0, 0)
    cur = await db.execute("SELECT COUNT(*) FROM jaw_states")
    row = await cur.fetchone()
    assert row[0] == 1


@pytest.mark.asyncio
async def test_zero_tonnage_is_persisted_as_a_measured_production_event(db):
    await database.save_production_event(0, 0)
    cur = await db.execute(
        "SELECT total_tonnes, good_tonnes, quality_measured FROM production_events"
    )
    row = await cur.fetchone()
    assert tuple(row) == (0, 0, 1)


@pytest.mark.asyncio
async def test_empty_period_does_not_report_partial_availability(db):
    today = datetime.now().date().isoformat()
    summary = await database.get_period_summary(today, today)
    assert summary["availability_pct"] is None
    assert summary["state_data_complete"] is False
    assert summary["tonnage_actual"] is None
    assert summary["performance_status"] == "Production data unavailable"
    assert summary["quality_status"] == "Production data unavailable"
    assert summary["overall_status"] == "Insufficient data"
    assert "Machine-state telemetry is incomplete for this period." in summary["data_quality"]["warnings"]


@pytest.mark.asyncio
async def test_period_summary_exposes_observed_state_totals_without_extrapolation(db):
    end = datetime.now().replace(microsecond=0)
    await db.executemany(
        """
        INSERT INTO jaw_states
            (timestamp, jaw_label, confidence, machine_status, target_vfd_hz)
        VALUES (?, 'jaw filled', 0.9, ?, 0)
        """,
        [
            (
                (end - timedelta(seconds=offset)).strftime("%Y-%m-%d %H:%M:%S"),
                "NORMAL" if offset >= 2 else "STOPPED",
            )
            for offset in range(4, -1, -1)
        ],
    )
    summary = await database.get_period_summary(
        end.date().isoformat(), end.date().isoformat()
    )

    assert summary["state_data_complete"] is False
    assert summary["availability_pct"] == 60.0
    assert summary["availability_basis"] == "observed_telemetry"
    assert summary["availability_observed_secs"] == 5
    assert summary["runtime_data_available"] is True
    assert summary["runtime_data_complete"] is False
    assert summary["tonnage_actual"] is None
    assert "the selected period is incomplete." in summary["data_quality"]["warnings"][0]


@pytest.mark.asyncio
async def test_period_summary_only_uses_production_events_in_selected_dates(db):
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)
    await db.executemany(
        """
        INSERT INTO production_events
            (timestamp, total_tonnes, good_tonnes, quality_measured, source)
        VALUES (?, ?, ?, 1, 'test')
        """,
        [
            (f"{yesterday.isoformat()} 12:00:00", 5, 4),
            (f"{today.isoformat()} 12:00:00", 9, 8),
        ],
    )

    summary = await database.get_period_summary(
        yesterday.isoformat(), yesterday.isoformat()
    )

    assert summary["production_event_count"] == 1
    assert summary["tonnage_actual"] == 5
    assert summary["tonnage_good"] == 4
    assert summary["quality_pct"] == 80.0
    assert summary["performance_pct"] is None


@pytest.mark.asyncio
async def test_period_summary_averages_vfd_speed_only_while_crusher_is_running(db):
    now = datetime.now().replace(microsecond=0)
    today = now.date().isoformat()
    await db.executemany(
        """
        INSERT INTO vfd_logs (timestamp, vfd_hz, jaw_label, machine_status)
        VALUES (?, ?, 'jaw filled', ?)
        """,
        [
            (
                (now - timedelta(seconds=2)).strftime("%Y-%m-%d %H:%M:%S"),
                900,
                "NORMAL",
            ),
            (
                (now - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S"),
                1200,
                "STONE STUCK",
            ),
            (now.strftime("%Y-%m-%d %H:%M:%S"), 1500, "STOPPED"),
        ],
    )

    summary = await database.get_period_summary(today, today)

    assert summary["avg_running_vfd_hz"] == 900
    assert summary["running_vfd_samples"] == 1


@pytest.mark.asyncio
async def test_manual_oee_inputs_feed_period_summary(db):
    today = datetime.now().date().isoformat()
    await database.save_oee_inputs(
        total_tonnes=12.5,
        good_tonnes=11.25,
        production_date=today,
        ideal_tph=85,
    )

    summary = await database.get_period_summary(today, today)

    assert summary["tonnage_actual"] == 12.5
    assert summary["tonnage_good"] == 11.25
    assert summary["quality_pct"] == 90.0
    assert summary["ideal_crusher_tph"] == 85.0
    assert summary["production_event_count"] == 1
    assert await database.get_ideal_crusher_tph() == 85.0


@pytest.mark.asyncio
async def test_manual_oee_inputs_leave_quality_unknown_when_not_inspected(db):
    today = datetime.now().date().isoformat()
    await database.save_oee_inputs(total_tonnes=12.5, production_date=today)

    summary = await database.get_period_summary(today, today)

    assert summary["tonnage_actual"] == 12.5
    assert summary["tonnage_good"] is None
    assert summary["quality_pct"] is None
    assert summary["quality_unknown_events"] == 1


@pytest.mark.asyncio
async def test_manual_oee_inputs_reject_invalid_measurements(db):
    today = datetime.now().date().isoformat()

    with pytest.raises(ValueError, match="between 0 and total_tonnes"):
        await database.save_oee_inputs(
            total_tonnes=10, good_tonnes=11, production_date=today,
        )
    with pytest.raises(ValueError, match="future"):
        await database.save_oee_inputs(
            total_tonnes=10, production_date="2999-01-01",
        )
    with pytest.raises(ValueError, match="plant-approved"):
        await database.save_oee_inputs()


@pytest.mark.asyncio
async def test_reset_deletes_only_selected_date_manual_oee_records(db, monkeypatch):
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)
    today_iso = today.isoformat()
    yesterday_iso = yesterday.isoformat()
    monkeypatch.setattr(database, "IDEAL_CRUSHER_TPH", 72.0)

    await database.save_oee_inputs(
        total_tonnes=8, good_tonnes=7, production_date=today_iso, ideal_tph=95,
    )
    await database.save_oee_inputs(
        total_tonnes=4, good_tonnes=3, production_date=yesterday_iso,
    )
    await database.save_production_event(5, 4, source="scale")
    await db.execute(
        "INSERT INTO app_settings (key, value) VALUES ('theme', 'dark')"
    )
    await db.execute("""
        INSERT INTO jaw_states
            (timestamp, jaw_label, confidence, machine_status, target_vfd_hz)
        VALUES (?, 'jaw filled', 0.9, 'NORMAL', 0)
    """, (f"{today_iso} 12:00:00",))
    await db.execute("""
        INSERT INTO vfd_logs (timestamp, vfd_hz, jaw_label, machine_status)
        VALUES (?, 30, 'jaw filled', 'NORMAL')
    """, (f"{today_iso} 12:00:00",))
    await db.commit()

    result = await database.reset_oee_inputs(
        today_iso, f"{today_iso} 06:00:00",
    )

    assert result["deleted_events"] == 1
    assert result["ideal_tph"] == 72.0
    assert result["shift_metrics"]["total_tonnes"] == 5
    assert result["shift_metrics"]["good_tonnes"] == 4
    assert result["shift_metrics"]["event_count"] == 1
    assert await database.get_ideal_crusher_tph() == 72.0
    cur = await db.execute("""
        SELECT source, timestamp FROM production_events ORDER BY id
    """)
    rows = await cur.fetchall()
    assert [(row["source"], row["timestamp"][:10]) for row in rows] == [
        ("manual_ui", yesterday_iso),
        ("scale", today_iso),
    ]
    cur = await db.execute("SELECT value FROM app_settings WHERE key = 'theme'")
    assert (await cur.fetchone())["value"] == "dark"
    for table in ("jaw_states", "vfd_logs"):
        cur = await db.execute(f"SELECT COUNT(*) FROM {table}")
        assert (await cur.fetchone())[0] == 1


@pytest.mark.asyncio
async def test_reset_with_no_measurements_is_safe_and_restores_configured_rate(db, monkeypatch):
    today = datetime.now().date().isoformat()
    monkeypatch.setattr(database, "IDEAL_CRUSHER_TPH", 64.0)
    await db.execute(
        "INSERT INTO app_settings (key, value) VALUES ('ideal_crusher_tph', '80')"
    )
    await db.commit()

    result = await database.reset_oee_inputs(
        today, f"{today} 06:00:00",
    )

    assert result["deleted_events"] == 0
    assert result["ideal_tph"] == 64.0
    assert await database.get_ideal_crusher_tph() == 64.0


@pytest.mark.asyncio
async def test_reset_rejects_invalid_or_future_dates(db):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        await database.reset_oee_inputs("11-11-2026", "2026-11-11 06:00:00")
    with pytest.raises(ValueError, match="future"):
        await database.reset_oee_inputs("2999-01-01", "2999-01-01 06:00:00")


@pytest.mark.asyncio
async def test_live_shift_summary_marks_empty_telemetry_incomplete(db):
    end = datetime.now().replace(microsecond=0)
    start = end - timedelta(minutes=1)
    summary = await database.get_shift_runtime_summary(
        start.strftime("%Y-%m-%d %H:%M:%S"),
        end.strftime("%Y-%m-%d %H:%M:%S"),
    )
    assert summary["availability_pct"] is None
    assert summary["state_data_complete"] is False


@pytest.mark.asyncio
async def test_live_shift_summary_normalizes_sample_boundaries_and_measured_zero(db, monkeypatch):
    end = datetime.now().replace(microsecond=0)
    start = end - timedelta(seconds=10)
    await db.executemany(
        """
        INSERT INTO jaw_states
            (timestamp, jaw_label, confidence, machine_status, target_vfd_hz)
        VALUES (?, 'jaw filled', 0.9, 'NORMAL', 0)
        """,
        [
            ((start + timedelta(seconds=second)).strftime("%Y-%m-%d %H:%M:%S"),)
            for second in range(11)
        ],
    )
    await database.save_production_event(0, 0)
    monkeypatch.setattr(database, "IDEAL_CRUSHER_TPH", 100)

    summary = await database.get_shift_runtime_summary(
        start.strftime("%Y-%m-%d %H:%M:%S"),
        end.strftime("%Y-%m-%d %H:%M:%S"),
    )
    assert summary["state_data_complete"] is True
    assert summary["availability_pct"] == 100.0
    assert summary["performance_pct"] == 0.0
    assert summary["quality_pct"] is None


def test_state_window_completeness_checks_edges_and_gaps():
    start = datetime(2026, 6, 15, 6, 0, 0)
    end = start + timedelta(seconds=10)

    assert database._state_window_is_complete(
        11, 11, 0, 1, "2026-06-15 06:00:00", "2026-06-15 06:00:10", start, end
    )
    assert not database._state_window_is_complete(
        11, 10, 0, 1, "2026-06-15 06:00:00", "2026-06-15 06:00:10", start, end
    )
    assert not database._state_window_is_complete(
        5, 5, 0, 6, "2026-06-15 06:00:00", "2026-06-15 06:00:10", start, end
    )
    assert not database._state_window_is_complete(
        11, 11, 0, 1, "2026-06-15 06:00:06", "2026-06-15 06:00:10", start, end
    )
    assert not database._state_window_is_complete(
        11, 11, 0, 1, "2026-06-15 06:00:00", "2026-06-15 06:00:04", start, end
    )
    assert not database._state_window_is_complete(
        11, 11, 1, 1, "2026-06-15 06:00:00", "2026-06-15 06:00:10", start, end
    )


@pytest.mark.asyncio
async def test_save_jaw_state_values(db):
    await database.save_jaw_state("jaw empty", 0.88, "NO RAW MATERIAL", 50, 0, 35)
    cur = await db.execute("SELECT jaw_label, confidence, machine_status, target_vfd_hz, empty_secs FROM jaw_states")
    row = await cur.fetchone()
    assert row[0] == "jaw empty"
    assert abs(row[1] - 0.88) < 0.001
    assert row[2] == "NO RAW MATERIAL"
    assert row[3] == 50
    assert row[4] == 35


@pytest.mark.asyncio
async def test_save_jaw_state_multiple_rows(db):
    for i in range(5):
        await database.save_jaw_state("jaw filled", 0.9, "NORMAL", 20)
    cur = await db.execute("SELECT COUNT(*) FROM jaw_states")
    row = await cur.fetchone()
    assert row[0] == 5


# ── save_alert / resolve_alert tests ──────────────────────────────────────

@pytest.mark.asyncio
async def test_save_alert_inserts_row(db):
    await database.save_alert("stone_stuck", "critical", "Stone stuck for 20s")
    cur = await db.execute("SELECT COUNT(*) FROM alerts")
    row = await cur.fetchone()
    assert row[0] == 1


@pytest.mark.asyncio
async def test_save_alert_no_duplicate(db):
    """Saving the same alert_id twice should not create a duplicate."""
    await database.save_alert("stone_stuck", "critical", "Stone stuck")
    await database.save_alert("stone_stuck", "critical", "Stone stuck again")
    cur = await db.execute("SELECT COUNT(*) FROM alerts WHERE alert_id='stone_stuck'")
    row = await cur.fetchone()
    assert row[0] == 1


@pytest.mark.asyncio
async def test_resolve_alert(db):
    await database.save_alert("stone_stuck", "critical", "Stone stuck")
    await database.resolve_alert("stone_stuck")
    cur = await db.execute("SELECT resolved FROM alerts WHERE alert_id='stone_stuck'")
    row = await cur.fetchone()
    assert row[0] == 1


@pytest.mark.asyncio
async def test_resolve_alert_sets_resolved_at(db):
    await database.save_alert("no_raw_material", "warning", "No feed")
    await database.resolve_alert("no_raw_material")
    cur = await db.execute("SELECT resolved_at FROM alerts WHERE alert_id='no_raw_material'")
    row = await cur.fetchone()
    assert row[0] is not None


@pytest.mark.asyncio
async def test_save_alert_after_resolve_creates_new(db):
    """After resolving, same alert_id can be inserted again."""
    await database.save_alert("stone_stuck", "critical", "First occurrence")
    await database.resolve_alert("stone_stuck")
    await database.save_alert("stone_stuck", "critical", "Second occurrence")
    cur = await db.execute("SELECT COUNT(*) FROM alerts WHERE alert_id='stone_stuck'")
    row = await cur.fetchone()
    assert row[0] == 2


# ── save_vfd_log tests ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_vfd_log_inserts_row(db):
    await database.save_vfd_log(37, "jaw partially filled", "NORMAL")
    cur = await db.execute("SELECT vfd_hz, jaw_label, machine_status FROM vfd_logs")
    row = await cur.fetchone()
    assert row[0] == 37
    assert row[1] == "jaw partially filled"
    assert row[2] == "NORMAL"


# ── Audit log tests ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_audit_record_round_trip_and_filters(db):
    saved = await database.save_audit_record(
        "operator", "Plant Manager", "192.0.2.10",
        "MANUAL_OVERRIDE_ENABLED", "Manual control enabled", "AUTO", "MANUAL",
    )
    assert saved["id"] > 0
    assert saved["timestamp"]
    assert saved["verified"] == 0

    records = await database.get_audit_records(
        user="operator", action="MANUAL_OVERRIDE_ENABLED", ip="192.0.2",
    )
    assert len(records) == 1
    assert records[0]["username"] == "operator"
    assert records[0]["prev"] == "AUTO"
    assert records[0]["next"] == "MANUAL"
    assert await database.get_audit_records(user="other") == []


# ── save_oee_snapshot tests ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_oee_snapshot(db):
    state = {
        "shift"          : {"shift": "day"},
        "availability_pct": 85.5,
        "timer_run"      : "06:00:00",
        "timer_stuck"    : "00:10:00",
        "timer_no_feed"  : "00:20:00",
        "frames_running" : 1000,
        "frames_stuck"   : 50,
        "frames_no_feed" : 100,
        "tonnage_actual" : 95.0,
    }
    await database.save_oee_snapshot(state)
    cur = await db.execute("SELECT availability_pct, tonnage_actual FROM oee_history")
    row = await cur.fetchone()
    assert abs(row[0] - 85.5) < 0.01
    assert abs(row[1] - 95.0) < 0.01


# ── save_shift_report tests ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_shift_report(db):
    state = {
        "shift"          : {"shift": "night", "start": "18:00"},
        "timer_run"      : "04:00:00",
        "timer_stuck"    : "00:30:00",
        "timer_no_feed"  : "01:30:00",
        "availability_pct": 66.7,
        "tonnage_actual" : 88.0,
        "alert_count"    : 3,
    }
    await database.save_shift_report(state)
    cur = await db.execute("SELECT shift_type, availability_pct, total_alerts FROM shift_reports")
    row = await cur.fetchone()
    assert row[0] == "night"
    assert abs(row[1] - 66.7) < 0.01
    assert row[2] == 3


# ── get_shift_reports tests ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_shift_reports_empty(db):
    result = await database.get_shift_reports()
    assert result == []


@pytest.mark.asyncio
async def test_get_shift_reports_returns_rows(db):
    state = {
        "shift": {"shift": "day", "start": "06:00"},
        "timer_run": "05:00:00", "timer_stuck": "00:05:00",
        "timer_no_feed": "00:10:00", "availability_pct": 90.0,
        "tonnage_actual": 110.0, "alert_count": 1,
    }
    await database.save_shift_report(state)
    result = await database.get_shift_reports()
    assert len(result) == 1
    assert result[0]["shift_type"] == "day"


@pytest.mark.asyncio
async def test_get_shift_reports_limit(db):
    state = {
        "shift": {"shift": "day", "start": "06:00"},
        "timer_run": "01:00:00", "timer_stuck": "00:00:00",
        "timer_no_feed": "00:00:00", "availability_pct": 100.0,
        "tonnage_actual": 10.0, "alert_count": 0,
    }
    for _ in range(5):
        await database.save_shift_report(state)
    result = await database.get_shift_reports(limit=3)
    assert len(result) == 3


# ── get_alerts_history tests ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_alerts_history_empty(db):
    result = await database.get_alerts_history()
    assert result == []


@pytest.mark.asyncio
async def test_get_alerts_history_returns_rows(db):
    await database.save_alert("stone_stuck", "critical", "Stuck!")
    result = await database.get_alerts_history()
    assert len(result) == 1
    assert result[0]["alert_id"] == "stone_stuck"
    assert result[0]["level"] == "critical"
