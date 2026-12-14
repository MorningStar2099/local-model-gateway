# ModelHub 接口契约

- 所有接口只监听 `127.0.0.1`。默认端口 8800（可在设置里改）。
- 字段名、取值与 `frontend/mock.js` 保持一致；改动必须三处同步（见 AGENTS.md）。
- 管理接口（`/api/*`）出错时返回 `{"detail": "给人看的中文错误信息"}` + 合适的 HTTP 状态码（前端直接把 `detail` 弹给用户）。
- 网关接口（`/v1/*`）出错时用 OpenAI 错误格式：`{"error": {"message": "...", "type": "...", "code": "..."}}`。

---

## 1. 管理接口（前端 ↔ Hub）

管理接口只给本机前端用，不需要调用方 Key；但必须验证 Host 与 Origin、拒绝跨站写请求并配置 CSRF 防护，避免恶意网页通过本地浏览器控制程序。`file://` 仅演示，真实管理页面由 Hub 同源托管。

### `GET /api/health`
```json
{ "ok": true, "version": "0.1.0" }
```

### `GET /api/overview`
```json
{
  "gpu": { "name": "NVIDIA GeForce RTX 4070", "total_gb": 16, "used_gb": 12.5, "free_gb": 3.5, "other_gb": 1.2 },
  "cpu_pct": 23,
  "ram": { "used_gb": 21.4, "total_gb": 64 },
  "models_total": 15,
  "disk_total_gb": 25.4,
  "active_apps": 4,
  "req_last_min": 28,
  "gateway": { "online": true, "url": "http://127.0.0.1:8800/v1" }
}
```
- `used_gb` 是整张卡已用显存（含 `other_gb`）；`other_gb` = 已用 − 各模型进程之和。
- `active_apps`：最近 60 秒内有请求的调用方数量。

### `GET /api/models` → `Model[]`

```json
{
  "id": "qwen3-asr-1.7b",
  "name": "Qwen3-ASR-1.7B",
  "modality": "asr",
  "format": "safetensors · BF16",
  "summary": "高精度语音转文字：把中英文录音或视频转成文字稿（GPU）",
  "used_by": "示例应用",
  "backend": "qwen-asr",
  "device": "gpu",
  "process": "qwen3-asr-1.7b",
  "status": "running",
  "vram_gb": 4.6,
  "vram_est_gb": 4.6,
  "ram_est_gb": null,
  "port": 9011,
  "disk_gb": 4.38,
  "path": "models",
  "ttl_s": 600,
  "autostart": false,
  "callers": { "subs": 4 },
  "endpoints": ["/v1/audio/transcriptions"],
  "metric": "实时率 0.08",
  "idle_unload_in_s": null,
  "error": null
}
```

| 字段 | 说明 |
| --- | --- |
| `modality` | `llm` 语言 · `rag` 嵌入/重排 · `asr` 语音识别 · `tts` 语音合成 · `audio` 音频处理 · `vision` 视觉 · `gen` 生成 |
| `device` | `gpu` / `cpu`。CPU 模型前端显示内存占用（`ram_est_gb`），不计入显存条 |
| `process` | 对应 llama-swap 里的进程 ID。多个模型共享进程时值相同（如 `vision-tools`），前端会提示「共用进程」 |
| `status` | `running` · `idle` · `loading` · `stopped` · `error` · `unconfigured`（判定规则见 PLAN §5.4） |
| `vram_gb` | 实测占用；未加载时为 0。共享进程时每个成员都填进程总量（前端按 `process` 去重） |
| `callers` | `{app_id: 最近 60 秒请求数}`。包含最近 24 小时调用过的调用方，当前没有请求时值为 0 |
| `metric` | 可选，一句话性能指标（如 `186 tok/s`、`实时率 0.08`），没有就省略 |
| `idle_unload_in_s` | 仅 `idle` 且 `ttl_s > 0` 时给出 |
| `error` | `error` / `unconfigured` 时必填，写清原因和建议 |

### `POST /api/models/{id}/start` · `/stop` · `/restart`
作用于该模型所在的**整个进程**。返回 `{ "ok": true }`。
- 启动前过显存守卫；`reject` 策略下显存不足时返回 409，`detail` 说明缺多少、建议卸载谁。
- 启动是异步的：返回后状态先变 `loading`，就绪后变 `idle`。

