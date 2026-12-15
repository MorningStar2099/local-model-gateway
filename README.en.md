[简体中文](README.md) · **English**

# ModelHub

ModelHub gives Windows apps a single local API endpoint and lets you manage model processes, GPU memory and client keys in one place.

**[Download the Windows x64 installer](https://github.com/MorningStar2099/local-model-gateway/releases/download/v0.1.0/ModelHub-0.1.0-windows-x64-Setup.exe)** · [Release notes and SHA-256](https://github.com/MorningStar2099/local-model-gateway/releases/tag/v0.1.0) · [Quick start](#quick-start) · [API reference](docs/API.md)

## Quick start

1. Sign in to GitHub with access to this repository. The installer is unsigned. Use PowerShell's `Get-FileHash` to compare its SHA-256 with the release notes.
2. Install and launch **ModelHub Gateway** from Start. Keep the console open, visit the [dashboard](http://127.0.0.1:8800/) and check that the [health endpoint](http://127.0.0.1:8800/api/health) returns `true` for `ok`.
3. Configure an inference backend as described below. Under **调用方** (Clients), create an app and save its key when it appears. You only see it once. Give the client the base URL `http://127.0.0.1:8800/v1`, the key and a model ID such as `demo`.

To explore the UI, open `frontend/index.html` from the source tree. The **演示模式** banner means the page is using sample data. It cannot confirm that inference works.

## Screenshots

![GPU memory breakdown, model states and details](docs/images/overview.png)

**Overview** · Check free GPU memory and running processes before starting another model. Select a model to see its endpoint and usage notes.

![Event log with filters for requests, models and errors](docs/images/events.png)

**Logs** · Trace request times, failed loads and idle unloads. Both screenshots show the actual Chinese UI in demo mode. The figures are illustrative and the models shown are not bundled.

## Features and use cases

- **Share models across apps.** FastAPI serves the management API and forwards requests. Assign separate keys to a note-taking app and a subtitle tool, for example, and review usage by client.
- **Switch tasks on a limited GPU.** Scan for local models, register them and start or stop them on demand. llama-swap manages inference processes and can unload idle models. GPU metrics depend on hardware and drivers.
- **Connect different backends.** Model IDs route requests to the right service. Available endpoints depend on the backend and registry entry.

## Installation and usage

The installer puts CPython 3.12.10, web gateway dependencies and llama-swap v283 in `%LOCALAPPDATA%\Programs\ModelHub Gateway`. The browser UI uses static HTML, CSS and JavaScript. The gateway defaults to port 8800 and the internal scheduler to 8801. If either is busy, create `data/settings.json` under the installation directory with, for example, `{"gateway_port":18800,"llama_swap_port":18801}`. Restart and update the URLs accordingly.

**Configure inference.** Setup copies the example registry to `config/models.yaml`. For the demo, supply `bin/llama-cpp/llama-server.exe`, its DLLs and a licensed `models/demo.gguf`. Make sure port 9001 is free. Alternatively, edit the command and model path in the registry. Restart the gateway, start the model and send a request to `/v1/chat/completions` with your Bearer key.

**Stop and uninstall.** Press Ctrl+C in the console. Confirm the gateway and scheduler have exited before removing ModelHub Gateway from Windows Installed apps. Configuration and runtime data are retained. Back up and move the old directory before reinstalling.

### Run from source

Install Python 3.11+ and uv. Place a compatible llama-swap binary at `bin/llama-swap/llama-swap.exe`, then run these PowerShell commands from the repository root.

```powershell
uv sync --project hub --locked
if (!(Test-Path config/models.yaml)) { Copy-Item config/models.example.yaml config/models.yaml }
.\hub\.venv\Scripts\python.exe -m hub.main --generate-only
.\hub\.venv\Scripts\python.exe -m hub.main
```

For the tray icon and desktop window, run `scripts/start_hub.bat` from the source distribution. See the [API reference](docs/API.md) in Chinese. The current implementation takes precedence if they differ.

## Additional services and tests

- `services/` contains wrappers for speech recognition, synthesis, audio separation and vision. Sync each service with its own dependency manifest separately, for example with `uv sync --project services/whisper-svc --locked`. Use the arguments in its `app.py` to configure the registry. FFmpeg can go in `bin/ffmpeg/bin/`.
- Breeze requires upstream inference code. Set `BREEZE_UPSTREAM_DIR` to its location. Bandit has no separate manifest. Its wrapper can use the Hub environment and requires `--msst-root` pointing to an audio-bgm-remover project with its own virtual environment.
- The `scripts/test_m*.py` integration tests depend on specific models and local services. Check model IDs and supply audio, text and images in `samples/`. Run in isolation because tests may change runtime data.

## Privacy and limits

The gateway and scheduler bind to loopback by default. Anonymous API access is disabled by default. Keep the management interface private. Registry commands run locally, so use trusted configurations and check each backend's network behavior.

The source tree contains code and examples. Keep the live `config/models.yaml`, `data/` (including logs and the database), models, binaries and virtual environments local. Setup includes no personal configuration, client keys, weights or optional inference services.
