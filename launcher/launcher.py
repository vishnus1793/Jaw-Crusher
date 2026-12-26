"""
Jaw Crusher Kiosk Launcher
Kannan Blue Metals | Software powered by Nithil Innovation

What it does (in order):
  1. Shows a full-screen branded splash (instead of the Windows desktop).
  2. Starts start.py in the background (FastAPI + Cloud Sync + Cloud Sender, all together).
  3. Waits until the backend answers, then opens the app full-screen (kiosk).
  4. Keeps watching: if the backend or the screen closes/crashes, it restarts it.

It is registered as the Windows shell, so there is no desktop, taskbar or Start menu
for the kiosk user. Any OTHER user (e.g. Admin) just gets the normal desktop.

Test safely on a normal desktop:   pythonw launcher.py --windowed
Maintenance (stop kiosk, show desktop): run stop_kiosk.ps1 (creates maintenance.flag; it is cleared at the next start)
"""
import getpass
import json
import logging
import logging.handlers
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
WINDOWED = "--windowed" in sys.argv
TEMP = "--temp" in sys.argv  # temporary fullscreen kiosk in the CURRENT session (any user)


def _arg_float(prefix, default):
    for a in sys.argv:
        if a.startswith(prefix):
            try:
                return float(a[len(prefix):])
            except ValueError:
                pass
    return default


TEMP_MINUTES = _arg_float("--minutes=", 10.0)  # auto-stop for --temp
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW

_cfg_file = BASE / "config.json"
if not IS_WIN and (BASE / "config.linux.json").exists():
    _cfg_file = BASE / "config.linux.json"      # Linux uses its own paths / browser list
with open(_cfg_file, encoding="utf-8") as f:
    _raw = f.read().replace("{ROOT}", str(BASE.parent).replace("\\", "/"))
    CFG = json.loads(_raw)

def _pick_log_dir():
    """First writable folder wins, so logging never crashes the launcher for a limited user."""
    for d in (CFG.get("log_dir"), ROOT / "logs", Path(os.environ.get("TEMP", ".")) / "JawCrusher"):
        if not d:
            continue
        try:
            d = Path(d)
            d.mkdir(parents=True, exist_ok=True)
            t = d / ".write_test"
            t.write_text("ok")
            t.unlink()
            return d
        except Exception:
            continue
    return Path(".")


LOG_DIR = _pick_log_dir()
_handler = logging.handlers.RotatingFileHandler(
    LOG_DIR / "launcher.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[_handler],
)
log = logging.getLogger("launcher")


# --------------------------------------------------------------------------- helpers
def startup_report():
    """One block in launcher.log that shows what this user can and cannot do."""
    log.info("==== launcher start: user=%s windowed=%s temp=%s ====", getpass.getuser(), WINDOWED, TEMP)
    log.info("python=%s  root=%s  logs=%s", sys.executable, ROOT, LOG_DIR)
    exe = (CFG.get("backend_cmd") or [""])[0]
    log.info("backend exe exists=%s  cwd exists=%s", os.path.exists(exe), os.path.isdir(CFG.get("backend_cwd") or "."))
    for rel in ("start.py", "backend/cloud_sync.py", "backend/cloud_sender.py"):
        log.info("%s exists=%s", rel, (ROOT / rel).exists())
    log.info("browser=%s", find_browser())
    for name in ("browser_profile",):
        d = ROOT / name
        try:
            d.mkdir(parents=True, exist_ok=True)
            t = d / ".write_test"
            t.write_text("ok")
            t.unlink()
            log.info("%s writable: yes", name)
        except Exception as e:
            log.error("%s NOT writable for this user: %s  (run fix_operator.ps1)", name, e)


def clear_stale_flag():
    """maintenance.flag only stops the kiosk that is running right now. A flag left over from
    an earlier stop_kiosk.ps1 must NOT stop the next start (that is what showed the desktop at boot)."""
    flag = ROOT / "maintenance.flag"
    if flag.exists():
        try:
            flag.unlink()
            log.warning("Removed old maintenance.flag left from a previous stop")
        except Exception:
            log.exception("Could not remove maintenance.flag")


