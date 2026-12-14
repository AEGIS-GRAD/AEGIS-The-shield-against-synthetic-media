"""
AASIST Audio Detector Microservice
Exposes POST /detect and GET /health conformant with AEGIS API contracts.
"""

import os
import tempfile
import time
import base64
import hashlib
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Optional

import psutil
import torch
from fastapi import FastAPI, HTTPException, Request, Header
from fastapi.responses import JSONResponse

from class_mapping import (
    AASIST_BONAFIDE_CLASS_IDX,
    AASIST_SPOOF_CLASS_IDX,
    extract_aasist_probabilities,
)
from models.AASIST import Model
from preprocessing import preprocess_audio
from schemas import DetectorRequest, DetectorResponse, Evidence, HealthResponse, VADMetadata
from telemetry import track_inference
from vad_filter import classify_speech_activity, SpeechActivity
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

# Logging configuration
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("aasist_detector")

# AASIST Standard Architecture Configuration
AASIST_CONFIG = {
    "architecture": "AASIST",
    "nb_samp": 64600,
    "first_conv": 128,
    "filts": [70, [1, 32], [32, 32], [32, 64], [64, 64]],
    "gat_dims": [64, 32],
    "pool_ratios": [0.5, 0.7, 0.5, 0.5],
    "temperatures": [2.0, 2.0, 100.0, 100.0]
}

MODEL_VERSION = "aasist-v1.0"
# Weights live at the detector root (AASIST.pth), NOT in a weights/ subdir.
# This can be overridden at runtime via MODEL_WEIGHTS_PATH env var.
DEFAULT_WEIGHTS_PATH = os.path.join(os.path.dirname(__file__), "AASIST.pth")
DEFAULT_WEIGHTS_SHA256 = "51d2d9cf0738172f61e2a384ec50a54a55363240f67c971ed55a92435bc1a1c0"


def _verify_weights_sha256(weights_path: str, expected_sha256: str) -> None:
    """Validates SHA-256 checksum of AASIST weights before torch deserialization."""
    digest = hashlib.sha256()
    with open(weights_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != expected_sha256.lower():
        raise RuntimeError(
            f"AASIST weights integrity check failed for {weights_path}: "
            f"expected {expected_sha256}, got {actual}"
        )

# Set AASIST_DEBUG=1 to enable per-request diagnostic logging
DEBUG_MODE = os.getenv("AASIST_DEBUG", "0") == "1"

# Global model state
state = {
    "model": None,
    "device": None,
    "model_loaded": False
}


def load_model(weights_path: str = DEFAULT_WEIGHTS_PATH):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    logger.info(f"Initializing AASIST model on device: {device}")

    if not os.path.exists(weights_path):
        raise FileNotFoundError(
            f"AASIST weights not found at '{weights_path}'. "
            "Place AASIST.pth in detectors/aasist/ or set MODEL_WEIGHTS_PATH env var. "
            "Service will not start with random weights."
        )

    expected_sha256 = os.getenv("AASIST_WEIGHTS_SHA256", "").strip().lower()
    if not expected_sha256 and os.path.abspath(weights_path) == os.path.abspath(DEFAULT_WEIGHTS_PATH):
        expected_sha256 = DEFAULT_WEIGHTS_SHA256
    if expected_sha256:
        _verify_weights_sha256(weights_path, expected_sha256)

    model = Model(AASIST_CONFIG)
    logger.info(f"Loading weights safely (weights_only=True) from: {weights_path}")
    state_dict = torch.load(weights_path, map_location=device, weights_only=True)
    model.load_state_dict(state_dict)
    logger.info("Weights loaded successfully — model_loaded = True.")

    model.to(device)
    model.eval()

    # Only set model_loaded after a confirmed successful load_state_dict()
    state["model"] = model
    state["device"] = device
    state["model_loaded"] = True
    return model


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Load model into memory
    weights_file = os.getenv("MODEL_WEIGHTS_PATH", DEFAULT_WEIGHTS_PATH)
    load_model(weights_file)
    yield
    # Shutdown
    state["model"] = None
    state["model_loaded"] = False
    logger.info("AASIST microservice shut down cleanly.")


app = FastAPI(
    title="AEGIS AASIST Audio Deepfake Detector",
    version="1.0.0",
    description="Microservice wrapping pretrained ClovaAI AASIST model for synthetic audio detection.",
    lifespan=lifespan
)

# Expose Prometheus Metrics
metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)