### `PATCH /api/models/{id}`
```json
{ "ttl_s": 600, "autostart": true, "summary": "大白话功能说明", "used_by": "给哪个软件用" }
```
任一字段可选。写回 `models.yaml`；仅在修改 `ttl_s` / `autostart` 时重新生成 llama-swap 配置。返回 `{ "ok": true }`。

### `POST /api/models`
「添加模型」弹窗提交的数据：
```json
{ "id": "my-model", "name": "My Model", "modality": "llm", "device": "gpu",
  "cmd": "llama-server -m models/demo.gguf --host 127.0.0.1 --port ${PORT}",
  "port": 9030, "vram_est_gb": 2.0, "backend": "自定义命令", "path": "—", "ttl_s": 600, "autostart": false }
```
- 以独立进程注册（`process = id`）。`port` 为空时由 Hub 分配下一个空闲端口。命令里的 `${PORT}` 替换为该端口。
- ID 重复返回 409。

### `POST /api/scan`
扫描设置中的模型目录，返回 `{ "found": 1, "new": [ { "path": "...", "format": "gguf", "size_gb": 4.1 } ] }`。新发现的模型**不会**自动注册。

### `GET /api/apps` → `App[]`
```json
{ "id": "subs", "name": "字幕工具", "key_prefix": "mh-subs-", "created_at": "2026-12-05",
  "req_today": 57, "last_seen_s": 8, "mode": "gateway",
  "models": ["qwen3-asr-1.7b", "qwen3-forced-aligner-0.6b"], "rpm": 4 }
```
`models`：最近 24 小时调用过的模型 ID。`last_seen_s`：距最近一次请求的秒数，从未调用过时给一个很大的数。

### `POST /api/apps` `{ "name": "Obsidian Copilot" }`
返回 `{ "id": "obsidian-copilot", "name": "Obsidian Copilot", "api_key": "EXAMPLE_ONLY" }`。明文 Key 只返回这一次。

### `POST /api/apps/{id}/rotate` → `{ "api_key": "EXAMPLE_ONLY" }`（旧 Key 立即失效）
### `DELETE /api/apps/{id}` → `{ "ok": true }`

### `GET /api/logs?limit=100&kind=&level=` → `Log[]`（新的在前）
```json
{ "ts": "18:24", "ts_iso": "2026-12-10T18:24:03+08:00", "level": "error", "kind": "model",
  "text": "Breeze-TTS-2 加载失败：显存不足" }
```
- `level`：`info` · `warn` · `error` · `debug`；`kind`：`request` · `model` · `app` · `system`。
- `text` 会以 HTML 方式渲染：**Hub 必须先转义所有动态内容**，只允许用 `<b>` 加粗调用方名称。

### `GET /api/logs/process/{id}?tail=200` → `{ "process": "...", "logs": "..." }`
查看模型所属 `llama-swap` 子进程的近期 stdout/stderr 日志（M5 详情面板「查看进程日志」）。

### `GET /api/settings` / `PUT /api/settings`
```json
{ "gateway_port": 8800, "llama_swap_port": 8801, "llama_swap_path": "bin/llama-swap/llama-swap.exe",
  "global_ttl_min": 10, "vram_policy": "evict_lru", "allow_anonymous": false, "model_dirs": ["models"] }
```
`vram_policy`：`evict_lru`（自动卸载最久没用的）或 `reject`（拒绝并提示）。修改端口后需要重启 Hub，`PUT` 返回 `{ "ok": true, "restart_required": true }`。

---

## 2. 网关接口（其他软件 ↔ Hub）：OpenAI 兼容

请求头：`Authorization: Bearer mh-<app>-xxxx`。Base URL：`http://127.0.0.1:8800/v1`。

| 路径 | 用途 | 支持的模型 |
| --- | --- | --- |
| `GET /v1/models` | 列出可用模型（只列 `enabled` 的） | 全部 |
| `POST /v1/chat/completions` | 对话（支持 `stream`） | `qwen3-0.6b`、`unlimited-svg` |
| `POST /v1/embeddings` | 文本向量 | `qwen3-embedding-0.6b` |
| `POST /v1/rerank` | 重排序（llama.cpp 格式：`query`、`documents`、`top_n`） | `qwen3-reranker-0.6b` |
| `POST /v1/audio/transcriptions` | 语音转文字（multipart） | `qwen3-asr-1.7b`、`sensevoice-small`、`faster-whisper-small.en` |
| `POST /v1/audio/speech` | 文字转语音 | `breeze-tts-2` |
| `POST /v1/images/generations` | 图片生成（M6） | `charturn-lora` |

