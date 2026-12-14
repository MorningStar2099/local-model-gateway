"""M5 + CPU 音频（SenseVoice）快速验收脚本。"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HUB_PY = ROOT / "hub" / ".venv" / "Scripts" / "python.exe"
SAMPLE_ZH = Path("samples/sample_zh.wav")


def main() -> int:
    import hub.desktop  # noqa: F401

    print("[M5 DESKTOP] hub.desktop imported OK (pystray + pywebview available)")

    proc = subprocess.Popen(
        [str(HUB_PY), "-m", "hub.main"],
        cwd=str(ROOT),
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )
    client = httpx.Client(base_url="http://127.0.0.1:8800", timeout=120.0, trust_env=False)
    app_id = None
    try:
        for _ in range(60):
            try:
                if client.get("/api/health", timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("Hub failed to start")

        app = client.post("/api/apps", json={"name": "M5验收客户端"}).json()
        app_id = app["id"]
        hdr = {"Authorization": "Bearer " + app["api_key"]}
        zh = SAMPLE_ZH.read_bytes()

        # 1. SenseVoice CPU verbose_json + srt
        r = client.post(
            "/v1/audio/transcriptions",
            headers=hdr,
            files={"file": ("s.wav", zh, "audio/wav")},
            data={"model": "sensevoice-small", "language": "zh", "response_format": "verbose_json"},
        )
        assert r.status_code == 200, r.text
        print("[SENSEVOICE verbose_json]", r.json())

        r_srt = client.post(
            "/v1/audio/transcriptions",
            headers=hdr,
            files={"file": ("s.wav", zh, "audio/wav")},
            data={"model": "sensevoice-small", "language": "zh", "response_format": "srt"},
        )
        assert r_srt.status_code == 200 and "-->" in r_srt.text
        print("[SENSEVOICE srt]", repr(r_srt.text[:100]))

        # 2. M5 process logs API
        r_plog = client.get("/api/logs/process/sensevoice-small")
        assert r_plog.status_code == 200 and "logs" in r_plog.json()
        print("[M5 PROCESS LOGS]", len(r_plog.json()["logs"]), "chars")

        # 3. M5 scan API
        r_scan = client.post("/api/scan")
        assert r_scan.status_code == 200 and "found" in r_scan.json()
        print("[M5 SCAN]", r_scan.json())

        client.post("/api/models/sensevoice-small/stop")
        print("[OK] SenseVoice + M5 checks passed!")
        return 0
    finally:
        if app_id:
            try:
                client.delete(f"/api/apps/{app_id}")
            except Exception:
                pass
        client.close()
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
