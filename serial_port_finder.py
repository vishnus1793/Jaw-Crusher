"""
Find the USB-to-RS485 adapter automatically.

The adapter gets a different port name depending on which USB socket it is plugged into
(COM3, COM5, ... on Windows, /dev/ttyUSB0, /dev/ttyUSB1 ... on Linux/Pi). This module:

  1. lists the USB serial ports (FTDI, CH340, CP210x, Prolific ... adapters; Bluetooth ports ignored),
  2. asks each one - read-only - whether the VFD answers on it (Modbus read of the status register),
  3. returns the port that works, and can write it to VFD_PORT in .env.

Nothing is ever WRITTEN to the drive here, so probing is safe while the crusher is running.

Command line (run from the project folder):
    python serial_port_finder.py            show ports and the detected VFD port
    python serial_port_finder.py --write    also save it as VFD_PORT in .env
"""
import logging
import os
import sys
import tempfile
from pathlib import Path

log = logging.getLogger("serial_port_finder")

# USB vendor ids of the usual USB-RS485 / USB-serial chips
KNOWN_VIDS = {
    0x0403,  # FTDI
    0x1A86,  # WCH CH340 / CH341 / CH9102
    0x10C4,  # Silicon Labs CP210x
    0x067B,  # Prolific PL2303
    0x04D8,  # Microchip
    0x0557,  # ATEN
    0x2341,  # Arduino-style USB serial
}
KEYWORDS = ("usb serial", "usb-serial", "rs485", "rs-485", "ch340", "ch341", "ch9102", "ftdi",
            "cp210", "prolific", "pl2303", "uart", "serial converter", "usb2.0-ser")
EXCLUDE = ("bluetooth",)


def _comports():
    from serial.tools import list_ports
    return list(list_ports.comports())


def list_usb_serial_ports():
    """USB serial candidates, best guess first: [{'device','description','vid','pid','score'}]."""
    out = []
    for p in _comports():
        text = f"{p.description or ''} {p.manufacturer or ''} {p.hwid or ''}".lower()
        if any(x in text for x in EXCLUDE):
            continue
        score = 0
        if p.vid in KNOWN_VIDS:
            score += 3
        if any(k in text for k in KEYWORDS):
            score += 2
        if p.vid is not None:
            score += 1                      # any USB device
        elif str(p.device).startswith(("/dev/ttyUSB", "/dev/ttyACM")):
            score += 2
        if score:
            out.append({"device": p.device, "description": p.description or "", "vid": p.vid,
                        "pid": p.pid, "score": score})
    out.sort(key=lambda d: (-d["score"], _natural(d["device"])))
    return out


def _natural(name):
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(name))]


def port_exists(port):
    """True when the port name is currently present on this computer."""
    if not port or str(port).lower() == "auto":
        return False
    want = str(port).lower()
    try:
        return any(p.device.lower() == want for p in _comports())
    except Exception:
        return False


def probe_port(port, baudrate=9600, parity="N", stopbits=1, bytesize=8, slave=1, timeout=0.6):
    """True if a Modbus device answers on this port. READ-ONLY (status registers 0x0003-0x0004)."""
    client = None
    try:
        from pymodbus.client import ModbusSerialClient
        client = ModbusSerialClient(port=port, baudrate=baudrate, parity=parity,
                                    stopbits=stopbits, bytesize=bytesize, timeout=timeout)
        if not client.connect():
            return False
        try:
            rr = client.read_holding_registers(address=0x0003, count=2, slave=slave)
        except TypeError:                                   # newer pymodbus renamed the argument
            rr = client.read_holding_registers(address=0x0003, count=2, device_id=slave)
        # A normal answer, or a Modbus "exception" answer, both prove that a drive is on this port.
        return (not rr.isError()) or hasattr(rr, "exception_code")
    except Exception as e:
        log.debug("probe %s failed: %s", port, e)
        return False
    finally:
        try:
            if client:
                client.close()
        except Exception:
            pass


