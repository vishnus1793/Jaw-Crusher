"""Runs AS the kiosk user (fix_operator.ps1 starts it) and writes logs\\operator_probe.txt.
Checks everything the kiosk needs, without opening any window. Prints no passwords/secrets."""
import getpass
import os
import socket
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
OUT = ROOT / "logs" / "operator_probe.txt"
lines = []


def say(ok, what, extra=""):
    lines.append(f"[{'OK ' if ok else 'FAIL'}] {what} {extra}".rstrip())


def write_test(d):
    try:
        d.mkdir(parents=True, exist_ok=True)
        t = d / ".probe"
        t.write_text("x")
        t.unlink()
        return True, ""
    except Exception as e:
        return False, str(e)


lines.append(f"user={getpass.getuser()}  python={sys.executable}")
lines.append(f"root={ROOT}")

for name in ("logs", "browser_profile"):
    ok, e = write_test(ROOT / name)
    say(ok, f"can write {name}", e)

for rel in ("start.py", "backend/cloud_sync.py", "backend/cloud_sender.py", ".env", "weights/best.pt", "launcher/config.json", "launcher/launcher.py"):
    p = ROOT / rel
    try:
        with open(p, "rb") as f:
            f.read(16)
        say(True, f"can read {rel}")
    except Exception as e:
        say(False, f"can read {rel}", str(e))

try:
    import tkinter  # noqa: F401
    say(True, "tkinter (splash) import")
except Exception as e:
    say(False, "tkinter (splash) import", str(e))

for mod in ("cv2", "torch", "ultralytics", "fastapi", "uvicorn", "httpx", "websockets"):
    t0 = time.time()
    try:
        __import__(mod)
        say(True, f"import {mod}", f"({time.time() - t0:.1f}s)")
    except Exception as e:
        say(False, f"import {mod}", repr(e))

for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
    if os.path.exists(exe):
        say(True, "Edge found", exe)
        break
else:
    say(False, "Edge found")

s = socket.socket()
try:
    s.bind(("127.0.0.1", 0))
    say(True, "can open a network port")
except Exception as e:
    say(False, "can open a network port", str(e))
finally:
    s.close()

try:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
except Exception:
    Path(os.environ.get("TEMP", ".")).joinpath("operator_probe.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
