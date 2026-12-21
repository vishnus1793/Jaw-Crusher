"""Read-only discovery of a continuous camera feed at the existing local API.

The original factory application owns the LAN camera. Probe only the configured
trusted local origin, never camera controls, never follow redirects, and never
print credentials. A single JPEG, HTML page, playlist or finite file is not a
verified stream. Run on the Plant PC, not EC2.
"""
import asyncio
from dataclasses import dataclass
import ipaddress
import json
import re
from urllib.parse import unquote, urlsplit

import httpx
import config

COMMON_PATHS = (
    "/video_feed", "/api/video_feed", "/api/camera/stream", "/api/camera/video_feed",
    "/api/camera/mjpeg", "/api/camera/live", "/camera/stream",
    "/api/video/stream", "/api/stream", "/mjpeg", "/stream",
    "/api/camera/video", "/api/camera/feed", "/video", "/api/video", "/camera_feed",
)
MEDIA_WORDS = re.compile(r"camera|video|mjpeg|stream|feed", re.I)
ACTION_WORDS = re.compile(r"(^|[/_.-])(start|stop|reset|restart|delete|remove|set|update|config|control|trigger|record|download|snapshot|frame|status|health|list|settings|capture)([/_.-]|$)", re.I)
MAX_PROBE = 1024 * 1024
MAX_ROUTES = 16
PROBE_SECONDS = 4.0
MEDIA_TYPES = {
    "multipart/x-mixed-replace": "mpjpeg",
    "video/mp4": "mp4",
    "video/mp2t": "mpegts",
    "video/webm": "matroska",
}


class ProbeError(RuntimeError):
    pass


