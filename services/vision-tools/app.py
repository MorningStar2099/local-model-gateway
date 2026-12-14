"""ModelHub vision-tools 共享进程服务（CPU ONNX，离线加载，子模型按需加载 + 15 分钟空闲卸载）。

支持模型：
- anime-face-detect     -> /v1/vision/detect
- anime-person-detect   -> /v1/vision/detect
- insightface-buffalo-l -> /v1/vision/detect, /v1/vision/face/embed
- ccip-caformer         -> /v1/vision/embeddings, /v1/vision/compare
"""
from __future__ import annotations

import argparse
import base64
import gc
import io
import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort
import uvicorn
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import BaseModel

# 强制离线，禁止任何隐式联网下载
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

SUBMODEL_IDLE_TTL_S = 900.0  # 15 分钟

_MODEL_PATHS: dict[str, Path] = {}
_LOCK = threading.RLock()
_LOADED: dict[str, Any] = {}
_LAST_USED: dict[str, float] = {}
_READY = False


def _load_image_rgb(raw: str) -> Image.Image:
    s = (raw or "").strip()
    if not s:
        raise HTTPException(status_code=400, detail="image 不能为空")

    # 本地绝对路径（只读）
    if (len(s) >= 3 and s[1] == ":" and s[2] in ("/", "\\")) or s.startswith("/"):
        p = Path(s)
        if not p.is_file():
            raise HTTPException(status_code=400, detail=f"找不到本地图片文件: {s}")
        with Image.open(p) as im:
            return im.convert("RGB")

    # data URL 或纯 base64
    if s.startswith("data:"):
        _, _, b64 = s.partition(",")
    else:
        b64 = s
    try:
        data = base64.b64decode(b64, validate=False)
        with Image.open(io.BytesIO(data)) as im:
            return im.convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"无法解析图片数据: {exc}")


def _make_ort_session(onnx_path: Path) -> ort.InferenceSession:
    if not onnx_path.is_file():
        raise HTTPException(status_code=500, detail=f"缺少 ONNX 模型文件: {onnx_path}")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, min(4, os.cpu_count() or 4))
    return ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])


def _get_submodel(model_id: str) -> Any:
    with _LOCK:
        _LAST_USED[model_id] = time.time()
        if model_id in _LOADED:
            return _LOADED[model_id]

        mpath = _MODEL_PATHS.get(model_id)
        if not mpath or not mpath.exists():
            raise HTTPException(status_code=404, detail=f"未找到模型 {model_id} 的本地路径: {mpath}")

        print(f"[vision-tools] Lazy-loading {model_id} from {mpath}...", flush=True)
        if model_id in ("anime-face-detect", "anime-person-detect"):
            sess = _make_ort_session(mpath / "model.onnx")
            labels_f = mpath / "labels.json"
            labels = json.loads(labels_f.read_text(encoding="utf-8")) if labels_f.is_file() else ["object"]
            obj = {"session": sess, "labels": labels}
        elif model_id == "ccip-caformer":
            feat_sess = _make_ort_session(mpath / "model_feat.onnx")
            metrics_onnx = mpath / "model_metrics.onnx"
            metrics_sess = _make_ort_session(metrics_onnx) if metrics_onnx.is_file() else None
            metrics_f = mpath / "metrics.json"
            threshold = 0.2132
            if metrics_f.is_file():
                threshold = float(json.loads(metrics_f.read_text(encoding="utf-8")).get("threshold", threshold))
            obj = {"feat": feat_sess, "metrics": metrics_sess, "threshold": threshold}
        elif model_id == "insightface-buffalo-l":
            # buffalo_l 目录结构为 <root>/models/buffalo_l/{det_10g.onnx, w600k_r50.onnx}
            from insightface.app import FaceAnalysis

            root_dir = mpath.parent.parent if mpath.parent.name == "models" else mpath.parent
            fa = FaceAnalysis(
                name="buffalo_l",
                root=str(root_dir),
                allowed_modules=["detection", "recognition"],
                providers=["CPUExecutionProvider"],
            )
            fa.prepare(ctx_id=-1, det_size=(640, 640))
            obj = {"fa": fa}
        else:
            raise HTTPException(status_code=400, detail=f"vision-tools 不支持模型: {model_id}")

        _LOADED[model_id] = obj
        _LAST_USED[model_id] = time.time()
        return obj


