"""
main.py — FastAPI WebSocket + REST API
Crusher Monitor — Kannan Blue Metals
"""

import json
import logging
import subprocess
import threading
import logging.handlers
import asyncio
import math
import cv2
import os
import time as _time
from contextlib import asynccontextmanager
from datetime import datetime

from aiortc import (
    RTCPeerConnection, RTCSessionDescription, VideoStreamTrack,
    RTCConfiguration, RTCIceServer,
)
from aiortc import RTCRtpSender
from av import VideoFrame
from fractions import Fraction

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from camera import crusher_camera
from crusher_logic import crusher_logic
from config import (
    HOST, PORT, LOG_DIR, STATIC_DIR, AUTH_USER, AUTH_PASS, LOG_LEVEL,
    WEBRTC_STUN_URLS, WEBRTC_TURN_URLS, WEBRTC_TURN_USERNAME,
    WEBRTC_TURN_CREDENTIAL, WEBRTC_ICE_TRANSPORT_POLICY,
)
from database import (
    init_db, close_db, save_jaw_state, save_alert, resolve_alert,
    save_vfd_log, save_oee_snapshot, save_shift_report,
    get_alerts_history, get_oee_history, get_vfd_history,
    get_shift_reports, get_state_summary_today, get_period_summary,
    get_vfd_history_range, save_production_event, get_shift_runtime_summary,
    save_audit_record, get_audit_records, get_ideal_crusher_tph,
    save_oee_inputs, reset_oee_inputs,
)
from oee_calculator import estimate_production_tonnes, oee_metrics_payload
from reports import (
    build_shift_pdf, build_shift_csv,
    build_period_pdf, build_period_csv, build_period_excel,
)
import reports as _reports_module
import s3_sync
from vfd_controller import vfd_controller

# ── Logging ──────────────────────────────────────────────────
os.makedirs(LOG_DIR, exist_ok=True)
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.handlers.RotatingFileHandler(
            f"{LOG_DIR}/crusher_yolo.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
        ),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger(__name__)


# ── Background DB save tasks ──────────────────────────────────
_last_vfd_save   = 0.0
_manual = {"on": False, "rpm": 0}   # operator manual override (only while AI says EMPTY)
_last_oee_save   = 0.0
_last_alert_ids  = set()


async def _db_background_task():
    """Runs every second — saves VFD every 5s, OEE every 60s"""
    global _last_vfd_save, _last_oee_save, _last_alert_ids
    try:
        while True:
            try:
                now   = _time.time()
                state = crusher_logic.get_state()

                # Persist an automatically closed shift before its snapshot is lost.
                completed_shift = crusher_logic.take_pending_shift_snapshot()
                if completed_shift:
                    await save_shift_report(completed_shift)

                # ── Save jaw state every frame ──────────────────
                await save_jaw_state(
                    jaw_label      = state.get("jaw_label", "unknown"),
                    confidence     = state.get("jaw_conf", 0.0),
                    machine_status = state.get("machine_status", "STOPPED"),
                    target_vfd_rpm = state.get("target_vfd_rpm", 0),
                    partial_secs   = state.get("partial_secs", 0),
                    empty_secs     = state.get("empty_secs", 0),
                )

                # ── Save VFD log every 5 seconds ────────────────
                if now - _last_vfd_save >= 5:
                    await save_vfd_log(
                        vfd_rpm        = state.get("target_vfd_rpm", 0),
                        jaw_label      = state.get("jaw_label", "unknown"),
                        machine_status = state.get("machine_status", "STOPPED"),
                    )
                    _last_vfd_save = now

                # ── Save OEE snapshot every 60 seconds ──────────
                if now - _last_oee_save >= 60:
                    await save_oee_snapshot(state)
                    _last_oee_save = now

                # ── Save new alerts ─────────────────────────────
                active = state.get("active_alerts", [])
                current_ids = {a["id"] for a in active}

                for alert in active:
                    if alert["id"] not in _last_alert_ids:
                        await save_alert(
                            alert_id = alert["id"],
                            level    = alert["level"],
                            message  = alert["message"],
                        )

                # Resolve alerts no longer active
                for aid in _last_alert_ids - current_ids:
                    await resolve_alert(aid)

                _last_alert_ids = current_ids

            except Exception as e:
                log.error("DB background task error: %s", e)

            await asyncio.sleep(1)
    except asyncio.CancelledError:
        log.info("DB background task cancelled cleanly.")
        raise


async def _vfd_background_task():
    """
    Every 1 s: send target_vfd_rpm to the VFD (only on change).
    Every 5 s: read Status Word + actual Hz from the drive for diagnostics.

    Auto-control only runs when the camera is actively classifying frames.
    When the camera is off (startup, fault, manual-test mode) the background
    task does NOT touch the VFD frequency — manual /api/vfd/set/{hz} commands
    are left intact and the drive holds its last speed.
    """
    last_status_read = 0.0
    _FRAME_STALE_SECS = 30   # warn if no new inference frame for this long
    try:
        while True:
            try:
                cam_state = crusher_camera.get_state()

                # Watchdog the independent live-preview pipeline.
                frame_age = cam_state.get("live_frame_age_s")
                if cam_state.get("cam_status") == "live" and frame_age is not None:
                    if frame_age > _FRAME_STALE_SECS:
                        log.critical(
                            "CAMERA WATCHDOG: live preview frame is %.1fs old — "
                            "capture/preview may be stalled. Restart via POST /api/camera/restart",
                            frame_age,
                        )

                # Do not let a live preview alone activate automatic VFD control.
                # The YOLO worker must have loaded successfully.
                if (
                    cam_state.get("cam_status") == "live"
                    and cam_state.get("inference_status") == "running"
                ):
                    cs_now = crusher_logic.get_state()
                    if _manual["on"] and cs_now.get("jaw_label") != "jaw empty":
                        # Manual is allowed only while EMPTY: feeder filled -> back to AUTO
                        _manual["on"] = False
                        vfd_controller._last_rpm = -1
                        log.info("Manual override cancelled: jaw no longer empty -> AUTO")
                    if _manual["on"]:
                        await vfd_controller.set_speed(_manual["rpm"])
                    else:
                        await vfd_controller.set_speed(cs_now.get("target_vfd_rpm", 0))
                # If inference is unavailable, preserve the drive's last speed.

                now = _time.time()
                if now - last_status_read >= 5:
                    await vfd_controller.read_status()
                    last_status_read = now
            except Exception as e:
                log.error("VFD background task error: %s", e)
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        log.info("VFD background task cancelled cleanly.")
        raise


# ── Lifespan ─────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Starting Crusher Monitor backend...")
    log.info("Starting camera capture and live preview independently of YOLO.")

    # Init database and recover current-shift counters before starting workers.
    await init_db()
    crusher_logic.set_ideal_crusher_tph(await get_ideal_crusher_tph())
    shift_start = crusher_logic.shift.start_time.strftime("%Y-%m-%d %H:%M:%S")
    shift_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    recovered = await get_shift_runtime_summary(shift_start, shift_end)
    crusher_logic.restore_shift_metrics(recovered)

    # Connect VFD Modbus
    await vfd_controller.connect()

    # Auto-start camera on boot. A camera/model failure must not prevent the
    # rest of the monitoring API from starting; /api/camera/restart can retry.
    try:
        crusher_camera.start()
        log.info("Camera capture start requested.")
    except Exception:
        log.exception("Camera could not start during application startup")

    # Start background tasks
    s3_sync.set_settings_provider(_settings_read)
    s3_sync.start()          # AWS S3 uploader (only when S3_BUCKET is set in .env)
    task_db  = asyncio.create_task(_db_background_task())
    task_vfd = asyncio.create_task(_vfd_background_task())

    yield

    log.info("Shutting down...")
    s3_sync.stop()
    task_db.cancel()
    task_vfd.cancel()
    # Wait for tasks to finish their current cycle before touching VFD/DB
    await asyncio.gather(task_db, task_vfd, return_exceptions=True)
    # Close all active WebRTC peers before stopping the camera.
    if webrtc_peers:
        await asyncio.gather(
            *(pc.close() for pc in list(webrtc_peers)),
            return_exceptions=True,
        )
        webrtc_peers.clear()

    await vfd_controller.stop_drive()   # safe-stop the VFD on server shutdown
    await vfd_controller.disconnect()
    crusher_camera.stop()
    await close_db()


# ── App ───────────────────────────────────────────────────────
app = FastAPI(
    title="Crusher Monitor API",
    version="3.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Serve PWA assets at root paths (/css, /js, /icons, /vendor, /assets)
# The multi-file ES-module app references these as absolute root paths.
for _sub in ("css", "js", "icons", "vendor", "assets"):
    _sub_dir = os.path.join(STATIC_DIR, _sub)
    if os.path.isdir(_sub_dir):
        app.mount(f"/{_sub}", StaticFiles(directory=_sub_dir), name=_sub)


@app.get("/health")
async def health():
    return JSONResponse({
        "status"    : "ok",
        "timestamp" : datetime.now().isoformat(),
        "vfd"       : vfd_controller.status.get("connected"),
        "camera"    : crusher_camera.get_state().get("cam_status"),
    })


# ── WebSocket Manager ─────────────────────────────────────────
class ConnectionManager:
    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)
        log.info(f"WebSocket connected. Total: {len(self.active)}")

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)
        log.info(f"WebSocket disconnected. Total: {len(self.active)}")

    async def broadcast(self, data: dict):
        msg  = json.dumps(data)
        dead = []
        for ws in self.active:
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            if ws in self.active:
                self.active.remove(ws)


