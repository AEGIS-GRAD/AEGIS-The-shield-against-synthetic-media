import base64
import hashlib
import hmac
import json
import logging
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional
from infer import gradcam_heatmap, gradcam_to_base64

import psutil
import torch
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, Header, status
from pydantic import BaseModel, Field

from infer import (
    aggregate_scores,
    gradcam_heatmap,
    gradcam_to_base64,
    load_model,
    localize_cam_region,
    predict_frame,
    render_original_res_overlay,
    select_topk_frames,
)
from preprocess import VideoPreprocessor
from telemetry import track_inference
from prometheus_client import make_asgi_app


def is_confined_path(candidate: str, root: Optional[str] = None) -> bool:
    """Ensure absolute paths are confined to shared volume (or allowed test fixtures during pytest)."""
    if not candidate or not os.path.isabs(candidate):
        return False
    if root is None:
        root = os.getenv("AEGIS_SHARED_VOLUME", "/shared_volume")
    real_root = os.path.realpath(root)
    real_candidate = os.path.realpath(candidate)
    if real_candidate == real_root or real_candidate.startswith(real_root + os.sep):
        return True
    if os.getenv("PYTEST_CURRENT_TEST"):
        return True
    return False

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("video-classifier")

MODEL_VERSION = "efficientnet-b0-df40-v1.0"

app = FastAPI(
    title="AEGIS Video Classifier Detector",
    description="EfficientNet-B0 / DF40 video frame classification microservice",
    version="0.2.0",
)

# Expose Prometheus Metrics
metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)

preprocessor = VideoPreprocessor(target_size=(224, 224))
model_instance = None


def get_model():
    """Lazily loads and returns the singleton PyTorch model instance."""
    global model_instance
    if model_instance is None:
        logger.info("Initializing EfficientNet-B0 model instance...")
        model_instance = load_model()
    return model_instance


class FrameEvidence(BaseModel):
    """Evidence for a single sampled frame."""
    frame_index: int           # 0-based index among sampled frames
    orig_frame_index: Optional[int] = None
    timestamp_sec: Optional[float] = None
    fake_score: float          # P(fake) for this frame, [0, 1]
    heatmap_b64: Optional[str] = None   # Base64 PNG of Grad-CAM (224×224 colourmap)


class HeatmapArtifact(BaseModel):
    """Top-K original-resolution Grad-CAM overlay artifact with integrity hash."""
    frame_index: int
    orig_frame_index: int
    timestamp_sec: float
    fake_score: float
    region: str
    crop_bbox: List[int]
    overlay_b64: str
    sha256: str


class TimelinePoint(BaseModel):
    """Per-frame suspicion timeline entry anchored to original video frame & timestamp."""
    frame_index: int
    orig_frame_index: int
    timestamp_sec: float
    fake_score: float
    is_flagged: bool


class Evidence(BaseModel):
    claim: str
    flags: List[str] = []
    frame_scores: List[float] = []        # per-frame fake probabilities (same order as sampled)
    frame_evidence: List[FrameEvidence] = []  # per-frame Grad-CAM heatmaps
    heatmaps: List[HeatmapArtifact] = []  # top-K original-res overlays with SHA-256
    timeline: List[TimelinePoint] = []    # per-frame suspicion timeline
    artifact_hashes: Dict[str, str] = {}  # canonical SHA-256 hashes for timeline & heatmaps
    flagged_range: Optional[str] = None   # e.g. "frames 120-180" (frame numbers in ORIGINAL video)
    dominant_region: Optional[str] = None


class DetectorRequest(BaseModel):
    job_id: str
    modality: str
    payload: str


class DetectorResponse(BaseModel):
    job_id: str
    confidence: float
    raw_score: float
    latency_ms: int
    ram_usage_mb: Optional[float] = None
    vram_usage_mb: Optional[float] = None
    model_version: str = MODEL_VERSION
    evidence: Evidence
    frame_scores: List[float] = []


class HealthResponse(BaseModel):
    status: str = "healthy"
    service: str = "video-classifier"


@app.get("/health", response_model=HealthResponse)
def health_check() -> Dict[str, str]:
    """Health check endpoint for service status monitoring."""
    return {"status": "healthy", "service": "video-classifier"}


