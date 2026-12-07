"""Where data lives, the two ports, and the server's secret key.

COUNSEL_BOOKING_HOME     data folder (default ~/CounselBooking; /data in the Docker image)
COUNSEL_BOOKING_PUBLIC   public listener, default 0.0.0.0:8740 (booking pages only; put a tunnel or proxy in front)
COUNSEL_BOOKING_ADMIN    admin listener, default 127.0.0.1:8741 (never expose it)
"""
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet


def home() -> Path:
    return Path(os.environ.get("COUNSEL_BOOKING_HOME", Path.home() / "CounselBooking")).expanduser()


def _addr(var, default):
    host, _, port = os.environ.get(var, default).rpartition(":")
    return host, int(port)


def public_addr():
    return _addr("COUNSEL_BOOKING_PUBLIC", "0.0.0.0:8740")


def admin_addr():
    return _addr("COUNSEL_BOOKING_ADMIN", "127.0.0.1:8741")


def _secret_file(name, make):
    p = home() / name
    if not p.exists():
        home().mkdir(parents=True, exist_ok=True)
        p.write_bytes(make())
        p.chmod(0o600)
    return p.read_bytes()


def secret() -> bytes:
    """Signs cancel and reschedule links and the admin form token."""
    return _secret_file("secret.key", lambda: secrets.token_bytes(32))


def fernet() -> Fernet:
    """Encrypts calendar tokens and the SMTP password in the database."""
    return Fernet(_secret_file("token.key", Fernet.generate_key))


def encrypt(text: str) -> str:
    return fernet().encrypt(text.encode()).decode() if text else ""


def decrypt(text: str) -> str:
    return fernet().decrypt(text.encode()).decode() if text else ""


def log(event: str, **fields):
    """Append-only activity log: what was booked, confirmed, declined, cancelled, deleted, and when."""
    home().mkdir(parents=True, exist_ok=True)
    line = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event, **fields}
    with open(home() / "activity.log", "a") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def read_log(limit=300):
    p = home() / "activity.log"
    if not p.exists():
        return []
    lines = p.read_text().splitlines()[-limit:]
    return [json.loads(x) for x in reversed(lines)]
