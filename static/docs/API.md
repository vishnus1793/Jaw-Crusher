# Backend contract (FastAPI on Raspberry Pi 5)

The PWA consumes these endpoints when `APP.dataSource = 'api'`. Shapes match the mock layer
(`js/services/mockService.js`, `js/services/mockData.js`).

```
Hikvision camera ─RTSP→ Raspberry Pi 5 (YOLO) → feeder state → FastAPI ─REST/WebSocket→ PWA
FastAPI → VFD controller ─RS485 / Modbus RTU→ ABB ACS580
```

## GET /api/v1/live
```json
{
  "timestamp": "2026-10-08T10:42:00Z",
  "connection": { "source": "api", "online": true },
  "crusher": { "status": "RUNNING|STOPPED|WARNING|FAULT", "motorCurrentA": 68.2 },
  "feeder":  { "aiState": "EMPTY|PARTIAL|FULL", "confidence": 92, "detectedAt": "…", "detecting": true },
  "vfd": {
    "requestedMode": "AUTO|MANUAL", "mode": "AUTO|MANUAL",
    "manualHz": 47, "commandHz": 47, "outputHz": 46.8, "autoHz": 43,
    "manualAllowed": true, "atMax": false, "interlock": false, "driveStatus": "Running"
  }
}
```

## WebSocket /ws/live
Messages: `{ "type": "live", "data": <same as /live> }` and `{ "type": "alert", "data": <alert> }`.

## GET /api/v1/vfd/trend?minutes=10
`[{ "t": 1696760000000, "hz": 43.0 }, …]`

## POST /api/v1/feeder/control
Body: `{ "mode": "AUTO" | "MANUAL", "manualHz": 47 }` (either field optional).
Must reject MANUAL unless the current AI state is EMPTY, and reject `manualHz` outside the
configured manual range. Returns 200 on success, 409/422 with `{ "detail": "…" }` otherwise.

## GET /api/v1/alerts?limit=100
`[{ "id", "severity": "fault|warning|info|normal", "type", "title", "description", "time", "read", "source" }]`

## POST /api/production/tonnage
Record one measured production increment:
```json
{ "total_tonnes": 12.5, "good_tonnes": 12.1 }
```
Omit `good_tonnes` only when quality was not inspected; Quality and Overall OEE
then remain unavailable. This endpoint is the current weighing-system integration
point; no automatic scale source is configured by the application.

## POST /api/v1/oee-inputs
Optional page entry for a measured production increment and/or plant-approved
ideal crusher rate:
```json
{
  "production_date": "2026-11-11",
  "total_tonnes": 12.5,
  "good_tonnes": 12.1,
  "ideal_tph": 85
}
```
Production is additive per entry; `good_tonnes` is optional and must be based on
inspection. The ideal rate is persisted and used by both Dashboard and Analytics.
Do not enter a running production counter as an increment.

## POST /api/v1/oee-inputs/reset
Body: `{ "production_date": "YYYY-MM-DD" }`. Deletes only `production_events`
whose source is `manual_ui` and timestamp falls on the selected date. In the
same transaction, restores `ideal_crusher_tph` to the environment-configured
value; other settings, automatic production records, telemetry, VFD history,
and shift reports are preserved.

## GET /api/v1/analytics?from=YYYY-MM-DD&to=YYYY-MM-DD&label=…
The response includes the selected `period`, runtime/downtime, `states`,
`detections`, `vfd` (`avgHz`, `minHz`, `maxHz`, `trend`, `manualPeriods`),
`stopEvents`, `alerts`, `oee`, and `days`.
The `oee` object includes `availability`, `performance`, `quality`, and `overall`
percentages, plus `metrics` with measured inputs and explicit units. Availability
uses the measured operating/planned time ratio for complete periods. If state
telemetry covers only part of the selected period, Availability and runtime totals
are explicitly labeled as observed-window values; they are not extrapolated to
the whole period. Performance remains unavailable when runtime coverage is
incomplete. Performance uses measured
production events and `IDEAL_CRUSHER_TPH`; values above 100% are retained with a
`validation_issue` so the rate or measurement can be checked. Quality and Overall
OEE remain unavailable until measured good-production data is available for every
production event. The Dashboard and Analytics pages use this same endpoint and
date-range calculation.
The configured ideal rate defaults to `IDEAL_CRUSHER_TPH` (zero intentionally
keeps Performance unavailable) and can be set using `/api/v1/oee-inputs`.
The identical structured payload is also available at the response-level
`oee_metrics` key for clients that do not use the legacy `oee` object.

For example, the following illustrates an incomplete single-shift response;
the planned minutes in a response reflect the selected period:
```json
{
  "availability": {
    "value": null,
    "operating_time_minutes": null,
    "planned_production_time_minutes": 480,
    "status": "Machine-state telemetry unavailable"
  },
  "performance": {
    "value": null,
    "actual_production_tonnes": null,
    "ideal_production_tonnes": null,
    "status": "Production data unavailable",
    "validation_issue": null
  },
  "quality": {
    "value": null,
    "good_production_tonnes": null,
    "total_production_tonnes": null,
    "status": "Production data unavailable"
  },
  "overall_oee": null,
  "status": "incomplete"
}
```

## Settings (future)
`GET/PUT /api/v1/settings` — frequencies (full/partial/empty, manual min/max), company, plant, support.

## Push
`POST /api/v1/push/subscribe` — body is the browser `PushSubscription` JSON.

## Audit
```
PWA → FastAPI → SQLite audit_logs
```
- `POST /api/v1/audit` — body `{ "action", "details", "prev", "next", "username", "role" }`.
  The server generates `id`, `ts`, and client `ip`.
- `GET /api/v1/audit?from=YYYY-MM-DD&to=YYYY-MM-DD&user=&role=&action=&ip=&limit=`
  → `[{ "id", "ts", "username", "role", "ip", "action", "details", "prev", "next", "verified", "ipSimulated" }]`

Login events recorded by the FastAPI credential endpoint are server-verified. Other UI events carry
client-submitted username and role claims and are unverified while the PWA uses demo authentication;
use authenticated server-side identity before treating them as a security audit trail.

Action keys: `LOGIN, LOGIN_FAILED, LOGOUT, MANUAL_OVERRIDE_ENABLED, MANUAL_OVERRIDE_DISABLED,
EMPTY_SPEED_CHANGED, FREQUENCY_SETTING_CHANGED, MANUAL_RANGE_CHANGED, PIN_VERIFIED, PIN_FAILED,
PROFILE_UPDATED, PROFILE_PHOTO_CHANGED, PASSWORD_CHANGED, COMPANY_DETAILS_UPDATED,
COMPANY_LOGO_CHANGED, NOTIFICATION_SETTING_CHANGED, SETTINGS_CHANGED`.

## Settings PIN
`POST /api/v1/settings/verify-pin` `{ "pin": "…" }` → `{ "ok": true, "token": "…" }` (short-lived
token required by `PUT /api/v1/settings` for Empty frequency / manual range changes). Rate-limit and
audit failures server-side.