def _reaper_loop() -> None:
    while True:
        time.sleep(60)
        now = time.time()
        with _LOCK:
            expired = [k for k, ts in _LAST_USED.items() if k in _LOADED and (now - ts) > SUBMODEL_IDLE_TTL_S]
            for k in expired:
                print(f"[vision-tools] Unloading idle submodel: {k}", flush=True)
                _LOADED.pop(k, None)
            if expired:
                gc.collect()


# ---------- YOLOv8 Anime Detection ----------
def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
        order = order[1:][iou <= iou_thr]
    return keep


def _run_yolo_detect(model_id: str, im: Image.Image, conf_thr: float, iou_thr: float) -> dict[str, Any]:
    bundle = _get_submodel(model_id)
    sess: ort.InferenceSession = bundle["session"]
    labels: list[str] = bundle["labels"]

    orig_w, orig_h = im.size
    inp = sess.get_inputs()[0]
    target_h = inp.shape[2] if isinstance(inp.shape[2], int) else 640
    target_w = inp.shape[3] if isinstance(inp.shape[3], int) else 640

    # Letterbox resize
    scale = min(target_w / orig_w, target_h / orig_h)
    new_w, new_h = int(round(orig_w * scale)), int(round(orig_h * scale))
    pad_w = (target_w - new_w) // 2
    pad_h = (target_h - new_h) // 2

    resized = im.resize((new_w, new_h), Image.Resampling.BILINEAR)
    canvas = Image.new("RGB", (target_w, target_h), (114, 114, 114))
    canvas.paste(resized, (pad_w, pad_h))

    arr = np.asarray(canvas, dtype=np.float32) / 255.0
    arr = np.transpose(arr, (2, 0, 1))[None, ...]  # NCHW

    out = sess.run(None, {inp.name: arr})[0]
    preds = np.squeeze(out, axis=0)
    # YOLOv8 output is usually [4 + num_classes, num_anchors] -> transpose to [num_anchors, 4 + num_classes]
    if preds.ndim == 2 and preds.shape[0] < preds.shape[1]:
        preds = preds.T

    cx, cy, bw, bh = preds[:, 0], preds[:, 1], preds[:, 2], preds[:, 3]
    cls_scores = preds[:, 4:]
    cls_ids = np.argmax(cls_scores, axis=1)
    scores = cls_scores[np.arange(len(cls_ids)), cls_ids]

    mask = scores >= conf_thr
    if not np.any(mask):
        return {"width": orig_w, "height": orig_h, "objects": []}

    cx, cy, bw, bh = cx[mask], cy[mask], bw[mask], bh[mask]
    scores = scores[mask]
    cls_ids = cls_ids[mask]

    x1 = np.clip((cx - bw / 2.0 - pad_w) / scale, 0, orig_w)
    y1 = np.clip((cy - bh / 2.0 - pad_h) / scale, 0, orig_h)
    x2 = np.clip((cx + bw / 2.0 - pad_w) / scale, 0, orig_w)
    y2 = np.clip((cy + bh / 2.0 - pad_h) / scale, 0, orig_h)
    boxes = np.stack([x1, y1, x2, y2], axis=1)

    keep = _nms(boxes, scores, iou_thr)
    objects = []
    for idx in keep:
        cid = int(cls_ids[idx])
        lbl = labels[cid] if cid < len(labels) else str(cid)
        objects.append(
            {
                "label": lbl,
                "score": round(float(scores[idx]), 4),
                "box": [round(float(v), 1) for v in boxes[idx]],
            }
        )
    return {"width": orig_w, "height": orig_h, "objects": objects}


# ---------- CCIP CaFormer ----------
def _ccip_extract(im: Image.Image) -> np.ndarray:
    bundle = _get_submodel("ccip-caformer")
    sess: ort.InferenceSession = bundle["feat"]
    inp = sess.get_inputs()[0]
    h = inp.shape[2] if isinstance(inp.shape[2], int) else 384
    w = inp.shape[3] if isinstance(inp.shape[3], int) else 384

    # CCIP standard preprocessing: resize to (w, h), RGB [0,1], ImageNet mean/std
    resized = im.resize((w, h), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = (arr - mean) / std
    arr = np.transpose(arr, (2, 0, 1))[None, ...]
    feat = sess.run(None, {inp.name: arr})[0]
    vec = np.asarray(feat, dtype=np.float32).reshape(-1)
    return vec


# ---------- FastAPI Routes ----------
app = FastAPI(title="ModelHub vision-tools")


@app.get("/health")
def health() -> JSONResponse:
    if _READY:
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False}, status_code=503)


class DetectReq(BaseModel):
    model: str
    image: str
    conf_threshold: float = 0.25
    iou_threshold: float = 0.7


