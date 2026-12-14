"""M4 视觉服务 vision-tools 验收脚本（经由 Hub :8800 网关端到端测试）。

测试项：
1. anime-face-detect & anime-person-detect：检测框位置正确，并保存画框预览图到 data/m4_detect_preview.png
2. ccip-caformer：同角色（东方月初两张图）差异度 < 不同角色（东方月初 vs 涂山红红）
3. insightface-buffalo-l：/v1/vision/detect 与 /v1/vision/face/embed 接口可用
4. 共享进程行为：4 个模型共用 vision-tools 进程，停止任意 1 个后全部 4 个变为 stopped
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import httpx
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HUB_PY = PROJECT_ROOT / "hub" / ".venv" / "Scripts" / "python.exe"
BASE = "http://127.0.0.1:8800"

CHAR_A1 = "samples/CHAR_A1.png"
CHAR_A2 = "samples/CHAR_A2.png"
CHAR_B1 = "samples/CHAR_B1.png"
PREVIEW_OUT = PROJECT_ROOT / "data" / "m4_detect_preview.png"


def main() -> int:
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(
        [str(HUB_PY), "-m", "hub.main"],
        cwd=str(PROJECT_ROOT),
        creationflags=creationflags,
    )
    client = httpx.Client(base_url=BASE, timeout=180.0, trust_env=False)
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

        app_info = client.post("/api/apps", json={"name": "M4视觉验收"}).json()
        app_id = app_info["id"]
        headers = {"Authorization": f"Bearer {app_info['api_key']}"}

        # 1. Anime face & person detection
        r_face = client.post(
            "/v1/vision/detect",
            headers=headers,
            json={"model": "anime-face-detect", "image": CHAR_A1, "conf_threshold": 0.25},
        )
        assert r_face.status_code == 200, f"anime-face-detect failed: {r_face.status_code} {r_face.text}"
        face_j = r_face.json()
        print(f"[1a ANIME-FACE] size={face_j['width']}x{face_j['height']} objects={face_j['objects']}")

        r_person = client.post(
            "/v1/vision/detect",
            headers=headers,
            json={"model": "anime-person-detect", "image": CHAR_A1, "conf_threshold": 0.25},
        )
        assert r_person.status_code == 200, f"anime-person-detect failed: {r_person.status_code} {r_person.text}"
        person_j = r_person.json()
        print(f"[1b ANIME-PERSON] objects={person_j['objects']}")

        # Draw bounding boxes preview
        with Image.open(CHAR_A1) as im:
            vis = im.convert("RGB")
            draw = ImageDraw.Draw(vis)
            for o in person_j.get("objects", []):
                draw.rectangle(o["box"], outline=(47, 126, 216), width=4)
            for o in face_j.get("objects", []):
                draw.rectangle(o["box"], outline=(220, 60, 60), width=4)
            PREVIEW_OUT.parent.mkdir(parents=True, exist_ok=True)
            vis.save(PREVIEW_OUT)
            print(f"[1c PREVIEW SAVED] {PREVIEW_OUT}")

        # 2. CCIP embeddings & compare (same char vs diff char)
        r_emb = client.post(
            "/v1/vision/embeddings",
            headers=headers,
            json={"model": "ccip-caformer", "images": [CHAR_A1, CHAR_A2]},
        )
        assert r_emb.status_code == 200, f"ccip embeddings failed: {r_emb.status_code} {r_emb.text}"
        emb_j = r_emb.json()
        assert len(emb_j["data"]) == 2 and emb_j["dim"] > 0
        print(f"[2a CCIP EMBED] dim={emb_j['dim']} count={len(emb_j['data'])}")

        r_same = client.post(
            "/v1/vision/compare",
            headers=headers,
            json={"model": "ccip-caformer", "image_a": CHAR_A1, "image_b": CHAR_A2},
        )
        assert r_same.status_code == 200, r_same.text
        same_j = r_same.json()

        r_diff = client.post(
            "/v1/vision/compare",
            headers=headers,
            json={"model": "ccip-caformer", "image_a": CHAR_A1, "image_b": CHAR_B1},
        )
        assert r_diff.status_code == 200, r_diff.text
        diff_j = r_diff.json()
        print(f"[2b CCIP COMPARE] same_char={same_j} | diff_char={diff_j}")
        assert same_j["difference"] < diff_j["difference"], f"Expected same < diff: {same_j} vs {diff_j}"

        # 3. InsightFace buffalo_l detect & embed
        r_if_det = client.post(
            "/v1/vision/detect",
            headers=headers,
            json={"model": "insightface-buffalo-l", "image": CHAR_A1, "conf_threshold": 0.25},
        )
        assert r_if_det.status_code == 200, f"insightface detect failed: {r_if_det.status_code} {r_if_det.text}"
        r_if_emb = client.post(
            "/v1/vision/face/embed",
            headers=headers,
            json={"model": "insightface-buffalo-l", "image": CHAR_A1},
        )
        assert r_if_emb.status_code == 200, f"insightface embed failed: {r_if_emb.status_code} {r_if_emb.text}"
        print(f"[3 INSIGHTFACE] detect_objs={len(r_if_det.json()['objects'])}, embed_faces={len(r_if_emb.json()['faces'])}")

        # 4. Shared process verification: stop 1 -> all 4 stopped
        ms_before = client.get("/api/models").json()
        vis_ids = {"ccip-caformer", "insightface-buffalo-l", "anime-face-detect", "anime-person-detect"}
        states_before = {m["id"]: m["status"] for m in ms_before if m["id"] in vis_ids}
        print(f"[4a SHARED BEFORE STOP] {states_before}")
        assert all(s in ("running", "idle") for s in states_before.values())

        assert client.post("/api/models/ccip-caformer/stop").status_code == 200
        time.sleep(1.0)
        ms_after = client.get("/api/models").json()
        states_after = {m["id"]: m["status"] for m in ms_after if m["id"] in vis_ids}
        print(f"[4b SHARED AFTER STOP] {states_after}")
        assert all(s == "stopped" for s in states_after.values())

        print("[ALL M4 CHECKS PASSED]")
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
