"""Ephemeral, per-plant preview frames. Never persist CCTV images to the telemetry DB."""
import threading
import time

_MAX_BYTES = 350_000
_TTL_SECONDS = 5.0
_lock = threading.Lock()
_frames = {}


def update_camera_frame(plant_id: str, jpeg: bytes):
    if not isinstance(jpeg, bytes) or not (4 <= len(jpeg) <= _MAX_BYTES):
        raise ValueError("Camera frame too large or empty")
    if not (jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")):
        raise ValueError("Invalid JPEG")
    with _lock:
        old = _frames.get(plant_id)
        sequence = old[0] + 1 if old else 1
        _frames[plant_id] = (sequence, time.monotonic(), jpeg)


def latest_camera_frame(plant_id: str):
    """Return (sequence, jpeg) only while a recent frame is available."""
    with _lock:
        entry = _frames.get(plant_id)
    if entry is None or time.monotonic() - entry[1] > _TTL_SECONDS:
        return None
    return entry[0], entry[2]
