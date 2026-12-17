"""Jaw AI backend for AWS Lambda (Function URL) + DynamoDB. Same API as ../app.py.

Only the Python standard library and boto3 (already inside Lambda) are used.
Lambda cannot keep a loop running, so runtime/downtime/alerts are worked out each time data arrives.
"""
import base64
import hashlib
import hmac
import json
import os
import random
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
STALE = {"plc": 20, "ai": 35, "camera": 35}  # seconds without data before "offline"
MAX_STEP = 20  # a longer gap is not counted as run or down time
MAX_TPH = 2000
FEEDERS = ("EMPTY", "PARTIALLY FULL", "FULL", "BIG ROCK", "BLOCKED")
DEFAULTS = {"amps_limit": 180, "hz_min": 25, "hz_max": 50, "hz_target": 37, "target_tonnes": 1200}
BOUNDS = {"amps_limit": (1, 2000), "hz_min": (0, 100), "hz_max": (1, 100), "hz_target": (0, 100),
          "target_tonnes": (1, 100000)}


def env(name, default=""):
    return os.environ.get(name, default)


class DynamoStore:
    """One row per key; the value is kept as JSON text, or bytes for the picture."""
    def __init__(self, table):
        import boto3
        self.table = boto3.resource("dynamodb").Table(table)

    def get(self, key, default=None):
        item = self.table.get_item(Key={"pk": key}, ConsistentRead=True).get("Item")
        if item is None:
            return default
        return item["blob"].value if "blob" in item else json.loads(item["data"])

    def put(self, key, value):
        field = "blob" if isinstance(value, bytes) else "data"
        self.table.put_item(Item={"pk": key, field: value if isinstance(value, bytes) else json.dumps(value)})


store = None


def db():
    global store
    if store is None:
        store = DynamoStore(env("TABLE", "jaw-ai"))
    return store