manager = ConnectionManager()

def _webrtc_ice_servers():
    """Build aiortc ICE servers from backend configuration."""
    servers = [RTCIceServer(urls=url) for url in WEBRTC_STUN_URLS]
    if WEBRTC_TURN_URLS:
        if not WEBRTC_TURN_USERNAME or not WEBRTC_TURN_CREDENTIAL:
            log.warning("TURN URLs configured without TURN credentials; TURN omitted")
        else:
            servers.append(RTCIceServer(
                urls=WEBRTC_TURN_URLS,
                username=WEBRTC_TURN_USERNAME,
                credential=WEBRTC_TURN_CREDENTIAL,
            ))
    return servers


@app.get("/api/webrtc/config")
async def webrtc_config():
    """Return browser ICE configuration. TURN credentials are necessarily
    delivered to the authenticated browser; use narrowly scoped/short-lived
    credentials and protect this endpoint with your application auth in production.
    """
    servers = [{"urls": url} for url in WEBRTC_STUN_URLS]
    if WEBRTC_TURN_URLS and WEBRTC_TURN_USERNAME and WEBRTC_TURN_CREDENTIAL:
        servers.append({
            "urls": WEBRTC_TURN_URLS,
            "username": WEBRTC_TURN_USERNAME,
            "credential": WEBRTC_TURN_CREDENTIAL,
        })
    return JSONResponse({
        "iceServers": servers,
        "iceTransportPolicy": WEBRTC_ICE_TRANSPORT_POLICY,
        "turnConfigured": bool(WEBRTC_TURN_URLS and WEBRTC_TURN_USERNAME and WEBRTC_TURN_CREDENTIAL),
    })


# Active WebRTC sessions. Each browser connection receives the raw RTSP feed;
# YOLO inference continues independently in camera.py.
webrtc_peers: set[RTCPeerConnection] = set()


class CrusherVideoTrack(VideoStreamTrack):
    """20 FPS latest-frame WebRTC track with bounded, millisecond-scale waits.

    It deliberately does not build a frame queue: each send uses the newest
    captured frame. If no new frame is ready, it repeats the previous frame.
    Scheduling is fixed-rate but does not burst to catch up after a late frame.
    """

    # Match the camera's measured ~19-20 FPS output.
    TARGET_FPS = max(
        1,
        min(30, int(os.environ.get("WEBRTC_TARGET_FPS", "20")))
    )
    FRAME_INTERVAL = 1.0 / TARGET_FPS
    CLOCK_RATE = 90000
    # Keep the camera/YOLO source at native resolution, but reduce WebRTC
    # encoder workload. Set WEBRTC_MAX_WIDTH=1920 to retain full HD.
    MAX_WIDTH = max(0, int(os.environ.get("WEBRTC_MAX_WIDTH", "1280")))
    MAX_HEIGHT = max(0, int(os.environ.get("WEBRTC_MAX_HEIGHT", "720")))

    def __init__(self, camera):
        super().__init__()
        self.camera = camera
        self.last_seq = -1
        self.last_frame = None
        self._pts = 0
        self._pts_step = self.CLOCK_RATE // self.TARGET_FPS
        self._time_base = Fraction(1, self.CLOCK_RATE)
        self._next_frame_time = _time.monotonic()
        self._last_age_log = 0.0
        self.frames_sent = 0
        self.repeated_frames = 0

    async def recv(self):
        # Match the measured camera rate (~20 FPS); aiortc's default track
        # clock is 30 FPS and can cause unnecessary repeats for a 20 FPS feed.
        now = _time.monotonic()
        delay = self._next_frame_time - now
        if delay > 0:
            await asyncio.sleep(delay)

        now = _time.monotonic()
        # Never try to "catch up" by sending frames in a burst after a
        # scheduling/encoding delay. If this call is late, restart the cadence
        # from now; otherwise retain the fixed-rate deadline.
        self._next_frame_time = max(
            self._next_frame_time + self.FRAME_INTERVAL,
            now + self.FRAME_INTERVAL,
        )

        # Non-blocking latest-frame read. The method only takes a short lock;
        # avoiding asyncio.to_thread removes executor scheduling overhead from
        # every frame. No FIFO queue is used, so stale frames cannot accumulate.
        frame, seq, raw_timestamp = self.camera.get_raw_frame_snapshot(
            self.last_seq,
            0.0,
            False,
        )

        if frame is not None:
            self.last_seq = seq
            self.last_frame = frame
        elif self.last_frame is not None:
            self.repeated_frames += 1

        if self.last_frame is None:
            import numpy as np
            frame = np.zeros((480, 640, 3), dtype=np.uint8)
        else:
            frame = self.last_frame

        if raw_timestamp and _time.monotonic() - self._last_age_log >= 5.0:
            age_ms = max(0.0, (_time.monotonic() - raw_timestamp) * 1000.0)
            log.info("WebRTC source-frame age: %.1f ms", age_ms)
            self._last_age_log = _time.monotonic()

        height, width = frame.shape[:2]
        if (
            self.MAX_WIDTH > 0 and self.MAX_HEIGHT > 0
            and (width > self.MAX_WIDTH or height > self.MAX_HEIGHT)
        ):
            scale = min(self.MAX_WIDTH / width, self.MAX_HEIGHT / height)
            out_width = max(2, int(width * scale) // 2 * 2)
            out_height = max(2, int(height * scale) // 2 * 2)
            frame = cv2.resize(
                frame, (out_width, out_height),
                interpolation=cv2.INTER_AREA,
            )

        video_frame = VideoFrame.from_ndarray(frame, format="bgr24")
        self.frames_sent += 1
        self._pts += self._pts_step
        video_frame.pts = self._pts
        video_frame.time_base = self._time_base
        return video_frame


# ── WebRTC video endpoint ──────────────────────────────────────

@app.post("/api/webrtc/offer")
async def webrtc_offer(request: Request):
    """Accept a browser SDP offer and return an SDP answer for raw camera video."""
    try:
        payload = await request.json()
        sdp = payload.get("sdp")
        offer_type = payload.get("type", "offer")
        if not sdp or offer_type != "offer":
            return JSONResponse(
                {"error": "A valid WebRTC offer (sdp/type) is required"},
                status_code=400,
            )

        ice_servers = _webrtc_ice_servers()
        pc = RTCPeerConnection(
            configuration=RTCConfiguration(iceServers=ice_servers)
        )
        webrtc_peers.add(pc)

        @pc.on("connectionstatechange")
        async def on_connectionstatechange():
            log.info("WebRTC peer state: %s", pc.connectionState)
            # "disconnected" is often transient (Wi-Fi roam / brief packet
            # loss). Keep the peer alive so ICE can recover; close only terminal
            # states. The browser applies its own short disconnect grace period.
            if pc.connectionState in ("failed", "closed"):
                webrtc_peers.discard(pc)
                await pc.close()

        pc.addTrack(CrusherVideoTrack(crusher_camera))
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type=offer_type)
        )

        # Prefer software H.264 (libx264 in aiortc/PyAV) for lower
        # encode/decode overhead where the browser supports it. Keep every
        # other negotiated video codec after H.264 as a compatibility fallback.
        video_transceiver = next(
            (transceiver for transceiver in pc.getTransceivers()
             if transceiver.kind == "video"),
            None,
        )
        if video_transceiver is not None:
            video_codecs = RTCRtpSender.getCapabilities("video").codecs
            h264_codecs = [
                codec for codec in video_codecs
                if codec.mimeType.lower() == "video/h264"
            ]
            fallback_codecs = [
                codec for codec in video_codecs
                if codec.mimeType.lower() != "video/h264"
            ]

            if h264_codecs:
                video_transceiver.setCodecPreferences(
                    h264_codecs + fallback_codecs
                )
                log.info(
                    "WebRTC video codec preference: H.264 first; "
                    "%d H.264 formats, %d fallback formats",
                    len(h264_codecs),
                    len(fallback_codecs),
                )
            else:
                log.warning(
                    "No H.264 encoder capability found; using default codec order"
                )

        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)

        return JSONResponse({
            "sdp": pc.localDescription.sdp,
            "type": pc.localDescription.type,
        })

    except Exception as exc:
        log.exception("WebRTC offer negotiation failed")
        if "pc" in locals():
            webrtc_peers.discard(pc)
            await pc.close()
        return JSONResponse(
            {"error": f"WebRTC negotiation failed: {exc}"},
            status_code=500,
        )


@app.get("/api/webrtc/status")
async def webrtc_status():
    """Lightweight diagnostics for active server-side WebRTC peers."""
    return JSONResponse({
        "peer_count": len(webrtc_peers),
        "peers": [
            {
                "connection_state": pc.connectionState,
                "ice_connection_state": pc.iceConnectionState,
                "signaling_state": pc.signalingState,
                "ice_gathering_state": pc.iceGatheringState,
            }
            for pc in list(webrtc_peers)
        ],
    })


# ── WebSocket Endpoint ────────────────────────────────────────
@app.websocket("/ws/camera")
async def camera_ws(websocket: WebSocket):
    await manager.connect(websocket)

    try:
        last_sent = 0.0
        update_interval = 0.1  # 10 telemetry updates per second

        while True:
            now = _time.monotonic()

            if now - last_sent >= update_interval:
                state = crusher_camera.get_state()

                # Video uses WebRTC; send telemetry only over WebSocket.
                state.pop("frame", None)
                state["vfd_manual"] = _manual["on"]
                state["vfd_manual_rpm"] = _manual["rpm"]
                await websocket.send_json(state)

                last_sent = now

            await asyncio.sleep(0.02)

    except WebSocketDisconnect:
        log.info("Camera WebSocket disconnected.")

    except Exception:
        log.exception("Camera WebSocket error.")

    finally:
        manager.disconnect(websocket)


