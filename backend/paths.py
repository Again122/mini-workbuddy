"""Path resolution shared by the web and packaged desktop applications."""

from __future__ import annotations

import os
import sys
from pathlib import Path


APP_NAME = "MiniWorkBuddy"


def is_frozen() -> bool:
    """Return whether the application is running from a PyInstaller bundle."""

    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """Return the directory containing bundled read-only resources."""

    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        return Path(bundle_dir).resolve()
    return Path(__file__).resolve().parents[1]


def default_user_data_root() -> Path:
    """Return a writable per-user directory for traces and generated files."""

    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        return (Path(local_app_data) / APP_NAME).resolve()
    return (Path.home() / f".{APP_NAME.lower()}").resolve()


def workspace_root() -> Path:
    """Return the writable workspace used by tools and session traces."""

    configured = os.getenv("MINIWORKBUDDY_WORKSPACE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if is_frozen():
        return (default_user_data_root() / "workspace").resolve()
    return (resource_root() / "backend" / "workspace").resolve()


def frontend_root() -> Path:
    """Return the frontend directory, including PyInstaller's _MEIPASS mode."""

    return (resource_root() / "frontend").resolve()


def env_file_path() -> Path:
    """Return the runtime .env file location."""

    configured = os.getenv("MINIWORKBUDDY_ENV_FILE", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if is_frozen():
        return (default_user_data_root() / ".env").resolve()
    return (resource_root() / ".env").resolve()


def seed_workspace_root() -> Path:
    """Return the bundled sample workspace copied on first desktop launch."""

    return (resource_root() / "backend" / "workspace").resolve()