def find_vfd_port(preferred=None, baudrate=9600, parity="N", stopbits=1, bytesize=8,
                  slave=1, timeout=0.6, probe=probe_port):
    """
    Returns {'port': str|None, 'verified': bool, 'reason': str, 'candidates': [...]}.
    verified=True  -> the drive answered on that port
    verified=False -> only one USB-serial adapter is plugged in, but the drive did not answer
                      (drive powered off / A-B wires swapped); that adapter is still returned.
    """
    cands = list_usb_serial_ports()
    names = [c["device"] for c in cands]
    order = list(names)
    if preferred and preferred in order:                    # try the configured port first
        order.remove(preferred)
        order.insert(0, preferred)
    for dev in order:
        if probe(dev, baudrate, parity, stopbits, bytesize, slave, timeout):
            return {"port": dev, "verified": True, "reason": "VFD answered", "candidates": names}
    if len(names) == 1:
        return {"port": names[0], "verified": False,
                "reason": "only one USB serial adapter found; the VFD did not answer (check drive power and A/B wires)",
                "candidates": names}
    if preferred and port_exists(preferred):
        return {"port": preferred, "verified": False,
                "reason": "VFD did not answer on any port; keeping the configured port", "candidates": names}
    if names:
        return {"port": names[0], "verified": False,
                "reason": f"{len(names)} USB serial adapters found and none answered; using the first one",
                "candidates": names}
    return {"port": None, "verified": False, "reason": "no USB serial adapter found", "candidates": []}


def persist_env_port(env_file, port):
    """Set VFD_PORT=<port> in the .env file (other lines are kept). Returns True if the file changed."""
    env_file = Path(env_file)
    try:
        text = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
        lines = text.splitlines()
        new_line = f"VFD_PORT={port}"
        done, changed = False, False
        for i, line in enumerate(lines):
            if line.strip().startswith("VFD_PORT="):
                if line.strip() != new_line:
                    lines[i] = new_line
                    changed = True
                done = True
        if not done:
            lines.append(new_line)
            changed = True
        if not changed:
            return False
        bak = env_file.with_name(env_file.name + ".bak")
        if env_file.exists() and not bak.exists():
            bak.write_text(text, encoding="utf-8")
        fd, tmp = tempfile.mkstemp(dir=str(env_file.parent), prefix=".env_", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, env_file)
        return True
    except Exception as e:
        log.warning("Could not write VFD_PORT to %s: %s", env_file, e)
        return False


def apply_port(port, env_file=None):
    """Make `port` the VFD port for this run: environment variable + (optionally) the .env file."""
    os.environ["VFD_PORT"] = port
    saved = persist_env_port(env_file, port) if env_file else False
    try:
        import config
        config.VFD_PORT = port              # modules read it at connect time
    except Exception:
        pass
    return saved


def _cli():
    here = Path(__file__).resolve().parent
    try:
        from dotenv import load_dotenv
        load_dotenv(here / ".env")
    except Exception:
        pass
    env = os.environ.get
    print("USB serial ports:")
    for c in list_usb_serial_ports() or []:
        vid = f"{c['vid']:04X}:{c['pid']:04X}" if c["vid"] is not None else "----"
        print(f"  {c['device']:<14} {vid}  {c['description']}")
    if not list_usb_serial_ports():
        print("  (none found - plug in the USB-RS485 adapter)")
    res = find_vfd_port(env("VFD_PORT"), int(env("VFD_BAUDRATE", "9600")), env("VFD_PARITY", "N"),
                        int(env("VFD_STOPBITS", "1")), int(env("VFD_BYTESIZE", "8")), int(env("VFD_SLAVE_ID", "1")))
    print(f"\nDetected VFD port: {res['port']}  ({'verified' if res['verified'] else 'NOT verified'}: {res['reason']})")
    if "--write" in sys.argv and res["port"]:
        print("Saved to .env" if persist_env_port(here / ".env", res["port"]) else ".env already has this port")
    return 0 if res["port"] else 1


if __name__ == "__main__":
    sys.exit(_cli())
