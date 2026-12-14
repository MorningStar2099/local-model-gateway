"""ModelHub 桌面壳（M5）：单实例互斥锁 + 系统托盘（pystray）+ 独立窗口（pywebview）。

用法：
  python -m hub.desktop          # 启动后端 + 托盘 + 打开独立窗口
  python -m hub.desktop --tray   # 启动后端 + 仅驻留托盘（适合开机自启）
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
import webbrowser
from typing import Any

import httpx
import uvicorn
from PIL import Image, ImageDraw

from hub.config import DATA_DIR, load_settings
from hub.main import create_app


def _fix_pythonw_stdio() -> None:
    """pythonw.exe 下 sys.stdout / sys.stderr 为 None，会导致 uvicorn 报错崩溃。"""
    log_dir = DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "desktop.log"
    if sys.stdout is None:
        sys.stdout = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)


def _acquire_single_instance_mutex(name: str = "Local\\ModelHub_SingleInstance_Mutex") -> Any:
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    err = kernel32.GetLastError()
    ERROR_ALREADY_EXISTS = 183
    if err == ERROR_ALREADY_EXISTS:
        return None
    return handle


def _make_tray_icon() -> Image.Image:
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(47, 126, 216, 255))
    draw.ellipse((18, 18, 46, 46), outline=(255, 255, 255, 255), width=4)
    draw.ellipse((28, 28, 36, 36), fill=(114, 188, 143, 255))
    return im


def _wait_ready(url: str, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = httpx.get(url + "/api/health", timeout=1.5, trust_env=False)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def main() -> int:
    _fix_pythonw_stdio()
    parser = argparse.ArgumentParser(description="ModelHub Desktop")
    parser.add_argument("--tray", action="store_true", help="启动后仅驻留系统托盘，不自动弹出窗口")
    args = parser.parse_args()

    settings = load_settings()
    gw_port = int(settings.get("gateway_port", 8800))
    url = f"http://127.0.0.1:{gw_port}"

    mutex = _acquire_single_instance_mutex()
    if not mutex:
        # 已有实例在运行，直接打开界面
        webbrowser.open(url)
        return 0

    app = create_app(manage_swap=True)
    server_cfg = uvicorn.Config(app, host="127.0.0.1", port=gw_port, log_level="warning", log_config=None)
    server = uvicorn.Server(server_cfg)

    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()
    _wait_ready(url, timeout=25.0)

    def _open_ui(_icon: Any = None, _item: Any = None) -> None:
        webbrowser.open(url)

    def _unload_all(_icon: Any = None, _item: Any = None) -> None:
        try:
            swap_port = int(settings.get("llama_swap_port", 8801))
            httpx.post(f"http://127.0.0.1:{swap_port}/api/models/unload", timeout=10.0, trust_env=False)
        except Exception:
            pass

    def _quit(icon: Any, _item: Any = None) -> None:
        server.should_exit = True
        try:
            icon.stop()
        except Exception:
            pass

    import pystray

    menu = pystray.Menu(
        pystray.MenuItem("打开 ModelHub 面板", _open_ui, default=True),
        pystray.MenuItem("卸载全部已加载模型", _unload_all),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出 ModelHub", _quit),
    )
    icon = pystray.Icon("ModelHub", _make_tray_icon(), f"ModelHub ({url})", menu)

    if args.tray:
        icon.run()
    else:
        # 在子线程跑托盘，主线程跑独立窗口（pywebview 要求主线程）
        tray_thread = threading.Thread(target=icon.run, daemon=True)
        tray_thread.start()
        try:
            import webview

            win = webview.create_window("ModelHub · 本地模型总管家", url, width=1280, height=820, min_size=(960, 640))
            webview.start()
            # 窗口关闭后继续驻留托盘，直到用户从托盘点「退出」
            while tray_thread.is_alive() and not server.should_exit:
                time.sleep(0.5)
        except Exception:
            # 兜底：直接用系统默认浏览器打开并保持托盘常驻
            webbrowser.open(url)
            while tray_thread.is_alive() and not server.should_exit:
                time.sleep(0.5)

    server.should_exit = True
    srv_thread.join(timeout=12.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
