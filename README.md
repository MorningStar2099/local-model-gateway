**简体中文** · [English](README.en.md)

# ModelHub 本地模型网关

ModelHub 让 Windows 上的多个应用共用一个本机 API 地址，集中管理模型启停、显存和调用方密钥。

**[下载 Windows x64 安装包](https://github.com/MorningStar2099/local-model-gateway/releases/download/v0.1.0/ModelHub-0.1.0-windows-x64-Setup.exe)** · [版本说明与 SHA-256](https://github.com/MorningStar2099/local-model-gateway/releases/tag/v0.1.0) · [快速入门](#快速入门) · [接口文档](docs/API.md)

## 快速入门

1. 用有仓库权限的 GitHub 账号下载安装包。安装包未签名，请用 PowerShell 的 `Get-FileHash` 核对版本页上的 SHA-256。
2. 安装后从开始菜单启动 **ModelHub Gateway**，保持终端开启。打开 [管理界面](http://127.0.0.1:8800/)，在 [健康检查](http://127.0.0.1:8800/api/health) 确认 `ok` 为 `true`。
3. 先按下文配置推理后端，再在「调用方」中创建应用，保存仅显示一次的密钥。客户端填入 `http://127.0.0.1:8800/v1`、密钥和模型 ID（示例为 `demo`）。

只想体验界面？双击源码中的 `frontend/index.html` 即可。看到「演示模式」时，页面使用虚构数据，无法验证推理是否可用。

## 界面展示

![总览中的显存分布、模型状态与详情](docs/images/overview.png)

**总览** · 在启动下一个模型前，查看剩余显存和正在运行的进程。选中模型可查看调用地址与用途备注。

![按调用、模型或错误筛选的事件日志](docs/images/events.png)

**日志** · 按时间排查请求耗时、加载失败或空闲卸载。两图均来自真实前端的演示模式，数字不代表实测性能或随包提供的模型。

## 核心功能与场景

- **多个客户端共享模型**。FastAPI 提供管理接口和请求转发。为笔记助手、字幕工具等分别分配密钥，按调用方查看使用情况。
- **显存有限时切换任务**。扫描和注册本地模型，按需启停。llama-swap 调度推理进程，可按空闲时间卸载。显存监控取决于硬件和驱动。
- **接入不同后端**。使用模型 ID 将请求转给相应服务。可用接口取决于后端和注册配置。

## 安装与使用

安装版位于 `%LOCALAPPDATA%\Programs\ModelHub Gateway`，包含 CPython 3.12.10、Web 网关依赖和 llama-swap v283。使用浏览器管理，前端由静态 HTML、CSS 和 JavaScript 构成。默认网关端口为 8800，内部调度端口为 8801。若端口被占用，可在安装目录创建 `data/settings.json`，例如 `{"gateway_port":18800,"llama_swap_port":18801}`，重启后相应修改访问地址。

**配置推理**。安装器将示例复制到 `config/models.yaml`。要运行示例，请自行准备 `bin/llama-cpp/llama-server.exe`、配套动态库和有权使用的 `models/demo.gguf`，并确保 9001 端口可用。也可以修改注册表中的命令和模型路径。重启后启动模型，再向 `/v1/chat/completions` 发送带 Bearer 密钥的请求。

**停止与卸载**。在终端按 Ctrl+C，确认网关和调度进程退出后，从 Windows「已安装的应用」卸载。配置和运行数据会保留。重新安装前，备份并移走原安装目录。

### 从源码运行

准备 Python 3.11+ 和 uv，将兼容的 llama-swap 放在 `bin/llama-swap/llama-swap.exe`。在仓库根目录运行以下 PowerShell 命令。

```powershell
uv sync --project hub --locked
if (!(Test-Path config/models.yaml)) { Copy-Item config/models.example.yaml config/models.yaml }
.\hub\.venv\Scripts\python.exe -m hub.main --generate-only
.\hub\.venv\Scripts\python.exe -m hub.main
```

也可用 `scripts/start_hub.bat` 运行源码版的托盘和桌面窗口。接口细节见 [API 文档](docs/API.md)，行为以当前代码为准。

## 扩展服务与测试

- `services/` 包含语音识别、合成、音频分离和视觉等服务。对有独立清单的服务分别运行 `uv sync --project services/whisper-svc --locked` 等命令，按各自的 `app.py` 参数配置注册表。FFmpeg 可放入 `bin/ffmpeg/bin/`。
- Breeze 需要上游推理代码，可设置 `BREEZE_UPSTREAM_DIR`。Bandit 没有独立依赖清单，封装层可使用 Hub 环境，另需通过 `--msst-root` 指向带独立虚拟环境的 audio-bgm-remover 工程。
- `scripts/test_m*.py` 是依赖具体模型和本地服务的集成测试。运行前检查脚本中的模型 ID，并自行准备 `samples/` 下的音频、文本和图像。请在隔离环境测试，脚本可能修改运行数据。

## 隐私与限制

网关和调度器默认仅监听本机回环地址，API 默认禁止匿名调用。请勿开放管理界面。注册表中的命令会在本机执行，请只用可信配置，并核查各后端的联网行为。

源码树仅含代码和示例。真实的 `config/models.yaml`、`data/`（含日志和数据库）、模型、可执行程序和虚拟环境请留在本机。安装包不含个人配置、调用密钥、模型权重或可选推理服务。