def open_desktop(reason):
    """Fallback / maintenance: hand over to the normal Windows desktop."""
    log.warning("Opening normal desktop: %s", reason)
    if IS_WIN and not WINDOWED and not TEMP:
        subprocess.Popen(["explorer.exe"])


_lock_sock = None


def single_instance():
    """Only one launcher at a time (prevents double splash / double backend)."""
    global _lock_sock
    _lock_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        _lock_sock.bind(("127.0.0.1", int(CFG.get("lock_port", 47123))))
        return True
    except OSError:
        return False


def healthy(url):
    """True if something answers HTTP at url (any status code counts as alive)."""
    if not url:
        return True
    try:
        urllib.request.urlopen(url, timeout=1.5).close()
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def _env_value(key):
    """Read one value from the project .env (no extra packages needed)."""
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def read_company_settings():
    """Company name + logo exactly as saved in the app (Profile > Company). Read straight from the
    app database, so it works before the backend is up. Falls back to the JSON copy."""
    import sqlite3

    data = {}
    try:
        data.update(json.loads((ROOT / "settings_backup.json").read_text(encoding="utf-8")))
    except Exception:
        pass
    db = _env_value("DB_PATH") or str(ROOT / "crusher_data.db")
    try:
        if os.path.exists(db):
            con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=3)
            try:
                for k, v in con.execute("SELECT key, value FROM app_settings WHERE key IN ('companyName','companyLogo')"):
                    try:
                        data[k] = json.loads(v)
                    except Exception:
                        pass
            finally:
                con.close()
    except Exception as e:
        log.warning("Could not read company settings from the database: %s", e)
    return data


def load_company_brand():
    """{'name': str, 'logo': PIL image or None}. logo is None when the operator never uploaded one
    (then the original splash with the built-in Kannan logo is shown)."""
    try:
        cfg = read_company_settings()
        name = str(cfg.get("companyName") or "").strip()
        logo = None
        src = cfg.get("companyLogo")
        if isinstance(src, str) and src.startswith("data:image") and "," in src:
            import base64
            import io
            from PIL import Image

            logo = Image.open(io.BytesIO(base64.b64decode(src.split(",", 1)[1]))).convert("RGBA")
        log.info("Company brand from profile: name=%r custom_logo=%s", name, logo is not None)
        return {"name": name, "logo": logo}
    except Exception:
        log.exception("Company brand could not be loaded - using the built-in logo")
        return {"name": "", "logo": None}


def get_health(url):
    """None if nothing answers; otherwise the /health JSON as a dict ({} if it is not JSON)."""
    if not url:
        return {}
    try:
        with urllib.request.urlopen(url, timeout=1.5) as r:
            try:
                d = json.loads(r.read().decode("utf-8", "replace"))
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
    except urllib.error.HTTPError:
        return {}
    except Exception:
        return None


def window_visible(title_part):
    """True when a visible window with this text in its title exists (Windows only).
    The app page sets its title when it has loaded, so this means 'the app is on screen'."""
    if not IS_WIN or not title_part:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _lp):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if title_part.lower() in buf.value.lower():
                        found.append(hwnd)
                        return False
            return True

        user32.EnumWindows(cb, 0)
        return bool(found)
    except Exception:
        return False


