# Crusher Monitor — OEE backend update

## Implemented OEE definitions

Component values are percentages in API output; measured values above 100 are preserved and reported as anomalies.

- **Availability** = `NORMAL runtime seconds / planned production seconds × 100`
- **Performance raw** = `total measured tonnes / (ideal TPH × NORMAL runtime hours) × 100`
- **Performance used in OEE** = `min(100, performance raw)`; raw is also returned so an ideal-rate baseline that is too low can be diagnosed.
- **Quality** = `measured good tonnes / total measured tonnes × 100`
- **OEE** = `Availability × Performance × Quality / 10,000`

Performance and OEE require a non-zero ideal TPH. Quality requires measured good tonnage for every production event in the selected period. Missing quality data is reported as `null` / `N/A`; it is never assumed to be 100%.

## Required environment configuration

Add to `.env`:

```dotenv
# Replace 0 with the plant-approved commissioned / validated crusher reference rate.
IDEAL_CRUSHER_TPH=0

# Plant-approved break allowance per shift; defaults to zero.
PLANNED_BREAK_MINUTES_PER_SHIFT=0

# Local shift boundaries and duration; the confirmed schedule is three 8-hour shifts.
SHIFT_DURATION_MINUTES=480
SHIFT_START_TIMES=06:00,14:00,22:00
```

Do not use a guessed capacity. Confirm the reference TPH with the plant/process owner.

## Record production measurements

Preferred API:

```http
POST /api/production/tonnage
Content-Type: application/json

{"total_tonnes": 2.5, "good_tonnes": 2.3}
```

- `total_tonnes`: measured incremental total output from a weigh scale / belt scale.
- `good_tonnes`: measured incremental accepted output after the plant's quality decision.
- `good_tonnes` must be between zero and `total_tonnes`.
- If `good_tonnes` is omitted, the event is recorded as quality-unmeasured and Quality/OEE remain unavailable for that period.

Legacy `POST /api/tonnage/{tonnes}` remains available. It records total output only, so periods containing legacy events cannot report a complete Quality/OEE value.

Each request represents an **increment**, not a cumulative meter reading. If the scale sends cumulative totals, send the difference from the previous reading, with duplicate/out-of-order protection implemented at the integration layer before production use.

## Endpoints

- `GET /api/oee`: live timers, Availability, Performance, Quality and OEE.
- `GET /api/v1/analytics?from=YYYY-MM-DD&to=YYYY-MM-DD`: period OEE and production metrics.
- `POST /api/production/tonnage`: persist total and good production increments.
- `GET /api/db/oee?hours=24`: minute-level OEE snapshots.
- Existing PDF, CSV and Excel report endpoints now include OEE components and tonnage.

## Database migration

On startup, `init_db()` creates `production_events` and adds new OEE columns to existing `oee_history` and `shift_reports` tables using `PRAGMA table_info` + `ALTER TABLE`. Existing historical records are retained. Historical Performance/Quality cannot be reconstructed for old periods unless production event data exists.

## Important commissioning / data-quality notes

1. The database records machine-state samples approximately once per second. When telemetry covers the full window, Availability uses planned production time. When it does not, Availability is still shown over the observed, classified samples and is labeled `observed_telemetry`; the API and reports warn that it does not represent the full period.
2. The live shift timer is anchored to the configured shift boundary (06:00, 14:00, and 22:00 by default); current-shift timers and production counters are recovered from SQLite on restart. Application downtime is included in planned time, which is conservative.
3. `NORMAL` is treated as productive runtime. `STONE STUCK`, `NO RAW MATERIAL`, `STOPPED`, and `FAULT` do not count as productive runtime. The existing 15-second partial-fill and 30-second empty-jaw debounce thresholds mean those initial grace intervals remain classified as `NORMAL`; adjust the thresholds only after validating the plant's operating policy.
4. Performance and Availability values above 100% are preserved, surfaced as data-quality anomalies, and not silently capped. Validate measurements and the ideal TPH baseline before interpreting them.
5. A recorded zero-tonne event is distinct from no production measurement. Performance can be zero when zero output was explicitly measured; without a production event it remains unavailable.
6. Break time is prorated across shift duration because the configuration has no break start/end schedule. Leave it at zero unless the plant defines the policy. For exact accounting, add scheduled break windows and subtract only their overlap with the selected period.
7. This is a software implementation, not a certified functional-safety interlock. Do not rely on CCTV/OEE logic as the sole protection against crusher choking, overload, or personnel hazards. Retain hardwired drive, motor, chute, and emergency-stop protections.