@app.post("/v1/vision/detect")
def vision_detect(req: DetectReq) -> JSONResponse:
    im = _load_image_rgb(req.image)
    if req.model in ("anime-face-detect", "anime-person-detect"):
        return JSONResponse(_run_yolo_detect(req.model, im, req.conf_threshold, req.iou_threshold))

    if req.model == "insightface-buffalo-l":
        fa = _get_submodel("insightface-buffalo-l")["fa"]
        bgr = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
        faces = fa.get(bgr)
        objects = []
        for f in faces:
            score = float(getattr(f, "det_score", 0.0))
            if score < req.conf_threshold:
                continue
            item: dict[str, Any] = {
                "label": "face",
                "score": round(score, 4),
                "box": [round(float(v), 1) for v in f.bbox.tolist()],
            }
            if getattr(f, "kps", None) is not None:
                item["landmarks"] = [[round(float(x), 1), round(float(y), 1)] for x, y in f.kps.tolist()]
            objects.append(item)
        return JSONResponse({"width": im.width, "height": im.height, "objects": objects})

    raise HTTPException(status_code=400, detail=f"不支持的检测模型: {req.model}")


class FaceEmbedReq(BaseModel):
    model: str = "insightface-buffalo-l"
    image: str


@app.post("/v1/vision/face/embed")
def vision_face_embed(req: FaceEmbedReq) -> JSONResponse:
    im = _load_image_rgb(req.image)
    fa = _get_submodel("insightface-buffalo-l")["fa"]
    bgr = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
    faces = fa.get(bgr)
    out = []
    for f in faces:
        emb = np.asarray(f.normed_embedding, dtype=np.float32)
        norm = float(np.linalg.norm(emb))
        if norm > 0:
            emb = emb / norm
        out.append(
            {
                "box": [round(float(v), 1) for v in f.bbox.tolist()],
                "score": round(float(getattr(f, "det_score", 0.0)), 4),
                "embedding": [float(x) for x in emb.tolist()],
            }
        )
    return JSONResponse({"faces": out})


class VisionEmbedReq(BaseModel):
    model: str = "ccip-caformer"
    images: list[str]


@app.post("/v1/vision/embeddings")
def vision_embeddings(req: VisionEmbedReq) -> JSONResponse:
    if not req.images:
        raise HTTPException(status_code=400, detail="images 不能为空")
    data = []
    dim = 0
    for idx, img_raw in enumerate(req.images):
        vec = _ccip_extract(_load_image_rgb(img_raw))
        dim = len(vec)
        data.append({"index": idx, "embedding": [float(x) for x in vec.tolist()]})
    return JSONResponse({"data": data, "dim": dim})


class VisionCompareReq(BaseModel):
    model: str = "ccip-caformer"
    image_a: str
    image_b: str


@app.post("/v1/vision/compare")
def vision_compare(req: VisionCompareReq) -> JSONResponse:
    va = _ccip_extract(_load_image_rgb(req.image_a))
    vb = _ccip_extract(_load_image_rgb(req.image_b))
    bundle = _get_submodel("ccip-caformer")
    threshold = float(bundle["threshold"])
    metrics_sess: ort.InferenceSession | None = bundle["metrics"]

    if metrics_sess is not None:
        pair = np.stack([va, vb], axis=0).astype(np.float32)
        inp_name = metrics_sess.get_inputs()[0].name
        mat = metrics_sess.run(None, {inp_name: pair})[0]
        diff = float(mat[0, 1])
    else:
        # 余弦距离兜底
        na = va / (np.linalg.norm(va) + 1e-8)
        nb = vb / (np.linalg.norm(vb) + 1e-8)
        diff = float(1.0 - np.dot(na, nb))

    return JSONResponse(
        {
            "difference": round(diff, 4),
            "same_character": bool(diff <= threshold),
            "threshold": round(threshold, 4),
        }
    )


def main() -> None:
    global _READY
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="models.yaml 路径")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9021)
    args = parser.parse_args()

    reg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    for m in reg.get("models") or []:
        if m.get("process") == "vision-tools" and m.get("path"):
            _MODEL_PATHS[m["id"]] = Path(str(m["path"]))

    def _on_sig(_s: int, _f: object) -> None:
        os._exit(0)

    signal.signal(signal.SIGINT, _on_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_sig)

    threading.Thread(target=_reaper_loop, daemon=True).start()
    _READY = True
    print(f"[vision-tools] Ready on http://{args.host}:{args.port} (models={list(_MODEL_PATHS.keys())})", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
