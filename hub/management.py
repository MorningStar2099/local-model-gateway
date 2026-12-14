"""ModelHub /api/* 管理接口（严格遵循 docs/API.md 契约 + Host/Origin/CSRF 防护）。"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from hub import __version__
from hub.scanner import scan_model_dirs
from hub.state import HubState, VramInsufficientError
from hub.store import format_event_html


def verify_local_management(request: Request) -> None:
    """验证 Host 与同源 Origin/Referer，阻止 DNS rebinding 与跨站写请求（CSRF）。"""
    state: HubState = request.app.state.hub
    gw_port = int(state.settings.get("gateway_port", 8800))
    allowed_hosts = {f"127.0.0.1:{gw_port}", f"localhost:{gw_port}", "127.0.0.1", "localhost"}

    host = (request.headers.get("host") or "").lower().strip()
    if host not in allowed_hosts:
        raise HTTPException(status_code=403, detail=f"非法 Host 头：{host}")

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").lower().strip()
        if sec_fetch_site == "cross-site":
            raise HTTPException(status_code=403, detail="拒绝跨站写请求（CSRF 防护）")

        origin = request.headers.get("origin")
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme != "http" or (parsed.netloc or "").lower() not in allowed_hosts:
                raise HTTPException(status_code=403, detail=f"拒绝跨源请求：{origin}")

        referer = request.headers.get("referer")
        if referer and not origin:
            parsed = urlparse(referer)
            if parsed.scheme != "http" or (parsed.netloc or "").lower() not in allowed_hosts:
                raise HTTPException(status_code=403, detail=f"拒绝非法来源请求：{referer}")


router = APIRouter(prefix="/api", dependencies=[Depends(verify_local_management)])


@router.get("/health")
async def api_health() -> dict[str, Any]:
    return {"ok": True, "version": __version__}


@router.get("/overview")
async def api_overview(request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    models, loaded_gpu_sum, _ = await state.get_models_snapshot()
    gpu = state.monitor.get_gpu_memory()
    other_gb = max(0.0, round(gpu["used_gb"] - loaded_gpu_sum, 2))
    cpu_pct, ram = state.monitor.get_system_stats()
    active_apps, req_last_min = state.store.get_overview_request_stats()
    swap_alive = await state.swap.is_alive()

    gw_port = int(state.settings.get("gateway_port", 8800))
    disk_total = round(sum(float(m.get("disk_gb") or 0.0) for m in models), 1)

    return {
        "gpu": {
            "name": gpu["name"],
            "total_gb": gpu["total_gb"],
            "used_gb": gpu["used_gb"],
            "free_gb": gpu["free_gb"],
            "other_gb": other_gb,
        },
        "cpu_pct": cpu_pct,
        "ram": ram,
        "models_total": len(models),
        "disk_total_gb": disk_total,
        "active_apps": active_apps,
        "req_last_min": req_last_min,
        "gateway": {
            "online": swap_alive,
            "url": f"http://127.0.0.1:{gw_port}/v1",
        },
    }


@router.get("/models")
async def api_models(request: Request) -> list[dict[str, Any]]:
    state: HubState = request.app.state.hub
    models, _, _ = await state.get_models_snapshot()
    return models


@router.post("/models/{model_id}/start")
async def api_model_start(model_id: str, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    m = state.find_model(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"找不到模型：{model_id}")
    proc_id = m["process"]
    proc = state.find_process(proc_id)
    if not proc or not proc.get("enabled", True) or not proc.get("cmd"):
        raise HTTPException(status_code=400, detail=str((proc or {}).get("note") or "该模型尚未配置，无法启动"))

    try:
        await state.ensure_vram_for_process(proc_id)
    except VramInsufficientError as exc:
        raise HTTPException(status_code=409, detail=exc.message)

    state.spawn_start_process(proc_id)
    return {"ok": True}


@router.post("/models/{model_id}/stop")
async def api_model_stop(model_id: str, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    m = state.find_model(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"找不到模型：{model_id}")
    proc_id = m["process"]
    ok, msg = await state.swap.unload(proc_id)
    state.tracker.mark_stopped(proc_id)
    if not ok:
        raise HTTPException(status_code=500, detail=f"停止 {proc_id} 失败：{msg}")
    state.store.add_event("info", "model", format_event_html("{proc} 已停止并释放资源", proc=proc_id))
    return {"ok": True}


@router.post("/models/{model_id}/restart")
async def api_model_restart(model_id: str, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    m = state.find_model(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"找不到模型：{model_id}")
    proc_id = m["process"]
    proc = state.find_process(proc_id)
    if not proc or not proc.get("enabled", True) or not proc.get("cmd"):
        raise HTTPException(status_code=400, detail=str((proc or {}).get("note") or "该模型尚未配置，无法重启"))

    await state.swap.unload(proc_id)
    state.tracker.mark_stopped(proc_id)
    try:
        await state.ensure_vram_for_process(proc_id)
    except VramInsufficientError as exc:
        raise HTTPException(status_code=409, detail=exc.message)

    state.spawn_start_process(proc_id)
    return {"ok": True}


class PatchModelBody(BaseModel):
    ttl_s: int | None = None
    autostart: bool | None = None
    summary: str | None = None
    used_by: str | None = None


@router.patch("/models/{model_id}")
async def api_model_patch(model_id: str, body: PatchModelBody, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    m = state.find_model(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"找不到模型：{model_id}")
    proc = state.find_process(m["process"])
    if not proc:
        raise HTTPException(status_code=404, detail=f"找不到所属进程：{m['process']}")

    need_swap_reload = False
    if body.ttl_s is not None:
        proc["ttl_s"] = max(0, int(body.ttl_s))
        need_swap_reload = True
    if body.autostart is not None:
        m["autostart"] = bool(body.autostart)
        proc["autostart"] = bool(body.autostart)
        need_swap_reload = True
    if body.summary is not None:
        m["summary"] = body.summary.strip()
    if body.used_by is not None:
        m["used_by"] = body.used_by.strip()

    if need_swap_reload:
        state.save_and_reload_registry()
    else:
        from hub.config import save_registry

        save_registry(state.registry)
    state.store.add_event("info", "model", format_event_html("已更新 {name} 的备注/参数", name=m.get("name", model_id)))
    return {"ok": True}


class AddModelBody(BaseModel):
    id: str
    name: str | None = None
    modality: str = "llm"
    device: str = "gpu"
    cmd: str
    port: int | None = None
    vram_est_gb: float = 0.0
    ram_est_gb: float | None = None
    backend: str = "自定义命令"
    path: str = "—"
    ttl_s: int = 600
    autostart: bool = False


@router.post("/models")
async def api_model_add(body: AddModelBody, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    mid = body.id.strip()
    if not re.match(r"^[A-Za-z0-9._-]+$", mid):
        raise HTTPException(status_code=400, detail="模型 ID 仅允许字母、数字、点、下划线和短横线")
    if state.find_model(mid) or state.find_process(mid):
        raise HTTPException(status_code=409, detail=f"模型 ID 已存在：{mid}")

    used_ports = {int(p.get("port", 0)) for p in (state.registry.get("processes") or {}).values()}
    port = body.port
    if not port:
        port = 9030
        while port in used_ports:
            port += 1

    cmd = body.cmd.strip().replace("${PORT}", "{port}")
    state.registry.setdefault("processes", {})[mid] = {
        "port": int(port),
        "device": body.device,
        "path": body.path,
        "health": "/health",
        "cmd": cmd,
        "enabled": True,
        "ttl_s": int(body.ttl_s),
        "autostart": bool(body.autostart),
    }

    endpoints_by_mod = {
        "llm": ["/v1/chat/completions"],
        "rag": ["/v1/embeddings"],
        "asr": ["/v1/audio/transcriptions"],
        "tts": ["/v1/audio/speech"],
        "audio": ["/v1/audio/separate"],
        "vision": ["/v1/vision/detect"],
        "gen": ["/v1/images/generations"],
    }
    entry: dict[str, Any] = {
        "id": mid,
        "name": (body.name or mid).strip(),
        "modality": body.modality,
        "format": "自定义",
        "process": mid,
        "backend": body.backend,
        "path": body.path,
        "disk_gb": 0.0,
        "endpoints": endpoints_by_mod.get(body.modality, ["/v1/chat/completions"]),
    }
    if body.device == "gpu":
        entry["vram_est_gb"] = float(body.vram_est_gb or 0.0)
    else:
        entry["ram_est_gb"] = float(body.ram_est_gb if body.ram_est_gb is not None else (body.vram_est_gb or 1.0))

    state.registry.setdefault("models", []).append(entry)
    state.save_and_reload_registry()
    state.store.add_event("info", "model", format_event_html("已注册自定义模型 {name}（:{port}）", name=entry["name"], port=port))
    return {"ok": True}


@router.post("/scan")
async def api_scan(request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    dirs = list(state.settings.get("model_dirs") or [])
    res = scan_model_dirs(dirs, state.registry)
    state.store.add_event(
        "debug" if res["found"] == 0 else "info",
        "model",
        format_event_html("扫描完成（{dirs}）：发现 {n} 个未登记模型", dirs=", ".join(dirs) or "无目录", n=res["found"]),
    )
    return res


@router.get("/apps")
async def api_apps(request: Request) -> list[dict[str, Any]]:
    state: HubState = request.app.state.hub
    return state.store.list_apps()


class CreateAppBody(BaseModel):
    name: str


@router.post("/apps")
async def api_apps_create(body: CreateAppBody, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="软件名称不能为空")
    return state.store.create_app(name)


@router.post("/apps/{app_id}/rotate")
async def api_apps_rotate(app_id: str, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    res = state.store.rotate_app_key(app_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"找不到调用方：{app_id}")
    return res


@router.delete("/apps/{app_id}")
async def api_apps_delete(app_id: str, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    ok = state.store.delete_app(app_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"找不到调用方：{app_id}")
    return {"ok": True}


@router.get("/logs")
async def api_logs(
    request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    kind: str | None = Query(default=None),
    level: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    state: HubState = request.app.state.hub
    return state.store.list_events(limit=limit, kind=kind or None, level=level or None)


@router.get("/logs/process/{model_id}")
async def api_process_logs(model_id: str, request: Request, tail: int = Query(default=200, ge=10, le=1000)) -> dict[str, Any]:
    """查看模型所属 llama-swap 子进程的近期日志（M5 增强）。"""
    state: HubState = request.app.state.hub
    m = state.find_model(model_id)
    proc_id = m["process"] if m else model_id
    text = await state.swap.get_logs(proc_id, tail=tail)
    return {"process": proc_id, "logs": text}


@router.get("/settings")
async def api_settings_get(request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    return dict(state.settings)


class SettingsBody(BaseModel):
    gateway_port: int
    llama_swap_port: int
    llama_swap_path: str
    global_ttl_min: int
    vram_policy: str
    allow_anonymous: bool
    model_dirs: list[str]


@router.put("/settings")
async def api_settings_put(body: SettingsBody, request: Request) -> dict[str, Any]:
    state: HubState = request.app.state.hub
    if body.vram_policy not in ("evict_lru", "reject"):
        raise HTTPException(status_code=400, detail="无效的显存策略")
    restart_required = state.update_settings(body.model_dump())
    return {"ok": True, "restart_required": restart_required}
