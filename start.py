"""
Jaw Crusher Monitor - one start command for the whole system.

    python start.py

Starts and watches:
  1. FastAPI server (main.py)  - camera, YOLO, VFD, dashboard on port 8000   [REQUIRED]
  2. Cloud Sync   (backend/cloud_sync.py)   - reads the local API, queues data for the mobile app
  3. Cloud Sender (backend/cloud_sender.py) - sends the queue + camera preview to AWS

The kiosk launcher (launcher/launcher.py) runs ONLY this file, so everything below
starts and stops together:
  - If the FastAPI server dies, start.py stops everything and exits with an error code;
    the launcher then starts start.py again (clean restart of the whole system).
  - If a cloud service dies, only that service is restarted (with a growing delay).
  - A cloud service whose settings are missing (backend/.env, SERVER_URL, INGEST_KEY) is
    skipped with a clear message in the log, so it never blocks the crusher monitor.
  - Ctrl+C / taskkill stops all services.
"""
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
HOST = os.environ.get("CRUSHER_HOST", "0.0.0.0")
PORT = os.environ.get("CRUSHER_PORT", "8000")
HEALTH_URL = f"http://127.0.0.1:{PORT}/health"

IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0          # CREATE_NO_WINDOW
NEW_GROUP = 0x00000200 if IS_WIN else 0          # CREATE_NEW_PROCESS_GROUP

CLOUD_START_AFTER_SECONDS = 120   # start cloud services even if /health is slow
RESTART_DELAYS = (5, 10, 30, 60)  # cloud service restart back-off (seconds)


def log(msg):
    print(f"[start.py {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def read_env_file(path):
    """Minimal .env reader (KEY=VALUE lines). Returns {} if the file is missing."""
    values = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def cloud_ready():
    """Return (ok, reason). cloud_sync/cloud_sender exit at once without these settings."""
    env_file = BACKEND / ".env"
    if not env_file.exists():
        return False, "backend/.env not found"
    cfg = {**read_env_file(env_file), **{k: v for k, v in os.environ.items()}}
    if not cfg.get("SERVER_URL", "").startswith("https://"):
        return False, "SERVER_URL (https://...) is not set in backend/.env"
    if len(cfg.get("INGEST_KEY", "")) < 16:
        return False, "INGEST_KEY (16+ characters) is not set in backend/.env"
    for mod in ("httpx", "websockets"):
        try:
            __import__(mod)
        except ImportError:
            return False, f"python package '{mod}' is not installed (pip install -r requirements.txt)"
    return True, ""


def detect_vfd_port():
    """Find the USB-RS485 adapter before the server starts, so VFD_PORT is right for this run
    (and saved in .env). Skipped when the VFD is disabled, uses Modbus TCP, or VFD_PORT_AUTO=false."""
    cfg = {**read_env_file(ROOT / ".env"), **os.environ}
    if cfg.get("VFD_ENABLED", "false").lower() != "true" or cfg.get("VFD_MODE", "rtu").lower() != "rtu":
        return
    if cfg.get("VFD_PORT_AUTO", "true").lower() != "true":
        return
    try:
        sys.path.insert(0, str(ROOT))
        import serial_port_finder as spf
        current = cfg.get("VFD_PORT", "auto")
        if spf.port_exists(current):
            res = spf.find_vfd_port(current, int(cfg.get("VFD_BAUDRATE", 9600)), cfg.get("VFD_PARITY", "N"),
                                    int(cfg.get("VFD_STOPBITS", 1)), int(cfg.get("VFD_BYTESIZE", 8)),
                                    int(cfg.get("VFD_SLAVE_ID", 1)))
            if res["port"] == current or not res["verified"]:
                log(f"VFD port: {current} (configured port is present)")
                return
        else:
            res = spf.find_vfd_port(current, int(cfg.get("VFD_BAUDRATE", 9600)), cfg.get("VFD_PARITY", "N"),
                                    int(cfg.get("VFD_STOPBITS", 1)), int(cfg.get("VFD_BYTESIZE", 8)),
                                    int(cfg.get("VFD_SLAVE_ID", 1)))
        if res["port"]:
            saved = spf.apply_port(res["port"], ROOT / ".env")
            log(f"VFD port set to {res['port']} ({res['reason']})" + (" - saved to .env" if saved else ""))
        else:
            log(f"VFD port: {res['reason']} - the server keeps searching while it runs")
    except Exception as e:
        log(f"VFD port search skipped: {e}")


def child_env():
    env = os.environ.copy()
    env.pop("__PYVENV_LAUNCHER__", None)   # set by venv pythonw.exe; confuses child Python (torch DLL errors)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


class Service:
    def __init__(self, name, cmd, cwd, required):
        self.name, self.cmd, self.cwd, self.required = name, cmd, cwd, required
        self.p = None
        self.failures = 0
        self.next_start = 0.0
        self.disabled = False

    def alive(self):
        return self.p is not None and self.p.poll() is None

    def start(self):
        log(f"Starting {self.name} ...")
        self.p = subprocess.Popen(
            self.cmd, cwd=str(self.cwd), env=child_env(),
            stdin=subprocess.DEVNULL,                # output is inherited -> goes to the launcher's backend.log
            creationflags=NO_WINDOW | NEW_GROUP,
        )
        self.started_at = time.time()
        log(f"{self.name} started (pid {self.p.pid})")

    def stop(self):
        if not self.alive():
            return
        pid = self.p.pid
        if IS_WIN:
            # kill the whole tree (uvicorn / venv python stub may have children)
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, creationflags=NO_WINDOW, timeout=15)
            except Exception:
                self.p.kill()
        else:
            self.p.terminate()
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        log(f"{self.name} stopped")


