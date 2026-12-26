"""Copies this PC's data to AWS S3, into these folders (prefixes) of one bucket:

    logos/       company logo (Profile > Company)
    profiles/    admin photo + profile.json (name, role, company, plant, support, feeder Hz)
    reports/     every PDF / CSV / Excel / photo saved in Analytics > Downloaded files
    documents/   monthly audit-log CSV
    archives/    old database rows, one gzip file per table per day (<table>/<YYYY-MM-DD>.jsonl.gz)
    backups/     a consistent copy of crusher_data.db, once a day (.db.gz)

Every file is ALSO kept on this PC in the same six folders (default: <project>/storage/, change with
STORAGE_DIR in .env), so the images / reports / backups can be opened directly - S3 not needed.

Safe by design: it only ever UPLOADS. Nothing is removed from the PC unless S3_ARCHIVE_DELETE=true,
and then only rows older than S3_ARCHIVE_DAYS whose archive file was uploaded successfully.
No internet / bad keys: the error is remembered and it simply retries on the next round.

Settings (.env):  S3_BUCKET (turns it on), S3_REGION=ap-south-1, S3_PREFIX= (e.g. plant-001/),
                  S3_SYNC_INTERVAL=300, S3_ARCHIVE_DAYS=30, S3_ARCHIVE_DELETE=false,
                  AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (or an AWS profile / IAM role).
"""
from __future__ import annotations

import base64
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import sqlite3
import shutil
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

FOLDERS = ("logos", "profiles", "reports", "documents", "archives", "backups")
ARCHIVE_TABLES = ("jaw_states", "vfd_logs", "oee_history", "alerts", "production_events", "shift_reports", "audit_logs")
PROFILE_KEYS = ("profileName", "profileRole", "companyName", "plantName", "supportPhone", "supportCountryCode",
                "supportEmail", "freqFull", "freqPartial", "freqEmpty", "manualMin", "manualMax", "manualDefault")
REPORT_EXT = {".pdf": "application/pdf", ".csv": "text/csv", ".jpg": "image/jpeg",
              ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

_BASE = Path(__file__).resolve().parent
_lock = threading.Lock()
_kick = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None
_settings_provider = None
_client_obj = None
_client_key = None
_cur = "local"          # which target the running round writes to: "local" (storage/ folder) or "s3"
_status = {"running": False, "last_ok": None, "last_error": None, "last_summary": {}, "uploaded_total": 0}


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or default).strip()


def bucket() -> str:
    return _env("S3_BUCKET")


def enabled() -> bool:
    return bool(bucket())


def _db_path() -> Path:
    return Path(_env("DB_PATH") or str(_BASE / "crusher_data.db"))


def _state_path(target: str | None = None) -> Path:
    return _db_path().with_name("s3_sync_state.json" if (target or _cur) == "s3" else "local_storage_state.json")


def storage_dir() -> Path:
    return Path(_env("STORAGE_DIR") or str(_BASE / "storage"))


def ensure_folders() -> None:
    for f in FOLDERS:
        try:
            (storage_dir() / f).mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("could not create %s", storage_dir() / f)


def reports_dir() -> Path:
    return Path(_env("REPORTS_DIR") or str(_BASE / "reports"))


def set_settings_provider(fn) -> None:
    global _settings_provider
    _settings_provider = fn


def _settings() -> dict:
    try:
        return (_settings_provider() if _settings_provider else {}) or {}
    except Exception:
        log.exception("S3 sync: settings could not be read")
        return {}


def _load_state(target: str | None = None) -> dict:
    try:
        return json.loads(_state_path(target).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(st: dict) -> None:
    p = _state_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st), encoding="utf-8")
    os.replace(tmp, p)


def _key(folder: str, name: str) -> str:
    prefix = _env("S3_PREFIX").strip("/")
    return f"{prefix + '/' if prefix else ''}{folder}/{name}"