def kill_kiosk_browser():
    """Close every Edge/Chrome that uses the kiosk profile (the first process may hand over to
    another one and exit, so killing only our own pid is not enough)."""
    if not IS_WIN:
        try:
            subprocess.run(["pkill", "-f", "browser_profile"], capture_output=True, timeout=10)
        except Exception:
            pass
        return
    ps = ("Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'msedge.exe' -or $_.Name -eq 'chrome.exe') "
          "-and $_.CommandLine -like '*browser_profile*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, creationflags=NO_WINDOW, timeout=20)
    except Exception:
        log.exception("could not close kiosk browser")


class Proc:
    """A child process with log file, start/stop and alive-check."""

    def __init__(self, name, cmd, cwd=None, env=None):
        self.name, self.cmd, self.cwd, self.env = name, cmd, cwd, env
        self.p = None
        self.last_start = 0.0

    def start(self):
        self.last_start = time.time()
        try:
            lp = LOG_DIR / f"{self.name}.log"
            try:  # keep logs small on a PC that runs for months
                if lp.exists() and lp.stat().st_size > 5_000_000:
                    lp.replace(LOG_DIR / f"{self.name}.log.1")
            except Exception:
                pass
            out = open(lp, "ab")
            self.p = subprocess.Popen(
                self.cmd,
                cwd=self.cwd or None,
                env=self.env,
                stdout=out,
                stderr=out,
                stdin=subprocess.DEVNULL,
                **({"creationflags": NO_WINDOW} if IS_WIN else {"start_new_session": True}),
            )
            log.info("%s started (pid %s)", self.name, self.p.pid)
        except Exception:
            self.p = None
            log.exception("%s failed to start: %s", self.name, self.cmd)

    def alive(self):
        return self.p is not None and self.p.poll() is None

    def stop(self):
        if self.alive():
            pid = self.p.pid
            if IS_WIN:
                # venv python.exe is only a stub that starts the real python as a CHILD.
                # terminate() would kill the stub and leave the real backend running (port 8000
                # and camera stay busy). Kill the whole process tree instead.
                try:
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                   capture_output=True, creationflags=NO_WINDOW, timeout=15)
                except Exception:
                    log.exception("taskkill failed for %s", self.name)
            else:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)   # backend + its children
                except Exception:
                    self.p.terminate()
            try:
                self.p.wait(5)
            except Exception:
                self.p.kill()
            log.info("%s stopped", self.name)


def backend_env():
    """Environment for the backend process.
    - Remove __PYVENV_LAUNCHER__: set by the venv pythonw.exe that runs this launcher; if a child
      inherits it, the child Python can misdetect its own paths (torch DLL load errors, WinError 126).
    - Force UTF-8: output goes to a log file, not a console, so Windows would otherwise use a legacy
      code page and crash on characters like arrows/checkmarks in log messages.
    - Put torch's DLL folder on PATH as an extra safety net.
    """
    env = os.environ.copy()
    env.pop("__PYVENV_LAUNCHER__", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    try:
        exe = Path(CFG["backend_cmd"][0])
        torch_lib = exe.parent.parent / "Lib" / "site-packages" / "torch" / "lib"
        if torch_lib.is_dir():
            env["PATH"] = str(torch_lib) + os.pathsep + env.get("PATH", "")
    except Exception:
        pass
    return env


def find_browser():
    for c in CFG.get("browser_candidates", []):
        if os.path.exists(c):
            return c
    for n in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
              "microsoft-edge", "microsoft-edge-stable", "msedge", "chrome"):
        w = shutil.which(n)
        if w:
            return w
    return None


