"""ModelHub /v1/* 统一网关：OpenAI 兼容接口 + 自定义能力透传 + 鉴权 + 显存守卫 + 流式零缓冲。"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from hub.state import FILES_DIR, HubState, VramInsufficientError
from hub.store import format_event_html

router = APIRouter(prefix="/v1")

STANDARD_SWAP_PATHS = {
    "/v1/chat/completions",
    "/v1/completions",
    "/v1/embeddings",
    "/v1/rerank",
    "/v1/audio/transcriptions",
    "/v1/audio/translations",
    "/v1/audio/speech",
    "/v1/images/generations",
}

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_UPLOAD_BYTES = 512 * 1024 * 1024  # 512 MB


def openai_error(status_code: int, message: str, err_type: str = "invalid_request_error", code: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": message, "type": err_type, "code": code}},
    )


def _authenticate(request: Request, state: HubState) -> tuple[str, str] | JSONResponse:
    auth = request.headers.get("authorization", "")
    raw_key = ""
    if auth.lower().startswith("bearer "):
        raw_key = auth[7:].strip()

    if raw_key:
        app = state.store.lookup_app_by_key(raw_key)
        if app:
            return app["id"], app["name"]
        return openai_error(401, "无效的 API Key", err_type="authentication_error", code="invalid_api_key")

    if state.settings.get("allow_anonymous", False):
        return "anonymous", "未识别"

    return openai_error(401, "缺少 API Key，请在 Authorization 头中提供 Bearer mh-... 密钥", err_type="authentication_error", code="missing_api_key")


def _extract_model_from_multipart(body: bytes, content_type: str) -> str | None:
    """不破坏原始 multipart 字节流，轻量提取 form field `model` 的值。"""
    m = re.search(r'boundary=([^;\s]+)', content_type, flags=re.IGNORECASE)
    if not m:
        return None
    boundary = m.group(1).strip('"').encode("latin-1", errors="ignore")
    marker = b"--" + boundary
    for part in body.split(marker):
        header_end = part.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        headers_raw = part[:header_end].decode("latin-1", errors="ignore")
        if re.search(r'name="model"', headers_raw, flags=re.IGNORECASE):
            val = part[header_end + 4 :]
            if val.endswith(b"\r\n"):
                val = val[:-2]
            return val.decode("utf-8", errors="ignore").strip()
    return None


@router.get("/models")
async def list_v1_models(request: Request) -> Response:
    state: HubState = request.app.state.hub
    auth_res = _authenticate(request, state)
    if isinstance(auth_res, JSONResponse):
        return auth_res

    processes = state.registry.get("processes") or {}
    data = []
    created = int(time.time())
    for m in state.registry.get("models") or []:
        proc = processes.get(m.get("process"))
        if not proc or not proc.get("enabled", True) or not proc.get("cmd"):
            continue
        data.append(
            {
                "id": m["id"],
                "object": "model",
                "created": created,
                "owned_by": "modelhub",
            }
        )
    return JSONResponse({"object": "list", "data": data})


@router.get("/files/{job}/{name}")
async def download_generated_file(job: str, name: str, request: Request) -> Response:
    state: HubState = request.app.state.hub
    auth_res = _authenticate(request, state)
    if isinstance(auth_res, JSONResponse):
        return auth_res

    if not _SAFE_SEGMENT_RE.match(job) or not _SAFE_SEGMENT_RE.match(name):
        return openai_error(400, "非法文件路径参数", code="invalid_path")

    target = (FILES_DIR / job / name).resolve()
    try:
        target.relative_to(FILES_DIR.resolve())
    except ValueError:
        return openai_error(403, "禁止访问目录外文件", code="forbidden_path")

    if not target.is_file():
        return openai_error(404, "文件不存在或已过期（保留 24 小时）", code="file_not_found")

    return FileResponse(str(target), filename=name)


@router.api_route("/{subpath:path}", methods=["POST", "GET"])
async def gateway_proxy(subpath: str, request: Request) -> Response:
    state: HubState = request.app.state.hub
    auth_res = _authenticate(request, state)
    if isinstance(auth_res, JSONResponse):
        return auth_res
    app_id, app_name = auth_res

    full_path = f"/v1/{subpath}"
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_UPLOAD_BYTES:
        return openai_error(413, "请求体过大（超过 512 MB 限制）", code="payload_too_large")

    body = await request.body()
    if len(body) > MAX_UPLOAD_BYTES:
        return openai_error(413, "请求体过大（超过 512 MB 限制）", code="payload_too_large")

    content_type = request.headers.get("content-type", "")
    model_id: str | None = None
    is_stream_req = False

    if "application/json" in content_type.lower() and body:
        try:
            payload = json.loads(body.decode("utf-8"))
            if isinstance(payload, dict):
                model_id = payload.get("model")
                is_stream_req = bool(payload.get("stream", False))
        except Exception:
            return openai_error(400, "请求体不是合法的 JSON", code="invalid_json")
    elif "multipart/form-data" in content_type.lower() and body:
        model_id = _extract_model_from_multipart(body, content_type)
    else:
        model_id = request.query_params.get("model")

    if not model_id:
        return openai_error(400, "请求缺少 model 字段", code="missing_model")

    model_cfg = state.find_model(model_id)
    if not model_cfg:
        return openai_error(404, f"未知模型：{model_id}", code="model_not_found")

    proc_id = model_cfg["process"]
    proc_cfg = state.find_process(proc_id)
    if not proc_cfg or not proc_cfg.get("enabled", True) or not proc_cfg.get("cmd"):
        return openai_error(400, f"模型 {model_id} 尚未配置或已禁用", code="model_unconfigured")

    # 显存守卫
    try:
        await state.ensure_vram_for_process(proc_id)
    except VramInsufficientError as exc:
        return openai_error(503, exc.message, err_type="server_error", code="insufficient_vram")

    # 决定转发到 llama-swap 的目标路径
    if full_path in STANDARD_SWAP_PATHS:
        target_path = full_path
    else:
        target_path = f"/upstream/{proc_id}{full_path}"

    swap_base = state.swap.base_url
    target_url = swap_base + target_path
    if request.url.query:
        target_url += "?" + request.url.query

    # 过滤逐跳头
    skip_headers = {"host", "content-length", "authorization", "connection", "transfer-encoding"}
    fwd_headers = {k: v for k, v in request.headers.items() if k.lower() not in skip_headers}

    state.tracker.begin_request(proc_id, model_id)
    t0 = time.perf_counter()

    # 流式请求：复用持久化 proxy_client 逐块透传，绝不缓冲
    if is_stream_req:
        client = state.proxy_client
        try:
            upstream_req = client.build_request(request.method, target_url, headers=fwd_headers, content=body)
            upstream_resp = await client.send(upstream_req, stream=True)
        except Exception as exc:
            state.tracker.end_request(proc_id, model_id)
            state.store.record_request(
                app_id=app_id,
                model_id=model_id,
                path=full_path,
                status_code=502,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                req_bytes=len(body),
            )
            return openai_error(502, f"上游模型服务不可用：{exc}", err_type="server_error", code="upstream_error")

        resp_headers = {
            k: v
            for k, v in upstream_resp.headers.items()
            if k.lower() not in {"content-length", "transfer-encoding", "connection"}
        }
        status_code = upstream_resp.status_code

        async def _stream_iter():
            resp_bytes = 0
            try:
                async for chunk in upstream_resp.aiter_raw():
                    resp_bytes += len(chunk)
                    yield chunk
            finally:
                dur_ms = (time.perf_counter() - t0) * 1000.0
                await upstream_resp.aclose()
                state.tracker.end_request(proc_id, model_id)
                state.store.record_request(
                    app_id=app_id,
                    model_id=model_id,
                    path=full_path,
                    status_code=status_code,
                    duration_ms=dur_ms,
                    req_bytes=len(body),
                    resp_bytes=resp_bytes,
                )
                state.store.add_event(
                    "info" if status_code < 400 else "error",
                    "request",
                    format_event_html(
                        "{bold_app} 流式调用 {model}（{sec} s）",
                        bold_app=app_name,
                        model=model_cfg.get("name", model_id),
                        sec=f"{dur_ms / 1000.0:.1f}",
                    ),
                )

        return StreamingResponse(
            _stream_iter(),
            status_code=status_code,
            headers=resp_headers,
            media_type=upstream_resp.headers.get("content-type", "text/event-stream"),
        )

    # 非流式请求
    try:
        upstream_resp = await state.proxy_client.request(request.method, target_url, headers=fwd_headers, content=body)
    except Exception as exc:
        dur_ms = (time.perf_counter() - t0) * 1000.0
        state.tracker.end_request(proc_id, model_id)
        state.store.record_request(
            app_id=app_id,
            model_id=model_id,
            path=full_path,
            status_code=502,
            duration_ms=dur_ms,
            req_bytes=len(body),
        )
        return openai_error(502, f"上游模型服务不可用：{exc}", err_type="server_error", code="upstream_error")

    dur_ms = (time.perf_counter() - t0) * 1000.0
    resp_content = upstream_resp.content
    prompt_tokens = 0
    completion_tokens = 0
    metric: str | None = None

    resp_ct = upstream_resp.headers.get("content-type", "")
    if "application/json" in resp_ct.lower() and resp_content:
        try:
            rj = json.loads(resp_content.decode("utf-8"))
            usage = rj.get("usage") if isinstance(rj, dict) else None
            if isinstance(usage, dict):
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                if completion_tokens > 0 and dur_ms > 0:
                    tps = completion_tokens / (dur_ms / 1000.0)
                    metric = f"{tps:.0f} tok/s"
        except Exception:
            pass

    state.tracker.end_request(proc_id, model_id, metric=metric)
    state.store.record_request(
        app_id=app_id,
        model_id=model_id,
        path=full_path,
        status_code=upstream_resp.status_code,
        duration_ms=dur_ms,
        req_bytes=len(body),
        resp_bytes=len(resp_content),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
    state.store.add_event(
        "info" if upstream_resp.status_code < 400 else "error",
        "request",
        format_event_html(
            "{bold_app} 调用 {model}（{sec} s）",
            bold_app=app_name,
            model=model_cfg.get("name", model_id),
            sec=f"{dur_ms / 1000.0:.2f}",
        ),
    )

    resp_headers = {
        k: v
        for k, v in upstream_resp.headers.items()
        if k.lower() not in {"content-length", "transfer-encoding", "connection"}
    }
    return Response(
        content=resp_content,
        status_code=upstream_resp.status_code,
        headers=resp_headers,
        media_type=resp_ct or None,
    )