def _client():
    global _client_obj, _client_key
    import boto3
    from botocore.config import Config
    region = _env("S3_REGION", "ap-south-1")
    ident = (region, _env("AWS_ACCESS_KEY_ID"), _env("AWS_PROFILE"))
    if _client_obj is None or ident != _client_key:
        _client_obj = boto3.client("s3", region_name=region, config=Config(
            retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10, read_timeout=60))
        _client_key = ident
    return _client_obj


def _write_local(folder: str, name: str, body: bytes) -> None:
    dst = storage_dir() / folder / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_bytes(body)
    os.replace(tmp, dst)


def _put(folder: str, name: str, body: bytes, content_type: str = "application/octet-stream") -> None:
    if _cur == "local":
        _write_local(folder, name, body)
        return
    _client().put_object(Bucket=bucket(), Key=_key(folder, name), Body=body, ContentType=content_type,
                         ServerSideEncryption="AES256")
    _status["uploaded_total"] += 1


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


def _image_from_data_url(src):
    """(bytes, ext) for a PNG/JPEG data URL, else None."""
    if not (isinstance(src, str) and src.startswith("data:image") and "," in src):
        return None
    try:
        raw = base64.b64decode(src.split(",", 1)[1])
    except Exception:
        return None
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return raw, "png"
    if raw[:3] == b"\xff\xd8\xff":
        return raw, "jpg"
    return None


def _ctype(ext: str) -> str:
    return "image/png" if ext == "png" else "image/jpeg"


