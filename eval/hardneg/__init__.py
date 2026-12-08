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
from eval.hardneg.image_curator import curate_image_pool
from eval.hardneg.leakage import (
    audit_modality_pool,
    check_candidate_against_eval,
    group_train_val_split,
)
from eval.hardneg.report import render_split_notes, write_audit_artifacts
from eval.hardneg.text_curator import curate_text_pool
from eval.hardneg.video_curator import curate_video_pool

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

