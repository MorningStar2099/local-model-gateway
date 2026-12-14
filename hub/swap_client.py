"""封装与 llama-swap 的内部 HTTP 通信（始终禁用系统代理 trust_env=False）。"""
from __future__ import annotations

from typing import Any

import httpx


class SwapClient:
    def __init__(self, port: int = 8801) -> None:
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            trust_env=False,
            timeout=httpx.Timeout(connect=5.0, read=300.0, write=60.0, pool=10.0),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def is_alive(self) -> bool:
        try:
            r = await self._client.get("/running", timeout=2.0)
            return r.status_code == 200
        except Exception:
            return False

    async def get_running(self) -> dict[str, dict[str, Any]]:
        """返回 {process_id: item}，失败时返回空字典。"""
        try:
            r = await self._client.get("/running", timeout=3.0)
            if r.status_code != 200:
                return {}
            data = r.json()
            items = data.get("running") or []
            return {item["model"]: item for item in items if isinstance(item, dict) and "model" in item}
        except Exception:
            return {}

    async def unload(self, process_id: str) -> tuple[bool, str]:
        try:
            r = await self._client.post(f"/api/models/unload/{process_id}", timeout=30.0)
            return r.status_code < 400, r.text.strip()
        except Exception as exc:
            return False, str(exc)

    async def unload_all(self) -> tuple[bool, str]:
        try:
            r = await self._client.post("/api/models/unload", timeout=30.0)
            return r.status_code < 400, r.text.strip()
        except Exception as exc:
            return False, str(exc)

    async def trigger_start(self, process_id: str, health_path: str = "/health") -> tuple[bool, str]:
        """通过 /upstream/{process_id}{health_path} 触发 llama-swap 按需拉起进程。"""
        hp = health_path if health_path.startswith("/") else "/" + health_path
        try:
            r = await self._client.get(f"/upstream/{process_id}{hp}", timeout=300.0)
            if r.status_code < 400:
                return True, r.text.strip()
            return False, f"HTTP {r.status_code}: {r.text.strip()[:300]}"
        except Exception as exc:
            return False, str(exc)

    async def get_logs(self, process_id: str | None = None, tail: int = 200) -> str:
        """读取 llama-swap 进程日志（M5 详情面板查看进程日志）。"""
        path = f"/logs/stream/{process_id}" if process_id else "/logs"
        try:
            if process_id:
                # /logs/stream/{id} 是 SSE，先尝试普通 /logs 并过滤或短超时读取
                lines: list[str] = []
                async with self._client.stream("GET", path, timeout=httpx.Timeout(2.0, read=1.5)) as resp:
                    if resp.status_code == 200:
                        async for line in resp.aiter_lines():
                            lines.append(line)
                            if len(lines) >= tail:
                                break
                if lines:
                    return "\n".join(lines[-tail:])
        except Exception:
            pass
        try:
            r = await self._client.get("/logs", timeout=3.0)
            if r.status_code == 200:
                all_lines = r.text.splitlines()
                if process_id:
                    filtered = [ln for ln in all_lines if process_id in ln]
                    return "\n".join(filtered[-tail:]) if filtered else "\n".join(all_lines[-tail:])
                return "\n".join(all_lines[-tail:])
        except Exception as exc:
            return f"获取日志失败: {exc}"
        return ""
