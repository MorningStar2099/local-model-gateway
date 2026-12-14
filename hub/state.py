"""Hub 运行时共享状态、串行化显存守卫与配置重载协调器。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import httpx

from hub.config import (
    DATA_DIR,
    LLAMA_SWAP_GENERATED_PATH,
    expand_cmd,
    load_registry,
    load_settings,
    save_registry,
    save_settings,
    validate_llama_swap_config,
    write_llama_swap_config,
)
from hub.monitor import Monitor, RuntimeTracker
from hub.store import Store, format_event_html
from hub.swap_client import SwapClient

FILES_DIR = DATA_DIR / "files"
VRAM_HEADROOM_GB = 0.5


class VramInsufficientError(Exception):
    def __init__(self, message: str, needed_gb: float, free_gb: float, suggest: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.needed_gb = needed_gb
        self.free_gb = free_gb
        self.suggest = suggest


class HubState:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = load_settings()
        self.registry: dict[str, Any] = load_registry()
        self.store = Store()
        self.swap = SwapClient(port=int(self.settings.get("llama_swap_port", 8801)))
        self.proxy_client = httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(connect=10.0, read=600.0, write=120.0, pool=10.0),
        )
        gpu_index = int((self.registry.get("defaults") or {}).get("gpu_index", 0))
        self.monitor = Monitor(gpu_index=gpu_index)
        self.tracker = RuntimeTracker()
        self.vram_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        FILES_DIR.mkdir(parents=True, exist_ok=True)

    async def close(self) -> None:
        for t in list(self._bg_tasks):
            t.cancel()
        await self.proxy_client.aclose()
        await self.swap.close()
        self.monitor.shutdown()
        self.store.close()

    def find_model(self, model_id: str) -> dict[str, Any] | None:
        for m in self.registry.get("models") or []:
            if m.get("id") == model_id:
                return m
        return None

    def find_process(self, proc_id: str) -> dict[str, Any] | None:
        return (self.registry.get("processes") or {}).get(proc_id)

    def members_of_process(self, proc_id: str) -> list[dict[str, Any]]:
        return [m for m in (self.registry.get("models") or []) if m.get("process") == proc_id]

    def process_vram_est(self, proc_id: str) -> float:
        members = self.members_of_process(proc_id)
        ests = [float(m.get("vram_est_gb") or 0.0) for m in members]
        return max(ests) if ests else 0.0

    def regenerate_swap_config(self) -> tuple[bool, str]:
        cfg_path = write_llama_swap_config(self.registry, self.settings, LLAMA_SWAP_GENERATED_PATH)
        swap_exe = Path(self.settings["llama_swap_path"])
        if swap_exe.is_file():
            return validate_llama_swap_config(swap_exe, cfg_path)
        return True, "llama-swap binary not checked"

    def save_and_reload_registry(self) -> None:
        save_registry(self.registry)
        ok, msg = self.regenerate_swap_config()
        if not ok:
            self.store.add_event("error", "system", format_event_html("配置校验失败：{msg}", msg=msg[:200]))

    def update_settings(self, new_settings: dict[str, Any]) -> bool:
        old_gw = int(self.settings.get("gateway_port", 8800))
        old_sw = int(self.settings.get("llama_swap_port", 8801))
        self.settings = save_settings(new_settings)
        self.regenerate_swap_config()
        self.store.add_event("info", "system", "系统设置已更新")
        restart_required = (
            int(self.settings.get("gateway_port", 8800)) != old_gw
            or int(self.settings.get("llama_swap_port", 8801)) != old_sw
        )
        return restart_required

    async def ensure_vram_for_process(self, proc_id: str) -> None:
        """串行化显存守卫：仅对 GPU 进程且当前未加载时执行检查与 LRU 淘汰。"""
        proc = self.find_process(proc_id)
        if not proc or proc.get("device", "gpu") != "gpu":
            return

        async with self.vram_lock:
            running_map = await self.swap.get_running()
            if proc_id in running_map:
                return

            needed = self.process_vram_est(proc_id)
            if needed <= 0:
                return

            free_gb = self.monitor.get_gpu_free_gb()
            if needed <= free_gb - VRAM_HEADROOM_GB:
                return

            policy = str(self.settings.get("vram_policy", "evict_lru"))
            # 找出当前已加载、GPU、空闲（无进行中请求）的候选进程
            candidates: list[tuple[float, str]] = []
            for r_pid in running_map.keys():
                if r_pid == proc_id:
                    continue
                r_proc = self.find_process(r_pid)
                if not r_proc or r_proc.get("device", "gpu") != "gpu":
                    continue
                if self.tracker.in_flight_proc.get(r_pid, 0) > 0:
                    continue
                last_used = self.tracker.last_req_proc.get(r_pid, 0.0)
                candidates.append((last_used, r_pid))
            candidates.sort(key=lambda x: x[0])

            if policy == "evict_lru":
                for _, victim_pid in candidates:
                    ok, _ = await self.swap.unload(victim_pid)
                    if ok:
                        self.tracker.mark_stopped(victim_pid)
                        self.store.add_event(
                            "warn",
                            "model",
                            format_event_html(
                                "显存不足，自动卸载最久未用进程 {victim} 以腾出空间给 {target}",
                                victim=victim_pid,
                                target=proc_id,
                            ),
                        )
                        # 给 GPU 驱动一点释放显存的时间
                        await asyncio.sleep(0.8)
                        free_gb = self.monitor.get_gpu_free_gb()
                        if needed <= free_gb - VRAM_HEADROOM_GB:
                            return

            # 仍不足（或策略为 reject）
            suggest = candidates[0][1] if candidates else None
            suggest_hint = f"可先卸载 {suggest}" if suggest else "可先关闭其他占用显存的程序"
            msg = (
                f"显存不足：需要约 {needed:.1f} GB（含 {VRAM_HEADROOM_GB:.1f} GB 余量），"
                f"当前仅剩 {free_gb:.1f} GB。{suggest_hint}，或在设置里开启「自动卸载最久未用」。"
            )
            self.tracker.mark_error(proc_id, msg)
            self.store.add_event(
                "error",
                "model",
                format_event_html("{proc} 加载失败：显存不足（需 {need} GB，剩 {free} GB）", proc=proc_id, need=f"{needed:.1f}", free=f"{free_gb:.1f}"),
            )
            raise VramInsufficientError(msg, needed_gb=needed, free_gb=free_gb, suggest=suggest)

    def spawn_start_process(self, proc_id: str) -> None:
        proc = self.find_process(proc_id)
        if not proc:
            return
        health_path = str(proc.get("health") or "/health")
        self.tracker.mark_starting(proc_id)
        self.store.add_event("info", "model", format_event_html("正在加载 {proc}…", proc=proc_id))

        async def _runner() -> None:
            ok, msg = await self.swap.trigger_start(proc_id, health_path=health_path)
            if ok:
                self.tracker.mark_started(proc_id)
                self.tracker.last_req_proc[proc_id] = time.time()
                self.store.add_event(
                    "info",
                    "model",
                    format_event_html("{proc} 已就绪 · :{port}", proc=proc_id, port=proc.get("port", "")),
                )
            else:
                err = f"启动失败：{msg}"
                self.tracker.mark_error(proc_id, err)
                self.store.add_event("error", "model", format_event_html("{proc} {err}", proc=proc_id, err=err))

        task = asyncio.create_task(_runner())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def get_models_snapshot(self) -> tuple[list[dict[str, Any]], float, dict[str, dict[str, Any]]]:
        running_map = await self.swap.get_running()
        callers_map = self.store.get_model_callers()
        models, loaded_gpu_sum = self.monitor.synthesize_models(
            registry=self.registry,
            settings=self.settings,
            running_map=running_map,
            tracker=self.tracker,
            callers_map=callers_map,
            expand_cmd_fn=expand_cmd,
        )
        return models, loaded_gpu_sum, running_map
