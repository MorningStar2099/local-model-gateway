"""ModelHub BandIt Plus (DnR) 三轨音频分离服务（去 BGM，保留人声 speech + 音效 effects）。"""
from __future__ import annotations

import argparse
import os
import secrets
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FILES_ROOT = PROJECT_ROOT / "data" / "files"

_WEIGHTS_PATH: Path | None = None
_CONFIG_PATH: Path | None = None
_MSST_DIR: Path | None = None
_WORKER_PY: Path | None = None
_READY = False


def _find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for cand in (Path("bin/ffmpeg/bin/ffmpeg.exe"),):
        if cand.is_file():
            return str(cand)
    raise RuntimeError("找不到 ffmpeg")


def _probe_duration(wav_path: Path) -> float:
    import wave

    try:
        with wave.open(str(wav_path), "rb") as wf:
            return round(wf.getnframes() / float(wf.getframerate()), 3)
    except Exception:
        return 0.0


app = FastAPI(title="ModelHub bandit-sep")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False}, status_code=503)


@app.post("/v1/audio/separate")
async def separate(
    file: UploadFile = File(...),
    model: str = Form(default="bandit-plus-dnr"),
    output_format: str = Form(default="wav"),
) -> JSONResponse:
    if not _READY or not _WEIGHTS_PATH or not _CONFIG_PATH or not _MSST_DIR or not _WORKER_PY:
        raise HTTPException(status_code=503, detail="服务尚未就绪")

    fmt = (output_format or "wav").lower()
    if fmt not in ("wav", "flac", "mp3"):
        raise HTTPException(status_code=400, detail="output_format 仅支持 wav / flac / mp3")

    ffmpeg = _find_ffmpeg()
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    data = await file.read()
    job_id = "sep_" + secrets.token_hex(4)
    job_dir = FILES_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="bandit_sep_") as tmp:
        tmp_path = Path(tmp)
        in_dir = tmp_path / "in"
        out_dir = tmp_path / "out"
        in_dir.mkdir()
        out_dir.mkdir()

        raw_in = tmp_path / f"raw{suffix}"
        raw_in.write_bytes(data)
        wav_in = in_dir / "input.wav"
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(raw_in), "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(wav_in)],
            check=True,
        )
        duration = _probe_duration(wav_in)

        cmd = [
            str(_WORKER_PY),
            str(_MSST_DIR / "inference.py"),
            "--model_type",
            "bandit",
            "--config_path",
            str(_CONFIG_PATH),
            "--start_check_point",
            str(_WEIGHTS_PATH),
            "--input_folder",
            str(in_dir),
            "--store_dir",
            str(out_dir),
            "--device_ids",
            "0",
        ]
        res = subprocess.run(cmd, cwd=str(_MSST_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise HTTPException(status_code=500, detail=f"BandIt Plus 推理失败: {res.stderr[-400:]}")

        stems: dict[str, dict[str, Any]] = {}
        for stem_name in ("speech", "music", "effects"):
            cand = out_dir / "input" / f"{stem_name}.wav"
            if not cand.is_file():
                cand = out_dir / f"input_{stem_name}.wav"
            if not cand.is_file():
                continue
            dst_name = f"{stem_name}.{fmt}"
            dst_path = job_dir / dst_name
            if fmt == "wav":
                shutil.move(str(cand), str(dst_path))
            else:
                subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(cand), str(dst_path)], check=True)
            stems[stem_name] = {
                "url": f"/v1/files/{job_id}/{dst_name}",
                "bytes": dst_path.stat().st_size,
            }

    if not stems:
        raise HTTPException(status_code=500, detail="未找到分离后的音轨文件")

    return JSONResponse({"duration": duration, "stems": stems})


def main() -> None:
    global _WEIGHTS_PATH, _CONFIG_PATH, _MSST_DIR, _WORKER_PY, _READY
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9017)
    parser.add_argument("--model-path", required=True)
    parser.add_argument(
        "--msst-root",
        default="services/bandit-sep/audio-bgm-remover",
        help="audio-bgm-remover 推理代码与 .venv 根目录",
    )
    args = parser.parse_args()

    _WEIGHTS_PATH = Path(args.model_path)
    base_dir = Path(args.msst_root)
    _CONFIG_PATH = _WEIGHTS_PATH.parent / "config_dnr_bandit_bsrnn_multi_mus64.yaml"
    _MSST_DIR = base_dir / "Music-Source-Separation-Training"
    _WORKER_PY = base_dir / ".venv" / "Scripts" / "python.exe"

    for req_p in (_WEIGHTS_PATH, _CONFIG_PATH, _MSST_DIR / "inference.py", _WORKER_PY):
        if not req_p.exists():
            raise FileNotFoundError(f"缺少必要文件: {req_p}")

    def _on_sig(_s: int, _f: object) -> None:
        os._exit(0)

    signal.signal(signal.SIGINT, _on_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_sig)

    FILES_ROOT.mkdir(parents=True, exist_ok=True)
    _READY = True
    print(f"[bandit-sep] Ready on http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
