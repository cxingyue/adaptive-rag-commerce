# -*- coding: utf-8 -*-
"""One-click desktop launcher for the source checkout.

Starts uvicorn on a free local port (or reuses an already-running instance),
waits for /api/v1/health, opens the Web UI in an Edge/Chrome app window, and
stops the server when that window closes.

Deps: pip install -e ".[dev]" (or set ADAPTIVE_RAG_PYTHON to an interpreter
that already has fastapi and uvicorn installed).
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
WINDOW_TITLE = "Adaptive-RAG"
BASE_PORT = 8000
PORT = BASE_PORT
URL = f"http://127.0.0.1:{PORT}/"
LOG = HERE / "server.log"

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _get(url: str, timeout: float = 2.0) -> str | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def is_our_service(port: int) -> bool:
    body = _get(f"http://127.0.0.1:{port}/openapi.json")
    return body is not None and "Adaptive-RAG Customer Service" in body


def server_up(port: int) -> bool:
    return _get(f"http://127.0.0.1:{port}/api/v1/health") is not None


def pick_port() -> int:
    """Reuse a running instance, otherwise take the first free port."""
    for port in range(BASE_PORT, BASE_PORT + 21):
        if is_our_service(port):
            return port
        if not server_up(port):
            return port
    raise RuntimeError(f"端口 {BASE_PORT}-{BASE_PORT + 20} 均被占用")


def find_python() -> str:
    env_py = os.environ.get("ADAPTIVE_RAG_PYTHON")
    candidates = [env_py] if env_py else []
    candidates += [str(HERE / ".venv" / "Scripts" / "python.exe"), sys.executable, "python"]
    for py in candidates:
        if not py:
            continue
        try:
            probe = subprocess.run(
                [py, "-c", "import sys, fastapi, uvicorn; assert sys.version_info >= (3, 11)"],
                capture_output=True,
                timeout=10,
            )
            if probe.returncode == 0:
                return py
        except Exception:
            continue
    raise RuntimeError("未找到可用的 Python 3.11+ 环境，请先运行 pip install -e \".[dev]\"")


def find_browser() -> str | None:
    return next((p for p in BROWSERS if os.path.isfile(p)), None)


def wait_ready(port: int, timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server_up(port):
            return True
        time.sleep(0.5)
    return False


def find_app_window():
    found = []
    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if WINDOW_TITLE in buf.value:
            found.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return found[0] if found else None


def wait_window(timeout: float = 30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = find_app_window()
        if hwnd:
            return hwnd
        time.sleep(0.3)
    return None


def popup(msg: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, str(msg), "Adaptive-RAG 启动失败", 0x10)
    except Exception:
        pass


def main() -> None:
    global PORT, URL
    proc = None
    try:
        PORT = pick_port()
        URL = f"http://127.0.0.1:{PORT}/"
        if not server_up(PORT):
            py = find_python()
            # Offline demo: prefer bundled models/ weights when present so startup
            # never stalls on huggingface.co timeouts.
            models_dir = HERE / "models"
            if models_dir.is_dir():
                os.environ["HF_HUB_OFFLINE"] = "1"
                os.environ.setdefault(
                    "LOCAL_EMBEDDING_MODEL", str(models_dir / "bge-small-zh-v1.5")
                )
                os.environ.setdefault(
                    "CROSS_ENCODER_MODEL", str(models_dir / "bge-reranker-base")
                )
            logf = open(LOG, "w", encoding="utf-8")
            proc = subprocess.Popen(
                [py, "-m", "uvicorn", "app.asgi:app", "--host", "127.0.0.1", "--port", str(PORT)],
                cwd=str(HERE),
                stdout=logf,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        if not wait_ready(PORT):
            raise RuntimeError("服务启动超时，请查看 server.log")

        browser = find_browser()
        if not browser:
            raise RuntimeError("未找到 Edge 或 Chrome 浏览器")

        profile = os.path.join(
            os.environ.get("TEMP", str(HERE)), f"adaptive_rag_ui_profile_v3_{PORT}"
        )
        app_url = f"{URL}?v={int(time.time())}"
        subprocess.Popen(
            [
                browser,
                f"--app={app_url}",
                f"--user-data-dir={profile}",
                "--disable-extensions",
                "--no-first-run", "--no-default-browser-check",
                "--disable-features=Translate",
                "--window-size=1180,860", "--window-position=80,60",
            ],
            cwd=str(HERE),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

        hwnd = wait_window()
        if hwnd is None:
            raise RuntimeError("没有检测到应用窗口，服务已停止")
        user32 = ctypes.windll.user32
        while user32.IsWindow(hwnd):
            time.sleep(0.5)
    except Exception as exc:
        popup(exc)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