# ── the six folders ───────────────────────────────────────────────────────
def _sync_logo_and_profile(st: dict, cfg: dict, out: dict) -> None:
    img = _image_from_data_url(cfg.get("companyLogo"))
    if img and st.get("logo") != _sha(img[0]):
        _put("logos", f"company-logo.{img[1]}", img[0], _ctype(img[1]))
        st["logo"] = _sha(img[0]); out["logos"] = out.get("logos", 0) + 1
    photo = _image_from_data_url(cfg.get("profilePhoto"))
    if photo and st.get("photo") != _sha(photo[0]):
        _put("profiles", f"admin-photo.{photo[1]}", photo[0], _ctype(photo[1]))
        st["photo"] = _sha(photo[0]); out["profiles"] = out.get("profiles", 0) + 1
    prof = {k: cfg.get(k) for k in PROFILE_KEYS if k in cfg}
    body = json.dumps(prof, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if st.get("profile") != _sha(body):
        _put("profiles", "profile.json", body, "application/json")
        st["profile"] = _sha(body); out["profiles"] = out.get("profiles", 0) + 1


def _sync_reports(st: dict, out: dict) -> None:
    done = st.setdefault("reports", {})
    d = reports_dir()
    if not d.is_dir():
        return
    for f in sorted(d.iterdir()):
        ext = f.suffix.lower()
        if ext not in REPORT_EXT or not f.is_file() or f.name.startswith("."):
            continue
        sig = f"{int(f.stat().st_mtime)}:{f.stat().st_size}"
        if done.get(f.name) == sig:
            continue
        _put("reports", f.name, f.read_bytes(), REPORT_EXT[ext])
        done[f.name] = sig
        out["reports"] = out.get("reports", 0) + 1


def _ro_conn() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{_db_path().as_posix()}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def _tables(con) -> set:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _sync_audit_csv(st: dict, out: dict) -> None:
    month = datetime.now().strftime("%Y-%m")
    with _ro_conn() as con:
        if "audit_logs" not in _tables(con):
            return
        rows = con.execute("SELECT * FROM audit_logs WHERE substr(timestamp,1,7)=? ORDER BY id", (month,)).fetchall()
        cols = [c[0] for c in con.execute("SELECT * FROM audit_logs LIMIT 0").description]
    sig = f"{month}:{len(rows)}:{rows[-1]['id'] if rows else 0}"
    if st.get("audit") == sig or not rows:
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([r[c] for c in cols])
    _put("documents", f"audit-log-{month}.csv", ("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv")
    st["audit"] = sig
    out["documents"] = out.get("documents", 0) + 1


def _sync_backup(st: dict, out: dict) -> None:
    today = datetime.now().strftime("%Y-%m-%d")
    if st.get("backup_day") == today or not _db_path().exists():
        return
    tmp = Path(tempfile.mkdtemp(prefix="crusher-bk-"))
    try:
        snap = tmp / "snap.db"
        src = sqlite3.connect(f"file:{_db_path().as_posix()}?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)               # consistent copy even while the app is writing
        finally:
            dst.close(); src.close()
        gz = tmp / "snap.db.gz"
        with open(snap, "rb") as a, gzip.open(gz, "wb", compresslevel=6) as b:
            while chunk := a.read(1 << 20):
                b.write(chunk)
        name = f"crusher_data-{today}.db.gz"
        if _cur == "local":
            dstdir = storage_dir() / "backups"
            dstdir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(gz, dstdir / (name + ".tmp"))
            os.replace(dstdir / (name + ".tmp"), dstdir / name)
            keep = max(1, int(_env("LOCAL_BACKUP_KEEP", "14") or 14))
            for old in sorted(dstdir.glob("crusher_data-*.db.gz"))[:-keep]:
                try:
                    old.unlink()
                except OSError:
                    pass
        else:
            _client().upload_file(str(gz), bucket(), _key("backups", name),
                                  ExtraArgs={"ServerSideEncryption": "AES256", "ContentType": "application/gzip"})
            _status["uploaded_total"] += 1
        st["backup_day"] = today
        out["backups"] = out.get("backups", 0) + 1
    finally:
        for f in tmp.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            tmp.rmdir()
        except OSError:
            pass


def _sync_archives(st: dict, out: dict) -> None:
    """Old rows -> archives/<table>/<day>.jsonl.gz (one day at a time, bounded per round)."""
    if time.time() - float(st.get("archive_checked", 0)) < 3600:
        return
    days_keep = max(1, int(_env("S3_ARCHIVE_DAYS", "30") or 30))
    delete = _cur == "s3" and _env("S3_ARCHIVE_DELETE", "false").lower() == "true"
    cutoff = (datetime.now() - timedelta(days=days_keep)).strftime("%Y-%m-%d")
    done = st.setdefault("archived", {})
    budget = 10
    finished_all = True
    with _ro_conn() as con:
        for table in ARCHIVE_TABLES:
            if table not in _tables(con):
                continue
            have = set(done.get(table, []))
            days = [r[0] for r in con.execute(
                f"SELECT DISTINCT substr(timestamp,1,10) d FROM {table} WHERE substr(timestamp,1,10) < ? ORDER BY d", (cutoff,))]
            for day in days:
                if day in have:
                    continue
                if budget <= 0:
                    finished_all = False
                    break
                rows = con.execute(f"SELECT * FROM {table} WHERE substr(timestamp,1,10)=?", (day,)).fetchall()
                if not rows:
                    continue
                buf = io.BytesIO()
                with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6) as g:
                    for r in rows:
                        g.write((json.dumps(dict(r), ensure_ascii=False, default=str) + "\n").encode("utf-8"))
                _put("archives", f"{table}/{day}.jsonl.gz", buf.getvalue(), "application/gzip")
                have.add(day)
                done[table] = sorted(have)
                budget -= 1
                out["archives"] = out.get("archives", 0) + 1
                if delete:
                    _delete_day(table, day)
    if finished_all:
        st["archive_checked"] = time.time()


def _delete_day(table: str, day: str) -> None:
    """Only called after that day's archive file is safely in S3 (S3_ARCHIVE_DELETE=true)."""
    con = sqlite3.connect(_db_path(), timeout=30)
    try:
        con.execute(f"DELETE FROM {table} WHERE substr(timestamp,1,10)=?", (day,))
        con.commit()
    finally:
        con.close()


# ── runner ────────────────────────────────────────────────────────────────
def _round(target: str, out: dict) -> str | None:
    global _cur
    _cur = target
    st = _load_state()
    cfg = _settings()
    steps = (
        lambda: _sync_logo_and_profile(st, cfg, out),
        lambda: _sync_reports(st, out),
        lambda: _sync_audit_csv(st, out),
        lambda: _sync_archives(st, out),
        lambda: _sync_backup(st, out),
    )
    err = None
    for step in steps:               # one failing folder never blocks the others
        try:
            step()
        except Exception as e:       # noqa: BLE001 - disk / network / credentials / permissions
            err = f"{type(e).__name__}: {e}"
            log.warning("%s storage step failed: %s", target, err)
    _save_state(st)
    return err


def sync_once() -> dict:
    """One full round: first the local storage/ folders, then (if S3_BUCKET is set) S3.
    Returns {folder: files uploaded to S3}. Raises nothing - errors are stored in status()."""
    if not _lock.acquire(blocking=False):
        return {}
    try:
        ensure_folders()
        local_out: dict = {}
        lerr = _round("local", local_out)
        _status["local_error"] = lerr
        _status["local_summary"] = local_out
        if local_out:
            log.info("Local storage updated: %s", local_out)
        out: dict = {}
        if not enabled():
            return out
        err = _round("s3", out)
        _status["last_summary"] = out
        _status["last_error"] = err
        if err is None:
            _status["last_ok"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if out:
            log.info("S3 sync uploaded: %s", out)
        return out
    finally:
        _lock.release()


def _loop() -> None:
    _status["running"] = True
    interval = max(30, int(_env("S3_SYNC_INTERVAL", "300") or 300))
    first = True
    while not _stop.is_set():
        try:
            sync_once()
        except Exception:
            log.exception("storage sync round crashed")
        _kick.wait(timeout=20 if first and not _status["last_ok"] else interval)
        first = False
        _kick.clear()
    _status["running"] = False


def start() -> bool:
    """Start the background worker: local storage/ folders always; S3 upload only when S3_BUCKET is set."""
    global _thread
    ensure_folders()
    if _thread and _thread.is_alive():
        return True
    if enabled():
        try:
            import boto3  # noqa: F401
        except ImportError:
            log.warning("S3 cloud storage: boto3 is not installed (pip install boto3)")
            _status["last_error"] = "boto3 is not installed"
    else:
        log.info("S3 cloud storage: off (set S3_BUCKET in .env to turn it on)")
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="storage-sync", daemon=True)
    _thread.start()
    log.info("Local storage folders: %s", storage_dir())
    if enabled():
        log.info("S3 cloud storage: uploading to s3://%s/%s (every %ss)", bucket(), _env("S3_PREFIX"), _env("S3_SYNC_INTERVAL", "300"))
    return True


def stop() -> None:
    _stop.set()
    _kick.set()


def kick() -> None:
    """Ask for an upload round now (after a report is saved / settings change)."""
    _kick.set()


def status() -> dict:
    st = _load_state("s3")
    pending = 0
    d = reports_dir()
    if d.is_dir():
        done = st.get("reports", {})
        for f in d.iterdir():
            if f.suffix.lower() in REPORT_EXT and f.is_file():
                if done.get(f.name) != f"{int(f.stat().st_mtime)}:{f.stat().st_size}":
                    pending += 1
    return {
        "enabled": enabled(),
        "bucket": bucket(),
        "region": _env("S3_REGION", "ap-south-1"),
        "prefix": _env("S3_PREFIX"),
        "folders": list(FOLDERS),
        "localDir": str(storage_dir()),
        "localCounts": {f: sum(1 for x in (storage_dir() / f).rglob("*") if x.is_file()) if (storage_dir() / f).is_dir() else 0 for f in FOLDERS},
        "localError": _status.get("local_error"),
        "running": bool(_thread and _thread.is_alive()),
        "lastOk": _status["last_ok"],
        "lastError": _status["last_error"],
        "lastSummary": _status["last_summary"],
        "uploadedThisRun": _status["uploaded_total"],
        "pendingReports": pending,
        "lastBackupDay": st.get("backup_day"),
        "archiveDays": {t: len(v) for t, v in (st.get("archived") or {}).items()},
    }