class Fail(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def day_of(ts):
    return datetime.fromtimestamp(ts, IST).date().isoformat()


def clock(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%H:%M")


def settings():
    return {**DEFAULTS, **db().get("settings", {})}


def add_alert(writer, name, kind, ts):
    """PLC and AI keep separate lists so that one never overwrites the other."""
    key = f"alerts#{day_of(ts)}#{writer}"
    rows = db().get(key, [])
    if not any(r[1] == name and ts - r[0] < 60 for r in rows):
        db().put(key, (rows + [[ts, name, kind]])[-150:])


# ---- incoming data -----------------------------------------------------------
def on_ai(feeder, confidence, detections, now):
    old = db().get("ai", {})
    fresh = old and now - old["at"] <= STALE["ai"]
    since = old["since"] if fresh and old["feeder"] == feeder else now
    if not fresh or old["feeder"] != feeder:
        alert = {"BIG ROCK": ("Big rock at jaw mouth", "Alarm"), "BLOCKED": ("Jaw blocked (bridging)", "Alarm"),
                 "FULL": ("Jaw nearly full", "Warning")}.get(feeder)
        if alert:
            add_alert("ai", *alert, now)
    if any(d["label"].lower() == "metal" for d in detections):
        add_alert("ai", "Metal detected", "Alarm", now)
    db().put("ai", {"feeder": feeder, "confidence": confidence, "detections": detections, "since": since, "at": now})


def why_stopped(ai, amps, limit, now):
    feeder = ai.get("feeder") if ai and now - ai["at"] <= STALE["ai"] else None
    if feeder in ("BIG ROCK", "BLOCKED"):
        return "Big rock / blocked"
    if feeder == "EMPTY":
        return "No feed"
    return "Electrical" if amps > limit else "Other"


def on_plc(reading, now):
    old = db().get("plc", {})
    gap = now - old["at"] if old else 0
    connected = bool(old) and gap <= STALE["plc"]
    if old and not connected:
        add_alert("plc", "PLC connection lost", "Alarm", old["at"] + STALE["plc"])
        add_alert("plc", "PLC connected again", "Warning", now)

    day, hour = day_of(now), str(datetime.fromtimestamp(now, IST).hour)
    record = db().get(f"day#{day}", {"hours": {}, "reasons": {}, "stops": 0})
    running = reading["running"]
    step = min(max(gap, 0), MAX_STEP) if connected else 0
    in_shift = int(env("SHIFT_START_HOUR", "9")) <= int(hour) < int(env("SHIFT_END_HOUR", "18"))

    tonnes, last = 0.0, old.get("tonnes_total")
    if last is not None:
        delta = reading["tonnes_total"] - last
        if 0 < delta <= MAX_TPH * max(gap, 1) / 3600 + 5:
            tonnes = delta
    bucket = record["hours"].setdefault(hour, [0, 0, 0])  # tonnes, run seconds, down seconds
    bucket[0] += tonnes
    if running:
        bucket[1] += step
    elif in_shift:
        bucket[2] += step

    limit = settings()["amps_limit"]
    reason = old.get("reason", "Other")
    since = old.get("since") if connected else now
    if connected and old["running"] != running:
        since = now
        if not running:
            record["stops"] += 1
            reason = why_stopped(db().get("ai"), reading["amps"], limit, now)
    if not running and in_shift and step:
        record["reasons"][reason] = record["reasons"].get(reason, 0) + step

    over = reading["amps"] > limit
    if over and not old.get("over"):
        add_alert("plc", "Motor current high", "Warning", now)
    ai = db().get("ai", {})
    fed_at = old.get("fed_at", now) if connected else now
    empty = ai and now - ai["at"] <= STALE["ai"] and ai["feeder"] == "EMPTY"
    if not (empty and running):
        fed_at = now
    elif now - fed_at >= 180:
        add_alert("plc", "No feed for 3 min", "Warning", now)
        fed_at = now

    db().put(f"day#{day}", record)
    if not db().get("first"):
        db().put("first", day)
    db().put("plc", {**reading, "at": now, "since": since, "reason": reason, "over": over, "fed_at": fed_at})


def simulate(now):
    """Test values (SOURCE=sim). A new reading is made when someone looks at the app."""
    old = db().get("plc", {})
    gap = now - old.get("at", 0)
    if gap < 4:
        return
    ai = db().get("ai", {})
    feeder = ai.get("feeder", "PARTIALLY FULL")
    if not ai or random.random() < (0.4 if feeder == "BIG ROCK" else 0.12):
        feeder = random.choices(["PARTIALLY FULL", "FULL", "EMPTY", "BIG ROCK"], [70, 12, 8, 10])[0]
    running = feeder != "BIG ROCK"
    on_ai(feeder, round(random.uniform(92, 98), 1),
          [{"label": "Big Rock", "confidence": 91}] if not running else [], now)
    on_plc({"running": running, "hz": round(random.uniform(36.5, 39.5), 1) if running else 0.0,
            "amps": round(random.uniform(130, 165), 1) if running else 0.0, "mode": "MANUAL",
            "tonnes_total": old.get("tonnes_total", 1000.0) + (0.055 * min(gap, MAX_STEP) if running else 0)}, now)


# ---- data for the app --------------------------------------------------------
def shares(reasons):
    total = sum(reasons.values())
    return [[k, round(v * 100 / total)] for k, v in sorted(reasons.items(), key=lambda x: -x[1])] if total else []


def span(seconds):
    return f"{int(seconds // 3600)}:{int(seconds % 3600 // 60):02d}"


def snapshot(role, now):
    if env("SOURCE", "sim") == "sim":
        simulate(now)
    plc, ai, day, limits = db().get("plc", {}), db().get("ai", {}), day_of(now), settings()
    plc_ok = bool(plc) and now - plc["at"] <= STALE["plc"]
    ai_ok = bool(ai) and now - ai["at"] <= STALE["ai"]
    camera_ok = now - db().get("camera_at", 0) <= STALE["camera"] or (env("SOURCE", "sim") == "sim" and ai_ok)
    record = db().get(f"day#{day}", {"hours": {}, "reasons": {}, "stops": 0})
    tonnes, run_s, down_s = (sum(b[i] for b in record["hours"].values()) for i in range(3))
    alerts = sorted(db().get(f"alerts#{day}#plc", []) + db().get(f"alerts#{day}#ai", []), reverse=True)
    live_plc, live_ai = (plc if plc_ok else {}), (ai if ai_ok else {})
    return {
        "machine": {"plant": env("PLANT_NAME", "Plant 1"), "name": env("MACHINE_NAME", "Jaw Crusher 01")},
        "simulated": env("SOURCE", "sim") == "sim",
        "today": day,
        "firstDay": db().get("first") or day,
        "online": {"plc": plc_ok, "ai": ai_ok, "camera": camera_ok},
        "live": {
            "running": live_plc.get("running"),
            "since": clock(plc["since"]) if plc_ok and plc.get("since") else "--:--",
            "updated": clock(plc["at"]) if plc else "--:--",
            "hz": live_plc.get("hz"), "amps": live_plc.get("amps"), "mode": live_plc.get("mode"),
            "feeder": live_ai.get("feeder"), "confidence": live_ai.get("confidence"),
            "detections": live_ai.get("detections", []),
            "hzTarget": limits["hz_target"], "hzMin": limits["hz_min"], "hzMax": limits["hz_max"],
            "ampsLimit": limits["amps_limit"], "target": limits["target_tonnes"],
            "tonnes": round(tonnes), "tph": round(tonnes * 3600 / run_s) if run_s >= 300 else None,
            "runtime": span(run_s), "downtime": span(down_s), "stops": record["stops"],
        },
        "alerts": [{"id": f"{ts}-{name}", "time": clock(ts), "name": name, "type": kind} for ts, name, kind in alerts[:200]],
        "reasons": shares(record["reasons"]),
        "role": role,
    }


def report(mode, start, end):
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise Fail(400, "Choose a valid date range")
    if mode not in ("Day", "Month", "Custom") or first > last or last - first > timedelta(days=400):
        raise Fail(400, "Choose a valid date range (up to 400 days)")
    recorded = db().get("first")
    if recorded:  # do not look up days from before the first record
        first = max(first, date.fromisoformat(recorded))
    target = settings()["target_tonnes"]
    rows, reasons, totals = [], {}, [0, 0, 0]
    for n in range((last - first).days + 1 if recorded else 0):
        day = (first + timedelta(days=n)).isoformat()
        record = db().get(f"day#{day}")
        if not record:
            continue
        sums = [sum(b[i] for b in record["hours"].values()) for i in range(3)]
        totals = [a + b for a, b in zip(totals, sums)]
        for name, seconds in record["reasons"].items():
            reasons[name] = reasons.get(name, 0) + seconds
        if mode == "Day":
            hours = max(int(env("SHIFT_END_HOUR", "18")) - int(env("SHIFT_START_HOUR", "9")), 1)
            rows += [{"key": f"{int(h):02d}:00", "tonnes": round(b[0]), "down": round(b[2] / 3600, 1),
                      "target": round(target / hours)}
                     for h, b in sorted(record["hours"].items(), key=lambda x: int(x[0])) if any(b)]
        else:
            rows.append({"key": day, "tonnes": round(sums[0]), "down": round(sums[2] / 3600, 1), "target": target})
    return {"rows": rows, "reasons": shares(reasons),
            "totals": {"tonnes": round(totals[0]), "run": round(totals[1] / 3600, 1), "down": round(totals[2] / 3600, 1)}}


# ---- login -------------------------------------------------------------------
def users():
    found = {env(f"{r}_USER"): (env(f"{r}_PASSWORD"), r.lower())
             for r in ("ADMIN", "OPERATOR") if env(f"{r}_USER") and env(f"{r}_PASSWORD")}
    # more people: EXTRA_USERS = name:password,name2:password2  (they are operators)
    for pair in env("EXTRA_USERS").split(","):
        name, _, password = pair.strip().partition(":")
        if name and len(password) >= 8:
            found.setdefault(name, (password, "operator"))
    return found


def sign(payload):
    key = env("SECRET_KEY")
    if len(key) < 32:
        raise Fail(500, "Server is not configured (SECRET_KEY)")
    return hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()


def login(body, address, now):
    failed = [t for t in db().get(f"fail#{address}", []) if t > now - 60]
    if len(failed) >= 5:
        raise Fail(429, "Too many attempts. Wait one minute.")
    name = str(body.get("username", ""))[:64]
    password, role = users().get(name, ("", ""))
    if not (password and hmac.compare_digest(str(body.get("password", "")).encode(), password.encode())):
        db().put(f"fail#{address}", failed + [now])
        raise Fail(401, "Wrong username or password")
    life = 30 * 86400 if body.get("remember") else 12 * 3600
    payload = base64.urlsafe_b64encode(json.dumps({"u": name, "e": now + life}).encode()).decode()
    return {"token": f"{payload}.{sign(payload)}", "user": name, "role": role}


def current_user(headers, now):
    payload, _, signature = headers.get("authorization", "").removeprefix("Bearer ").partition(".")
    if payload and hmac.compare_digest(signature.encode(), sign(payload).encode()):
        data = json.loads(base64.urlsafe_b64decode(payload))
        if data["e"] > now and data["u"] in users():
            return users()[data["u"]][1]
    raise Fail(401, "Please sign in again")


# ---- routing -----------------------------------------------------------------
def number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise Fail(422, "A value is missing or out of range")
    return value


def route(method, path, headers, query, raw, address, now):
    def body():
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise Fail(422, "Send JSON")
        if not isinstance(data, dict):
            raise Fail(422, "Send a JSON object")
        return data

    if (method, path) == ("POST", "/api/auth/login"):
        return login(body(), address, now)

    if method == "POST" and path.startswith("/api/ingest/"):
        key = env("INGEST_KEY")
        if len(key) < 16 or not hmac.compare_digest(headers.get("x-ingest-key", "").encode(), key.encode()):
            raise Fail(401, "Wrong ingest key")
        if path == "/api/ingest/frame":
            if len(raw) > 350_000:
                raise Fail(413, "Picture is larger than 350 KB")
            if not raw.startswith(b"\xff\xd8"):
                raise Fail(400, "Send a JPEG picture")
            db().put("frame", raw)
            db().put("camera_at", now)
            return {"ok": True}
        data = body()
        if path == "/api/ingest/ai":
            found = data.get("detections", [])
            if data.get("feeder") not in FEEDERS or not isinstance(found, list):
                raise Fail(422, "Unknown feeder state")
            found = [{"label": str(d.get("label", ""))[:40], "confidence": number(d.get("confidence"), 0, 100)}
                     for d in found[:50] if isinstance(d, dict)]
            on_ai(data["feeder"], number(data.get("confidence"), 0, 100), found, now)
            return {"ok": True}
        if path == "/api/ingest/plc":
            if env("SOURCE", "sim") != "push":
                raise Fail(409, "Set SOURCE=push to send PLC readings here")
            if not isinstance(data.get("running"), bool) or data.get("mode") not in ("AUTO", "MANUAL"):
                raise Fail(422, "running or mode is wrong")
            on_plc({"running": data["running"], "mode": data["mode"], "hz": number(data.get("hz"), 0, 400),
                    "amps": number(data.get("amps"), 0, 5000),
                    "tonnes_total": number(data.get("tonnes_total"), 0, 1e12)}, now)
            return {"ok": True}

    role = current_user(headers, now)
    if (method, path) == ("GET", "/api/live"):
        return snapshot(role, now)
    if (method, path) == ("GET", "/api/reports"):
        return report(query.get("mode"), query.get("start"), query.get("end"))
    if (method, path) == ("PUT", "/api/settings"):
        if role != "admin":
            raise Fail(403, "Only an admin can change the limits")
        data = body()
        values = {k: number(data.get(k), *BOUNDS[k]) for k in DEFAULTS}
        if not values["hz_min"] <= values["hz_target"] <= values["hz_max"] or values["hz_min"] >= values["hz_max"]:
            raise Fail(400, "Frequency must be: minimum <= target <= maximum")
        db().put("settings", values)
        return values
    if (method, path) == ("GET", "/api/camera/frame"):
        if env("SOURCE", "sim") == "sim" and os.path.exists(SAMPLE):
            with open(SAMPLE, "rb") as picture:
                return picture.read()
        if now - db().get("camera_at", 0) > STALE["camera"]:
            raise Fail(404, "Camera offline")
        return db().get("frame")
    raise Fail(404, "Not found")


SAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feed.jpg")


def lambda_handler(event, _context=None):
    http = event["requestContext"]["http"]
    raw = event.get("body") or ""
    raw = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()
    status = 200
    try:
        result = route(http["method"], event.get("rawPath", "/"), event.get("headers", {}),
                       event.get("queryStringParameters") or {}, raw, http.get("sourceIp", "?"), time.time())
    except Fail as error:
        status, result = error.status, {"detail": error.detail}
    if isinstance(result, bytes):
        return {"statusCode": 200, "headers": {"Content-Type": "image/jpeg", "Cache-Control": "no-store"},
                "body": base64.b64encode(result).decode(), "isBase64Encoded": True}
    return {"statusCode": status, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(result)}
