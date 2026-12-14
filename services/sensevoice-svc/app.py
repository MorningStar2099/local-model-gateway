"""ModelHub SenseVoice-Small (sherpa-onnx CPU) 语音转写服务。"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse

_RECOGNIZER: Any = None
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


def _load_wav_16k_mono(src: Path, tmp_dir: Path) -> tuple[np.ndarray, int, float]:
    wav = tmp_dir / "audio_16k.wav"
    ffmpeg = _find_ffmpeg()
    if ffmpeg:
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(src), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
            check=True,
        )
        samples, sr = sf.read(str(wav), dtype="float32", always_2d=False)
    else:
        samples, sr = sf.read(str(src), dtype="float32", always_2d=False)
        if getattr(samples, "ndim", 1) > 1:
            samples = samples.mean(axis=1)
    samples = np.asarray(samples, dtype=np.float32)
    dur = len(samples) / float(sr) if sr else 0.0
    return samples, int(sr), round(dur, 3)


def _srt_ts(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


app = FastAPI(title="ModelHub sensevoice-svc")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False, "error": _LOAD_ERROR or "loading"}, status_code=503)


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    model: str = Form(default="sensevoice-small"),
    language: str | None = Form(default=None),
    response_format: str = Form(default="json"),
):
    if not _READY or _RECOGNIZER is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")

    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    data = await file.read()
    with tempfile.TemporaryDirectory(prefix="sensevoice_") as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / f"in{suffix}"
        src.write_bytes(data)
        samples, sr, duration = _load_wav_16k_mono(src, tmp_path)

        stream = _RECOGNIZER.create_stream()
        stream.accept_waveform(sr, samples)
        _RECOGNIZER.decode_stream(stream)
        res = stream.result

    text = (getattr(res, "text", "") or "").strip()
    detected_lang = (getattr(res, "lang", "") or language or "auto").strip("<>| ")
    emotion = (getattr(res, "emotion", "") or "").strip("<>| ")
    event = (getattr(res, "event", "") or "").strip("<>| ")
    segments = [{"start": 0.0, "end": duration, "text": text}] if text else []

    fmt = (response_format or "json").lower()
    if fmt == "text":
        return PlainTextResponse(text)
    if fmt == "srt":
        srt = f"1\n{_srt_ts(0.0)} --> {_srt_ts(duration)}\n{text}\n" if text else ""
        return PlainTextResponse(srt, media_type="text/plain; charset=utf-8")
    if fmt == "verbose_json":
        extra: dict[str, Any] = {}
        if emotion:
            extra["emotion"] = emotion
        if event:
            extra["events"] = [event]
        payload: dict[str, Any] = {
            "text": text,
            "language": detected_lang or "auto",
            "duration": duration,
            "segments": segments,
        }
        if extra:
            payload["extra"] = extra
        return JSONResponse(payload)
    return JSONResponse({"text": text})


def main() -> None:
    global _RECOGNIZER, _READY, _LOAD_ERROR
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9014)
    parser.add_argument("--model-path", required=True)
    parser.add_argument("--num-threads", type=int, default=4)
    args = parser.parse_args()

    model_dir = Path(args.model_path)
    onnx_file = model_dir / "model.int8.onnx"
    if not onnx_file.is_file():
        onnx_file = model_dir / "model.onnx"
    tokens_file = model_dir / "tokens.txt"
    if not onnx_file.is_file() or not tokens_file.is_file():
        raise FileNotFoundError(f"缺少 SenseVoice 模型文件: {model_dir}")

    def _on_sig(_s: int, _f: object) -> None:
        os._exit(0)

    signal.signal(signal.SIGINT, _on_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_sig)

    import sherpa_onnx

    print(f"[sensevoice-svc] Loading {onnx_file}...", flush=True)
    _RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(onnx_file),
        tokens=str(tokens_file),
        num_threads=args.num_threads,
        use_itn=True,
        provider="cpu",
    )
    _READY = True
    print(f"[sensevoice-svc] Ready on http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
