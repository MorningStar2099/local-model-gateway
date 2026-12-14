"""M2 验收脚本：端到端验证 Hub (:8800) 管理接口、安全校验、OpenAI 网关、显存守卫与流式首 token 延迟。"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
HUB_PY = PROJECT_ROOT / "hub" / ".venv" / "Scripts" / "python.exe"
BASE = "http://127.0.0.1:8800"
SWAP_BASE = "http://127.0.0.1:8801"


def main() -> int:
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(
        [str(HUB_PY), "-m", "hub.main"],
        cwd=str(PROJECT_ROOT),
        creationflags=creationflags,
    )
    client = httpx.Client(base_url=BASE, timeout=120.0, trust_env=False)
    swap_client = httpx.Client(base_url=SWAP_BASE, timeout=120.0, trust_env=False)
    created_app_id: str | None = None
    try:
        # 0. Wait for Hub & llama-swap ready
        for _ in range(60):
            try:
                r = client.get("/api/health", timeout=2.0)
                if r.status_code == 200 and r.json().get("ok"):
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("Hub failed to start")

        # 1. Static frontend + /api/overview + /api/models
        r_html = client.get("/")
        assert r_html.status_code == 200 and "ModelHub" in r_html.text
        ov = client.get("/api/overview").json()
        models = client.get("/api/models").json()
        assert len(models) == 15, f"Expected 15 models, got {len(models)}"
        assert ov["gateway"]["online"] is True
        print(f"[1 OVERVIEW/MODELS] GPU={ov['gpu']['name']} {ov['gpu']['used_gb']}/{ov['gpu']['total_gb']}GB, models={len(models)}")

        # 2. Security: Host & Origin CSRF check
        r_bad_host = client.get("/api/health", headers={"Host": "evil.example.com"})
        assert r_bad_host.status_code == 403, f"Expected 403 for bad host, got {r_bad_host.status_code}"
        r_bad_origin = client.post("/api/apps", json={"name": "evil"}, headers={"Origin": "http://evil.example.com"})
        assert r_bad_origin.status_code == 403, f"Expected 403 for cross-origin POST, got {r_bad_origin.status_code}"
        print("[2 SECURITY] Host check=403, Cross-Origin CSRF=403")

        # 3. Start & Stop model via /api/models/{id}/start & /stop
        r = client.post("/api/models/qwen3-0.6b/start")
        assert r.status_code == 200 and r.json()["ok"]
        for _ in range(60):
            ms = client.get("/api/models").json()
            m0 = next(x for x in ms if x["id"] == "qwen3-0.6b")
            if m0["status"] in ("idle", "running"):
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("qwen3-0.6b did not become ready")
        print(f"[3 START] qwen3-0.6b status={m0['status']} vram_gb={m0['vram_gb']}")

        # 4. Create App + Call /v1/chat/completions + Verify stats
        app_resp = client.post("/api/apps", json={"name": "M2验收客户端"}).json()
        created_app_id = app_resp["id"]
        api_key = app_resp["api_key"]
        assert api_key.startswith("mh-")
        headers = {"Authorization": f"Bearer {api_key}"}

        # 4a. Unauthenticated & wrong key -> 401
        r_no_key = client.post("/v1/chat/completions", json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "hi"}]})
        assert r_no_key.status_code == 401 and "error" in r_no_key.json()
        r_bad_key = client.post("/v1/chat/completions", headers={"Authorization": "Bearer mh-bad-key"}, json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "hi"}]})
        assert r_bad_key.status_code == 401
        print("[4a AUTH] Missing key=401, Invalid key=401")

        # 4b. Authenticated call
        r_chat = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "说一个词：你好。/no_think"}], "max_tokens": 16},
        )
        assert r_chat.status_code == 200, r_chat.text
        apps_list = client.get("/api/apps").json()
        my_app = next(a for a in apps_list if a["id"] == created_app_id)
        assert my_app["req_today"] >= 1 and "qwen3-0.6b" in my_app["models"]
        print(f"[4b GATEWAY+STATS] reply={repr(r_chat.json()['choices'][0]['message']['content'][:40])}, req_today={my_app['req_today']}")

        # 5. Streaming TTFT overhead: Hub (:8800) vs direct llama-swap (:8801)
        def measure_ttft(cl: httpx.Client, extra_headers: dict[str, str]) -> float:
            t0 = time.perf_counter()
            ttft: float | None = None
            with cl.stream(
                "POST",
                "/v1/chat/completions",
                headers=extra_headers,
                json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "数123。/no_think"}], "max_tokens": 16, "stream": True},
            ) as resp:
                assert resp.status_code == 200
                for line in resp.iter_lines():
                    if ttft is None and line.startswith("data: ") and line != "data: [DONE]":
                        ttft = (time.perf_counter() - t0) * 1000.0
            if ttft is None:
                raise RuntimeError("No stream chunk")
            return ttft

        ttft_direct = measure_ttft(swap_client, {})
        ttft_hub = measure_ttft(client, headers)
        diff_ms = ttft_hub - ttft_direct
        assert diff_ms < 100.0, f"Streaming TTFT overhead too high: {diff_ms:.1f}ms"
        print(f"[5 STREAM TTFT] direct={ttft_direct:.1f}ms, hub={ttft_hub:.1f}ms, overhead={diff_ms:.1f}ms")

        # 6. VRAM guard test (reject policy & evict_lru policy)
        orig_settings = client.get("/api/settings").json()
        # 6a. reject policy: test via temporarily setting vram_policy=reject and adding a dummy 99GB model
        reject_st = dict(orig_settings, vram_policy="reject")
        assert client.put("/api/settings", json=reject_st).status_code == 200
        # Register a temporary 99GB test model
        r_add = client.post(
            "/api/models",
            json={
                "id": "_test-huge-vram",
                "name": "Huge VRAM Test",
                "modality": "llm",
                "device": "gpu",
                "cmd": "cmd /c echo ok",
                "port": 9099,
                "vram_est_gb": 99.0,
            },
        )
        assert r_add.status_code == 200, r_add.text
        r_rej_api = client.post("/api/models/_test-huge-vram/start")
        assert r_rej_api.status_code == 409, f"Expected 409, got {r_rej_api.status_code}: {r_rej_api.text}"
        r_rej_gw = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "_test-huge-vram", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r_rej_gw.status_code == 503 and r_rej_gw.json()["error"]["code"] == "insufficient_vram"
        print(f"[6a VRAM REJECT] /api=409, /v1=503 ({r_rej_api.json()['detail'][:50]}...)")

        # 6b. evict_lru policy: switch back to evict_lru, trigger _test-huge-vram -> should evict idle qwen3-0.6b first!
        assert client.put("/api/settings", json=dict(orig_settings, vram_policy="evict_lru")).status_code == 200
        # Wait 0.5s so qwen3-0.6b has in_flight=0
        r_evict = client.post("/api/models/_test-huge-vram/start")
        # It will still be 409 (since 99GB > 12GB total), BUT qwen3-0.6b MUST have been evicted!
        ms_after = client.get("/api/models").json()
        q0 = next(x for x in ms_after if x["id"] == "qwen3-0.6b")
        assert q0["status"] == "stopped", f"Expected qwen3-0.6b evicted to stopped, got {q0['status']}"
        print("[6b VRAM EVICT_LRU] qwen3-0.6b automatically evicted before 99GB guard check")

        # 7. Stop & cleanup test model + test app
        if created_app_id:
            assert client.delete(f"/api/apps/{created_app_id}").status_code == 200
            r_deleted = client.post("/v1/chat/completions", headers=headers, json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "hi"}]})
            assert r_deleted.status_code == 401
        print("[7 CLEANUP APP] Deleted app key immediately returns 401")

        # Restore original models.yaml (remove _test-huge-vram)
        from hub.config import load_registry, save_registry
        reg = load_registry()
        reg["models"] = [m for m in reg["models"] if m["id"] != "_test-huge-vram"]
        reg["processes"].pop("_test-huge-vram", None)
        save_registry(reg)
        print("[ALL M2 CHECKS PASSED]")
        return 0
    finally:
        client.close()
        swap_client.close()
        try:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        print("[CLEANUP] Hub stopped")


if __name__ == "__main__":
    raise SystemExit(main())
