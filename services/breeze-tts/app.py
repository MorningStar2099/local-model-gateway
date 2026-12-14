"""ModelHub Breeze-TTS-2 语音合成服务（OpenAI /v1/audio/speech 兼容）。"""
from __future__ import annotations

import argparse
import gc
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

os.environ.setdefault("HF_HUB_OFFLINE", "1")

UPSTREAM_DIR = Path(os.environ.get("BREEZE_UPSTREAM_DIR", "services/breeze-tts/upstream"))
if UPSTREAM_DIR.is_dir() and str(UPSTREAM_DIR) not in sys.path:
    sys.path.insert(0, str(UPSTREAM_DIR))

_TOKENIZER: Any = None
_MODEL: Any = None
_AUDIO_TOKENIZER: Any = None
_RUNTIME: Any = None
_READY = False
_LOAD_ERROR: str | None = None

DEFAULT_VOICES = {"alloy", "echo", "fable", "onyx", "nova", "shimmer", "default", ""}


def _find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for cand in (Path("bin/ffmpeg/bin/ffmpeg.exe"),):
        if cand.is_file():
            return str(cand)
    return None


class SpeechRequest(BaseModel):
    model: str = "breeze-tts-2"
    input: str
    voice: str = "default"
    response_format: str = "wav"
    speed: float = 1.0
    instruction: str | None = None
    ref_audio: str | None = None
    ref_text: str | None = None
    seed: int = 42


app = FastAPI(title="ModelHub breeze-tts")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False, "error": _LOAD_ERROR or "loading"}, status_code=503)


@app.post("/v1/audio/speech")
def speech(req: SpeechRequest) -> Response:
    if not _READY or _RUNTIME is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")
    text = (req.input or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="input 不能为空")

    from breeze_infer.runtime import set_all_seeds
    from breeze_infer.templates import get_template, prepare_inputs, select_template_name

    request_item: dict[str, Any] = {
        "id": "speech-req",
        "text": text,
        "speaker": "S0",
    }
    instr = (req.instruction or "").strip()
    if not instr and req.voice and req.voice.strip().lower() not in DEFAULT_VOICES:
        instr = req.voice.strip()
    if instr:
        request_item["instruction"] = instr
    if req.ref_audio and req.ref_text:
        ref_p = Path(req.ref_audio)
        if not ref_p.is_file():
            raise HTTPException(status_code=400, detail=f"找不到参考音频: {req.ref_audio}")
        request_item["ref_audio_path"] = str(ref_p)
        request_item["ref_text"] = req.ref_text.strip()

    template_name = select_template_name(request_item)
    set_all_seeds(int(req.seed))
    inputs = prepare_inputs(
        _TOKENIZER,
        _AUDIO_TOKENIZER,
        _MODEL,
        [request_item],
        get_template(template_name),
        guidance_scale=1.0,
        guidance_scale_ref=None,
        guidance_scale_ins=None,
    )

    chunks = []
    for chunk in _RUNTIME.iter_audio_chunks(inputs, request_id="speech-req", seed=int(req.seed)):
        chunks.append(np.asarray(chunk.audio, dtype=np.float32))
    audio = np.concatenate(chunks, axis=0) if chunks else np.zeros((1600,), dtype=np.float32)
    sr = int(_RUNTIME.sample_rate)

    fmt = (req.response_format or "wav").lower()
    if fmt == "mp3":
        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            raise HTTPException(status_code=500, detail="输出 mp3 需要 ffmpeg")
        with tempfile.TemporaryDirectory(prefix="breeze_mp3_") as tmp:
            wav_p = Path(tmp) / "out.wav"
            mp3_p = Path(tmp) / "out.mp3"
            sf.write(str(wav_p), audio, sr, subtype="PCM_16")
            subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(wav_p), str(mp3_p)], check=True)
            return Response(content=mp3_p.read_bytes(), media_type="audio/mpeg")

    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return Response(content=buf.getvalue(), media_type="audio/wav")


def main() -> None:
    global _TOKENIZER, _MODEL, _AUDIO_TOKENIZER, _RUNTIME, _READY, _LOAD_ERROR
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9015)
    parser.add_argument("--model-path", required=True)
    args = parser.parse_args()

    model_path = Path(args.model_path)
    if not model_path.exists():
        raise FileNotFoundError(f"模型路径不存在: {model_path}")

    import torch
    from breeze_infer.runtime import load_runtime, resolve_device, update_generation_config_for_breeze
    from models.fast_streaming import FastBreezeStreamingRuntime, FastStreamingConfig

    def _cleanup_exit(_s: int, _f: object) -> None:
        global _MODEL, _RUNTIME
        _RUNTIME = None
        _MODEL = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        os._exit(0)

    signal.signal(signal.SIGINT, _cleanup_exit)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _cleanup_exit)

    print(f"[breeze-tts] Loading {model_path} (eager mode)...", flush=True)
    _TOKENIZER, _MODEL, _AUDIO_TOKENIZER = load_runtime(
        model_path,
        device=resolve_device(),
        attn_implementation="eager",
    )
    update_generation_config_for_breeze(_MODEL)
    cfg = FastStreamingConfig(
        max_new_tokens=1500,
        max_seq_len=2048,
        fast_all=False,
        repetition_penalty=1.1,
    )
    _RUNTIME = FastBreezeStreamingRuntime(_MODEL, _AUDIO_TOKENIZER, cfg, tokenizer=_TOKENIZER)
    _READY = True
    print(f"[breeze-tts] Ready on http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