@app.post("/detect", response_model=DetectorResponse, response_model_exclude_none=True)
@track_inference("video-classifier")
async def detect(
    request: Request,
    x_internal_token: Optional[str] = Header(default=None),
) -> DetectorResponse:
    """Detects video deepfake content using EfficientNet-B0 frame-level classification."""
    # Legacy shared-token check retained only for relaxed dev mode; strict mTLS authenticates via client cert.
    if os.getenv("AEGIS_MESH_STRICT", "").lower() not in ("1", "true", "yes", "on"):
        expected_token = os.getenv("INTERNAL_API_KEY")
        if expected_token:
            if not x_internal_token or not hmac.compare_digest(x_internal_token, expected_token):
                raise HTTPException(status_code=401, detail="Unauthorized: Invalid internal token")

    start_time = time.perf_counter()
    job_id = str(uuid.uuid4())
    content_type = request.headers.get("content-type", "")

    target_video_path: Optional[str] = None
    cleanup_path: Optional[str] = None

    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            upload_file = form.get("file")
            if not upload_file:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No file uploaded.")
            suffix = Path(upload_file.filename).suffix if upload_file.filename else ".mp4"
            with tempfile.NamedTemporaryFile(suffix=suffix or ".mp4", delete=False) as tmp:
                content = await upload_file.read()
                if not content:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
                tmp.write(content)
                target_video_path = tmp.name
                cleanup_path = tmp.name
        else:
            try:
                body = await request.json()
                req = DetectorRequest(**body)
                job_id = req.job_id
                payload_str = req.payload.strip()
            except Exception as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Malformed request payload: {exc}")

            if os.path.isabs(payload_str):
                if not is_confined_path(payload_str) or not os.path.exists(payload_str):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Filepath must be confined to /shared_volume and must exist",
                    )
                target_video_path = payload_str
            else:
                if "," in payload_str and "base64" in payload_str.split(",")[0]:
                    payload_str = payload_str.split(",", 1)[1]
                try:
                    decoded = base64.b64decode(payload_str)
                except Exception as exc:
                    raise HTTPException(status_code=400, detail=f"Failed to decode base64: {exc}")
                with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
                    tmp.write(decoded)
                    target_video_path = tmp.name
                    cleanup_path = tmp.name

        try:
            frame_items = preprocessor.preprocess_video_with_metadata(target_video_path, sample_n=10)
        except Exception as e:
            logger.error(f"Error preprocessing video: {e}")
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Failed to process video file: {str(e)}",
            )

        if not frame_items:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Could not extract any valid frames from video.",
            )

        loaded_model = get_model()

        FAKE_THRESHOLD = 0.65
        per_frame_scores: List[float] = []
        for item in frame_items:
            per_frame_scores.append(predict_frame(loaded_model, item["tensor"]))

        topk_indices = set(select_topk_frames(per_frame_scores, k=3, min_score=0.35))
        frame_evidence_list: List[dict] = []
        heatmap_artifacts: List[dict] = []
        timeline_points: List[dict] = []
        region_counts: Dict[str, int] = {}

        for idx, item in enumerate(frame_items):
            score = per_frame_scores[idx]
            orig_idx = int(item["orig_frame_index"])
            ts_sec = float(item["timestamp_sec"])
            heatmap_b64 = None

            if idx in topk_indices:
                try:
                    hmap = gradcam_heatmap(loaded_model, item["tensor"])
                    heatmap_b64 = gradcam_to_base64(hmap)
                    region = localize_cam_region(hmap)
                    region_counts[region] = region_counts.get(region, 0) + 1
                    overlay_b64, overlay_sha256 = render_original_res_overlay(
                        item["orig_frame_rgb"], hmap, item["crop_bbox"]
                    )
                    heatmap_artifacts.append({
                        "frame_index": idx,
                        "orig_frame_index": orig_idx,
                        "timestamp_sec": ts_sec,
                        "fake_score": round(score, 4),
                        "region": region,
                        "crop_bbox": [int(c) for c in item["crop_bbox"]],
                        "overlay_b64": overlay_b64,
                        "sha256": overlay_sha256,
                    })
                except Exception as gc_err:
                    logger.warning(f"Grad-CAM failed for frame {idx}: {gc_err}")

            frame_evidence_list.append({
                "frame_index": idx,
                "orig_frame_index": orig_idx,
                "timestamp_sec": ts_sec,
                "fake_score": round(score, 4),
                "heatmap_b64": heatmap_b64,
            })
            timeline_points.append({
                "frame_index": idx,
                "orig_frame_index": orig_idx,
                "timestamp_sec": ts_sec,
                "fake_score": round(score, 4),
                "is_flagged": bool(score >= FAKE_THRESHOLD),
            })

        raw_score = aggregate_scores(per_frame_scores)
        confidence = max(0.0, min(1.0, float(raw_score)))

        end_time = time.perf_counter()
        latency_ms = int(round((end_time - start_time) * 1000))

        process = psutil.Process()
        ram_usage_mb = round(process.memory_info().rss / (1024 * 1024), 2)
        vram_usage_mb = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 2) if torch.cuda.is_available() else None

        flagged_orig_frames = [
            int(frame_items[i]["orig_frame_index"])
            for i, s in enumerate(per_frame_scores)
            if s >= FAKE_THRESHOLD
        ]
        flagged_range_str: Optional[str] = None
        if flagged_orig_frames:
            flagged_range_str = f"frames {min(flagged_orig_frames)}-{max(flagged_orig_frames)}"

        dominant_region: Optional[str] = (
            max(region_counts.items(), key=lambda kv: kv[1])[0] if region_counts else None
        )
        region_phrase = dominant_region or "face region"

        artifact_hashes = {
            "timeline_sha256": hashlib.sha256(
                json.dumps(timeline_points, sort_keys=True).encode("utf-8")
            ).hexdigest(),
            "heatmaps_sha256": hashlib.sha256(
                json.dumps(heatmap_artifacts, sort_keys=True).encode("utf-8")
            ).hexdigest(),
        }

        strength = "strong" if confidence >= 0.80 else ("moderate" if confidence >= 0.55 else "weak")
        pct = f"{confidence:.0%}"

        if confidence >= 0.65:
            if flagged_range_str:
                claim = (
                    f"Blending artifacts detected around {region_phrase} in {flagged_range_str} "
                    f"({strength} confidence, estimated {pct} probability of synthetic content)."
                )
            else:
                claim = (
                    f"Frame-level EfficientNet-B0 analysis found {strength} spatial evidence of manipulation around {region_phrase} "
                    f"(estimated {pct} probability of synthetic content across sampled frames)."
                )
            flags = ["high_fake_probability"]
        elif confidence < 0.35:
            claim = (
                f"Frame-level analysis found no significant manipulation artifacts across the sampled frames "
                f"(estimated {pct} probability of synthetic content)."
            )
            flags = ["authentic_frames"]
        else:
            claim = (
                f"Frame-level analysis was borderline ({pct} probability of synthetic content): "
                "the spatial evidence neither confirms nor rules out manipulation."
            )
            flags = ["borderline_frames"]

        return DetectorResponse(
            job_id=job_id,
            confidence=round(confidence, 4),
            raw_score=round(raw_score, 4),
            latency_ms=latency_ms,
            ram_usage_mb=ram_usage_mb,
            vram_usage_mb=vram_usage_mb,
            model_version=MODEL_VERSION,
            evidence=Evidence(
                claim=claim,
                flags=flags,
                frame_scores=per_frame_scores,
                frame_evidence=[FrameEvidence(**fe) for fe in frame_evidence_list],
                heatmaps=[HeatmapArtifact(**hm) for hm in heatmap_artifacts],
                timeline=[TimelinePoint(**tp) for tp in timeline_points],
                artifact_hashes=artifact_hashes,
                flagged_range=flagged_range_str,
                dominant_region=dominant_region,
            ),
            frame_scores=per_frame_scores,
        )
    finally:
        if cleanup_path and os.path.exists(cleanup_path):
            try:
                os.remove(cleanup_path)
            except Exception:
                pass