# --------------------------------------------------------------------------- kiosk logic
class Kiosk:
    def __init__(self):
        self.web = CFG.get("mode", "web") == "web"
        self.delay = float(CFG.get("restart_delay_seconds", 5))
        self.backend = Proc("backend", CFG["backend_cmd"], CFG.get("backend_cwd"), env=backend_env())
        self.browser = None
        self.browser_up_since = None
        self.opened_unhealthy = False
        self.t0 = time.time()
        self.title = CFG.get("app_window_title", "Crusher Monitor")
        self.health = None          # last /health answer (dict) or None
        self.healthy_since = None   # when /health first answered
        self.window_since = None    # when the app window first showed on screen
        # If something already answers on the health URL (an old backend left running), do not
        # start a second one - it could never bind the port and would restart in a loop.
        self.external = bool(CFG.get("health_url")) and healthy(CFG.get("health_url"))
        if self.external:
            log.warning("A backend already answers on %s - using it instead of starting another", CFG.get("health_url"))
        else:
            self.backend.start()

    def _browser_cmd(self):
        exe = find_browser()
        if not exe:
            log.error("No Edge/Chrome found - cannot open the app screen")
            return None
        return [
            exe,
            "--kiosk", CFG["app_url"],
            "--edge-kiosk-type=fullscreen",
            f"--user-data-dir={ROOT / 'browser_profile'}",
            "--no-first-run",
            "--noerrdialogs",
            "--disable-infobars",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-pinch",
            "--overscroll-history-navigation=0",
            "--disable-features=Translate,msEdgeShoppingUI,msEdgeSidebarV2,msEdgeRose,msUndersideButton",
            "--disable-print-preview",
            "--disable-pdf-extension",
            "--disable-save-password-bubble",
            "--disable-extensions",
            "--disable-component-update",
            "--no-default-browser-check",
            "--autoplay-policy=no-user-gesture-required",
        ]

    def _poll(self):
        """Refresh what we know: backend answer, camera state, is the app window on screen."""
        self.health = get_health(CFG.get("health_url"))
        if self.health is not None and self.healthy_since is None:
            self.healthy_since = time.time()
            log.info("Backend answers /health: %s", self.health)
        if self.web:
            up = window_visible(self.title) if IS_WIN else (self.browser is not None and self.browser.alive())
            if up and self.window_since is None:
                self.window_since = time.time()
                log.info("App window is on screen")
            elif not up:
                self.window_since = None

    def camera_live(self):
        return bool(self.health) and str(self.health.get("camera", "")).lower() == "live"

    def stage(self):
        """(progress 0..1 target, status text) for the splash."""
        el = time.time() - self.t0
        if self.window_since is not None:
            return 1.0, "Ready"
        if self.browser is not None and self.browser.last_start:
            return 0.92, "Opening dashboard..."
        if self.health is not None:
            return (0.85, "Camera connected") if self.camera_live() else (0.70, "Connecting to camera...")
        # backend still starting: creep from 5% to 55% (never reaches the next stage by itself)
        creep = 0.05 + 0.50 * (1 - 2.718 ** (-el / 25.0))
        return creep, ("Loading AI model..." if el > 4 else "Starting services...")

    def supervise(self):
        """One watchdog pass. Returns 'maintenance' if the maintenance flag is present."""
        if (ROOT / "maintenance.flag").exists():
            self.shutdown()
            return "maintenance"
        if TEMP and time.time() - self.t0 > TEMP_MINUTES * 60:
            log.info("Temporary kiosk time (%s min) is over - stopping", TEMP_MINUTES)
            self.shutdown()
            return "maintenance"

        self._poll()

        if not self.backend.alive() and time.time() - self.backend.last_start >= self.delay:
            if self.external and self.health is not None:
                pass  # the already-running backend is fine
            else:
                self.external = False
                log.warning("Backend not running - restarting")
                self.backend.start()

        if self.web:
            proc_alive = self.browser is not None and self.browser.alive()
            # Edge may hand the window to another process and exit: a visible window counts as alive.
            alive = proc_alive or self.window_since is not None
            if not alive:
                self.browser_up_since = None
                due = self.browser is None or time.time() - self.browser.last_start >= self.delay
                if due:
                    el = time.time() - self.t0
                    ok = self.health is not None
                    # Open the app when the backend answered AND the camera is live, or the camera
                    # had camera_wait_seconds to connect. Never wait forever.
                    waited = self.healthy_since is not None and \
                        time.time() - self.healthy_since >= float(CFG.get("camera_wait_seconds", 15))
                    force = el >= float(CFG.get("start_anyway_after_seconds", 120))
                    if (ok and (self.camera_live() or waited)) or force:
                        cmd = self._browser_cmd()
                        if cmd:
                            if self.browser is None:
                                self.browser = Proc("browser", cmd)
                            else:
                                kill_kiosk_browser()  # no half-open leftovers
                            self.browser.start()
                            self.browser_up_since = time.time()
                            self.opened_unhealthy = not ok
                            if not ok:
                                log.warning("Opening screen although backend is not answering yet")
            else:
                if self.browser_up_since is None:
                    self.browser_up_since = time.time()
                # Screen was opened before the backend was ready: reload it once the backend answers.
                if self.opened_unhealthy and self.health is not None:
                    log.info("Backend is ready now - reopening the screen")
                    self.opened_unhealthy = False
                    self.browser.stop()
                    kill_kiosk_browser()
                # Browser process is up but the page never showed (blank/crashed): start it again.
                elif (IS_WIN and self.window_since is None and self.browser_up_since is not None
                      and time.time() - self.browser_up_since > float(CFG.get("window_timeout_seconds", 40))):
                    log.warning("Browser running but no app window - restarting the browser")
                    self.browser.stop()
                    kill_kiosk_browser()
                    self.browser_up_since = None
        return None

    def ui_ready(self):
        """True when the operator can see the app: the page is on screen (and stayed there 2 s)."""
        if self.web:
            return self.window_since is not None and time.time() - self.window_since >= 2
        return self.backend.alive() and self.health is not None

    def shutdown(self):
        if self.browser:
            self.browser.stop()
        self.backend.stop()


