"""Safe Mode: remember an IP rate-limit instead of trying to evade it.

When z.ai answers SIGNUP_RATE_LIMITED we stop starting new attempts and show
the unlock time. Nothing here rotates IPs, proxies or fingerprints.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

STATE_FILE = "rate_limit.json"
ENABLED_FILE = "safe_mode.json"
RETRY_RE = re.compile(r"retry_after_seconds[\"':\s]+(\d+)")
SCOPE_RE = re.compile(r"scope[\"':\s]+([A-Za-z0-9_:.-]+)")


def _state_path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_FILE


def enabled(data_dir: Path) -> bool:
    """Manual switch; Safe Mode is on unless the user explicitly turns it off."""
    path = Path(data_dir) / ENABLED_FILE
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value.get("enabled") is not False
    except (OSError, ValueError, AttributeError):
        return True


def set_enabled(data_dir: Path, value: bool) -> bool:
    path = Path(data_dir) / ENABLED_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"enabled": bool(value)}, sort_keys=True),
                        encoding="utf-8")
    except OSError:
        pass
    return bool(value)


def scan(data_dir: Path) -> dict:
    """Read worker logs and persist the newest IP rate-limit observation."""
    data_dir = Path(data_dir)
    logs_dir = data_dir / "logs" / "workers"
    newest = None
    if logs_dir.is_dir():
        for path in list(logs_dir.glob("auto-*.log")) + list(logs_dir.glob("g*.log")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "SIGNUP_RATE_LIMITED" not in text:
                continue
            retry_match = RETRY_RE.search(text)
            if not retry_match:
                continue
            observed = path.stat().st_mtime
            if newest is None or observed > newest["observed_at"]:
                scope_match = SCOPE_RE.search(text)
                newest = {
                    "observed_at": observed,
                    "retry_after_seconds": int(retry_match.group(1)),
                    "scope": scope_match.group(1) if scope_match else "unknown",
                    "source": path.name,
                }
    path = _state_path(data_dir)
    if newest is None:
        if path.is_file():
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = {}
            if previous.get("manual_until", 0) > time.time():
                return status(data_dir)
        if path.is_file():
            try:
                path.unlink()
            except OSError:
                pass
        return status(data_dir)
    newest["unlock_at"] = newest["observed_at"] + newest["retry_after_seconds"]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(newest, ensure_ascii=True, sort_keys=True), encoding="utf-8")
    except OSError:
        pass
    return status(data_dir)


def _human_left(seconds: int) -> str:
    hours, rest = divmod(max(0, int(seconds)), 3600)
    minutes = rest // 60
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {rest % 60}s"
    return f"{rest}s"


def status(data_dir: Path) -> dict:
    """Current Safe Mode status. Never includes tokens, emails or paths beyond a log name."""
    path = _state_path(data_dir)
    record = {}
    if path.is_file():
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                record = value
        except (OSError, ValueError):
            record = {}
    unlock = float(record.get("unlock_at") or 0)
    left = max(0, int(unlock - time.time()))
    active = left > 0
    scope = str(record.get("scope") or "")
    message = ""
    if active:
        message = ("Provider rate limit is active"
                   + (f" ({scope})" if scope else "")
                   + ". No attempts can start until "
                   + time.strftime("%Y-%m-%d %H:%M", time.localtime(unlock))
                   + f" — {_human_left(left)} left.")
    return {
        "enabled": enabled(data_dir),
        "active": active,
        "seconds_left": left if active else 0,
        "seconds_left_human": _human_left(left) if active else "",
        "unlock_at": unlock,
        "unlock_at_iso": (time.strftime("%Y-%m-%dT%H:%M:%S",
                                       time.localtime(unlock)) if active else ""),
        "scope": scope,
        "retry_after_seconds": int(record.get("retry_after_seconds") or 0),
        "source": str(record.get("source") or ""),
        "message": message,
    }


def guard(data_dir: Path) -> None:
    """Raise RuntimeError when Safe Mode blocks a new run."""
    if not enabled(data_dir):
        return
    state = status(data_dir)
    if state["active"]:
        raise RuntimeError(state["message"])


def compliance_notice() -> str:
    return ("Auto-creating accounts, solving captchas or rotating IPs to bypass "
            "provider limits may violate the service provider's terms. "
            "Use this tool with accounts you are entitled to use.")
