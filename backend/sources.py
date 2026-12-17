"""Where the data comes from: a simulator for testing, or a PLC over Modbus TCP.

Both are READ ONLY. Nothing here ever writes to the machine.
"""
import asyncio
import json
import logging
import random
import time
from pathlib import Path

import config

log = logging.getLogger("jaw")
SAMPLE_PICTURE = config.HERE.parent / "public" / "feed.jpg"


async def simulator(engine):
    """Invented values that move like a crusher, so the app can be tested without a plant."""
    total = engine._get("last_total", 1000.0)
    picture = SAMPLE_PICTURE.read_bytes() if SAMPLE_PICTURE.exists() else None
    feeder = "PARTIALLY FULL"
    change_at = 0.0
    while True:
        now = time.time()
        if now >= change_at:
            feeder = random.choices(["PARTIALLY FULL", "FULL", "EMPTY", "BIG ROCK"], [70, 12, 8, 10])[0]
            change_at = now + random.uniform(8, 12) if feeder == "BIG ROCK" else now + random.uniform(20, 40)
        running = feeder != "BIG ROCK"  # a big rock stops the crusher until it clears
        total += random.uniform(0.3, 0.5) if running else 0  # about 200 t/h at a 2 s step
        engine.update_plc({
            "running": running,
            "hz": round(random.uniform(36.5, 39.5), 1) if running else 0.0,
            "amps": round(random.uniform(130, 165), 1) if running else 0.0,
            "mode": "MANUAL",
            "tonnes_total": total,
        }, now)
        detections = [{"label": "Big Rock", "confidence": 91}] if feeder == "BIG ROCK" else []
        engine.update_ai(feeder, round(random.uniform(92, 98), 1), detections, now)
        if picture:
            engine.update_frame(picture, now)
        engine.tick(now)
        await asyncio.sleep(2)


def decode(registers, item):
    """Turns one or two 16-bit registers into a number (high word first)."""
    words = registers[: item.get("words", 1)]
    value = 0
    for word in words:
        value = (value << 16) | word
    bits = 16 * len(words)
    if item.get("signed") and value >= 1 << (bits - 1):
        value -= 1 << bits
    return value * item.get("scale", 1)


async def read_plc(client, mapping):
    data = {}
    for name, item in mapping.items():
        read = client.read_input_registers if item.get("table") == "input" else client.read_holding_registers
        reply = await read(item["address"], count=item.get("words", 1), device_id=config.MODBUS_UNIT)
        if reply.isError():
            raise IOError(f"PLC refused to read '{name}'")
        data[name] = decode(reply.registers, item)
    if "running" in data:
        data["running"] = bool(data["running"])
    if "auto" in data:
        data["mode"] = "AUTO" if data.pop("auto") else "MANUAL"
    for key in ("hz", "amps"):
        if key in data:
            data[key] = round(data[key], 1)
    return data


async def modbus(engine):
    from pymodbus.client import AsyncModbusTcpClient

    mapping = {k: v for k, v in json.loads(Path(config.MODBUS_MAP).read_text()).items() if not k.startswith("_")}
    client = AsyncModbusTcpClient(config.MODBUS_HOST, port=config.MODBUS_PORT, timeout=2)
    while True:
        try:
            if not client.connected:
                await client.connect()
            engine.update_plc(await read_plc(client, mapping))
        except Exception as error:  # keep trying; the app shows "offline" meanwhile
            log.warning("Modbus: %s", error)
            client.close()
        engine.tick()
        await asyncio.sleep(2)


async def push_only(engine):
    """Data arrives through the ingest API; only the clock is needed."""
    while True:
        engine.tick()
        await asyncio.sleep(2)


RUNNERS = {"sim": simulator, "modbus": modbus, "push": push_only}
