"""Environment detection, external tool discovery, and settings persistence for PS2Tool_2027."""

from __future__ import annotations

import json
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SETTINGS_PATH = APP_DIR / ".ps2tool_settings.json"

ProgressCallback = Callable[[float, str], None]


class CancelledError(Exception):
    """Raised when the user cancels a running job."""


def check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Operation cancelled by user.")


def load_settings() -> dict[str, str]:
    defaults = {
        "ffmpeg_path": "",
        "ffprobe_path": "",
        "chdman_path": "",
        "default_output_dir": "",
    }
    if not SETTINGS_PATH.exists():
        return defaults
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update({k: str(v) for k, v in data.items() if k in defaults})
    except (OSError, ValueError):
        pass
    return defaults


def save_settings(settings: dict[str, str]) -> None:
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _check_executable(candidate: str | None) -> str | None:
    if not candidate:
        return None
    p = Path(candidate)
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    found = shutil.which(candidate)
    return found


def find_ffmpeg(configured: str = "") -> str | None:
    found = _check_executable(configured) or shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-untyped]

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:  # noqa: BLE001, S110
        pass
    return None


def find_ffprobe(configured: str = "") -> str | None:
    return _check_executable(configured) or shutil.which("ffprobe")


def find_chdman(configured: str = "") -> str | None:
    found = _check_executable(configured) or shutil.which("chdman")
    if found:
        return found
    for local_name in ("chdman", "chdman.exe"):
        for folder in (APP_DIR, APP_DIR / "tools"):
            candidate = folder / local_name
            if candidate.is_file():
                return str(candidate)
    return None


def has_lz4() -> bool:
    try:
        import lz4.block  # noqa: F401

        return True
    except ImportError:
        return False


def get_tool_status(settings: dict[str, str] | None = None) -> dict[str, dict[str, str | bool]]:
    cfg = settings if settings is not None else load_settings()
    ffmpeg = find_ffmpeg(cfg.get("ffmpeg_path", ""))
    ffprobe = find_ffprobe(cfg.get("ffprobe_path", ""))
    chdman = find_chdman(cfg.get("chdman_path", ""))
    lz4_ok = has_lz4()
    return {
        "ffmpeg": {
            "available": bool(ffmpeg),
            "path": ffmpeg or "",
            "hint": "Install via 'sudo apt install ffmpeg' or pip install imageio-ffmpeg",
        },
        "ffprobe": {
            "available": bool(ffprobe),
            "path": ffprobe or "",
            "hint": "Optional (ffmpeg fallback used automatically if missing)",
        },
        "chdman": {
            "available": bool(chdman),
            "path": chdman or "",
            "hint": "Install via 'sudo apt install mame-tools' (Linux) or add chdman.exe to PATH / Settings (Windows)",
        },
        "lz4": {
            "available": lz4_ok,
            "path": "python lz4.block" if lz4_ok else "",
            "hint": "Install via 'pip install lz4'",
        },
    }
