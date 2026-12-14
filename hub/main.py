"""ModelHub Hub 主程序：管理 llama-swap 生命周期 + FastAPI 网关/管理接口 + 托管 frontend/。"""
from __future__ import annotations

import argparse
import asyncio
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from hub.config import (
    DATA_DIR,
    LLAMA_SWAP_GENERATED_PATH,
    PROJECT_ROOT,
    load_registry,
    load_settings,
    validate_llama_swap_config,
    write_llama_swap_config,
)
from hub.gateway import router as gateway_router
from hub.management import router as management_router
from hub.state import FILES_DIR, HubState

FRONTEND_DIR = PROJECT_ROOT / "frontend"
LOG_DIR = DATA_DIR / "logs"


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / "modelhub.log"
    handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handler.setFormatter(fmt)
    root = logging.getLogger("modelhub")
    root.setLevel(logging.INFO)
    if not root.handlers:
        root.addHandler(handler)


def start_llama_swap(
    llama_swap_path: Path,
    config_path: Path,
    port: int,
    watch: bool = True,
) -> subprocess.Popen[bytes]:
    if not llama_swap_path.is_file():
        raise FileNotFoundError(f"找不到 llama-swap 可执行文件: {llama_swap_path}")

    cmd = [
        str(llama_swap_path),
        "-config",
        str(config_path),
        "-listen",
        f"127.0.0.1:{port}",
    ]
    if watch:
        cmd.append("-watch-config")

    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)

    return subprocess.Popen(cmd, creationflags=creationflags)


def stop_process(proc: subprocess.Popen[bytes] | None, timeout: float = 10.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5.0)
        except Exception:
            pass


def cleanup_expired_files(max_age_s: float = 86400.0) -> None:
    if not FILES_DIR.exists():
        return
    now = time.time()
    for job_dir in list(FILES_DIR.iterdir()):
        if not job_dir.is_dir():
            continue
        try:
            mtime = job_dir.stat().st_mtime
            if now - mtime > max_age_s:
                for f in job_dir.iterdir():
                    f.unlink(missing_ok=True)
                job_dir.rmdir()
        except Exception:
            pass


def create_app(manage_swap: bool = True) -> FastAPI:
    setup_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        hub_state = HubState()
        app.state.hub = hub_state

        ok, msg = hub_state.regenerate_swap_config()
        if not ok:
            raise RuntimeError(f"llama-swap 配置校验失败:\n{msg}")

        swap_proc: subprocess.Popen[bytes] | None = None
        if manage_swap:
            swap_exe = Path(hub_state.settings["llama_swap_path"])
            swap_port = int(hub_state.settings.get("llama_swap_port", 8801))
            swap_proc = start_llama_swap(swap_exe, LLAMA_SWAP_GENERATED_PATH, swap_port, watch=True)
            for _ in range(40):
                if await hub_state.swap.is_alive():
                    break
                await asyncio.sleep(0.25)

        hub_state.store.add_event("info", "system", "ModelHub 已启动，仅监听 127.0.0.1")

        # 后台维护协程：清理超过 24 小时的分离音频文件 & 90 天前的 SQLite 明细
        async def _maintenance_loop() -> None:
            while True:
                try:
                    cleanup_expired_files()
                    hub_state.store.prune_old_details(retain_days=90)
                except Exception:
                    pass
                await asyncio.sleep(3600)

        maint_task = asyncio.create_task(_maintenance_loop())
        try:
            yield
        finally:
            maint_task.cancel()
            try:
                await hub_state.swap.unload_all()
            except Exception:
                pass
            stop_process(swap_proc)
            await hub_state.close()

    app = FastAPI(title="ModelHub", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.include_router(management_router)
    app.include_router(gateway_router)
    if FRONTEND_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="ModelHub Hub Server")
    parser.add_argument("--generate-only", action="store_true", help="只生成并校验 llama-swap 配置")
    parser.add_argument("--no-swap", action="store_true", help="不自动拉起 llama-swap（仅调试用）")
    args = parser.parse_args()

    settings = load_settings()
    registry = load_registry()
    cfg_path = write_llama_swap_config(registry=registry, settings=settings)

    llama_swap_path = Path(settings["llama_swap_path"])
    ok, msg = validate_llama_swap_config(llama_swap_path, cfg_path)
    if not ok:
        print(f"[ModelHub] llama-swap 配置校验失败:\n{msg}", file=sys.stderr)
        return 1
    print(f"[ModelHub] 已生成并校验配置: {cfg_path}")
    if args.generate_only:
        return 0

    gw_port = int(settings.get("gateway_port", 8800))
    print(f"[ModelHub] 启动 Hub -> http://127.0.0.1:{gw_port}/ (仅本机回环)")
    app = create_app(manage_swap=not args.no_swap)
    uvicorn.run(app, host="127.0.0.1", port=gw_port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