# --------------------------------------------------------------------------- splash screen
class Splash:
    """Full-screen splash. Uses the designed background image if present
    (assets/splash_bg.png) and draws only the live parts (progress bar + status text)
    on top. Falls back to a simple text layout if the image/Pillow is missing."""

    # Light theme (both company logos are dark-on-white)
    BG, FG, ACCENT, MUTED, SUB, TRACK = "#ffffff", "#1c1c1c", "#f5b400", "#7a7a7a", "#555555", "#eeeeee"
    # Where the bar/status sit inside splash_bg.png (pixels of the 1672x941 design)
    IMG_REF = {"bar_cx": 835, "bar_cy": 508, "bar_w": 690, "bar_h": 14, "status_y": 595}

    def __init__(self):
        import tkinter as tk

        self.tk = tk
        self.root = r = tk.Tk()
        r.title("Jaw Crusher")
        r.configure(bg=self.BG)
        if WINDOWED:
            r.geometry("1100x680")
            self.sw, self.sh = 1100, 680
        else:
            r.attributes("-fullscreen", True)
            r.attributes("-topmost", True)
            r.config(cursor="none")
            self.sw, self.sh = r.winfo_screenwidth(), r.winfo_screenheight()
        r.protocol("WM_DELETE_WINDOW", lambda: None)  # cannot be closed by the operator
        self._imgs = []
        self.mode = "text"
        self.brand = load_company_brand()
        self._target = 0.0   # where the bar should be (0..1)
        self._shown = 0.0    # where it is now (eased towards the target)

        rel = CFG.get("splash_image")
        if rel and (BASE / rel).exists():
            try:
                self._build_image_mode(BASE / rel)
                self.mode = "image"
            except Exception:
                log.exception("Splash image failed - using text layout")
                for w in r.winfo_children():
                    w.destroy()
        if self.mode == "text":
            self._build_text_mode()
        self._animate()

    # ---- image layout
    def _build_image_mode(self, path):
        from PIL import Image, ImageTk  # Pillow is installed in the venv by setup_kiosk.ps1

        tk = self.tk
        # A logo uploaded in Profile > Company replaces the built-in Kannan logo. The Nithil
        # logo and everything else stay as designed (static).
        clean = BASE / "assets" / "splash_bg_clean.png"
        custom = self.brand.get("logo") is not None and clean.exists()
        if custom:
            path = clean
        im = Image.open(path).convert("RGB")
        iw, ih = im.size
        scale = min(self.sw / iw, self.sh / ih)
        nw, nh = int(iw * scale), int(ih * scale)
        im = im.resize((nw, nh), Image.LANCZOS)
        ox, oy = (self.sw - nw) // 2, (self.sh - nh) // 2
        edge = "#%02x%02x%02x" % Image.open(path).convert("RGB").getpixel((5, 5))  # letterbox colour

        self.canvas = c = tk.Canvas(self.root, width=self.sw, height=self.sh,
                                    bg=edge, highlightthickness=0, bd=0)
        c.pack(fill="both", expand=True)
        photo = ImageTk.PhotoImage(im)
        self._imgs.append(photo)
        c.create_image(ox, oy, image=photo, anchor="nw")

        if custom:
            try:
                self._draw_company(c, ox, oy, scale)
            except Exception:
                log.exception("Company logo could not be drawn")

        ref = self.IMG_REF
        cx, cy = ox + ref["bar_cx"] * scale, oy + ref["bar_cy"] * scale
        half, bh = ref["bar_w"] * scale / 2, ref["bar_h"] * scale / 2
        self._tl, self._tr = cx - half, cx + half
        c.create_rectangle(self._tl, cy - bh, self._tr, cy + bh, fill="#e2e2e2", width=0)
        self._chunk = c.create_rectangle(self._tl, cy - bh, self._tl, cy + bh, fill="#f5a800", width=0)
        self._cy, self._bh = cy, bh
        self._status_id = c.create_text(cx, oy + ref["status_y"] * scale, text="Starting system...",
                                        fill="#333333", font=("Segoe UI", -max(14, int(26 * scale))))

    def _draw_company(self, c, ox, oy, scale):
        """Company lockup (uploaded logo + name) in the spot where the built-in logo was."""
        from tkinter import font as tkfont
        from PIL import Image, ImageTk

        cx_ref, cy_ref, box_h, max_w = 836, 207, 138, 600
        logo = self.brand["logo"]
        words = (self.brand.get("name") or "").split()
        head, rest = (words[0], " ".join(words[1:])) if words else ("", "")

        lh = max(20, int(box_h * scale))
        lw = int(logo.width * lh / logo.height)
        lw_cap = int((300 if logo.width / logo.height > 1.6 else 210) * scale)
        if lw > lw_cap:
            lw, lh = lw_cap, int(logo.height * lw_cap / logo.width)
        photo = ImageTk.PhotoImage(logo.resize((lw, lh), Image.LANCZOS))
        self._imgs.append(photo)

        gap = int(30 * scale)
        size = int(66 * scale)
        fam = "Segoe UI"

        def widths(sz):
            f1 = tkfont.Font(family=fam, size=-sz, weight="bold")
            f2 = tkfont.Font(family=fam, size=-max(10, int(sz * 0.42)))
            sub = "  ".join(" ".join(w) for w in rest.upper().split()) if rest else ""
            return f1, f2, sub, max(f1.measure(head), f2.measure(sub) if sub else 0)

        f1, f2, sub, tw = widths(size)
        while head and lw + gap + tw > max_w * scale and size > 20:   # long name: shrink to fit
            size -= 2
            f1, f2, sub, tw = widths(size)
        total = lw + (gap + tw if head else 0)
        x0 = ox + cx_ref * scale - total / 2
        cy = oy + cy_ref * scale
        c.create_image(x0, cy, image=photo, anchor="w")
        if head:
            tx = x0 + lw + gap
            if sub:
                c.create_text(tx, cy - size * 0.22, text=head, anchor="w", font=f1, fill="#111111")
                c.create_text(tx + 2, cy + size * 0.62, text=sub, anchor="w", font=f2, fill="#555555")
            else:
                c.create_text(tx, cy, text=head, anchor="w", font=f1, fill="#111111")

    # ---- text-only fallback layout
    def _build_text_mode(self):
        tk, r = self.tk, self.root
        center = tk.Frame(r, bg=self.BG)
        center.place(relx=0.5, rely=0.42, anchor="center")
        self._logo(center, CFG.get("logo_company"), 190)
        tk.Label(center, text=CFG.get("welcome_line", ""), font=("Segoe UI", 44, "bold"),
                 fg=self.FG, bg=self.BG).pack(pady=(24, 6))
        tk.Label(center, text=CFG.get("subtitle", ""), font=("Segoe UI", 20),
                 fg=self.SUB, bg=self.BG).pack()

        self.bar = tk.Canvas(center, width=520, height=6, bg=self.TRACK, highlightthickness=0)
        self.bar.pack(pady=(36, 10))
        self._chunk = self.bar.create_rectangle(0, 0, 0, 6, fill=self.ACCENT, width=0)
        self.status = tk.Label(center, text="Starting...", font=("Segoe UI", 13),
                               fg=self.MUTED, bg=self.BG)
        self.status.pack()

        bottom = tk.Frame(r, bg=self.BG)
        bottom.place(relx=0.5, rely=0.96, anchor="s")
        tk.Label(bottom, text=CFG.get("powered_line", ""), font=("Segoe UI", 14),
                 fg=self.MUTED, bg=self.BG).pack()
        self._logo(bottom, CFG.get("logo_vendor"), 80)

    def _logo(self, parent, rel, max_h):
        if not rel:
            return
        path = BASE / rel
        if not path.exists():
            log.warning("Logo not found: %s (showing text only)", path)
            return
        try:
            try:
                from PIL import Image, ImageTk  # optional, gives smooth resize
                im = Image.open(path).convert("RGBA")
                if im.height > max_h:
                    im = im.resize((int(im.width * max_h / im.height), max_h), Image.LANCZOS)
                photo = ImageTk.PhotoImage(im)
            except ImportError:
                photo = self.tk.PhotoImage(file=str(path))  # PNG only, no resize
            self._imgs.append(photo)  # keep a reference or it disappears
            self.tk.Label(parent, image=photo, bg=self.BG).pack(pady=(0, 4))
        except Exception:
            log.exception("Could not load logo %s", path)

    # ---- animation / status
    def _animate(self):
        # glide towards the target; never move backwards, so the bar always flows forward
        self._shown += max(0.0, self._target - self._shown) * 0.06
        if self._target - self._shown < 0.0005:
            self._shown = max(self._shown, self._target)
        p = min(1.0, self._shown)
        if self.mode == "image":
            x = self._tl + (self._tr - self._tl) * p
            self.canvas.coords(self._chunk, self._tl, self._cy - self._bh, x, self._cy + self._bh)
        else:
            self.bar.coords(self._chunk, 0, 0, 520 * p, 6)
        self.root.after(20, self._animate)

    def set_progress(self, p):
        self._target = max(self._target, min(1.0, p))

    def set_status(self, text):
        if self.mode == "image":
            self.canvas.itemconfig(self._status_id, text=text)
        else:
            self.status.config(text=text)

    def close(self, fade_ms=500):
        """Fade out, so the app appears smoothly instead of the splash disappearing at once."""
        try:
            steps = max(1, fade_ms // 25)

            def step(i=0):
                try:
                    if i >= steps:
                        self.root.destroy()
                        return
                    self.root.attributes("-alpha", max(0.0, 1.0 - (i + 1) / steps))
                    self.root.after(25, lambda: step(i + 1))
                except Exception:
                    try:
                        self.root.destroy()
                    except Exception:
                        pass

            self._target = 1.0
            step()
        except Exception:
            self.root.destroy()


# --------------------------------------------------------------------------- main
def run():
    if not single_instance():
        return

    kiosk_user = (CFG.get("kiosk_user") or "").lower()
    if IS_WIN and not WINDOWED and not TEMP and kiosk_user and getpass.getuser().lower() != kiosk_user:
        open_desktop(f"user '{getpass.getuser()}' is not the kiosk user")
        return

    startup_report()
    clear_stale_flag()
    if TEMP:
        log.info("TEMPORARY kiosk session for %s minutes", TEMP_MINUTES)
    kiosk = Kiosk()
    min_s = float(CFG.get("min_splash_seconds", 6))
    slow_s = float(CFG.get("slow_start_seconds", 90))
    result = {"maintenance": False}

    try:
        splash = Splash()
    except Exception:
        log.exception("Splash could not start - continuing without it")
        splash = None

    if splash is None:
        while True:
            if kiosk.supervise() == "maintenance":
                open_desktop("maintenance flag found")
                return
            if time.time() - kiosk.t0 >= min_s and kiosk.ui_ready():
                break
            time.sleep(1)
        log.info("Kiosk running (no splash)")
        while True:
            if kiosk.supervise() == "maintenance":
                open_desktop("maintenance flag found")
                return
            time.sleep(2)

    max_s = float(CFG.get("max_splash_seconds", 150))

    def tick():
        if kiosk.supervise() == "maintenance":
            result["maintenance"] = True
            splash.close(0)
            return
        elapsed = time.time() - kiosk.t0
        progress, text = kiosk.stage()
        if elapsed > slow_s and kiosk.window_since is None:
            text = "Taking longer than usual... please wait"
        splash.set_progress(progress)
        splash.set_status(text)
        if elapsed >= min_s and kiosk.ui_ready():
            log.info("App is on screen - closing splash")
            splash.close()
            return
        if elapsed >= max_s:  # never keep the operator behind the splash for ever
            log.warning("Splash timeout (%ss) - closing splash although the app is not on screen", max_s)
            splash.close()
            return
        splash.root.after(1000, tick)

    splash.root.after(500, tick)
    splash.root.mainloop()

    # Splash is gone. From here on we only watch and restart.
    if result["maintenance"]:
        open_desktop("maintenance flag found")
        return
    log.info("Kiosk running")
    while True:
        if kiosk.supervise() == "maintenance":
            open_desktop("maintenance flag found")
            return
        time.sleep(2)


if __name__ == "__main__":
    try:
        run()
    except Exception:
        log.exception("Launcher crashed")
        open_desktop("launcher crashed")  # never leave the PC on a black screen
