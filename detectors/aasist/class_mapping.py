"""Shared AASIST class-index constants and probability extraction helper.

ClovaAI AASIST outputs 2-class logits where:
- index 0 = spoof (synthetic / deepfake)
- index 1 = bonafide (authentic / human)
"""

from __future__ import annotations

from typing import Tuple

import torch

AASIST_SPOOF_CLASS_IDX = 0
AASIST_BONAFIDE_CLASS_IDX = 1


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def extract_aasist_probabilities(logits: torch.Tensor) -> Tuple[float, float, float]:
    """Extracts `(spoof_prob, bonafide_prob, spoof_logit)` from AASIST output logits."""
    if not isinstance(logits, torch.Tensor):
        raise TypeError(f"Expected torch.Tensor logits, got {type(logits).__name__}")

    if logits.ndim == 2:
        if logits.shape[0] < 1 or logits.shape[1] != 2:
            raise ValueError(f"Expected logits shape (B, 2), got {tuple(logits.shape)}")
        logits_1d = logits[0]
    elif logits.ndim == 1:
        if logits.shape[0] != 2:
            raise ValueError(f"Expected 1D logits of length 2, got {tuple(logits.shape)}")
        logits_1d = logits
    else:
        raise ValueError(f"Expected 1D or 2D logits tensor, got shape {tuple(logits.shape)}")

    probs = torch.softmax(logits_1d.float(), dim=-1)
    spoof_prob = _clamp01(probs[AASIST_SPOOF_CLASS_IDX].item())
    bonafide_prob = _clamp01(probs[AASIST_BONAFIDE_CLASS_IDX].item())
    spoof_logit = float(logits_1d[AASIST_SPOOF_CLASS_IDX].item())
    return spoof_prob, bonafide_prob, spoof_logit