# ── REST Endpoints ────────────────────────────────────────────

@app.post("/api/auth/login")
async def auth_login(request: Request):
    """
    Server-side credential check.
    Credentials are read from .env (AUTH_USER / AUTH_PASS).
    Returns 200 + role on success, 401 on failure.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid request body"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "Invalid request body"}, status_code=400)
    username = body.get("username", "")
    password = body.get("password", "")
    if username == AUTH_USER and password == AUTH_PASS:
        await save_audit_record(
            username=AUTH_USER,
            role="Plant Manager",
            ip=request.client.host if request.client else "unknown",
            action="LOGIN",
            details="Successful login",
            verified=True,
        )
        log.info("Login success for user: %s", username)
        return JSONResponse({"ok": True, "role": "Plant Manager", "site": "Chennimalai"})
    await save_audit_record(
        username=username[:100] if isinstance(username, str) else "unknown",
        role="Unknown",
        ip=request.client.host if request.client else "unknown",
        action="LOGIN_FAILED",
        details="Invalid username or password",
        verified=True,
    )
    log.warning("Failed login attempt for user: %s", username)
    return JSONResponse({"ok": False, "error": "Invalid username or password"}, status_code=401)


@app.get("/api/config")
async def get_public_config():
    """
    Returns non-secret backend config for the dashboard to display
    (RTSP host without credentials, VFD profile, etc.).
    """
    import re
    from config import RTSP_URL, MODEL_PATH, VFD_PROFILE, VFD_MODE, VFD_PORT, VFD_ENABLED, VFD_MAX_RPM
    # Strip user:pass@ from RTSP URL before exposing
    rtsp_safe = re.sub(r"://[^@/]+@", "://", RTSP_URL or "")
    return JSONResponse({
        "rtsp_host"   : rtsp_safe,
        "model"       : os.path.basename(MODEL_PATH or ""),
        "vfd_enabled" : VFD_ENABLED,
        "vfd_profile" : VFD_PROFILE,
        "vfd_mode"    : VFD_MODE,
        "vfd_port"    : VFD_PORT if VFD_ENABLED else None,
        "vfd_max_rpm" : VFD_MAX_RPM,
    })


@app.get("/api/status")
async def get_status():
    state    = crusher_camera.get_state()
    vfd_stat = vfd_controller.status
    return JSONResponse({
        "cam_status"          : state.get("cam_status"),
        "machine_status"      : state.get("machine_status"),
        "jaw_label"           : state.get("jaw_label"),
        "jaw_conf"            : state.get("jaw_conf"),
        "target_vfd_rpm"      : state.get("target_vfd_rpm"),
        "camera_fps"          : state.get("camera_fps"),
        "capture_fps"         : state.get("capture_fps"),
        "inference_fps"       : state.get("inference_fps"),
        "live_frame_count"    : state.get("live_frame_count"),
        "live_frame_age_s"    : state.get("live_frame_age_s"),
        "inference_status"    : state.get("inference_status", "starting"),
        "inference_error"     : state.get("inference_error"),
        "frame_count"         : state.get("frame_count"),
        "frame_age_s"         : state.get("frame_age_s"),
        "vfd_connected"       : vfd_stat.get("connected"),
        "vfd_consecutive_errors" : vfd_stat.get("consecutive_errors"),
    })


@app.get("/api/crusher")
async def get_crusher():
    return JSONResponse(crusher_logic.get_state())


@app.get("/api/oee")
async def get_oee():
    state = crusher_logic.get_state()
    shift_start = crusher_logic.shift.start_time.strftime("%Y-%m-%d %H:%M:%S")
    shift_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    summary = await get_shift_runtime_summary(shift_start, shift_end)
    if not summary:
        return JSONResponse(
            {"error": "Could not calculate live shift OEE"},
            status_code=500,
        )
    return JSONResponse({
        "availability_pct" : summary.get("availability_pct"),
        "availability_raw_pct": summary.get("availability_raw_pct"),
        "performance_pct"  : summary.get("performance_pct"),
        "performance_raw_pct": summary.get("performance_raw_pct"),
        "quality_pct"      : summary.get("quality_pct"),
        "oee_pct"          : summary.get("oee_pct"),
        "ideal_crusher_tph": state.get("ideal_crusher_tph"),
        "planned_production_secs": summary.get("planned_production_secs"),
        "theoretical_tonnage": summary.get("theoretical_tonnage"),
        "tonnage_actual"   : (
            summary.get("total_tonnes")
            if summary.get("event_count", 0) else None
        ),
        "tonnage_good"     : (
            summary.get("good_tonnes")
            if summary.get("quality_data_complete") else None
        ),
        "production_event_count": summary.get("event_count", 0),
        "quality_data_complete": summary.get("quality_unknown_events", 0) == 0
        and summary.get("event_count", 0) > 0,
        "state_data_complete": summary.get("state_data_complete", False),
        "availability_basis": summary.get("availability_basis"),
        "availability_status": summary.get("availability_status"),
        "performance_status": summary.get("performance_status"),
        "quality_status": summary.get("quality_status"),
        "overall_status": summary.get("overall_status"),
        "data_quality": summary.get("data_quality"),
        "oee_metrics": oee_metrics_payload(summary),
        "calculation_mode": "live",
        "shift_id": shift_start,
        "calculated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "timer_run"        : state["timer_run"],
        "timer_stuck"      : state["timer_stuck"],
        "timer_no_feed"    : state["timer_no_feed"],
        "timer_idle"       : state["timer_idle"],
        "timer_shift"      : state["timer_shift"],
        "frames_running"   : state["frames_running"],
        "frames_stuck"     : state["frames_stuck"],
        "frames_no_feed"   : state["frames_no_feed"],
    })


@app.get("/api/alerts")
async def get_alerts():
    state = crusher_logic.get_state()
    return JSONResponse({
        "active_alerts" : state["active_alerts"],
        "alert_count"   : state["alert_count"],
    })


@app.get("/api/history")
async def get_history():
    return JSONResponse({"history": crusher_logic.get_history()})


@app.get("/api/snapshot")
async def get_snapshot():
    """Return the newest independent preview as raw JPEG bytes."""
    jpeg, frame_count, frame_age = crusher_camera.get_live_frame()

    if jpeg is None:
        state = crusher_camera.get_state()
        return JSONResponse({
            "error": "No preview frame available",
            "cam_status": state.get("cam_status"),
            "last_error": state.get("last_error"),
        }, status_code=503)

    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "X-Frame-Count": str(frame_count),
            "X-Frame-Age": (
                str(round(frame_age, 3)) if frame_age is not None else ""
            ),
        },
    )


@app.post("/api/tonnage/{tonnes}")
async def add_tonnage(tonnes: float):
    """Backward-compatible total-tonnage increment; quality remains unknown."""
    if not math.isfinite(tonnes) or tonnes < 0 or tonnes > 1000:
        return JSONResponse({"ok": False, "error": "tonnes must be between 0 and 1000"}, status_code=400)
    try:
        await save_production_event(tonnes, good_tonnes=None, source="legacy_api")
        crusher_logic.update_tonnage(tonnes)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({
        "ok": True, "added_total_tonnes": tonnes,
        "quality_recorded": False,
        "message": "Performance data recorded; Quality/OEE remains unavailable until good tonnage is measured.",
    })


@app.post("/api/production/tonnage")
async def add_production_tonnage(request: Request):
    """Record a scale increment with optional measured good tonnage.

    JSON: {"total_tonnes": 2.5, "good_tonnes": 2.3}
    Omit good_tonnes only when quality has not been measured.
    """
    try:
        payload = await request.json()
        total_tonnes = float(payload["total_tonnes"])
        good_value = payload.get("good_tonnes")
        good_tonnes = float(good_value) if good_value is not None else None
        if not math.isfinite(total_tonnes) or total_tonnes < 0 or total_tonnes > 1000:
            raise ValueError("total_tonnes must be between 0 and 1000")
        if good_tonnes is not None and (
            not math.isfinite(good_tonnes) or not 0 <= good_tonnes <= total_tonnes
        ):
            raise ValueError("good_tonnes must be between 0 and total_tonnes")
        await save_production_event(total_tonnes, good_tonnes, source="production_api")
        crusher_logic.update_tonnage(total_tonnes, good_tonnes)
        return JSONResponse({
            "ok": True, "total_tonnes_added": total_tonnes,
            "good_tonnes_added": good_tonnes,
            "quality_recorded": good_tonnes is not None,
        })
    except (KeyError, TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/v1/oee-inputs")
async def add_oee_inputs(request: Request):
    """Save a measured production increment and/or the approved ideal rate."""
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("Request body must be an object")

        total_value = payload.get("total_tonnes")
        good_value = payload.get("good_tonnes")
        rate_value = payload.get("ideal_tph")
        total_tonnes = float(total_value) if total_value not in (None, "") else None
        good_tonnes = float(good_value) if good_value not in (None, "") else None
        ideal_tph = float(rate_value) if rate_value not in (None, "") else None
        production_date = payload.get("production_date")

        await save_oee_inputs(
            total_tonnes=total_tonnes,
            good_tonnes=good_tonnes,
            production_date=production_date,
            ideal_tph=ideal_tph,
        )
        if ideal_tph is not None:
            crusher_logic.set_ideal_crusher_tph(ideal_tph)
        if total_tonnes is not None and production_date == datetime.now().date().isoformat():
            crusher_logic.update_tonnage(total_tonnes, good_tonnes)

        return JSONResponse({
            "ok": True,
            "production_recorded": total_tonnes is not None,
            "quality_recorded": good_tonnes is not None,
            "ideal_tph": ideal_tph,
        })
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/v1/oee-inputs/reset")
async def reset_oee_measurements(request: Request):
    """Reset manual OEE measurements for one date, preserving machine history."""
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("Request body must be an object")
        production_date = payload.get("production_date")
        if not isinstance(production_date, str):
            raise ValueError("production_date is required")
        shift_start = crusher_logic.shift.start_time.strftime("%Y-%m-%d %H:%M:%S")
        result = await reset_oee_inputs(production_date, shift_start)
        crusher_logic.set_ideal_crusher_tph(result["ideal_tph"])
        if production_date == datetime.now().date().isoformat():
            crusher_logic.restore_production_metrics(result["shift_metrics"])
        return JSONResponse({
            "ok": True,
            "production_date": production_date,
            "deleted_events": result["deleted_events"],
            "ideal_tph": result["ideal_tph"],
            "message": "Manual OEE measurements reset; machine history was preserved.",
        })
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/shift/reset")
async def reset_shift():
    # Save shift report before reset
    state = crusher_logic.get_state()
    await save_shift_report(state)
    crusher_logic.reset_shift()
    return JSONResponse({"ok": True, "message": "Shift reset and report saved"})


_POWER_DELAY_S = 8
_power_timer = None


def _power_cancel_pending() -> bool:
    """Stop a waiting restart / power-off. True if one was waiting."""
    global _power_timer
    t, _power_timer = _power_timer, None
    if t is not None and t.is_alive():
        t.cancel()
        return True
    return False


def _is_local_request(request: Request) -> bool:
    ip = request.client.host if request.client else ""
    return ip in ("127.0.0.1", "::1", "localhost") or os.environ.get("ALLOW_REMOTE_POWER", "0") == "1"


@app.post("/api/system/power")
async def system_power(request: Request):
    """Restart / power off THIS PC (kiosk power buttons).
    Only accepted from the PC itself (set ALLOW_REMOTE_POWER=1 in .env to allow other devices).
    Starts an 8 second countdown so the screen can show 'Cancel'."""
    if not _is_local_request(request):
        return JSONResponse({"ok": False, "error": "Power control works only on the kiosk PC itself"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("shutdown", "restart"):
        return JSONResponse({"ok": False, "error": "action must be 'shutdown' or 'restart'"}, status_code=400)
    label = "Power off" if action == "shutdown" else "Restart"
    await save_audit_record(
        username="kiosk", role="Operator",
        ip=request.client.host if request.client else "unknown",
        action="POWER_OFF" if action == "shutdown" else "RESTART",
        details=f"{label} requested from the dashboard", verified=True,
    )
    log.warning("%s requested from the dashboard - starting in %s s", label, _POWER_DELAY_S)
    # The countdown (with Cancel) is shown by the app itself. Windows' own countdown
    # ("You're about to be signed out") is NOT used, so no Windows pop-up appears: we wait here
    # and then run the command with no delay.
    _power_cancel_pending()
    flag = "/s" if action == "shutdown" else "/r"

    def _run_power():
        global _power_timer
        _power_timer = None
        try:
            if os.name == "nt":
                subprocess.Popen(["shutdown", flag, "/f", "/t", "0"], creationflags=0x08000000)
            else:
                _linux_power(action)
        except Exception:
            log.exception("shutdown command failed")

    global _power_timer
    _power_timer = threading.Timer(_POWER_DELAY_S, _run_power)
    _power_timer.daemon = True
    _power_timer.start()
    return JSONResponse({"ok": True, "action": action, "delay_seconds": _POWER_DELAY_S})


def _linux_power(action: str):
    """Linux: power off / reboot. Tries the logged-in user's rights first (systemctl via polkit),
    then passwordless sudo, then plain shutdown/reboot. Windows code path is unchanged."""
    sysd = "poweroff" if action == "shutdown" else "reboot"
    flag = "-h" if action == "shutdown" else "-r"
    tries = [["systemctl", sysd], ["sudo", "-n", "systemctl", sysd],
             ["shutdown", flag, "now"], ["sudo", "-n", "shutdown", flag, "now"]]
    for cmd in tries:
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=20)
            if r.returncode == 0:
                return
            log.warning("%s -> exit %s %s", " ".join(cmd), r.returncode, r.stderr.decode(errors="ignore").strip()[:200])
        except FileNotFoundError:
            continue
    log.error("Linux power command failed. Allow it: sudo visudo -> '%s ALL=(ALL) NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot'", os.environ.get("USER", "user"))


@app.post("/api/system/power/cancel")
async def system_power_cancel(request: Request):
    """Cancel a pending restart / power off (during the countdown)."""
    if not _is_local_request(request):
        return JSONResponse({"ok": False, "error": "Power control works only on the kiosk PC itself"}, status_code=403)
    if _power_cancel_pending():
        log.warning("Power request cancelled")
        return JSONResponse({"ok": True, "error": ""})
    if os.name != "nt":
        return JSONResponse({"ok": False, "error": "Nothing to cancel"})
    # nothing of ours pending - also drop a Windows countdown started by someone else
    r = subprocess.run(["shutdown", "/a"], capture_output=True, creationflags=0x08000000)
    log.warning("Power request cancelled (exit %s)", r.returncode)
    return JSONResponse({"ok": r.returncode == 0, "error": "" if r.returncode == 0 else "Nothing to cancel"})


@app.post("/api/camera/restart")
async def restart_camera():
    log.info("Manual camera restart requested via API.")
    await crusher_camera.restart()
    return JSONResponse({"ok": True, "message": "Camera restart initiated."})


@app.get("/api/camera/status")
async def camera_status():
    state = crusher_camera.get_state()
    return JSONResponse({
        "cam_status": state.get("cam_status"),
        "camera_fps": state.get("camera_fps"),
        "capture_fps": state.get("capture_fps"),
        "inference_fps": state.get("inference_fps"),
        "live_frame_count": state.get("live_frame_count"),
        "live_frame_age_s": state.get("live_frame_age_s"),
        "inference_status": state.get("inference_status", "starting"),
        "inference_error": state.get("inference_error"),
        "frame_count": state.get("frame_count"),
        "frame_age_s": state.get("frame_age_s"),
        "last_error": state.get("last_error"),
    })


@app.get("/api/v1/live")
async def pwa_live():
    """PWA dashboard: live snapshot in the shape the JS service expects."""
    cam  = crusher_camera.get_state()
    cs   = crusher_logic.get_state()
    vfd  = vfd_controller.status

    machine_status = cs.get("machine_status", "STOPPED")
    jaw_label      = cs.get("jaw_label", "unknown")
    jaw_conf       = cs.get("jaw_conf", 0.0)
    target_rpm     = cs.get("target_vfd_rpm", 0)
    target_hz      = round(target_rpm * 50 / 1500, 1)
    actual_rpm     = vfd.get("actual_rpm") or 0
    actual_hz      = round(actual_rpm * 50 / 1500, 1)
    sw             = vfd.get("status_word") or {}

    MACHINE_TO_CRUSHER = {
        "NORMAL": "RUNNING", "STONE STUCK": "WARNING",
        "NO RAW MATERIAL": "RUNNING", "STOPPED": "STOPPED", "FAULT": "FAULT",
    }
    JAW_TO_AI = {
        "jaw filled": "FULL", "jaw partially filled": "PARTIAL", "jaw empty": "EMPTY",
    }

    if vfd.get("connected"):
        if sw.get("tripped"):  drive_status = "Fault"
        elif sw.get("running"): drive_status = "Running"
        else:                   drive_status = "Stopped"
    elif machine_status == "FAULT":                                        drive_status = "Fault"
    elif machine_status in ("NORMAL", "STONE STUCK", "NO RAW MATERIAL"):   drive_status = "Running"
    else:                                                                   drive_status = "Stopped"

    ai_state = JAW_TO_AI.get(jaw_label, "EMPTY")

    return JSONResponse({
        "timestamp" : datetime.now().isoformat() + "Z",
        "connection": {"source": "api", "online": cam.get("cam_status") == "live"},
        "crusher"   : {
            "status"        : MACHINE_TO_CRUSHER.get(machine_status, "STOPPED"),
            "motorCurrentA" : None,
        },
        "feeder"    : {
            "aiState"    : ai_state,
            "confidence" : round(jaw_conf * 100),
            "detectedAt" : datetime.now().isoformat() + "Z",
            "detecting"  : cam.get("cam_status") == "live",
        },
        "vfd"       : {
            "requestedMode": "MANUAL" if _manual["on"] else "AUTO",
            "mode"         : "MANUAL" if _manual["on"] else "AUTO",
            "manualHz"     : round(_manual["rpm"] * 50 / 1500, 1) if _manual["rpm"] else target_hz,
            "commandHz"    : round(_manual["rpm"] * 50 / 1500, 1) if _manual["on"] else target_hz,
            "outputHz"     : actual_hz if actual_hz > 0 else (round(_manual["rpm"] * 50 / 1500, 1) if _manual["on"] else target_hz),
            "autoHz"       : target_hz,
            "manualAllowed": ai_state == "EMPTY",
            "atMax"        : target_rpm >= 1290,
            "interlock"    : machine_status == "FAULT",
            "driveStatus"  : drive_status,
        },
    })


@app.get("/api/v1/vfd/trend")
async def pwa_vfd_trend(minutes: int = 10):
    """PWA dashboard: VFD Hz trend — [{t: epoch_ms, hz: float}]."""
    data = await get_vfd_history(minutes)
    trend = []
    for row in reversed(data):   # DB returns DESC, we need ASC
        try:
            ts = datetime.strptime(row["timestamp"], "%Y-%m-%d %H:%M:%S")
            hz = round(int(row["vfd_hz"]) * 50 / 1500, 1)   # vfd_hz column stores RPM
            trend.append({"t": int(ts.timestamp() * 1000), "hz": hz})
        except Exception:
            pass
    return JSONResponse(trend)


@app.get("/api/v1/alerts")
async def pwa_alerts(limit: int = 100):
    """PWA dashboard: alert history in the shape the JS service expects."""
    data = await get_alerts_history(limit)
    alerts = []
    for a in data:
        alert_id = a.get("alert_id", "UNKNOWN")
        alerts.append({
            "id"         : str(a["id"]),
            "severity"   : a.get("level", "info"),
            "type"       : alert_id.upper().replace("-", "_"),
            "title"      : alert_id.replace("-", " ").replace("_", " ").title(),
            "description": a.get("message", ""),
            "time"       : a["timestamp"].replace(" ", "T") + "Z",
            "read"       : bool(a.get("resolved", 0)),
            "source"     : "Jaw Crusher",
        })
    return JSONResponse(alerts)


@app.post("/api/v1/audit")
async def pwa_audit_create(request: Request):
    """Persist an audit event; user and role are client claims, not authenticated identity."""
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected a JSON object"}, status_code=400)

    fields = {
        "action": (64, True),
        "details": (2000, False),
        "prev": (500, False),
        "next": (500, False),
        "username": (100, False),
        "role": (100, False),
    }
    values = {}
    for name, (max_length, required) in fields.items():
        value = payload.get(name, "")
        if not isinstance(value, str) or len(value) > max_length:
            return JSONResponse({"error": f"Invalid {name}"}, status_code=400)
        if required and not value.strip():
            return JSONResponse({"error": f"{name} is required"}, status_code=400)
        values[name] = value.strip()

    action = values["action"]
    if not action.replace("_", "").isalnum() or not action.isascii():
        return JSONResponse({"error": "Invalid action"}, status_code=400)
    ip = request.client.host if request.client else "unknown"
    record = await save_audit_record(
        username=values["username"] or "unknown",
        role=values["role"] or "Unknown",
        ip=ip,
        action=action,
        details=values["details"],
        prev=values["prev"],
        next=values["next"],
    )
    return JSONResponse({**record, "verified": False, "ipSimulated": False}, status_code=201)


@app.get("/api/v1/audit")
async def pwa_audit_list(
    from_date: str = Query(default=None, alias="from"),
    to_date: str = Query(default=None, alias="to"),
    user: str = "",
    role: str = "",
    action: str = "",
    ip: str = "",
    limit: int = Query(default=2000, ge=1, le=5000),
):
    """Return persisted audit events for the UI and downloadable reports."""
    for value in (from_date, to_date):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                return JSONResponse(
                    {"error": "Dates must use YYYY-MM-DD"}, status_code=400
                )
    data = await get_audit_records(
        limit=limit,
        from_date=from_date,
        to_date=to_date,
        user=user or None,
        role=role or None,
        action=action or None,
        ip=ip or None,
    )
    records = []
    for record in data:
        record["ts"] = record.pop("timestamp")
        record["verified"] = bool(record["verified"])
        record["ipSimulated"] = False
        records.append(record)
    return JSONResponse(records)


@app.get("/api/v1/analytics")
async def pwa_analytics(
    from_date: str = Query(default=None, alias="from"),
    to_date: str = Query(default=None, alias="to"),
    label: str = "",
):
    """PWA dashboard: analytics summary for a date range."""
    from datetime import date as _date
    today     = _date.today().isoformat()
    from_date = from_date or today
    to_date   = to_date   or today
    try:
        from_dt = datetime.strptime(from_date, "%Y-%m-%d").date()
        to_dt = datetime.strptime(to_date, "%Y-%m-%d").date()
        if to_dt < from_dt:
            raise ValueError("to_date must be on or after from_date")
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "expected_format": "YYYY-MM-DD"}, status_code=400)

    summary  = await get_period_summary(from_date, to_date)
    if not summary:
        return JSONResponse({"error": "Could not calculate analytics for the requested period"}, status_code=500)
    vfd_data = await get_vfd_history_range(
        summary.get("period_start", f"{from_date} 00:00:00"),
        summary.get("period_end", f"{to_date} 23:59:59"),
    )

    run      = summary.get("run_secs",     0) or 0
    stuck    = summary.get("stuck_secs",   0) or 0
    no_feed  = summary.get("no_feed_secs", 0) or 0
    idle     = summary.get("idle_secs", 0) or 0
    state_complete = summary.get("state_data_complete", False)
    production_available = summary.get("production_data_available", False)
    avail    = summary.get("availability_pct")
    perf     = summary.get("performance_pct")
    quality  = summary.get("quality_pct")
    overall  = summary.get("oee_pct")
    oee_metrics = oee_metrics_payload(summary)
    # avg/peak Hz — vfd_hz column stores RPM, convert to Hz
    avg_hz  = round((summary.get("avg_vfd_hz", 0) or 0) * 50 / 1500, 1)
    peak_hz = round((summary.get("peak_vfd_hz", 0) or 0) * 50 / 1500, 1)

    # ── Estimated figures when no scale / full state telemetry is available ──────
    # Estimate only operating output: rated capacity x run time x running VFD rate.
    observed = summary.get("observed_secs", 0) or 0
    tonnage_actual = summary.get("tonnage_actual")
    prod_estimated = False
    avail_estimated = avail is None
    perf_estimated = False
    ref_hz = 0.0
    try:
        ref_hz = float((_settings_read() or {}).get("freqEmpty") or 0) or float(os.environ.get("MAX_FREQ_HZ", "50"))
    except Exception:
        ref_hz = float(os.environ.get("MAX_FREQ_HZ", "50"))
    ideal_tph = summary.get("ideal_crusher_tph") or float(os.environ.get("IDEAL_TPH", "0") or 0)
    if avail is None and observed > 0:
        avail = round(min(100.0, run / observed * 100.0), 1)
    running_vfd_samples = summary.get("running_vfd_samples", 0) or 0
    avg_running_hz = (
        float(summary["avg_running_vfd_hz"]) * 50 / 1500
        if summary.get("avg_running_vfd_hz") is not None else None
    )
    if (
        tonnage_actual is None
        and ideal_tph > 0
        and ref_hz > 0
        and running_vfd_samples > 0
        and avg_running_hz is not None
    ):
        tonnage_estimate = estimate_production_tonnes(
            run_secs=run,
            ideal_tph=ideal_tph,
            average_running_hz=avg_running_hz,
            reference_hz=ref_hz,
        )
        if tonnage_estimate is not None:
            tonnage_actual = round(tonnage_estimate, 1)
            prod_estimated = True
            production_available = True
    if (
        perf is None
        and avg_running_hz is not None
        and ref_hz > 0
        and run > 0
        and running_vfd_samples > 0
    ):
        perf = round(min(100.0, avg_running_hz / ref_hz * 100.0), 1)
        perf_estimated = True
    runtime_ok = bool(summary.get("runtime_data_available")) or observed > 0
    downtime_est = max(0, observed - run) if observed > 0 else None

    trend = []
    for row in reversed(vfd_data):
        ts_str = row.get("timestamp", "")
        if ts_str[:10] < from_date or ts_str[:10] > to_date:
            continue
        try:
            ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
            hz = round(int(row["vfd_hz"]) * 50 / 1500, 1)
            trend.append({"t": int(ts.timestamp() * 1000), "hz": hz})
        except Exception:
            pass

    return JSONResponse({
        "period"        : {
            "from": from_date, "to": to_date, "label": label,
            "days": summary.get("days", 1),
            "mode": summary.get("calculation_mode"),
            "shiftId": summary.get("shift_id"),
            "generatedAt": summary.get("calculated_at"),
        },
        "source"        : "api",
        "runtimeSec"    : run if runtime_ok else None,
        "observedRuntimeSec": run,
        "elapsedSec"    : summary.get("planned_production_secs", 0),
        "downtimeSec"   : max(
            0, (summary.get("planned_production_secs", 0) or 0) - run
        ) if state_complete else (
            stuck + no_feed + idle
            if summary.get("runtime_data_available") else downtime_est
        ),
        "plannedProductionSec": summary.get("planned_production_secs", 0),
        "observedStateSec": summary.get("observed_secs", 0),
        "stateDataComplete": state_complete,
        "runtimeDataComplete": state_complete,
        "unobservedSec" : max(
            0, (summary.get("planned_production_secs", 0) or 0)
            - (summary.get("observed_secs", 0) or 0)
        ),
        "idleSec"       : idle,
        "feederRuntimeSec": run if summary.get("runtime_data_available") else None,
        "vfdRuntimeSec" : run if summary.get("runtime_data_available") else None,
        "outputT"       : tonnage_actual,
        "productionEstimated": prod_estimated,
        "productionBasis": {
            "method": "estimated" if prod_estimated else ("measured" if tonnage_actual is not None else None),
            "idealTph": ideal_tph or None,
            "avgRunningHz": round(avg_running_hz, 1) if avg_running_hz is not None else None,
            "referenceHz": ref_hz or None,
            "runSec": run,
        },
        "goodOutputT"   : (
            summary.get("tonnage_good")
            if summary.get("quality_data_complete") else None
        ),
        "productionAvailable": production_available,
        "runtimeAvailable": runtime_ok,
        "downtimeAvailable": runtime_ok,
        "avgTph"        : round(
            (tonnage_actual or 0) / (run / 3600), 2
        ) if production_available and run > 0 and (state_complete or prod_estimated) else None,
        "idealTph"      : summary.get("ideal_crusher_tph", 0),
        "states"        : {"EMPTY": no_feed, "PARTIAL": stuck, "FULL": run},
        "detections"    : {"EMPTY": 0, "PARTIAL": 0, "FULL": 0},
        "vfd"           : {
            "avgHz"        : avg_hz,
            "minHz"        : 0,
            "maxHz"        : peak_hz,
            "trend"        : trend,
            "manualPeriods": [],
        },
        "stopEvents"    : [],
        "alerts"        : {
            "total": summary.get("total_alerts", 0), "fault": 0,
            "warning": 0, "info": summary.get("total_alerts", 0), "manual": 0,
        },
        "oee_metrics"   : oee_metrics,
        "oee"           : {
            "availability": avail,
            "availabilityRaw": summary.get("availability_raw_pct"),
            "availabilityBasis": summary.get("availability_basis") if not avail_estimated else "observed_telemetry",
            "availabilityStatus": summary.get("availability_status") if not avail_estimated else "Run time / observed time",
            "performance": perf,
            "performanceStatus": summary.get("performance_status") if not perf_estimated else "Estimated from drive speed",
            "quality": quality,
            "qualityStatus": summary.get("quality_status"),
            "overall": overall,
            "overallStatus": summary.get("overall_status"),
            "performanceRaw": summary.get("performance_raw_pct"),
            "isComplete": (
                None not in (avail, perf, quality, overall)
                and summary.get("data_quality", {}).get("is_complete", False)
            ),
            "qualityDataComplete": summary.get("quality_data_complete", False),
            "qualityUnknownEvents": summary.get("quality_unknown_events", 0),
            "productionEvents": summary.get("production_event_count", 0),
            "dataQuality": summary.get("data_quality", {}),
            "metrics": oee_metrics,
        },
        "days"          : [],
    })


@app.get("/api/v1/machines/feeder-1/status")
async def flutter_machine_status():
    """Flutter app compatible endpoint"""
    state = crusher_camera.get_state()
    cs    = crusher_logic.get_state()
    return JSONResponse({
        "cam_status"      : state.get("cam_status"),
        "machine_status"  : cs.get("machine_status"),
        "jaw_label"       : cs.get("jaw_label"),
        "jaw_conf"        : cs.get("jaw_conf"),
        "target_vfd_rpm"  : cs.get("target_vfd_rpm"),
        "availability_pct": cs.get("availability_pct"),
        "performance_pct" : cs.get("performance_pct"),
        "quality_pct"     : cs.get("quality_pct"),
        "oee_pct"         : cs.get("oee_pct"),
        "active_alerts"   : cs.get("active_alerts"),
        "timer_run"       : cs.get("timer_run"),
        "timer_stuck"     : cs.get("timer_stuck"),
        "timer_no_feed"   : cs.get("timer_no_feed"),
        "camera_fps"      : state.get("camera_fps"),
        "shift"           : cs.get("shift"),
    })


# ── NEW DB History Endpoints ──────────────────────────────────

@app.get("/api/db/alerts")
async def db_alerts(limit: int = 100):
    """Get alert history from database"""
    data = await get_alerts_history(limit)
    return JSONResponse({"alerts": data, "count": len(data)})


@app.get("/api/db/oee")
async def db_oee(hours: int = 24):
    """Get OEE history from database"""
    data = await get_oee_history(hours)
    return JSONResponse({"oee_history": data, "count": len(data)})


@app.get("/api/db/vfd")
async def db_vfd(minutes: int = 60):
    """Get VFD history from database"""
    data = await get_vfd_history(minutes)
    return JSONResponse({"vfd_logs": data, "count": len(data)})


@app.get("/api/db/shifts")
async def db_shifts(limit: int = 30):
    """Get shift reports from database"""
    data = await get_shift_reports(limit)
    return JSONResponse({"shift_reports": data, "count": len(data)})


@app.get("/api/db/summary")
async def db_summary():
    """Get today's state summary from database"""
    data = await get_state_summary_today()
    return JSONResponse({"summary": data})


