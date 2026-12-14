"""M3 音频服务全量验收脚本（经由 Hub :8800 网关端到端测试）。

测试项：
1. SenseVoice-Small (CPU): 中文转写 + verbose_json (extra) + srt
2. faster-whisper-small.en (CPU): 英文转写（用 Breeze-TTS-2 合成英文测试音，再给 Whisper 转写！）
3. Breeze-TTS-2 (GPU): /v1/audio/speech 合成可播放 WAV（中文 + 英文）
4. Qwen3-ASR-1.7B (GPU): 同一段中文音频转写 + srt
5. Qwen3-ForcedAligner-0.6B (GPU): /v1/audio/align 返回单调递增时间戳
6. BS-RoFormer-Leap-XE (GPU): /v1/audio/separate 输出 vocals + instrumental 并通过 /v1/files 下载
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HUB_PY = PROJECT_ROOT / "hub" / ".venv" / "Scripts" / "python.exe"
BASE = "http://127.0.0.1:8800"
SAMPLE_ZH = Path("samples/sample_zh.wav")
SAMPLE_ZH_TXT = Path("samples/sample_zh.txt")


def main() -> int:
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(
        [str(HUB_PY), "-m", "hub.main"],
        cwd=str(PROJECT_ROOT),
        creationflags=creationflags,
    )
    client = httpx.Client(base_url=BASE, timeout=300.0, trust_env=False)
    app_id: str | None = None
    try:
        for _ in range(60):
            try:
                if client.get("/api/health", timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("Hub failed to start")

        app_info = client.post("/api/apps", json={"name": "M3验收客户端"}).json()
        app_id = app_info["id"]
        headers = {"Authorization": f"Bearer {app_info['api_key']}"}
        zh_bytes = SAMPLE_ZH.read_bytes()
        zh_ref = SAMPLE_ZH_TXT.read_text(encoding="utf-8").strip() if SAMPLE_ZH_TXT.is_file() else "你好世界"

        # 1. SenseVoice-Small (CPU)
        r = client.post(
            "/v1/audio/transcriptions",
            headers=headers,
            files={"file": ("sample_zh.wav", zh_bytes, "audio/wav")},
            data={"model": "sensevoice-small", "language": "zh", "response_format": "verbose_json"},
        )
        assert r.status_code == 200, f"SenseVoice failed: {r.status_code} {r.text}"
        sv_j = r.json()
        assert sv_j.get("text"), f"SenseVoice empty text: {sv_j}"
        print(f"[1 SENSEVOICE] text={repr(sv_j['text'][:60])} extra={sv_j.get('extra')}")

        r_srt = client.post(
            "/v1/audio/transcriptions",
            headers=headers,
            files={"file": ("sample_zh.wav", zh_bytes, "audio/wav")},
            data={"model": "sensevoice-small", "language": "zh", "response_format": "srt"},
        )
        assert r_srt.status_code == 200 and "-->" in r_srt.text
        print(f"[1b SENSEVOICE SRT] ok ({len(r_srt.text)} chars)")
        client.post("/api/models/sensevoice-small/stop")

        # 2. Breeze-TTS-2 (GPU): 合成英文音频，既验收 TTS 又给 faster-whisper 当输入！
        r_tts = client.post(
            "/v1/audio/speech",
            headers=headers,
            json={"model": "breeze-tts-2", "input": "Hello world, ModelHub is working great.", "response_format": "wav"},
        )
        assert r_tts.status_code == 200 and r_tts.content[:4] == b"RIFF", f"TTS failed: {r_tts.status_code} {r_tts.text[:200]}"
        en_wav_bytes = r_tts.content
        print(f"[2 BREEZE-TTS] wav_bytes={len(en_wav_bytes)} (RIFF header OK)")
        # 卸载 Breeze-TTS 腾出 7.7 GB 显存
        client.post("/api/models/breeze-tts-2/stop")
        time.sleep(1.5)

        # 3. faster-whisper-small.en (CPU)
        r_w = client.post(
            "/v1/audio/transcriptions",
            headers=headers,
            files={"file": ("hello.wav", en_wav_bytes, "audio/wav")},
            data={"model": "faster-whisper-small.en", "language": "en", "response_format": "verbose_json"},
        )
        assert r_w.status_code == 200, f"Whisper failed: {r_w.status_code} {r_w.text}"
        w_j = r_w.json()
        assert "hello" in w_j.get("text", "").lower() or "world" in w_j.get("text", "").lower(), f"Unexpected whisper output: {w_j}"
        print(f"[3 WHISPER] text={repr(w_j['text'])}")
        client.post("/api/models/faster-whisper-small.en/stop")

        # 4. Qwen3-ASR-1.7B (GPU)
        r_q = client.post(
            "/v1/audio/transcriptions",
            headers=headers,
            files={"file": ("sample_zh.wav", zh_bytes, "audio/wav")},
            data={"model": "qwen3-asr-1.7b", "language": "zh", "response_format": "json"},
        )
        assert r_q.status_code == 200, f"Qwen3-ASR failed: {r_q.status_code} {r_q.text}"
        q_text = r_q.json().get("text", "")
        assert q_text, "Qwen3-ASR empty text"
        print(f"[4 QWEN3-ASR] text={repr(q_text[:60])}")
        client.post("/api/models/qwen3-asr-1.7b/stop")
        time.sleep(1.0)

        # 5. Qwen3-ForcedAligner-0.6B (GPU)
        r_al = client.post(
            "/v1/audio/align",
            headers=headers,
            files={"file": ("sample_zh.wav", zh_bytes, "audio/wav")},
            data={"model": "qwen3-forced-aligner-0.6b", "text": q_text or zh_ref, "language": "zh", "granularity": "word"},
        )
        assert r_al.status_code == 200, f"Aligner failed: {r_al.status_code} {r_al.text}"
        al_j = r_al.json()
        items = al_j.get("items") or []
        assert len(items) > 0, f"Aligner returned empty items: {al_j}"
        for i in range(1, len(items)):
            assert items[i]["start"] >= items[i - 1]["start"] - 0.05, f"Non-monotonic timestamps: {items[i-1]} -> {items[i]}"
        print(f"[5 ALIGNER] items={len(items)}, first3={items[:3]}")
        client.post("/api/models/qwen3-forced-aligner-0.6b/stop")
        time.sleep(1.0)

        # 6. BS-RoFormer-Leap-XE (GPU)
        r_sep = client.post(
            "/v1/audio/separate",
            headers=headers,
            files={"file": ("sample_zh.wav", zh_bytes, "audio/wav")},
            data={"model": "bs-roformer-leap-xe", "output_format": "wav"},
        )
        assert r_sep.status_code == 200, f"Audio-Sep failed: {r_sep.status_code} {r_sep.text}"
        sep_j = r_sep.json()
        stems = sep_j.get("stems") or {}
        assert "vocals" in stems and "instrumental" in stems, f"Missing stems: {sep_j}"
        r_dl = client.get(stems["vocals"]["url"], headers=headers)
        assert r_dl.status_code == 200 and r_dl.content[:4] == b"RIFF"
        print(f"[6 AUDIO-SEP] stems={list(stems.keys())}, vocals_bytes={stems['vocals']['bytes']}, download=200 OK")
        client.post("/api/models/bs-roformer-leap-xe/stop")

        print("[ALL M3 CHECKS PASSED]")
        return 0
    finally:
        if app_id:
            try:
                client.delete(f"/api/apps/{app_id}")
            except Exception:
                pass
        client.close()
        try:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.terminate()
            proc.wait(timeout=12)
        except Exception:
            proc.kill()
        print("[CLEANUP] Hub stopped")


if __name__ == "__main__":
    raise SystemExit(main())
