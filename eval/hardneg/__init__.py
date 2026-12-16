"""Hard-negative fine-tuning dataset curation and leakage auditing (Month 4 Task 7)."""

from eval.hardneg.config import (
    DEFAULT_CONFIG_PATH,
    MissingRawDataError,
    REPO_ROOT,
    check_raw_sources_status,
    load_hardneg_config,
    resolve_path,
)
from eval.hardneg.eval_index import (
    ModalityEvalIndex,
    ProtectedEvalIndex,
    build_protected_eval_index,
)
from eval.hardneg.leakage import (
    audit_modality_pool,
    check_candidate_against_eval,
    group_train_val_split,
)
from eval.hardneg.report import render_split_notes, write_audit_artifacts

_LAZY_EXPORTS = {
    "curate_image_pool": "eval.hardneg.image_curator",
    "curate_text_pool": "eval.hardneg.text_curator",
    "curate_video_pool": "eval.hardneg.video_curator",
}


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        import importlib

        mod = importlib.import_module(_LAZY_EXPORTS[name])
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "MissingRawDataError",
    "REPO_ROOT",
    "ModalityEvalIndex",
    "ProtectedEvalIndex",
    "audit_modality_pool",
    "build_protected_eval_index",
    "check_candidate_against_eval",
    "check_raw_sources_status",
    "curate_image_pool",
    "curate_text_pool",
    "curate_video_pool",
    "group_train_val_split",
    "load_hardneg_config",
    "render_split_notes",
    "resolve_path",
    "write_audit_artifacts",
]

