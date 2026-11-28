"""
rppg streaming service variant.  Run:  uvicorn app.main:app --port 8002
Keeps one StreamingRPPG per session id so several live feeds can be scored at once.
"""
import hmac
import os
import threading, time
from typing import Dict, List, Optional
from fastapi import FastAPI, HTTPException, Header
from pydantic import BaseModel, Field
try:
    from .streaming import StreamingRPPG
except ImportError:
    from streaming import StreamingRPPG

app = FastAPI(title="AEGIS rPPG (streaming)")
_sessions: Dict[str, StreamingRPPG] = {}
_last_seen: Dict[str, float] = {}
_lock = threading.Lock()
SESSION_TTL = 300.0


def _verify_token(x_internal_token: Optional[str] = None):
    if os.getenv("AEGIS_MESH_STRICT", "").lower() not in ("1", "true", "yes", "on"):
        expected = os.getenv("INTERNAL_API_KEY")
        if expected:
            if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
                raise HTTPException(status_code=401, detail="Unauthorized: Invalid internal token")


class Sample(BaseModel):
    t: float = Field(..., description="frame timestamp in seconds")
    rgb: Optional[List[float]] = Field(None, min_length=3, max_length=3,
                                       description="mean R,G,B of the face ROI; omit if no face")


def _get(sid: str, fps: float = 10.0) -> StreamingRPPG:
    with _lock:
        now = time.time()
        for k in [k for k, v in _last_seen.items() if now - v > SESSION_TTL]:
            _sessions.pop(k, None); _last_seen.pop(k, None)
        if sid not in _sessions:
            _sessions[sid] = StreamingRPPG(fps=fps)
        _last_seen[sid] = now
        return _sessions[sid]


@app.get("/health")
def health():
    return {"status": "healthy", "service": "rppg", "mode": "streaming",
            "sessions": len(_sessions)}


@app.post("/stream/{sid}/sample")
def sample(
    sid: str,
    s: Sample,
    fps: float = 10.0,
    x_internal_token: Optional[str] = Header(default=None),
):
    _verify_token(x_internal_token)
    det = _get(sid, fps)
    if s.rgb is None:
        det.notify_no_face(s.t); return det.last.to_dict()
    return det.push(s.t, s.rgb).to_dict()


@app.get("/stream/{sid}/score")
def score(
    sid: str,
    x_internal_token: Optional[str] = Header(default=None),
):
    _verify_token(x_internal_token)
    if sid not in _sessions:
        raise HTTPException(404, "unknown session")
    return _sessions[sid].last.to_dict()


@app.delete("/stream/{sid}")
def reset(
    sid: str,
    x_internal_token: Optional[str] = Header(default=None),
):
    _verify_token(x_internal_token)
    with _lock:
        _sessions.pop(sid, None); _last_seen.pop(sid, None)
    return {"status": "closed"}
