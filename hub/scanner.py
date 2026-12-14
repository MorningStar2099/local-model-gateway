"""只读扫描用户配置的模型目录，发现未在 models.yaml 中登记的新模型。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

WEIGHT_EXTS = {
    ".gguf": "gguf",
    ".safetensors": "safetensors",
    ".onnx": "onnx",
    ".ckpt": "ckpt",
    ".chpt": "chpt",
}

SKIP_DIRS = {".git", ".cache", "node_modules", "__pycache__", ".venv", "venv"}


def scan_model_dirs(model_dirs: list[str], registry: dict[str, Any]) -> dict[str, Any]:
    registered_paths: set[Path] = set()
    for m in registry.get("models") or []:
        for key in ("path", "source_path"):
            p = m.get(key)
            if p and p != "—":
                try:
                    registered_paths.add(Path(str(p)).resolve())
                except Exception:
                    pass
    for proc in (registry.get("processes") or {}).values():
        p = proc.get("path")
        if p and p != "—":
            try:
                registered_paths.add(Path(str(p)).resolve())
            except Exception:
                pass

    def _is_registered(candidate: Path) -> bool:
        try:
            res = candidate.resolve()
        except Exception:
            return False
        for rp in registered_paths:
            if res == rp or rp in res.parents or res in rp.parents:
                return True
        return False

    found_items: list[dict[str, Any]] = []
    seen_dirs: set[Path] = set()

    for raw_dir in model_dirs:
        root = Path(raw_dir)
        if not root.exists() or not root.is_dir():
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in SKIP_DIRS]
            cur_dir = Path(dp)

            # 1) 单文件 GGUF / CKPT 直接按文件报告
            has_hf_safetensors = False
            hf_dir_bytes = 0
            for fn in fns:
                low = fn.lower()
                full = cur_dir / fn
                if low.endswith((".gguf", ".ckpt", ".chpt")):
                    if not _is_registered(full):
                        try:
                            sz = full.stat().st_size
                        except OSError:
                            sz = 0
                        if sz >= 10_000_000:
                            found_items.append(
                                {
                                    "path": full.as_posix(),
                                    "format": full.suffix.lstrip(".").lower(),
                                    "size_gb": round(sz / (1024**3), 2),
                                }
                            )
                elif low.endswith(".safetensors") or low.endswith(".onnx") or low == "model.bin":
                    has_hf_safetensors = True
                try:
                    hf_dir_bytes += full.stat().st_size
                except OSError:
                    pass

            # 2) 目录级模型（safetensors / onnx / ct2）按目录聚合报告
            if has_hf_safetensors and cur_dir not in seen_dirs and not _is_registered(cur_dir):
                seen_dirs.add(cur_dir)
                if hf_dir_bytes >= 10_000_000:
                    fmt = "safetensors"
                    lows = [f.lower() for f in fns]
                    if any(f.endswith(".onnx") for f in lows):
                        fmt = "onnx"
                    elif "model.bin" in lows and not any(f.endswith(".safetensors") for f in lows):
                        fmt = "ct2"
                    found_items.append(
                        {
                            "path": cur_dir.as_posix(),
                            "format": fmt,
                            "size_gb": round(hf_dir_bytes / (1024**3), 2),
                        }
                    )

    return {"found": len(found_items), "new": found_items}
