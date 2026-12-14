"""M1 验收脚本：直接测试 llama-swap (:8801) 与 Qwen3 三件套。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from hub.config import (  # noqa: E402
    load_registry,
    load_settings,
    validate_llama_swap_config,
    write_llama_swap_config,
)
from hub.main import start_llama_swap, stop_process  # noqa: E402


def main() -> int:
    st = load_settings()
    reg = load_registry()
    cfg_path = write_llama_swap_config(reg, st)
    swap_exe = Path(st["llama_swap_path"])
    ok, msg = validate_llama_swap_config(swap_exe, cfg_path)
    assert ok, f"validate failed: {msg}"
    print("[OK] Config validated:", cfg_path)

    port = int(st["llama_swap_port"])
    base = f"http://127.0.0.1:{port}"
    proc = start_llama_swap(swap_exe, cfg_path, port, watch=True)
    try:
        for _ in range(40):
            try:
                r = httpx.get(f"{base}/running", timeout=2.0, trust_env=False)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("llama-swap failed to start")

        client = httpx.Client(base_url=base, timeout=120.0, trust_env=False)

        # 1a. Chat non-stream
        r = client.post(
            "/v1/chat/completions",
            json={
                "model": "qwen3-0.6b",
                "messages": [{"role": "user", "content": "用一句话回复：1+1等于几？/no_think"}],
                "max_tokens": 64,
            },
        )
        assert r.status_code == 200, r.text
        chat_text = r.json()["choices"][0]["message"]["content"]
        print("[1a CHAT]", repr(chat_text[:120]))

        # 1b. Chat stream=true
        chunks: list[str] = []
        with client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "qwen3-0.6b",
                "messages": [{"role": "user", "content": "从1数到5。/no_think"}],
                "max_tokens": 48,
                "stream": True,
            },
        ) as resp:
            assert resp.status_code == 200
            for line in resp.iter_lines():
                if line.startswith("data: ") and line != "data: [DONE]":
                    obj = json.loads(line[6:])
                    delta = obj["choices"][0].get("delta", {})
                    if delta.get("content"):
                        chunks.append(delta["content"])
        joined = "".join(chunks)
        print(f"[1b STREAM] chunks={len(chunks)}, text={repr(joined[:120])}")
        assert len(chunks) > 1, "Expected multiple streamed chunks"

        # 2. Embeddings
        r = client.post(
            "/v1/embeddings",
            json={
                "model": "qwen3-embedding-0.6b",
                "input": "本地模型网关 ModelHub",
            },
        )
        assert r.status_code == 200, r.text
        emb = r.json()["data"][0]["embedding"]
        print(f"[2 EMBEDDINGS] dim={len(emb)}, sample={[round(x, 4) for x in emb[:4]]}")
        assert len(emb) == 1024, f"Expected 1024 dim, got {len(emb)}"

        # 3. Rerank
        r = client.post(
            "/v1/rerank",
            json={
                "model": "qwen3-reranker-0.6b",
                "query": "如何管理本地大模型和显存？",
                "documents": [
                    "今天晚饭吃红烧肉配米饭。",
                    "ModelHub 统一管理本地模型的启停、显存监控和空闲自动卸载。",
                    "太阳系有八大行星，地球是第三颗。",
                ],
                "top_n": 3,
            },
        )
        print(f"[3 RERANK] status={r.status_code} body={r.text[:600]}")

        # 4. Concurrent /running
        r = client.get("/running")
        print(f"[4 RUNNING] {r.text}")
        running_data = r.json()
        running_models = [x["model"] for x in running_data.get("running", [])]
        print(f"[4 RUNNING MODELS] {running_models}")

        # 5. TTL auto-unload test: set qwen3-0.6b ttl=8s via watch-config, trigger & wait
        reg_short = load_registry()
        reg_short["processes"]["qwen3-0.6b"]["ttl_s"] = 8
        write_llama_swap_config(reg_short, st)
        print("[5 TTL] Updated qwen3-0.6b ttl_s=8 via -watch-config, triggering request...")
        time.sleep(1.5)
        r = client.post(
            "/v1/chat/completions",
            json={
                "model": "qwen3-0.6b",
                "messages": [{"role": "user", "content": "hi /no_think"}],
                "max_tokens": 8,
            },
        )
        assert r.status_code == 200, r.text
        print("[5 TTL] Waiting 12s for TTL auto-unload...")
        time.sleep(12)
        r = client.get("/running")
        print(f"[5 TTL AFTER 12s] {r.text}")
        # Restore normal config
        write_llama_swap_config(reg, st)

        return 0
    finally:
        stop_process(proc)
        print("[CLEANUP] llama-swap stopped")


if __name__ == "__main__":
    raise SystemExit(main())