@dataclass(frozen=True, repr=False)
class LocalVideo:
    origin: str
    path: str
    format: str
    token: str = ""

    @property
    def url(self):
        return self.origin + self.path

    @property
    def headers(self):
        headers = {"Accept-Encoding": "identity"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers


def local_origin(env=config.env):
    raw = env("SOURCE_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ProbeError("SOURCE_URL is not a valid origin") from None
    if (parts.scheme not in ("http", "https") or not host or parts.username or parts.password
            or parts.path or parts.query or parts.fragment or port == 0):
        raise ProbeError("SOURCE_URL must be the trusted local API origin, without credentials")
    if host not in ("localhost", "127.0.0.1", "::1"):
        try:
            private = ipaddress.ip_address(host).is_private
        except ValueError:
            private = False
        if not private or env("ALLOW_HTTP_LAN", "false").lower() != "true":
            raise ProbeError("Auto-check requires localhost, or an explicitly trusted private LAN IP")
    return raw


def safe_path(path, explicit=False):
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return False
    decoded = unquote(path)
    if not re.fullmatch(r"/[A-Za-z0-9/_\-.]+", decoded) or decoded != path:
        return False
    if (any(c in decoded for c in ("?", "#", "\\", "{", "}", "\r", "\n", "\x00"))
            or "//" in decoded or ".." in decoded.split("/") or len(decoded) > 200):
        return False
    if ACTION_WORDS.search(decoded):
        return False
    return explicit or bool(MEDIA_WORDS.search(decoded))


def declared_paths(schema):
    if not isinstance(schema, dict) or not isinstance(schema.get("paths"), dict):
        return []
    scored = []
    for path, route in schema["paths"].items():
        if not safe_path(path) or not isinstance(route, dict) or not isinstance(route.get("get"), dict):
            continue
        operation = route["get"]
        # Never supply undocumented required camera IDs/query values.
        route_params, op_params = route.get("parameters", []), operation.get("parameters", [])
        if not isinstance(route_params, list) or not isinstance(op_params, list):
            continue
        params = route_params + op_params
        if any(isinstance(item, dict) and (item.get("required") or "$ref" in item) for item in params):
            continue
        responses = operation.get("responses", {})
        declared = any(
            isinstance(response, dict) and isinstance(response.get("content"), dict)
            and any(t.split(";")[0].lower() in MEDIA_TYPES
                    for t in response["content"] if isinstance(t, str))
            for response in responses.values()
        ) if isinstance(responses, dict) else False
        scored.append((not declared, path))
    return [path for _, path in sorted(scored)][:MAX_ROUTES]


def media_format(headers):
    mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    # A length-delimited media file is not a continuously produced source.
    if headers.get("content-length") is not None:
        return None
    return MEDIA_TYPES.get(mime)


def has_continuous_media(fmt, data):
    """Require multiple complete JPEGs or recognizable progressive video bytes.

    For other containers require multiple structural packets/clusters, not
    just a MIME type or an HTML page that references a player.
    """
    if fmt == "mpjpeg":
        count, offset = 0, 0
        while True:
            start = data.find(b"\xff\xd8", offset)
            if start < 0:
                return False
            end = data.find(b"\xff\xd9", start + 2)
            if end < 0:
                return False
            count += 1
            if count >= 2:
                return True
            offset = end + 2
    if fmt == "mp4":
        # Check bounded top-level MP4 boxes as they arrive, not arbitrary
        # strings inside an HTML body or an encoded video packet.
        offset = count = 0
        initialized = saw_moof = False
        while offset + 8 <= len(data):
            size = int.from_bytes(data[offset:offset + 4], "big")
            kind = data[offset + 4:offset + 8]
            if size < 8 or size > MAX_PROBE or offset + size > len(data):
                return False
            if kind == b"moov":
                initialized = True
            elif kind == b"moof":
                saw_moof = True
            elif kind == b"mdat" and saw_moof:
                count += 1
                saw_moof = False
                if initialized and count >= 2:
                    return True
            offset += size
        return False
    if fmt == "mpegts":
        return any(all(data[start + 188 * i] == 0x47 for i in range(8))
                   for start in range(min(188, max(0, len(data) - 188 * 7))))
    if fmt == "matroska":
        return data.startswith(b"\x1a\x45\xdf\xa3") and data.count(b"\x1f\x43\xb6\x75") >= 2
    return False


def source_token(env=config.env):
    # The existing SOURCE_AUTH_TOKEN is already authorized for SOURCE_URL.
    # It is used only in this trusted local HTTP client with redirects off.
    token = env("CAMERA_STREAM_AUTH_TOKEN", "") or env("SOURCE_AUTH_TOKEN", "")
    if "\r" in token or "\n" in token:
        raise ProbeError("Invalid local source auth configuration")
    return token


async def get_json(client, url):
    """Bound JSON discovery/status bodies; never load an arbitrary file."""
    try:
        async with client.stream("GET", url) as response:
            if response.status_code != 200:
                return None
            data = bytearray()
            async with asyncio.timeout(3):
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_PROBE:
                        return None
            return json.loads(data)
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError):
        return None


async def camera_status(client, origin):
    meta = await get_json(client, origin + "/api/camera/status")
    if not isinstance(meta, dict) or not isinstance(meta.get("cam_status"), str):
        return None  # source doesn't expose the existing status contract
    age = meta.get("live_frame_age_s", meta.get("frame_age_s"))
    return meta["cam_status"].lower() == "live" and (
        not isinstance(age, (int, float)) or 0 <= age <= 5)


async def inspect_path(client, origin, path):
    try:
        async with asyncio.timeout(PROBE_SECONDS):
            async with client.stream("GET", origin + path) as response:
                if response.status_code != 200:
                    return None
                fmt = media_format(response.headers)
                if not fmt:
                    return None
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    remaining = MAX_PROBE - len(data)
                    data.extend(chunk[:remaining])
                    if has_continuous_media(fmt, data):
                        # Must be an open-ended response; MIME and multiple
                        # media units have been observed. The publisher
                        # separately verifies decoded fragments after encoding.
                        return fmt
                    if len(data) >= MAX_PROBE:
                        return None
    except (httpx.HTTPError, asyncio.TimeoutError):
        pass
    return None


async def discover(env=config.env, transport=None, report=print):
    origin = local_origin(env)
    token = source_token(env)
    explicit = env("CAMERA_STREAM_PATH", "").strip()
    if explicit and not safe_path(explicit, explicit=True):
        raise ProbeError("CAMERA_STREAM_PATH must be a read-only continuous media path, not snapshot/control")
    headers = LocalVideo(origin, "", "", token).headers
    async with httpx.AsyncClient(headers=headers, transport=transport, trust_env=False,
                                 follow_redirects=False, timeout=httpx.Timeout(4, connect=2)) as client:
        report("Checking configured local camera API (no camera controls)")
        if await camera_status(client, origin) is False:
            raise ProbeError("Original camera API reports offline or stale; wait until the local camera is live")
        if explicit:
            paths = [explicit]
        else:
            schema = await get_json(client, origin + "/openapi.json")
            # Read only known media-like GET routes and a bounded list of
            # conventional video routes; never guess a camera IP or password.
            declared = declared_paths(schema)
            paths = list(dict.fromkeys(declared + list(COMMON_PATHS)))[:MAX_ROUTES]
        found = []
        for path in paths:
            fmt = await inspect_path(client, origin, path)
            if fmt:
                report("Verified continuous source: " + path + " (" + fmt + ")")
                found.append((path, fmt))
                if len(found) > 1:
                    raise ProbeError("Multiple verified camera streams. Set CAMERA_STREAM_PATH to the correct path")
        if not found:
            raise ProbeError("No verified continuous camera endpoint found; /api/snapshot is not a video stream. Use the original app's shared video URL or an authorized LAN RTSP stream")
        path, fmt = found[0]
        return LocalVideo(origin, path, fmt, token)


async def pump_local_video(source, stdin, transport=None):
    """Stream localhost bytes to FFmpeg with bounded backpressure.

    Do not pass local HTTP auth tokens via FFmpeg command-line arguments or
    allow FFmpeg to follow redirects to a different origin. No video buffering
    on disk. If current camera status becomes stale, stop this video session.
    """
    timeout = httpx.Timeout(6, connect=3)
    async with httpx.AsyncClient(headers=source.headers, transport=transport,
                                 trust_env=False, follow_redirects=False, timeout=timeout) as client:
        async def transfer():
            async with client.stream("GET", source.url) as response:
                if response.status_code != 200 or media_format(response.headers) != source.format:
                    raise ProbeError("Verified local source is no longer streaming")
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    stdin.write(chunk)
                    await asyncio.wait_for(stdin.drain(), 1.5)

        async def monitor():
            # Status requests must never serialize behind the video bytes.
            while True:
                if await camera_status(client, source.origin) is False:
                    raise ProbeError("Local camera is offline or stale")
                await asyncio.sleep(3)

        tasks = [asyncio.create_task(transfer()), asyncio.create_task(monitor())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            stdin.close()


if __name__ == "__main__":
    try:
        video = asyncio.run(discover())
        print("Verified input:", video.path, "|", video.format)
        print("Run python camera_stream_sender.py — no USB device configuration needed.")
    except ProbeError as exc:
        raise SystemExit(str(exc))
    except (httpx.HTTPError, OSError, ValueError):
        raise SystemExit("Cannot inspect the configured local camera API; check SOURCE_URL and local app")