def healthy():
    try:
        urllib.request.urlopen(HEALTH_URL, timeout=1.5).close()
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def main():
    os.chdir(ROOT)
    # Make sure `python start.py` imports main.py / config.py from the project root
    py = sys.executable

    api = Service("FastAPI Server",
                  [py, "-m", "uvicorn", "main:app", "--host", HOST, "--port", PORT],
                  ROOT, required=True)
    cloud = [
        Service("Cloud Sync", [py, "cloud_sync.py"], BACKEND, required=False),
        Service("Cloud Sender", [py, "cloud_sender.py"], BACKEND, required=False),
    ]
    services = [api] + cloud

    stopping = {"flag": False}

    def _stop(*_):
        stopping["flag"] = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    if IS_WIN:
        signal.signal(signal.SIGBREAK, _stop)

    exit_code = 0
    t0 = time.time()
    log(f"Project root: {ROOT}")
    log(f"Python: {py}")

    detect_vfd_port()
    api.start()
    cloud_checked = False
    ready_logged = False

    try:
        while not stopping["flag"]:
            # 1) the crusher monitor is the heart: if it dies, restart the whole system
            if not api.alive():
                log(f"FastAPI Server exited with code {api.p.returncode} - stopping all services "
                    "so the launcher can restart the system")
                exit_code = api.p.returncode or 1
                break

            up = ready_logged or healthy()   # poll /health only until the API has answered once
            if up and not ready_logged:
                ready_logged = True
                log(f"System ready:  http://localhost:{PORT}   (docs: http://localhost:{PORT}/docs)")

            # 2) cloud services start once the API answers (or after a timeout)
            if up or time.time() - t0 >= CLOUD_START_AFTER_SECONDS:
                if not cloud_checked:
                    cloud_checked = True
                    ok, why = cloud_ready()
                    if not ok:
                        log(f"Cloud services SKIPPED: {why}")
                        for s in cloud:
                            s.disabled = True
                for s in cloud:
                    if s.disabled or s.alive():
                        continue
                    if s.p is not None:  # it was running and has now ended
                        ran = time.time() - s.started_at
                        s.failures = 0 if ran > 120 else s.failures + 1
                        delay = RESTART_DELAYS[min(s.failures, len(RESTART_DELAYS)) - 1] if s.failures else RESTART_DELAYS[0]
                        s.next_start = time.time() + delay
                        log(f"{s.name} exited with code {s.p.returncode} - restarting in {delay}s")
                        s.p = None
                    if time.time() >= s.next_start:
                        s.start()

            time.sleep(1)
    finally:
        log("Stopping all services ...")
        for s in reversed(services):
            try:
                s.stop()
            except Exception as e:
                log(f"could not stop {s.name}: {e}")
        log("All services stopped.")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
