"""MiniWorkBuddy desktop entry point.

The FastAPI service runs in a background thread and pywebview opens the same
frontend in a native window. Closing the window asks uvicorn to stop gracefully;
startup and shutdown failures are logged and shown without letting the process
crash silently.
"""

from __future__ import annotations

import argparse
import atexit
import ctypes
import logging
import os
import shutil
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn

from backend.paths import APP_NAME, default_user_data_root, seed_workspace_root

HOST = "127.0.0.1"
PORT = 8000
BASE_URL = f"http://{HOST}:{PORT}/"
WINDOW_URL = f"{BASE_URL}?desktop=1"
LOG_FILE_NAME = "desktop.log"


def _windowed_exe_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _configure_logging() -> Path:
    log_dir = default_user_data_root()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / LOG_FILE_NAME
    logging.basicConfig(
        filename=str(log_path),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        encoding="utf-8",
    )
    return log_path


def _show_error(message: str, log_path: Path | None = None) -> None:
    text = message
    if log_path is not None:
        text = f"{message}\n\n日志文件：{log_path}"
    try:
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, text[:6000], APP_NAME, 0x10)
        else:
            print(text, file=sys.stderr)
    except Exception:
        logging.exception("Unable to show the desktop error dialog")


def _copy_if_missing(source: Path, target: Path) -> None:
    if not source.is_file() or target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def configure_runtime_paths(data_dir: str | None = None) -> tuple[Path, Path, Path]:
    """Prepare persistent directories before importing the FastAPI app."""

    data_root = (
        Path(data_dir).expanduser().resolve()
        if data_dir
        else default_user_data_root()
    )
    workspace = data_root / "workspace"
    for child in ("data", "output", "sessions"):
        (workspace / child).mkdir(parents=True, exist_ok=True)

    source_data = seed_workspace_root() / "data"
    if source_data.is_dir():
        target_data = workspace / "data"
        target_data.mkdir(parents=True, exist_ok=True)
        for item in source_data.iterdir():
            if item.is_file():
                _copy_if_missing(item, target_data / item.name)

    env_path = data_root / ".env"
    _copy_if_missing(seed_workspace_root().parents[1] / ".env.example", env_path)

    os.environ["MINIWORKBUDDY_WORKSPACE_DIR"] = str(workspace)
    os.environ["MINIWORKBUDDY_ENV_FILE"] = str(env_path)
    os.environ.setdefault("PYTHONUTF8", "1")
    return data_root, workspace, env_path


class DesktopBackend:
    """Own one uvicorn server thread and guarantee a cleanup path."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._server: uvicorn.Server | None = None
        self._error: BaseException | None = None
        self._stopped = False

    def start(self, timeout: float = 30.0) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._error = None
            self._stopped = False
            config = uvicorn.Config(
                "backend.app:app",
                host=HOST,
                port=PORT,
                log_level="warning",
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=3.0,
            )
            self._server = uvicorn.Server(config)
            self._thread = threading.Thread(
                target=self._run,
                name="miniworkbuddy-uvicorn",
                daemon=True,
            )
            self._thread.start()

        deadline = time.monotonic() + timeout
        probe_url = f"{BASE_URL}openapi.json"
        while time.monotonic() < deadline:
            if self._error is not None:
                raise RuntimeError(
                    "后台 FastAPI 服务启动失败："
                    f"{type(self._error).__name__}: {self._error}"
                ) from self._error
            if self._thread is not None and not self._thread.is_alive():
                raise RuntimeError("后台 FastAPI 服务线程已退出")
            try:
                request = urllib.request.Request(
                    probe_url,
                    headers={"Connection": "close"},
                )
                with urllib.request.urlopen(request, timeout=1.5) as response:
                    if response.status == 200:
                        logging.info("FastAPI ready at %s", BASE_URL)
                        return
            except (OSError, urllib.error.URLError):
                time.sleep(0.2)
        raise TimeoutError(f"FastAPI 启动超时（{timeout:g} 秒）")

    def _run(self) -> None:
        try:
            # Import explicitly so PyInstaller includes the backend package.
            import backend.app  # noqa: F401

            if self._server is None:
                raise RuntimeError("uvicorn server is not initialized")
            self._server.run()
        except BaseException as exc:
            self._error = exc
            logging.error("uvicorn thread failed:\n%s", traceback.format_exc())

    def request_shutdown(self) -> None:
        try:
            server = self._server
            if server is not None:
                server.should_exit = True
        except Exception:
            logging.exception("Failed to request uvicorn shutdown")

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            thread = self._thread
            server = self._server

        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=10.0)
        if thread is not None and thread.is_alive() and server is not None:
            server.force_exit = True
            thread.join(timeout=5.0)
        if thread is not None and thread.is_alive():
            logging.warning("uvicorn thread did not stop within the grace period")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MiniWorkBuddy Desktop")
    parser.add_argument("--debug", action="store_true", help="Enable pywebview debug mode")
    parser.add_argument("--data-dir", default="", help="Override the persistent data directory")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Start and stop the backend without opening a window",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    log_path: Path | None = None
    backend: DesktopBackend | None = None
    exit_code = 0
    try:
        log_path = _configure_logging()
        data_root, workspace, env_path = configure_runtime_paths(args.data_dir or None)
        logging.info(
            "Desktop runtime starting data_root=%s workspace=%s env=%s exe_dir=%s",
            data_root,
            workspace,
            env_path,
            _windowed_exe_dir(),
        )
        backend = DesktopBackend()
        atexit.register(backend.stop)
        backend.start()

        if args.smoke_test:
            print(f"MiniWorkBuddy backend ready at {BASE_URL}")
            return 0

        import webview

        # EdgeChromium otherwise cancels download links without any prompt.
        webview.settings["ALLOW_DOWNLOADS"] = True

        window = webview.create_window(
            APP_NAME,
            WINDOW_URL,
            width=1280,
            height=800,
            min_size=(900, 600),
            background_color="#090b11",
            confirm_close=False,
        )

        def on_window_closed() -> None:
            try:
                if backend is not None:
                    backend.request_shutdown()
            except Exception:
                logging.exception("Window-close callback failed")

        window.events.closed += on_window_closed
        webview.start(debug=args.debug, private_mode=False)
    except Exception as exc:
        exit_code = 1
        logging.error("Desktop startup failed:\n%s", traceback.format_exc())
        _show_error(
            f"MiniWorkBuddy 启动失败：\n{type(exc).__name__}: {exc}",
            log_path,
        )
    finally:
        if backend is not None:
            try:
                backend.stop()
            except Exception:
                logging.exception("Backend cleanup failed")
            finally:
                try:
                    atexit.unregister(backend.stop)
                except Exception:
                    pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
