"""Configuration loader and fail-closed source checks for Task 7 hard-negative curation."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "eval" / "config" / "data_paths.yaml"


class MissingRawDataError(FileNotFoundError):
    """Raised when required external raw datasets are absent (fail-closed policy)."""


def resolve_path(path_str: str | Path, repo_root: Path = REPO_ROOT) -> Path:
    """Resolve relative paths against repo_root while preserving absolute paths."""
    p = Path(path_str)
    if p.is_absolute():
        return p
    return repo_root / p


def load_hardneg_config(config_path: Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load `hardneg` configuration from data_paths.yaml and merge task4 eval protections."""
    cfg_path = Path(config_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Config file not found: {cfg_path}")

    raw_yaml = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw_yaml, dict) or "hardneg" not in raw_yaml:
        raise ValueError(f"Missing top-level 'hardneg' block in {cfg_path}")

    cfg = copy.deepcopy(raw_yaml["hardneg"])
    for mod in ("video", "image", "text"):
        if mod not in cfg or not isinstance(cfg[mod], dict):
            raise ValueError(f"Missing 'hardneg.{mod}' section in {cfg_path}")

    # Automatically inherit Task 4 held-out generators so they can never leak into fine-tuning.
    task4 = raw_yaml.get("task4") or {}
    t4_img_gens = (task4.get("image") or {}).get("eval_generators") or []
    img_blocked = set(str(g).strip() for g in cfg["image"].get("blocked_eval_generators") or [] if str(g).strip())
    img_blocked.update(str(g).strip() for g in t4_img_gens if str(g).strip())
    cfg["image"]["blocked_eval_generators"] = sorted(img_blocked)

    t4_llm = (task4.get("text") or {}).get("llm_model")
    txt_blocked = set(str(g).strip() for g in cfg["text"].get("blocked_eval_generators") or [] if str(g).strip())
    if t4_llm:
        txt_blocked.add(str(t4_llm).strip())
    cfg["text"]["blocked_eval_generators"] = sorted(txt_blocked)

    return cfg


def check_raw_sources_status(
    cfg: Dict[str, Any],
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Inspect whether configured external raw source paths exist on this host."""
    status: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for modality in ("video", "image", "text"):
        mod_sources = (cfg.get(modality) or {}).get("sources") or {}
        mod_status: Dict[str, Dict[str, Any]] = {}
        for key, raw_val in mod_sources.items():
            if not raw_val:
                mod_status[key] = {"path": "", "exists": False, "state": "UNCONFIGURED"}
                continue
            resolved = resolve_path(str(raw_val), repo_root=repo_root)
            exists = resolved.exists()
            mod_status[key] = {
                "path": str(raw_val),
                "exists": exists,
                "state": "AVAILABLE" if exists else "NOT_MOUNTED_LOCALLY",
            }
        status[modality] = mod_status
    return status

