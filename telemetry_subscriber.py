"""Print live crusher telemetry from a Crusher Monitor WebSocket."""

import argparse
import asyncio
import json
import logging
import os
from urllib.parse import urlsplit

from websockets import WebSocketException, connect


log = logging.getLogger("telemetry_subscriber")


def websocket_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        parsed.port
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid WebSocket URL: {exc}") from exc

    if parsed.scheme not in {"ws", "wss"} or not hostname:
        raise argparse.ArgumentTypeError(
            "URL must use ws:// or wss:// and include a hostname"
        )
    return value


async def subscribe(url: str) -> None:
    retry_delay = 1

    while True:
        try:
            async with connect(
                url,
                ping_interval=20,
                ping_timeout=20,
                close_timeout=5,
                max_size=1_048_576,
            ) as websocket:
                log.info("Connected to %s", url)
                retry_delay = 1

                async for message in websocket:
                    try:
                        telemetry = json.loads(message)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        log.warning("Ignoring a non-JSON WebSocket message")
                        continue

                    print(
                        json.dumps(telemetry, separators=(",", ":"), ensure_ascii=False),
                        flush=True,
                    )

                log.warning("WebSocket closed; reconnecting")
        except (OSError, WebSocketException) as exc:
            log.warning("WebSocket unavailable (%s); retrying in %s s", exc, retry_delay)

        await asyncio.sleep(retry_delay)
        retry_delay = min(retry_delay * 2, 30)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Subscribe to and print Crusher Monitor telemetry as JSON lines."
    )
    parser.add_argument(
        "--url",
        type=websocket_url,
        default=os.environ.get(
            "CRUSHER_WS_URL", "ws://127.0.0.1:8000/ws/camera"
        ),
        help="WebSocket URL (default: CRUSHER_WS_URL or local Crusher Monitor)",
    )
    args = parser.parse_args()

    try:
        asyncio.run(subscribe(args.url))
    except KeyboardInterrupt:
        log.info("Subscriber stopped")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    main()
