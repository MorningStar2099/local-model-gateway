"""ModelHub Qwen3-Audio 服务：支持 --role asr（Qwen3-ASR-1.7B）与 --role aligner（Qwen3-ForcedAligner-0.6B）。"""
from __future__ import annotations

import argparse
import gc
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from typing import Any


def _ensure_nagisa_safe() -> None:
    """Windows 下 dynet C++ 无法打开含中文路径的 nagisa_v001.model；失败时注入轻量兜底模块。"""
    try:
        import nagisa  # noqa: F401
    except Exception:
        shim = types.ModuleType("nagisa")

        class _Res:
            def __init__(self, words: list[str]) -> None:
                self.words = words
                self.postags = ["UNK"] * len(words)

        def _tagging(text: str) -> _Res:
            return _Res(list(text))

        shim.tagging = _tagging  # type: ignore[attr-defined]
        sys.modules["nagisa"] = shim

import soundfile as sf
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse

os.environ.setdefault("HF_HUB_OFFLINE", "1")

_ROLE = "asr"
_MODEL: Any = None
_READY = False
_LOAD_ERROR: str | None = None

LANG_MAP = {
    "auto": None,
    "zh": "Chinese",
    "zh-cn": "Chinese",
    "chinese": "Chinese",
    "en": "English",
    "english": "English",
    "yue": "Cantonese",
    "ja": "Japanese",
    "ko": "Korean",
}


def _find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for cand in (Path("bin/ffmpeg/bin/ffmpeg.exe"),):
        if cand.is_file():
            return str(cand)
    return None


def _to_wav16k(src: Path, dst: Path) -> float:
    ffmpeg = _find_ffmpeg()
    if ffmpeg:
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(src), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)],
            check=True,
        )
    else:
        shutil.copyfile(src, dst)
    info = sf.info(str(dst))
    return round(float(info.duration), 3)


def _srt_ts(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


app = FastAPI(title="ModelHub qwen-audio")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True, "role": _ROLE})
    return JSONResponse({"ok": False, "error": _LOAD_ERROR or "loading"}, status_code=503)


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    model: str = Form(default="qwen3-asr-1.7b"),
    language: str | None = Form(default=None),
    response_format: str = Form(default="json"),
):
    if _ROLE != "asr":
        raise HTTPException(status_code=400, detail="当前进程角色为 aligner，不支持 /v1/audio/transcriptions")
    if not _READY or _MODEL is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")

    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    data = await file.read()
    lang = LANG_MAP.get((language or "auto").strip().lower(), language)

    with tempfile.TemporaryDirectory(prefix="qwen_asr_") as tmp:
        src = Path(tmp) / f"in{suffix}"
        wav = Path(tmp) / "audio.wav"
        src.write_bytes(data)
        duration = _to_wav16k(src, wav)
        part = _MODEL.transcribe(audio=str(wav), language=lang, return_time_stamps=False)[0]

    text = (getattr(part, "text", "") or "").strip()
    detected_lang = str(getattr(part, "language", "") or language or "auto")
    segments = [{"start": 0.0, "end": duration, "text": text}] if text else []

    fmt = (response_format or "json").lower()
    if fmt == "text":
        return PlainTextResponse(text)
    if fmt == "srt":
        srt = f"1\n{_srt_ts(0.0)} --> {_srt_ts(duration)}\n{text}\n" if text else ""
        return PlainTextResponse(srt, media_type="text/plain; charset=utf-8")
    if fmt == "verbose_json":
        return JSONResponse(
            {
                "text": text,
                "language": detected_lang,
                "duration": duration,
                "segments": segments,
            }
        )
    return JSONResponse({"text": text})


@app.post("/v1/audio/align")
async def align(
    file: UploadFile = File(...),
    model: str = Form(default="qwen3-forced-aligner-0.6b"),
    text: str = Form(...),
    language: str = Form(default="zh"),
    granularity: str = Form(default="word"),
):
    if _ROLE != "aligner":
        raise HTTPException(status_code=400, detail="当前进程角色为 asr，不支持 /v1/audio/align")
    if not _READY or _MODEL is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")

    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    data = await file.read()
    lang = LANG_MAP.get((language or "zh").strip().lower(), language) or "Chinese"

    with tempfile.TemporaryDirectory(prefix="qwen_align_") as tmp:
        src = Path(tmp) / f"in{suffix}"
        wav = Path(tmp) / "audio.wav"
        src.write_bytes(data)
        duration = _to_wav16k(src, wav)
        res = _MODEL.align(audio=str(wav), text=text, language=lang)[0]

    items: list[dict[str, Any]] = []
    for it in res:
        t = str(getattr(it, "text", "") or "")
        st = round(float(getattr(it, "start_time", 0.0)), 3)
        ed = round(float(getattr(it, "end_time", st)), 3)
        if granularity == "char" and len(t) > 1:
            step = (ed - st) / len(t)
            for idx, ch in enumerate(t):
                items.append({"text": ch, "start": round(st + idx * step, 3), "end": round(st + (idx + 1) * step, 3)})
        else:
            items.append({"text": t, "start": st, "end": ed})

    return JSONResponse({"duration": duration, "items": items})


def main() -> None:
    global _ROLE, _MODEL, _READY, _LOAD_ERROR
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=["asr", "aligner"], required=True)
    parser.add_argument("--model-path", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9011)
    parser.add_argument("--device", default="cuda:0")
    args = parser.parse_args()

    _ROLE = args.role
    model_path = Path(args.model_path)
    if not model_path.exists():
        raise FileNotFoundError(f"模型路径不存在: {model_path}")

    import torch

    def _cleanup_exit(_s: int, _f: object) -> None:
        global _MODEL
        _MODEL = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        os._exit(0)

    signal.signal(signal.SIGINT, _cleanup_exit)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _cleanup_exit)

    device = args.device if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
    print(f"[qwen-audio:{_ROLE}] Loading {model_path} on {device} ({dtype})...", flush=True)
    _ensure_nagisa_safe()

    if _ROLE == "asr":
        from qwen_asr import Qwen3ASRModel

        _MODEL = Qwen3ASRModel.from_pretrained(
            str(model_path),
            dtype=dtype,
            device_map=device,
            max_inference_batch_size=2,
            max_new_tokens=1024,
        )
    else:
        from qwen_asr import Qwen3ForcedAligner

        _MODEL = Qwen3ForcedAligner.from_pretrained(
            str(model_path),
            dtype=dtype,
            device_map=device,
        )

    _READY = True
    print(f"[qwen-audio:{_ROLE}] Ready on http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