`/v1/audio/transcriptions` 统一参数：`file`、`model`、`language`（可选，如 `zh`/`en`/`auto`）、`response_format`（`json` 默认 · `text` · `srt` · `verbose_json`）。
`verbose_json` 统一返回：
```json
{ "text": "...", "language": "zh", "duration": 192.4,
  "segments": [ { "start": 0.0, "end": 3.2, "text": "..." } ],
  "extra": { "emotion": "NEUTRAL", "events": ["Speech"] } }
```
`extra` 为各模型的额外信息（如 SenseVoice 的情绪与声音事件），可省略。

---

## 3. 网关接口：自定义能力

同样带 Key、同样经 Hub。Hub 把它们转发到 llama-swap 的 `/upstream/{process_id}{path}`。

### `POST /v1/audio/separate`（multipart）· 模型 `bs-roformer-leap-xe`
入参：`file`、`model`、`output_format`（`wav` 默认 / `flac` / `mp3`）。
```json
{ "duration": 215.3,
  "stems": {
    "vocals":       { "url": "/v1/files/sep_7f3a/vocals.wav",       "bytes": 37982144 },
    "instrumental": { "url": "/v1/files/sep_7f3a/instrumental.wav", "bytes": 37982144 } } }
```
文件通过 `GET /v1/files/{job}/{name}` 下载（同样要 Key），保留 24 小时。

### `POST /v1/audio/align`（multipart）· 模型 `qwen3-forced-aligner-0.6b`
入参：`file`、`model`、`text`（音频对应的完整文本）、`language`、`granularity`（`char` / `word`，默认 `word`）。
```json
{ "duration": 12.8,
  "items": [ { "text": "今天", "start": 0.32, "end": 0.71 }, { "text": "天气", "start": 0.71, "end": 1.05 } ] }
```

### `POST /v1/vision/detect`（JSON）· 模型 `anime-face-detect` · `anime-person-detect` · `insightface-buffalo-l`
```json
{ "model": "anime-face-detect", "image": "<base64 或 data URL 或本地绝对路径>", "conf_threshold": 0.25, "iou_threshold": 0.7 }
```
```json
{ "width": 1024, "height": 1536,
  "objects": [ { "label": "face", "score": 0.93, "box": [x1, y1, x2, y2] } ] }
```
坐标为原图像素。InsightFace 额外返回 `"landmarks": [[x,y] × 5]`。

### `POST /v1/vision/face/embed` · 模型 `insightface-buffalo-l`
```json
{ "model": "insightface-buffalo-l", "image": "..." }
```
```json
{ "faces": [ { "box": [x1,y1,x2,y2], "score": 0.99, "embedding": [512 个浮点数, L2 归一化] } ] }
```

### `POST /v1/vision/embeddings` · 模型 `ccip-caformer`
```json
{ "model": "ccip-caformer", "images": ["...", "..."] }
```
```json
{ "data": [ { "index": 0, "embedding": [ ... ] }, { "index": 1, "embedding": [ ... ] } ], "dim": 768 }
```
`dim` 以模型实际维度为准。

### `POST /v1/vision/compare` · 模型 `ccip-caformer`
```json
{ "model": "ccip-caformer", "image_a": "...", "image_b": "..." }
```
```json
{ "difference": 0.12, "same_character": true, "threshold": 0.178 }
```
CCIP 输出的是**差异度**（越小越像），阈值使用模型官方推荐值。

> `image` 传本地绝对路径时，服务只读取调用方明确指定的文件，不做任何写入。

---

## 4. 自写服务的统一约定（`services/*`）

每个服务都是一个独立的 FastAPI 进程：

- 启动参数：`--host 127.0.0.1 --port <端口> --model-path <路径>`，以及各自需要的参数（如 `--device cuda|cpu`、`--role asr|aligner`）。
- `GET /health` → 加载完成后返回 200 `{"ok": true}`，加载中返回 503（llama-swap 用它判断就绪，配置为 `checkEndpoint: /health`）。
- 对外路径与第 2、3 节完全一致（Hub/llama-swap 原样透传）。
- 收到 SIGTERM / CTRL_BREAK 时释放显存后退出（Windows 下确认 llama-swap 的停止方式能真正结束 Python 子进程）。
- 日志写 stdout，由 llama-swap 收集。
