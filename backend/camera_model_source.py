"""Follow the original model's explicitly selected local dotenv source.

Only the operator-provided model config is read. Never scan the machine,
guess camera addresses, copy credentials to EC2, or write the original file.
The model must use the same file/key for its active RTSP camera.
"""
import asyncio
from pathlib import Path
import re
from urllib.parse import urlsplit

import config

MAX_CONFIG_BYTES = 256 * 1024
RTSP_KEYS = ("CAMERA_URL", "RTSP_URL")


class ModelSourceError(RuntimeError):
    """A safe diagnostic that contains neither the URL nor its credentials."""


def follow_enabled(env=config.env):
    return bool(env("CAMERA_MODEL_ENV_FILE", "").strip()) or env("CAMERA_STREAM_FOLLOW_MODEL", "").strip().lower() == "true"


def model_rtsp_url(env=config.env):
    configured_path = env("CAMERA_MODEL_ENV_FILE", "").strip()
    file = Path(configured_path) if configured_path else config.HERE / ".env"
    if not file.is_absolute():
        file = config.HERE / file
    key = env("CAMERA_MODEL_URL_KEY", "").strip()
    if key and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        raise ModelSourceError("Invalid CAMERA_MODEL_URL_KEY")
    keys = (key,) if key else RTSP_KEYS
    try:
        with file.open("rb") as reader:
            raw = reader.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise ModelSourceError("Model environment file is too large")
        content = raw.decode("utf-8-sig")
    except (OSError, UnicodeError, ValueError):
        raise ModelSourceError("Cannot read the configured model .env file") from None
    found = {}
    seen = set()
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or name not in keys:
            continue
        if name in seen:
            raise ModelSourceError("Duplicate model camera key; select a single active RTSP value")
        seen.add(name)
        value = value.strip()
        if value.startswith(("'", '"')):
            quote = value[0]
            close = value.rfind(quote)
            tail = value[close + 1:].strip()
            if close == 0 or (tail and not tail.startswith("#")):
                raise ModelSourceError("Model camera value must be a complete single-line URL")
            value = value[1:close]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if value:
            found[name] = value
    if not found:
        raise ModelSourceError("No active model camera URL; check the configured .env file and camera key")
    if len(set(found.values())) != 1:
        raise ModelSourceError("Multiple different model camera URLs; set CAMERA_MODEL_URL_KEY to the active key")
    url = next(iter(found.values()))
    try:
        parts = urlsplit(url)
        if (len(url) > 4096 or any(c.isspace() or ord(c) < 32 for c in url) or
                "${" in url or parts.scheme.lower() not in ("rtsp", "rtsps") or
                not parts.hostname or parts.fragment or parts.port == 0):
            raise ValueError
    except ValueError:
        raise ModelSourceError("Model camera value must be a complete authorized RTSP/RTSPS URL, not a snapshot/device index") from None
    return url


async def relay_following_model(initial, read_source, relay, interval=2.0):
    """Close current publisher completely before the next camera can start.

    A missing/invalid file also stops the old stream, rather than showing a
    different camera as the model's active source.
    """
    task = asyncio.create_task(relay(initial))
    try:
        while True:
            done, _ = await asyncio.wait((task,), timeout=interval)
            if task in done:
                await task
                return False
            if await asyncio.to_thread(read_source) != initial:
                return True
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    try:
        model_rtsp_url()
        print("Model RTSP source configuration found (address and credentials hidden).")
        print("Continuous video connectivity is checked when the publisher starts.")
    except ModelSourceError as error:
        raise SystemExit(str(error)) from None
