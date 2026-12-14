"""ModelHub faster-whisper CPU int8 语音转写服务。"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse

os.environ.setdefault("HF_HUB_OFFLINE", "1")

_MODEL: Any = None
_READY = False
_LOAD_ERROR: str | None = None


def _find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for cand in (Path("bin/ffmpeg/bin/ffmpeg.exe"),):
        if cand.is_file():
            return str(cand)
    return None


def _decode_16k_float32(src: Path, tmp_dir: Path) -> np.ndarray:
    wav_path = tmp_dir / "audio_16k.wav"
    ffmpeg = _find_ffmpeg()
    if ffmpeg:
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(src), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav_path)],
            check=True,
        )
    else:
        wav_path = src
    with wave.open(str(wav_path), "rb") as wf:
        pcm = wf.readframes(wf.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _srt_ts(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _format_srt(segments: list[dict[str, Any]]) -> str:
    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(f"{i}\n{_srt_ts(seg['start'])} --> {_srt_ts(seg['end'])}\n{seg['text'].strip()}\n")
    return "\n".join(lines)


app = FastAPI(title="ModelHub whisper-svc")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False, "error": _LOAD_ERROR or "loading"}, status_code=503)


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    model: str = Form(default="faster-whisper-small.en"),
    language: str | None = Form(default=None),
    response_format: str = Form(default="json"),
):
    if not _READY or _MODEL is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")

    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    data = await file.read()
    with tempfile.TemporaryDirectory(prefix="whisper_svc_") as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / f"in{suffix}"
        src.write_bytes(data)
        audio_np = _decode_16k_float32(src, tmp_path)
        lang = None if (not language or language.lower() == "auto") else language
        seg_iter, info = _MODEL.transcribe(audio_np, language=lang, vad_filter=False)
        segments = []
        texts = []
        for s in seg_iter:
            txt = (s.text or "").strip()
            if txt:
                texts.append(txt)
                segments.append({"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": txt})
        full_text = " ".join(texts).strip()
        duration = round(float(getattr(info, "duration", 0.0) or 0.0), 3)
        detected_lang = str(getattr(info, "language", lang or "en"))

    fmt = (response_format or "json").lower()
    if fmt == "text":
        return PlainTextResponse(full_text)
    if fmt == "srt":
        return PlainTextResponse(_format_srt(segments), media_type="text/plain; charset=utf-8")
    if fmt == "verbose_json":
        return JSONResponse(
            {
                "text": full_text,
                "language": detected_lang,
                "duration": duration,
                "segments": segments,
            }
        )
    return JSONResponse({"text": full_text})


def main() -> None:
    global _MODEL, _READY, _LOAD_ERROR
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9013)
    parser.add_argument("--model-path", required=True)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()

    model_path = Path(args.model_path)
    if not model_path.exists():
        raise FileNotFoundError(f"模型路径不存在: {model_path}")

    def _on_sig(_s: int, _f: object) -> None:
        os._exit(0)

    signal.signal(signal.SIGINT, _on_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_sig)

    from faster_whisper import WhisperModel

    print(f"[whisper-svc] Loading {model_path} on {args.device} (int8)...", flush=True)
    _MODEL = WhisperModel(str(model_path), device=args.device, compute_type="int8", local_files_only=True)
    _READY = True
    print(f"[whisper-svc] Ready on http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
