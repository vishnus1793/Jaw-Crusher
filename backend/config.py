"""Settings read from environment variables (or backend/.env)."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


def _load_env_file():
    path = HERE / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


_load_env_file()


def env(name, default=""):
    return os.environ.get(name, default)


SOURCE = env("SOURCE", "sim").lower()  # sim | modbus | push
TZ = ZoneInfo(env("TIMEZONE", "Asia/Kolkata"))
DB_PATH = env("DB_PATH", str(HERE / "jaw.db"))
PLANT = env("PLANT_NAME", "Plant 1")
MACHINE = env("MACHINE_NAME", "Jaw Crusher 01")
SHIFT_START = int(env("SHIFT_START_HOUR", "9"))
SHIFT_END = int(env("SHIFT_END_HOUR", "18"))
SECRET_KEY = env("SECRET_KEY")
INGEST_KEY = env("INGEST_KEY")
USERS = {
    env(f"{role}_USER"): (env(f"{role}_PASSWORD"), role.lower())
    for role in ("ADMIN", "OPERATOR")
    if env(f"{role}_USER") and env(f"{role}_PASSWORD")
}
MODBUS_HOST = env("MODBUS_HOST", "192.168.1.50")
MODBUS_PORT = int(env("MODBUS_PORT", "502"))
MODBUS_UNIT = int(env("MODBUS_UNIT", "1"))
MODBUS_MAP = env("MODBUS_MAP", str(HERE / "modbus_map.json"))
CORS_ORIGINS = env("CORS_ORIGINS", "https://localhost,http://localhost,http://localhost:5173,http://127.0.0.1:5173").split(",")


def check():
    """Refuse to start with missing or weak secrets."""
    problems = []
    if len(SECRET_KEY) < 32:
        problems.append("SECRET_KEY must be at least 32 characters")
    if len(INGEST_KEY) < 16:
        problems.append("INGEST_KEY must be at least 16 characters")
    if not USERS:
        problems.append("set ADMIN_USER and ADMIN_PASSWORD")
    if any(len(password) < 8 for password, _ in USERS.values()):
        problems.append("passwords must be at least 8 characters")
    if SOURCE not in ("sim", "modbus", "push"):
        problems.append("SOURCE must be sim, modbus or push")
    if problems:
        raise SystemExit("Configuration error: " + "; ".join(problems) + ". See backend/.env.example")