# ── Persistent operator settings (profile, company, frequencies, support) ──
import sqlite3 as _sqlite3

_SETTINGS_KEYS = {
    "companyName", "plantName", "companyLogo", "profileName", "profileRole", "profilePhoto",
    "freqFull", "freqPartial", "freqEmpty", "manualMin", "manualMax", "manualDefault",
    "supportPhone", "supportCountryCode", "supportEmail", "mailTo", "authSession", "theme", "demoPassword",
}
_SETTINGS_DB = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "crusher_data.db")


_SETTINGS_JSON = os.path.join(os.path.dirname(_SETTINGS_DB) or ".", "settings_backup.json")


def _settings_mirror(data: dict) -> None:
    """Second copy (plain JSON) so a locked/odd database never loses operator settings."""
    try:
        tmp = _SETTINGS_JSON + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _SETTINGS_JSON)
    except Exception:
        log.exception("settings mirror write failed")


def _settings_mirror_read() -> dict:
    try:
        with open(_SETTINGS_JSON, encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _settings_conn():
    con = _sqlite3.connect(_SETTINGS_DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT)")
    return con


def _company_name() -> str:
    try:
        return str((_settings_read() or {}).get("companyName") or "").strip() or "Kannan Blue Metals"
    except Exception:
        return "Kannan Blue Metals"


def _settings_read() -> dict:
    data = _settings_mirror_read()
    try:
        con = _settings_conn()
        try:
            data.update({k: json.loads(v) for k, v in con.execute("SELECT key, value FROM app_settings")})
        finally:
            con.close()
    except Exception:
        log.exception("settings db read failed (using JSON copy)")
    return data


# Reports (PDF / CSV / Excel) use the company name, plant and logo saved in Profile > Company.
_reports_module.set_profile_provider(_settings_read)


def _settings_write(partial: dict) -> dict:
    merged = _settings_mirror_read()
    merged.update(partial)
    _settings_mirror(merged)          # always keep the JSON copy current
    s3_sync.kick()                    # logo / profile changes go to S3 soon
    try:
        return _settings_write_db(partial, merged)
    except Exception:
        log.exception("settings db write failed (JSON copy saved)")
        return merged


def _settings_write_db(partial: dict, merged: dict) -> dict:
    con = _settings_conn()
    try:
        now = datetime.now().isoformat(timespec="seconds")
        for k, v in partial.items():
            con.execute(
                "INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (k, json.dumps(v), now),
            )
        con.commit()
        return {**merged, **{k: json.loads(v) for k, v in con.execute("SELECT key, value FROM app_settings")}}
    finally:
        con.close()


@app.get("/api/v1/settings")
async def settings_get():
    """Operator settings stored in the database (survive browser/profile resets)."""
    try:
        return JSONResponse({"ok": True, "settings": await asyncio.to_thread(_settings_read)})
    except Exception as e:
        log.exception("settings read failed")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@app.post("/api/v1/settings")
async def settings_save(request: Request):
    """Save a partial settings object. Unknown keys are ignored."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("JSON object expected")
        partial = {k: v for k, v in body.items() if k in _SETTINGS_KEYS}
        if len(json.dumps(partial)) > 4_000_000:
            return JSONResponse({"ok": False, "error": "Settings too large (image?)"}, status_code=413)
        saved = await asyncio.to_thread(_settings_write, partial)
        return JSONResponse({"ok": True, "settings": saved})
    except Exception as e:
        log.exception("settings save failed")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


# ── Saved report files (everything downloaded from Analytics is kept here) ──
from fastapi.responses import FileResponse as _FileResponse

REPORTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports")
_REPORT_EXT = {".pdf": "application/pdf", ".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".jpg": "image/jpeg"}
_MAX_REPORT_BYTES = 60 * 1024 * 1024


def _safe_report_name(name: str) -> str:
    name = os.path.basename((name or "").replace("\\", "/")).strip()
    base, ext = os.path.splitext(name)
    ext = ext.lower()
    if ext not in _REPORT_EXT:
        raise ValueError("Only .pdf, .csv, .xlsx and .jpg files are stored")
    base = "".join(c for c in base if c.isalnum() or c in " ._-()")[:120].strip(" .") or "report"
    return base + ext


@app.post("/api/v1/files")
async def files_save(request: Request, name: str = ""):
    """Keep a copy of a report the operator downloaded (raw file body)."""
    try:
        fname = _safe_report_name(name)
        data = await request.body()
        if not data or len(data) > _MAX_REPORT_BYTES:
            return JSONResponse({"ok": False, "error": "Empty or too large"}, status_code=400)
        os.makedirs(REPORTS_DIR, exist_ok=True)
        path = os.path.join(REPORTS_DIR, fname)
        if os.path.exists(path):
            b, e = os.path.splitext(fname)
            fname = f"{b}_{datetime.now().strftime('%H%M%S')}{e}"
            path = os.path.join(REPORTS_DIR, fname)
        await asyncio.to_thread(lambda: open(path, "wb").write(data))
        s3_sync.kick()                    # new report -> S3 reports/
        return JSONResponse({"ok": True, "name": fname})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception as e:
        log.exception("report save failed")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@app.get("/api/v1/cloud-storage")
async def cloud_storage_status():
    """AWS S3 upload status for the Profile page (no keys are ever returned)."""
    return JSONResponse({"ok": True, **await asyncio.to_thread(s3_sync.status)})


@app.post("/api/v1/cloud-storage/sync")
async def cloud_storage_sync():
    """'Sync now' - runs one upload round and reports the result."""
    out = await asyncio.to_thread(s3_sync.sync_once)     # always refreshes the local storage/ folders
    st = await asyncio.to_thread(s3_sync.status)
    if st.get("localError"):
        return JSONResponse({"ok": False, "error": st["localError"], **st}, status_code=500)
    if s3_sync.enabled() and st["lastError"]:
        return JSONResponse({"ok": False, "error": st["lastError"], **st}, status_code=502)
    return JSONResponse({"ok": True, "uploaded": out, **st})


@app.get("/api/v1/files")
async def files_list():
    """List saved report files, newest first."""
    items = []
    if os.path.isdir(REPORTS_DIR):
        for n in os.listdir(REPORTS_DIR):
            ext = os.path.splitext(n)[1].lower()
            fp = os.path.join(REPORTS_DIR, n)
            if ext in _REPORT_EXT and os.path.isfile(fp):
                st = os.stat(fp)
                items.append({"name": n, "type": ext[1:], "size": st.st_size,
                              "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
    items.sort(key=lambda x: x["modified"], reverse=True)
    return JSONResponse({"ok": True, "folder": REPORTS_DIR, "files": items})


@app.get("/api/v1/files/{name}")
async def files_get(name: str, download: int = 0):
    try:
        fname = _safe_report_name(name)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Bad file name"}, status_code=400)
    path = os.path.join(REPORTS_DIR, fname)
    if not os.path.isfile(path):
        return JSONResponse({"ok": False, "error": "File not found"}, status_code=404)
    disp = "attachment" if download else "inline"
    return _FileResponse(path, media_type=_REPORT_EXT[os.path.splitext(fname)[1].lower()],
                         headers={"Content-Disposition": f'{disp}; filename="{fname}"'})


@app.delete("/api/v1/files/{name}")
async def files_delete(name: str):
    try:
        fname = _safe_report_name(name)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Bad file name"}, status_code=400)
    path = os.path.join(REPORTS_DIR, fname)
    if not os.path.isfile(path):
        return JSONResponse({"ok": False, "error": "File not found"}, status_code=404)
    os.remove(path)
    return JSONResponse({"ok": True})


# ── VFD Endpoints ────────────────────────────────────────────

@app.get("/api/vfd/status")
async def vfd_status():
    """Live Modbus connection status and write counters."""
    return JSONResponse(vfd_controller.status)


@app.post("/api/vfd/set/{rpm}")
async def vfd_set(rpm: int):
    """
    Manually override the VFD speed (0–1000 RPM).
    0 sends the stop command.
    """
    if rpm < 0 or rpm > 1500:
        return JSONResponse({"ok": False, "error": "rpm must be 0–1500"}, status_code=400)
    if crusher_logic.get_state().get("jaw_label") != "jaw empty":
        return JSONResponse({"ok": False, "error": "Manual control is allowed only while the feeder is EMPTY"}, status_code=409)
    _manual["on"], _manual["rpm"] = True, rpm
    vfd_controller._last_rpm = -1         # force write even if value unchanged
    await vfd_controller.set_speed(rpm)
    return JSONResponse({"ok": True, "rpm": rpm})


@app.post("/api/vfd/auto")
async def vfd_auto():
    """Return to AI automatic control."""
    _manual["on"] = False
    vfd_controller._last_rpm = -1
    return JSONResponse({"ok": True, "mode": "AUTO"})


@app.post("/api/vfd/stop")
async def vfd_force_stop():
    """Send stop command to VFD immediately."""
    await vfd_controller.stop_drive()
    return JSONResponse({"ok": True, "message": "Stop command sent to VFD."})


@app.post("/api/vfd/reset-fault")
async def vfd_reset_fault():
    """
    Send the ABB fault-reset command (CW = 0x04FF).
    Use after the drive has tripped — e.g. overcurrent, undervoltage.
    """
    await vfd_controller.reset_fault()
    return JSONResponse({"ok": True, "message": "Fault-reset command sent to VFD."})


# ── Report Endpoints ─────────────────────────────────────────

@app.get("/api/reports/shift-pdf")
async def report_shift_pdf(limit: int = 20):
    """
    Generate and return a PDF containing the last `limit` shift reports.
    The browser receives it as a file download.
    """
    try:
        rows       = await get_shift_reports(limit)
        live_state = crusher_logic.get_state()
        pdf_bytes  = await asyncio.to_thread(build_shift_pdf, rows, live_state)
        filename   = f"crusher_shift_report_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf"
        return Response(
            content     = pdf_bytes,
            media_type  = "application/pdf",
            headers     = {"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        log.error("PDF report error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/reports/shift-csv")
async def report_shift_csv(limit: int = 20):
    """
    Generate and return a CSV file with a Daily Summary header block
    followed by the last `limit` shift reports.
    """
    try:
        rows       = await get_shift_reports(limit)
        live_state = crusher_logic.get_state()
        csv_text   = build_shift_csv(rows, live_state)
        filename   = f"crusher_shift_report_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        return Response(
            content     = csv_text,
            media_type  = "text/csv",
            headers     = {"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        log.error("CSV report error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


# ── Period Report Endpoints (DB-based, any date range) ───────

def _period_dates(period: str, from_date: str = "", to_date: str = "") -> tuple[str, str, str]:
    """Return (from_date, to_date, label) for a given period string."""
    from datetime import date, timedelta
    today = date.today()
    if period == "1w":
        return (today - timedelta(days=6)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"), "1 Week"
    if period == "1m":
        return (today - timedelta(days=29)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"), "1 Month"
    if period == "custom" and from_date and to_date:
        return from_date, to_date, "Custom Range"
    # default: 1d
    td = today.strftime("%Y-%m-%d")
    return td, td, "1 Day"


@app.get("/api/reports/pdf")
async def report_pdf(
    period: str   = "1d",
    from_date: str = "",
    to_date: str   = "",
):
    """
    Generate PDF for any period.
    ?period=1d|1w|1m|custom  &from_date=YYYY-MM-DD &to_date=YYYY-MM-DD
    """
    try:
        fd, td, label = _period_dates(period, from_date, to_date)
        summary   = await get_period_summary(fd, td)
        pdf_bytes = await asyncio.to_thread(build_period_pdf, summary, label, fd, td)
        filename  = f"crusher_report_{fd}_{td}.pdf"
        return Response(
            content    = pdf_bytes,
            media_type = "application/pdf",
            headers    = {"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        log.error("PDF report error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/reports/csv")
async def report_csv(
    period: str   = "1d",
    from_date: str = "",
    to_date: str   = "",
):
    """Generate CSV for any period."""
    try:
        fd, td, label = _period_dates(period, from_date, to_date)
        summary  = await get_period_summary(fd, td)
        csv_text = await asyncio.to_thread(build_period_csv, summary, label, fd, td)
        filename = f"crusher_report_{fd}_{td}.csv"
        return Response(
            content    = csv_text,
            media_type = "text/csv",
            headers    = {"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        log.error("CSV report error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/reports/excel")
async def report_excel(
    period: str   = "1d",
    from_date: str = "",
    to_date: str   = "",
):
    """Generate Excel .xlsx for any period."""
    try:
        fd, td, label  = _period_dates(period, from_date, to_date)
        summary        = await get_period_summary(fd, td)
        excel_bytes    = await asyncio.to_thread(build_period_excel, summary, label, fd, td)
        filename       = f"crusher_report_{fd}_{td}.xlsx"
        return Response(
            content    = excel_bytes,
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers    = {"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        log.error("Excel report error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


# ── MJPEG Stream ──────────────────────────────────────────────

@app.get("/stream/mjpeg")
async def mjpeg_stream():
    """Serve the independent latest-JPEG preview as a continuous MJPEG stream."""

    async def generate():
        last_frame_count = -1
        while True:
            jpeg, frame_count, frame_age = crusher_camera.get_live_frame()

            if jpeg is not None and frame_count != last_frame_count:
                last_frame_count = frame_count
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                    + jpeg
                    + b"\r\n"
                )
            elif frame_age is not None and frame_age > 5:
                await asyncio.sleep(0.1)
            else:
                # Short wait only when there is no newly published frame.
                await asyncio.sleep(0.01)

    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Accel-Buffering": "no",
        },
    )


# ── E-mail a saved report ────────────────────────────────────
import smtplib as _smtplib
import ssl as _ssl
import mimetypes as _mimetypes
from email.message import EmailMessage as _EmailMessage


_MAIL_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mail_config.json")
_mail_lock = threading.Lock()


def _mail_cfg() -> dict:
    """Mail settings: saved in-app (mail_config.json) first, then SMTP_* in .env."""
    saved = {}
    try:
        with open(_MAIL_JSON, encoding="utf-8") as f:
            saved = json.load(f) or {}
    except (OSError, ValueError):
        pass
    def pick(key, env, default=""):
        return str(saved.get(key) or os.environ.get(env, "") or default).strip()
    host = pick("host", "SMTP_HOST")
    user = pick("user", "SMTP_USER")
    pwd = str(saved.get("password") or os.environ.get("SMTP_PASSWORD", ""))
    if "gmail" in host.lower() or "gmail" in user.lower() or "googlemail" in host.lower():
        pwd = pwd.replace(" ", "")          # Google shows app passwords in groups of 4
    try:
        port = int(pick("port", "SMTP_PORT", "587") or 587)
    except ValueError:
        port = 587
    return {"host": host, "port": port, "user": user, "password": pwd,
            "sender": pick("sender", "SMTP_FROM") or user}


def _send_report_mail(path: str, fname: str, to: str, subject: str, body: str) -> None:
    c = _mail_cfg()
    if not c["host"] or not c["user"] or not c["password"]:
        raise RuntimeError("E-mail is not set up yet. Open Email report > Set up email.")
    msg = _EmailMessage()
    msg["From"] = c["sender"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    ctype = _mimetypes.guess_type(fname)[0] or "application/octet-stream"
    maintype, _, subtype = ctype.partition("/")
    with open(path, "rb") as f:
        msg.add_attachment(f.read(), maintype=maintype, subtype=subtype or "octet-stream", filename=fname)
    _smtp_session(c, msg)


def _smtp_session(c: dict, msg=None) -> None:
    """Connect + log in (and send msg if given). Raises on failure."""
    ctx = _ssl.create_default_context()
    if c["port"] == 465:
        with _smtplib.SMTP_SSL(c["host"], c["port"], context=ctx, timeout=30) as s:
            s.login(c["user"], c["password"])
            if msg is not None:
                s.send_message(msg)
    else:
        with _smtplib.SMTP(c["host"], c["port"], timeout=30) as s:
            s.ehlo()
            s.starttls(context=ctx)
            s.ehlo()
            s.login(c["user"], c["password"])
            if msg is not None:
                s.send_message(msg)


def _mail_error_text(e: Exception) -> str:
    if isinstance(e, _smtplib.SMTPAuthenticationError):
        return "The mail server refused the user name / password. For Gmail use an App Password (Google Account > Security > 2-Step Verification > App passwords), not the normal password."
    if isinstance(e, (OSError, _smtplib.SMTPConnectError)):
        return f"Cannot reach the mail server ({e})."
    return str(e)


def _tcp_ok(host: str, port: int, t: float = 3.0) -> bool:
    import socket
    try:
        socket.create_connection((host, port), timeout=t).close()
        return True
    except OSError:
        return False


def _internet_status() -> dict:
    """Online = any well-known host answers (several tried, in case one is blocked)."""
    c = _mail_cfg()
    configured = bool(c["host"] and c["user"] and c["password"])
    smtp_ok = _tcp_ok(c["host"], c["port"]) if c["host"] else False
    online = smtp_ok
    if not online:
        for h, p in (("1.1.1.1", 443), ("8.8.8.8", 53), ("8.8.4.4", 443), ("208.67.222.222", 443),
                     ("www.google.com", 443), ("www.microsoft.com", 443)):
            if _tcp_ok(h, p, 2.5):
                online = True
                break
    return {"ok": True, "online": online, "smtp": smtp_ok, "configured": configured,
            "host": c["host"], "user": c["user"], "port": c["port"]}


@app.get("/api/v1/internet")
async def internet_status():
    """Is the PC online, and can it reach the mail server?"""
    return JSONResponse(await asyncio.to_thread(_internet_status))


@app.get("/api/v1/email/config")
async def email_config_get():
    c = _mail_cfg()
    return JSONResponse({"ok": True, "host": c["host"], "port": c["port"], "user": c["user"],
                         "sender": c["sender"] if c["sender"] != c["user"] else "", "hasPassword": bool(c["password"])})


@app.post("/api/v1/email/config")
async def email_config_set(request: Request):
    """Save the sending mailbox from the app and test the login. Body: {host, port, user, password?, sender?}"""
    try:
        d = await request.json()
        if not isinstance(d, dict):
            raise ValueError
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid request"}, status_code=400)
    cur = _mail_cfg()
    host = str(d.get("host") or "").strip()
    user = str(d.get("user") or "").strip()
    pwd = str(d.get("password") or "") or cur["password"]
    sender = str(d.get("sender") or "").strip()
    try:
        port = int(d.get("port") or 587)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "Port must be a number (587 or 465)"}, status_code=400)
    if not host or not user or not pwd:
        return JSONResponse({"ok": False, "error": "Enter the mail server, e-mail address and password"}, status_code=400)
    if any(ch in (host + user + sender) for ch in "\r\n"):
        return JSONResponse({"ok": False, "error": "Invalid characters"}, status_code=400)
    cfg = {"host": host, "port": port, "user": user, "password": pwd, "sender": sender}
    test = dict(_mail_cfg(), **{k: v for k, v in cfg.items() if k != "sender"})
    if "gmail" in (host + user).lower():
        test["password"] = pwd.replace(" ", "")
    try:
        await asyncio.to_thread(_smtp_session, test)
    except Exception as e:
        log.warning("mail setup test failed: %s", e)
        return JSONResponse({"ok": False, "error": _mail_error_text(e)}, status_code=400)
    with _mail_lock:
        tmp = _MAIL_JSON + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        os.replace(tmp, _MAIL_JSON)
        try:
            os.chmod(_MAIL_JSON, 0o600)
        except OSError:
            pass
    log.info("E-mail sender saved from the app: %s via %s:%s", user, host, port)
    return JSONResponse({"ok": True})


@app.delete("/api/v1/email/config")
async def email_config_clear():
    with _mail_lock:
        try:
            os.remove(_MAIL_JSON)
        except FileNotFoundError:
            pass
    return JSONResponse({"ok": True})


@app.post("/api/v1/support/message")
async def support_message(request: Request):
    """Operator writes to support from the Help page; goes to the Support e-mail saved in Profile."""
    try:
        d = await request.json()
        text = str((d or {}).get("message", "")).strip()[:2000]
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid request"}, status_code=400)
    if not text:
        return JSONResponse({"ok": False, "error": "Type your message first"}, status_code=400)
    cfg = _settings_read() or {}
    to = str(cfg.get("supportEmail") or "").strip()
    if not to or "@" not in to or any(c in to for c in "\r\n"):
        return JSONResponse({"ok": False, "error": "No support e-mail is set in Profile"}, status_code=400)
    c = _mail_cfg()
    if not (c["host"] and c["user"] and c["password"]):
        return JSONResponse({"ok": False, "error": "E-mail sender is not set up on this PC (Analytics > Downloaded files > Email > Set up email)"}, status_code=400)
    if not (await asyncio.to_thread(_internet_status))["online"]:
        return JSONResponse({"ok": False, "error": "No internet connection"}, status_code=503)
    company = _company_name()
    plant = str(cfg.get("plantName") or "").strip()
    msg = _EmailMessage()
    msg["From"] = c["sender"]
    msg["To"] = to
    msg["Subject"] = f"Crusher Monitor support - {company}"[:200]
    msg.set_content(f"{text}\n\n--\n{company}{(' - ' + plant) if plant else ''}\nSent from the Crusher Monitor kiosk")
    try:
        await asyncio.to_thread(_smtp_session, c, msg)
    except Exception as e:
        log.warning("support message failed: %s", e)
        return JSONResponse({"ok": False, "error": _mail_error_text(e)}, status_code=502)
    return JSONResponse({"ok": True})


@app.post("/api/v1/files/{name}/email")
async def files_email(name: str, request: Request):
    """E-mail one saved report as an attachment. Body: {to, subject?, message?}"""
    try:
        data = await request.json()
        to = str((data or {}).get("to", "")).strip()
        if not to or "@" not in to or any(c in to for c in "\r\n"):
            return JSONResponse({"ok": False, "error": "Enter a valid e-mail address"}, status_code=400)
        fname = os.path.basename(name)
        path = os.path.join(REPORTS_DIR, fname)
        if not fname.lower().endswith((".pdf", ".csv", ".xlsx", ".jpg")) or not os.path.isfile(path):
            return JSONResponse({"ok": False, "error": "File not found"}, status_code=404)
        subject = str((data or {}).get("subject") or f"Crusher report - {fname}").replace("\r", " ").replace("\n", " ")[:200]
        body = str((data or {}).get("message") or f"Please find the attached crusher report.\n\n{_company_name()} - Jaw Crusher Monitor")[:5000]
        net = await asyncio.to_thread(_internet_status)
        if not net["online"]:
            return JSONResponse({"ok": False, "error": "No internet connection. Connect the PC to the internet and try again."}, status_code=503)
        if net["configured"] and not net["smtp"]:
            return JSONResponse({"ok": False, "error": f"Internet is on but the mail server ({net['host']}) cannot be reached."}, status_code=503)
        try:
            await asyncio.to_thread(_send_report_mail, path, fname, to, subject, body)
        except RuntimeError:
            raise
        except Exception as e:
            log.warning("report e-mail failed: %s", e)
            return JSONResponse({"ok": False, "error": _mail_error_text(e)}, status_code=502)
        log.info("Report %s e-mailed to %s", fname, to)
        return JSONResponse({"ok": True})
    except RuntimeError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception as e:
        log.exception("report e-mail failed")
        return JSONResponse({"ok": False, "error": f"Could not send: {e}"}, status_code=500)


# ── Dashboard + PWA root files ────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard():
    html_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(html_path):
        with open(html_path, encoding="utf-8") as f:
            return HTMLResponse(f.read())
    return HTMLResponse("<h1>Dashboard not found.</h1>")


@app.get("/sw.js")
async def service_worker():
    """PWA service worker — must be served at root scope."""
    path = os.path.join(STATIC_DIR, "sw.js")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return Response(f.read(), media_type="application/javascript")
    return Response("", media_type="application/javascript")


@app.get("/manifest.webmanifest")
async def web_manifest():
    path = os.path.join(STATIC_DIR, "manifest.webmanifest")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return Response(f.read(), media_type="application/manifest+json")
    return Response("{}", media_type="application/manifest+json")


# ── Entry Point ───────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=HOST, port=PORT, reload=False)
