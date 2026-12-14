"""ModelHub 配置管理：读写 config/models.yaml、data/settings.json，生成 llama-swap 配置。"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
MODELS_YAML_PATH = CONFIG_DIR / "models.yaml"
SETTINGS_JSON_PATH = DATA_DIR / "settings.json"
LLAMA_SWAP_GENERATED_PATH = DATA_DIR / "llama-swap.generated.yaml"

DEFAULT_SETTINGS: dict[str, Any] = {
    "gateway_port": 8800,
    "llama_swap_port": 8801,
    "llama_swap_path": str((PROJECT_ROOT / "bin" / "llama-swap" / "llama-swap.exe").as_posix()),
    "global_ttl_min": 10,
    "vram_policy": "evict_lru",
    "allow_anonymous": False,
    "model_dirs": [],
}

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def load_settings() -> dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    if SETTINGS_JSON_PATH.is_file():
        try:
            loaded = json.loads(SETTINGS_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            pass
    return data


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    merged = load_settings()
    merged.update(settings)
    atomic_write_text(SETTINGS_JSON_PATH, json.dumps(merged, ensure_ascii=False, indent=2))
    return merged


def load_registry() -> dict[str, Any]:
    if not MODELS_YAML_PATH.is_file():
        raise FileNotFoundError(f"找不到模型注册表: {MODELS_YAML_PATH}")
    data = yaml.safe_load(MODELS_YAML_PATH.read_text(encoding="utf-8")) or {}
    data.setdefault("env", {})
    data.setdefault("defaults", {"ttl_s": 600, "gpu_index": 0})
    data.setdefault("processes", {})
    data.setdefault("models", [])
    return data


def save_registry(registry: dict[str, Any]) -> None:
    text = yaml.safe_dump(registry, allow_unicode=True, sort_keys=False, width=4096)
    atomic_write_text(MODELS_YAML_PATH, text)


def expand_cmd(cmd_template: str, env_map: dict[str, Any], proc: dict[str, Any]) -> str:
    def _sub_env(match: re.Match[str]) -> str:
        key = match.group(1)
        val = env_map.get(key)
        if val is None:
            return match.group(0)
        return str(val)

    expanded = _ENV_VAR_RE.sub(_sub_env, cmd_template)
    expanded = expanded.replace("{port}", str(proc.get("port", "")))
    expanded = expanded.replace("${PORT}", str(proc.get("port", "")))
    expanded = expanded.replace("{path}", str(proc.get("path") or ""))
    expanded = expanded.replace("{registry}", str(MODELS_YAML_PATH.as_posix()))
    return expanded


def build_llama_swap_config(
    registry: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    reg = registry if registry is not None else load_registry()
    st = settings if settings is not None else load_settings()

    env_map = reg.get("env") or {}
    defaults = reg.get("defaults") or {}
    default_ttl_s = int(st.get("global_ttl_min", 10)) * 60
    if "ttl_s" in defaults and st.get("global_ttl_min") is None:
        default_ttl_s = int(defaults["ttl_s"])

    processes: dict[str, dict[str, Any]] = reg.get("processes") or {}
    models_list: list[dict[str, Any]] = reg.get("models") or []

    # 按 process 聚合模型信息（用于 aliases 与 autostart）
    members_by_proc: dict[str, list[dict[str, Any]]] = {}
    for m in models_list:
        pid = m.get("process")
        if pid:
            members_by_proc.setdefault(pid, []).append(m)

    swap_models: dict[str, Any] = {}
    preload_ids: list[str] = []

    for proc_id, proc in processes.items():
        if not proc.get("enabled", True):
            continue
        cmd_tpl = proc.get("cmd")
        if not cmd_tpl:
            continue

        port = int(proc["port"])
        ttl_s = proc.get("ttl_s")
        if ttl_s is None:
            ttl_s = default_ttl_s
        ttl_s = int(ttl_s)

        cmd = expand_cmd(str(cmd_tpl), env_map, proc)
        entry: dict[str, Any] = {
            "cmd": cmd,
            "proxy": f"http://127.0.0.1:{port}",
            "ttl": ttl_s,
            "checkEndpoint": str(proc.get("health") or "/health"),
        }

        members = members_by_proc.get(proc_id, [])
        aliases = [m["id"] for m in members if m.get("id") and m["id"] != proc_id]
        if aliases:
            entry["aliases"] = aliases

        if proc.get("autostart") or any(m.get("autostart") for m in members):
            preload_ids.append(proc_id)

        swap_models[proc_id] = entry

    cfg: dict[str, Any] = {
        "healthCheckTimeout": 300,
        "logLevel": "info",
        "includeAliasesInList": True,
        "models": swap_models,
    }

    # matrix：允许所有已启用进程并发运行，显存准入与淘汰由 Hub 显存守卫统一控制
    if swap_models:
        vars_map: dict[str, str] = {}
        for idx, proc_id in enumerate(swap_models.keys()):
            vars_map[f"p{idx}"] = proc_id
        cfg["matrix"] = {
            "vars": vars_map,
            "sets": {
                "all": " & ".join(vars_map.keys()),
            },
        }

    if preload_ids:
        cfg["hooks"] = {
            "on_startup": {
                "preload": preload_ids,
            }
        }

    return cfg


def write_llama_swap_config(
    registry: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    output_path: Path = LLAMA_SWAP_GENERATED_PATH,
) -> Path:
    cfg = build_llama_swap_config(registry=registry, settings=settings)
    header = "# Auto-generated by ModelHub from config/models.yaml. Do not edit manually.\n"
    body = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=4096)
    atomic_write_text(output_path, header + body)
    return output_path


def validate_llama_swap_config(
    llama_swap_path: str | Path,
    config_path: Path = LLAMA_SWAP_GENERATED_PATH,
) -> tuple[bool, str]:
    proc = subprocess.run(
        [str(llama_swap_path), "-config", str(config_path), "-validate"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode == 0, out
