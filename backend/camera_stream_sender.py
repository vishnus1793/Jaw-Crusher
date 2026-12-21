"""Plant-PC-only H.264 live video publisher. Run alongside cloud_sync/cloud_sender.

Default: auto-check and reuse the original localhost app's continuous LAN camera
feed. Optional explicit LAN RTSP/HTTP URL or available USB device. Do not take
over the original AI model's camera capture. FFmpeg runs only on the Plant PC.
"""
import asyncio
import json
import shutil
import sys
from urllib.parse import urlsplit

import websockets
import config
from video_mp4 import MAX_INIT, MAX_FRAGMENT, initialization_mime, read_pair, validate_fragment
from camera_stream_probe import discover, ProbeError, pump_local_video
from camera_model_source import follow_enabled, model_rtsp_url, relay_following_model, ModelSourceError


def build_command(env=config.env, platform=sys.platform, local_source=None):
    executable = env("CAMERA_FFMPEG", "ffmpeg")
    device = env("CAMERA_STREAM_DEVICE", "").strip()
    url = env("CAMERA_STREAM_URL", "").strip()
    path = env("CAMERA_STREAM_PATH", "").strip()
    if sum(map(bool, (device, url, path))) > 1:
        raise ValueError("Choose only one of CAMERA_STREAM_DEVICE, CAMERA_STREAM_URL or CAMERA_STREAM_PATH")
    if local_source is None and not (device or url):
        raise ValueError("Verify the original localhost camera stream before building the encoder command")
    if local_source is not None and (device or url):
        raise ValueError("Do not combine a verified localhost stream with a separate camera source")
    fps = int(env("CAMERA_STREAM_FPS", "20"))
    bitrate = int(env("CAMERA_STREAM_KBPS", "800"))
    if not 10 <= fps <= 25 or not 250 <= bitrate <= 2000:
        raise ValueError("Camera FPS must be 10-25; bitrate 250-2000 kbps")
    cmd = [executable, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if local_source is not None:
        # Python supplies the verified local media directly. The existing
        # source password/token never appears in FFmpeg's process arguments.
        if local_source.format not in ("mpjpeg", "mp4", "mpegts", "matroska"):
            raise ValueError("Unsupported verified local video format")
        if local_source.format == "mpjpeg":
            # Live JPEG multipart streams often have no embedded timestamps.
            # Use arrival time rather than assuming that the LAN feed is 25fps.
            cmd += ["-use_wallclock_as_timestamps", "1"]
        cmd += ["-f", local_source.format, "-probesize", "262144", "-analyzeduration", "500000", "-i", "pipe:0"]
    elif device:
        if platform == "win32":
            cmd += ["-f", "dshow", "-rtbufsize", "16M", "-i", "video=" + device]
        elif platform.startswith("linux"):
            if not device.startswith("/dev/video"):
                raise ValueError("Linux camera device must be /dev/videoN")
            cmd += ["-f", "v4l2", "-i", device]
        else:
            raise ValueError("Use a continuous camera URL on this OS")
    else:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http", "rtsp", "rtsps") or not parts.hostname:
            raise ValueError("Expected an authorized continuous HTTP(S) or RTSP camera URL")
        if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1") and env("ALLOW_HTTP_LAN", "false").lower() != "true":
            raise ValueError("Non-local HTTP camera requires ALLOW_HTTP_LAN=true")
        if parts.path.rstrip("/").endswith(("/snapshot", "/frame")):
            raise ValueError("Use a continuous video endpoint, not a single JPEG snapshot")
        if parts.scheme in ("rtsp", "rtsps"):
            cmd += ["-rtsp_transport", "tcp"]
        else:
            cmd += ["-rw_timeout", "6000000"]
            source = urlsplit(env("SOURCE_URL", "http://127.0.0.1:8000"))
            if (env("CAMERA_STREAM_AUTH_TOKEN", "") or env("SOURCE_AUTH_TOKEN", "")) and (source.scheme, source.netloc) == (parts.scheme, parts.netloc):
                raise ValueError("Use CAMERA_STREAM_PATH for authenticated localhost video; direct FFmpeg must not forward local credentials")
        cmd += ["-i", url]
    gop = max(1, fps // 2)
    cmd += [
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", f"fps={fps},scale=960:540:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-profile:v", "baseline", "-level:v", "3.1", "-pix_fmt", "yuv420p",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-bf", "0",
        "-b:v", f"{bitrate}k", "-maxrate", f"{bitrate}k", "-bufsize", f"{max(125, bitrate // 2)}k",
        "-movflags", "+empty_moov+default_base_moof+frag_keyframe+skip_trailer",
        "-flush_packets", "1", "-f", "mp4", "pipe:1"
    ]
    return cmd


async def stop_process(proc):
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.communicate()  # drain the bounded pipe before waiting for exit


class RelayStageError(RuntimeError):
    """Report the failing stage without exposing a camera URL or credentials."""


class LatestFragmentBuffer:
    """Drain FFmpeg continuously; never replay a backlog after network stalls."""

    def __init__(self):
        self.queue = asyncio.Queue(maxsize=1)
        self.dropped = 0

    def offer(self, fragment):
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait((asyncio.get_running_loop().time(), fragment))

    async def read_encoder(self, reader):
        while True:
            fragment = await asyncio.wait_for(read_pair(reader, (b"moof", b"mdat"), MAX_FRAGMENT), 5)
            validate_fragment(fragment)
            self.offer(fragment)

    async def next_fresh(self, producer):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.5
        while True:
            if producer.done():
                producer.result()  # surface encoder errors, not a stale picture
                raise RuntimeError("Encoder stopped")
            pending = asyncio.create_task(self.queue.get())
            try:
                done, _ = await asyncio.wait((pending, producer), timeout=max(0, deadline - loop.time()),
                                             return_when=asyncio.FIRST_COMPLETED)
                if producer in done:
                    producer.result()
                    raise RuntimeError("Encoder stopped")
                if pending not in done:
                    raise asyncio.TimeoutError()
                received, fragment = pending.result()
                if loop.time() - received <= 1.5:
                    return fragment
                self.dropped += 1
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)


async def relay_once(url, command, local_source=None):
    proc = feeder = producer = None
    stage = "encoder startup"
    try:
        # Never print command, credentials or FFmpeg stderr containing camera URLs.
        proc = await asyncio.create_subprocess_exec(*command,
            stdin=asyncio.subprocess.PIPE if local_source is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        feeder = asyncio.create_task(pump_local_video(local_source, proc.stdin)) if local_source else None
        # Start the encoder before claiming the cloud publisher. Slow RTSP
        # initialization no longer consumes the server's 15-second init window.
        init = await asyncio.wait_for(read_pair(proc.stdout, (b"ftyp", b"moov"), MAX_INIT), 25)
        initialization_mime(init)
        buffer = LatestFragmentBuffer()
        producer = asyncio.create_task(buffer.read_encoder(proc.stdout))
        stage = "cloud WebSocket handshake"
        print("Camera encoder initialized; connecting cloud video", flush=True)
        async with websockets.connect(url, additional_headers={"X-Ingest-Key": config.INGEST_KEY},
                                      compression=None, max_size=1024, open_timeout=30,
                                      ping_interval=20, ping_timeout=30, close_timeout=2, write_limit=32768) as ws:
            stage = "cloud publisher acknowledgement"
            ready = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if ready.get("type") != "publisher_ready":
                raise RuntimeError("Camera relay not ready")
            stage = "cloud video initialization upload"
            await asyncio.wait_for(ws.send(init), 3)
            connected = False
            sent = 0
            next_report = asyncio.get_running_loop().time() + 15
            while True:
                stage = "encoder video fragment"
                fragment = await buffer.next_fresh(producer)
                stage = "cloud video fragment upload"
                await asyncio.wait_for(ws.send(fragment), 2.5)
                sent += 1
                if not connected:
                    connected = True
                    print("Continuous video connected", flush=True)
                now = asyncio.get_running_loop().time()
                if now >= next_report:
                    print(f"Continuous video active: {sent} fragments sent, {buffer.dropped} old fragments skipped", flush=True)
                    next_report = now + 15
    except (OSError, RuntimeError, ValueError, asyncio.IncompleteReadError,
            asyncio.TimeoutError, websockets.exceptions.WebSocketException) as error:
        status = ""
        if isinstance(error, websockets.exceptions.InvalidStatus):
            status = f" HTTP {error.response.status_code}"
        elif isinstance(error, websockets.exceptions.ConnectionClosed) and error.rcvd is not None:
            status = f" close code {error.rcvd.code}"
        raise RelayStageError(f"{stage}: {type(error).__name__}{status}") from None
    finally:
        tasks = [task for task in (feeder, producer) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if proc is not None:
            await stop_process(proc)


async def main():
    server = urlsplit(config.env("SERVER_URL", "").rstrip("/"))
    if server.scheme != "https" or not server.netloc or server.username or server.password or server.path not in ("", "/") or server.query or server.fragment:
        raise SystemExit("SERVER_URL must be the existing HTTPS backend origin")
    if len(config.INGEST_KEY) < 16:
        raise SystemExit("Configure the existing INGEST_KEY privately")
    device = config.env("CAMERA_STREAM_DEVICE", "").strip()
    source_url = config.env("CAMERA_STREAM_URL", "").strip()
    source_path = config.env("CAMERA_STREAM_PATH", "").strip()
    follow_model = follow_enabled()
    if follow_model:
        if device or source_url or source_path:
            print("Following model configuration; manual camera selectors are ignored", flush=True)
        device = source_url = source_path = ""
    elif sum(map(bool, (device, source_url, source_path))) > 1:
        raise SystemExit("Choose one camera source only")
    if not shutil.which(config.env("CAMERA_FFMPEG", "ffmpeg")):
        raise SystemExit("Install FFmpeg with libx264, or set CAMERA_FFMPEG to its executable")
    explicit = bool(device or source_url)
    try:
        command = build_command() if explicit else None
    except (ValueError, TypeError) as error:
        raise SystemExit(str(error))
    url = "wss://" + server.netloc + "/ws/camera/publish"
    delay = 2
    while True:
        started = asyncio.get_running_loop().time()
        try:
            if follow_model:
                selected = await asyncio.to_thread(model_rtsp_url)
                async def relay_selected(active_url):
                    def chosen_env(name, default=""):
                        if name == "CAMERA_STREAM_URL":
                            return active_url
                        if name in ("CAMERA_STREAM_DEVICE", "CAMERA_STREAM_PATH"):
                            return ""
                        return config.env(name, default)
                    encoder = build_command(env=chosen_env)
                    print("Connecting model's configured RTSP source (credentials hidden)...", flush=True)
                    await relay_once(url, encoder)
                changed = await relay_following_model(selected, model_rtsp_url, relay_selected)
                if changed:
                    print("Model RTSP source changed; switching video only", flush=True)
                    delay = 2
                    continue
            else:
                local_source = None if explicit else await discover()
                encoder = command if explicit else build_command(local_source=local_source)
                print("Connecting camera video relay...", flush=True)
                await relay_once(url, encoder, local_source)
        except ModelSourceError as error:
            print("Waiting for model RTSP configuration:", str(error), flush=True)
        except ProbeError as error:
            print("Waiting for verified continuous local camera:", str(error), flush=True)
        except RelayStageError as error:
            print("Camera video unavailable (" + str(error) + ")", flush=True)
        except (OSError, RuntimeError, ValueError, asyncio.IncompleteReadError,
                asyncio.TimeoutError, websockets.exceptions.WebSocketException) as error:
            print("Camera video unavailable (" + type(error).__name__ + ")", flush=True)
        if asyncio.get_running_loop().time() - started > 15:
            delay = 2
        print("Retry in", delay, "s", flush=True)
        await asyncio.sleep(delay)
        delay = min(15, delay * 2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Camera video stopped")