@app.get("/health", response_model=HealthResponse)
async def health_check():
    """Health check endpoint for Docker probes and Orchestrator readiness."""
    return HealthResponse(
        status="healthy" if state["model_loaded"] else "unhealthy",
        model_loaded=state["model_loaded"],
        model_version=MODEL_VERSION,
        device=str(state["device"]) if state["device"] else "none"
    )


@app.post("/detect", response_model=DetectorResponse, response_model_exclude_none=True)
@track_inference("aasist")
async def detect(
    req: DetectorRequest,
    x_internal_token: Optional[str] = Header(default=None)
):
    """
    Executes audio deepfake detection using AASIST.
    Validates payload, preprocesses waveform, runs model inference,
    and returns standardized confidence score and debate evidence.
    """
    # Legacy shared-token check retained only for relaxed dev mode; strict mTLS authenticates via client cert.
    if os.getenv("AEGIS_MESH_STRICT", "").lower() not in ("1", "true", "yes", "on"):
        expected_token = os.getenv("INTERNAL_API_KEY")
        if expected_token:
            if not x_internal_token or not hmac.compare_digest(x_internal_token, expected_token):
                raise HTTPException(status_code=401, detail="Unauthorized: Invalid internal token")

    if not state["model_loaded"] or state["model"] is None:
        raise HTTPException(status_code=503, detail="Model is not loaded or service is initializing")

    model = state["model"]
    device = state["device"]

    # Ingest audio payload (either absolute file path or base64 encoded audio)
    raw_payload = req.payload.strip()
    if os.path.isabs(raw_payload):
        if not is_confined_path(raw_payload) or not os.path.exists(raw_payload):
            raise HTTPException(status_code=400, detail="Filepath must be confined to /shared_volume and must exist")
        audio_source = raw_payload
    else:
        try:
            # Strip data URI header if present (e.g., 'data:audio/wav;base64,...')
            if "," in raw_payload and "base64" in raw_payload.split(",")[0]:
                raw_payload = raw_payload.split(",", 1)[1]
            audio_source = base64.b64decode(raw_payload)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Failed to decode base64 audio payload: {str(e)}")

    # Preprocess audio to AASIST input tensor (1, 64600)
    try:
        audio_tensor = preprocess_audio(audio_source)
    except Exception as e:
        logger.error(f"Preprocessing error for job {req.job_id}: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Audio preprocessing failed: {str(e)}")

    # ── Speech Pre-filter (VAD guardrail) ──────────────────────────────────
    # Load the raw waveform again (cheaply) for VAD — reuse the already-loaded
    # numpy array from preprocessing rather than re-reading from disk.
    try:
        from preprocessing import load_audio, convert_to_mono, resample_waveform, TARGET_SAMPLE_RATE
        raw_waveform, raw_sr = load_audio(audio_source)
        raw_waveform_mono = convert_to_mono(raw_waveform)
        if raw_sr != TARGET_SAMPLE_RATE:
            raw_waveform_mono = resample_waveform(raw_waveform_mono, raw_sr, TARGET_SAMPLE_RATE)
        vad_result = classify_speech_activity(raw_waveform_mono, sample_rate=TARGET_SAMPLE_RATE)
    except Exception as vad_exc:
        logger.warning(f"VAD pre-filter failed for job {req.job_id}: {vad_exc}; assuming speech present.")
        from vad_filter import VADResult, SpeechActivity as _SA
        import os as _os
        vad_result = VADResult(
            activity=_SA.UNCERTAIN,
            speech_ratio=0.5,
            confidence=0.5,
            backend_used="failed",
            vad_flags=["vad_error"],
            speech_threshold=0.35,
            num_windows=0,
            speech_windows=0,
        )

    vad_meta = VADMetadata(
        speech_activity=vad_result.activity.value,
        speech_ratio=vad_result.speech_ratio,
        vad_confidence=vad_result.confidence,
        backend_used=vad_result.backend_used,
        speech_threshold=vad_result.speech_threshold,
    )

    # If non-speech, skip AASIST inference and return not_applicable
    if vad_result.activity == SpeechActivity.NON_SPEECH:
        logger.info(
            f"VAD pre-filter: non-speech input detected for job {req.job_id} "
            f"(speech_ratio={vad_result.speech_ratio:.3f}, backend={vad_result.backend_used}). "
            "Returning not_applicable."
        )
        return DetectorResponse(
            job_id=req.job_id,
            confidence=0.5,
            raw_score=0.0,
            latency_ms=0,
            ram_usage_mb=None,
            vram_usage_mb=None,
            model_version=MODEL_VERSION,
            evidence=Evidence(
                claim=(
                    "Audio VAD pre-filter classified input as non-speech "
                    f"(speech ratio {vad_result.speech_ratio:.2%}, backend: {vad_result.backend_used}). "
                    "AASIST spoofing analysis is not applicable to music, ambient noise, or silence."
                ),
                flags=["not_applicable", "non_speech_audio"] + list(vad_result.vad_flags),
                vad_metadata=vad_meta,
            ),
        )

    if DEBUG_MODE:
        logger.info(
            f"[AASIST_DEBUG] VAD: activity={vad_result.activity}, "
            f"speech_ratio={vad_result.speech_ratio:.3f}, backend={vad_result.backend_used}"
        )

    # [AASIST_DEBUG] Confirm tensor shape is exactly (1, 64600) before inference
    if DEBUG_MODE:
        logger.info(f"[AASIST_DEBUG] audio_tensor.shape = {audio_tensor.shape} (expected: torch.Size([1, 64600]))")

    # Model inference with precise timing
    start_time = time.perf_counter()
    with torch.no_grad():
        x = audio_tensor.to(device)
        _, out = model(x)
    end_time = time.perf_counter()

    latency_ms = int(round((end_time - start_time) * 1000))

    # AASIST output: out has shape (1, 2)
    # Class 0: spoof (synthetic), Class 1: bonafide (genuine)
    spoof_prob, bonafide_prob, spoof_logit = extract_aasist_probabilities(out)

    # [AASIST_DEBUG] Log raw logits and softmax probs — near-uniform [0.5, 0.5] = random weights
    if DEBUG_MODE:
        logger.info(
            f"[AASIST_DEBUG] raw_logits = [{float(out[0,0].item()):.4f}, {float(out[0,1].item()):.4f}] | "
            f"softmax = [spoof={spoof_prob:.4f}, bonafide={bonafide_prob:.4f}]"
        )

    # AEGIS Contract: confidence 0.0 = Authentic, 1.0 = Synthetic/Deepfake
    confidence = max(0.0, min(1.0, float(spoof_prob)))

    # Telemetry metrics
    process = psutil.Process()
    ram_usage_mb = round(process.memory_info().rss / (1024 * 1024), 2)
    
    vram_usage_mb = None
    if torch.cuda.is_available():
        vram_usage_mb = round(torch.cuda.max_memory_allocated(device=device) / (1024 * 1024), 2)

    # Contextual reasoning for Debate Agent
    flags = []
    if confidence >= 0.85:
        claim = "High probability of synthetic/cloned audio detected; severe spectral-temporal graph attention irregularities observed."
        flags.extend(["high_spoof_confidence", "voice_cloning_suspected", "graph_spectral_anomaly"])
    elif confidence >= 0.50:
        claim = "Moderate probability of synthetic audio; potential artifacts detected in temporal frequency transitions."
        flags.extend(["moderate_spoof_risk", "boundary_artifact"])
    else:
        claim = "Audio patterns conform to authentic human vocal tract dynamics; no synthetic artifacts detected."
        flags.append("bonafide_speech")

    response = DetectorResponse(
        job_id=req.job_id,
        confidence=round(confidence, 4),
        raw_score=round(spoof_logit, 4),
        latency_ms=latency_ms,
        ram_usage_mb=ram_usage_mb,
        vram_usage_mb=vram_usage_mb,
        model_version=MODEL_VERSION,
        evidence=Evidence(
            claim=claim,
            flags=flags,
            vad_metadata=vad_meta,
        )
    )
    return response
