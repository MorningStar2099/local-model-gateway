"""ModelHub BS-RoFormer-Leap-XE 人声与伴奏分离服务（/v1/audio/separate）。"""
from __future__ import annotations

import argparse
import gc
import os
import secrets
import shutil
import signal
import tempfile
from pathlib import Path
from typing import Any

import soundfile as sf
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FILES_ROOT = PROJECT_ROOT / "data" / "files"

_SEPARATOR: Any = None
_MODEL_DIR: Path | None = None
_MODEL_NAME: str = ""
_READY = False
_LOAD_ERROR: str | None = None


def _ensure_ffmpeg_in_path() -> None:
    if shutil.which("ffmpeg"):
        return
    for d in (Path("bin/ffmpeg/bin"),):
        if (d / "ffmpeg.exe").is_file():
            os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
            return


app = FastAPI(title="ModelHub audio-sep")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False, "error": _LOAD_ERROR or "loading"}, status_code=503)


@app.post("/v1/audio/separate")
async def separate(
    file: UploadFile = File(...),
    model: str = Form(default="bs-roformer-leap-xe"),
    output_format: str = Form(default="wav"),
) -> JSONResponse:
    if not _READY or _SEPARATOR is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")

    fmt = (output_format or "wav").lower()
    if fmt not in ("wav", "flac", "mp3"):
        raise HTTPException(status_code=400, detail="output_format 仅支持 wav / flac / mp3")

    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    data = await file.read()
    job_id = "sep_" + secrets.token_hex(4)
    job_dir = FILES_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="audio_sep_") as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / f"input{suffix}"
        src.write_bytes(data)

        try:
            duration = round(float(sf.info(str(src)).duration), 3)
        except Exception:
            duration = 0.0

        _SEPARATOR.output_dir = str(tmp_path)
        _SEPARATOR.output_format = fmt
        if getattr(_SEPARATOR, "model_instance", None) is not None:
            _SEPARATOR.model_instance.output_dir = str(tmp_path)
            _SEPARATOR.model_instance.output_format = fmt
        output_files = _SEPARATOR.separate(str(src))

        stems: dict[str, dict[str, Any]] = {}
        for f_raw in output_files:
            f_path = Path(f_raw)
            if not f_path.is_absolute():
                f_path = tmp_path / f_path
            if not f_path.is_file():
                continue
            low = f_path.name.lower()
            if "vocal" in low and "no_vocal" not in low and "instrumental" not in low:
                stem_key = "vocals"
            else:
                stem_key = "instrumental"
            dst_name = f"{stem_key}.{fmt}"
            dst_path = job_dir / dst_name
            shutil.move(str(f_path), str(dst_path))
            stems[stem_key] = {
                "url": f"/v1/files/{job_id}/{dst_name}",
                "bytes": dst_path.stat().st_size,
            }
            if duration == 0.0:
                try:
                    duration = round(float(sf.info(str(dst_path)).duration), 3)
                except Exception:
                    pass

    if not stems:
        raise HTTPException(status_code=500, detail="人声分离未生成任何音轨文件")

    return JSONResponse({"duration": duration, "stems": stems})


def main() -> None:
    global _SEPARATOR, _MODEL_DIR, _MODEL_NAME, _READY, _LOAD_ERROR
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9016)
    parser.add_argument("--model-path", required=True)
    args = parser.parse_args()

    _ensure_ffmpeg_in_path()
    model_path = Path(args.model_path)
    if not model_path.exists():
        raise FileNotFoundError(f"模型文件不存在: {model_path}")

    _MODEL_DIR = model_path.parent
    _MODEL_NAME = model_path.name

    import torch
    from audio_separator.separator import Separator

    def _cleanup_exit(_s: int, _f: object) -> None:
        global _SEPARATOR
        _SEPARATOR = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        os._exit(0)

    signal.signal(signal.SIGINT, _cleanup_exit)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _cleanup_exit)

    FILES_ROOT.mkdir(parents=True, exist_ok=True)
    yaml_candidates = list(_MODEL_DIR.glob("*.yaml")) + list(_MODEL_DIR.glob("*.yml"))
    yaml_path = str(yaml_candidates[0]) if yaml_candidates else None

    class LocalSeparator(Separator):
        def download_model_files(self, model_filename: str):  # type: ignore[override]
            return (_MODEL_NAME, "MDXC", _MODEL_NAME, str(model_path), yaml_path)

    print(f"[audio-sep] Loading {_MODEL_NAME} (yaml={yaml_path}) from {_MODEL_DIR}...", flush=True)
    _SEPARATOR = LocalSeparator(
        model_file_dir=str(_MODEL_DIR),
        output_dir=str(FILES_ROOT),
        output_format="wav",
    )
    _SEPARATOR.load_model(model_filename=_MODEL_NAME)
    _READY = True
    print(f"[audio-sep] Ready on http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
