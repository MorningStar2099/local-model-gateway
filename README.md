# ModelHub 本地模型网关

ModelHub 在 Windows 上统一管理本地模型的注册、启停、显存监控和调用方密钥。FastAPI 提供管理接口与请求转发，llama-swap 调度推理进程。前端为静态 HTML、CSS 和 JavaScript，双击 `frontend/index.html` 可查看模拟数据。

## 从示例启动

准备 Python 3.11 或更高版本和 uv。在仓库根目录放置兼容的 `bin/llama-swap/llama-swap.exe`。示例使用 llama.cpp，实际推理前还需放置 `bin/llama-cpp/llama-server.exe`、配套动态库和自行取得的 `models/demo.gguf`，或编辑本地注册表中的命令和模型路径。

在 PowerShell 中运行以下命令。

```powershell
uv sync --project hub --locked
if (!(Test-Path config/models.yaml)) { Copy-Item config/models.example.yaml config/models.yaml }
.\hub\.venv\Scripts\python.exe -m hub.main --generate-only
.\hub\.venv\Scripts\python.exe -m hub.main
```

打开 http://127.0.0.1:8800/ ，通过管理界面创建调用方，保存只显示一次的密钥。网关基础地址为 http://127.0.0.1:8800/v1 ，内部调度端口默认为 8801。接口说明见 [API 文档](docs/API.md)，具体行为以当前代码为准。也可以通过 `scripts/start_hub.bat` 启动桌面模式。

## 扩展服务与测试

- `services/` 包含语音识别、合成、音频分离和视觉等服务。对有独立清单的服务分别运行 `uv sync --project services/whisper-svc --locked` 等命令，按各自的 `app.py` 参数配置注册表。FFmpeg 可放入 `bin/ffmpeg/bin/`。
- Breeze 需要上游推理代码，可设置 `BREEZE_UPSTREAM_DIR`。Bandit 没有独立依赖清单，封装层可使用 Hub 环境，另需通过 `--msst-root` 指向带独立虚拟环境的 audio-bgm-remover 工程。
- `scripts/test_m*.py` 是依赖具体模型和本地服务的集成测试。运行前检查脚本中的模型 ID，并自行准备 `samples/` 下的音频、文本和图像。请在隔离环境测试，脚本可能修改运行数据。

仓库仅包含源码及示例。真实的 `config/models.yaml`、运行数据 `data/`、模型、可执行程序及虚拟环境均由本机管理。注册表中的命令会在本机执行，请只使用可信配置。
