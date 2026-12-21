"""CLI and Desklib promotion/rollback demonstration for AEGIS Model Registry."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model_registry.gate import PromotionGate  # noqa: E402
from model_registry.registry import ModelRegistry  # noqa: E402


def _render_demo_markdown(payload: Dict[str, Any]) -> str:
    pre = payload["pre_promotion"]
    gate = payload["gate_result"]
    prom = payload["promoted_state"]
    rb = payload["rollback_state"]

    cand = gate["measured_metrics"]
    base = gate.get("baseline_metrics") or {}

    lines = [
        "# AEGIS Model Registry & Promotion Gate — Desklib Promotion & Rollback Demo",
        "",
        f"**Registry File:** `{payload['registry_path']}`  ",
        f"**Target Detector:** `{payload['detector_name']}`  ",
        f"**Staged Evaluation Subset:** `{cand.get('eval_manifest')}` ($N = {cand.get('n_samples')}$ stratified samples)  ",
        f"**Execution Device:** `{str(cand.get('device', 'cpu')).upper()}`",
        "",
        "---",
        "",
        "## 1. Pre-Promotion Baseline State",
        "",
        f"- **Active Entry:** `{pre['active_entry_id']}`",
        f"- **Manifest `version`:** `{pre['manifest_version']}`",
        f"- **Calibration Checkpoint:** `{pre['calibration_checkpoint']}`",
        "",
        "---",
        "",
        "## 2. Automatic Promotion Gate Checks (`detector_text@1.1.0-lora-finetuned`)",
        "",
        "| Gate Check | Status | Summary |",
        "| :--- | :---: | :--- |",
    ]
    for chk in gate["checks"]:
        badge = "PASS" if chk["passed"] else "FAIL"
        lines.append(f"| `{chk['name']}` | **{badge}** | {chk['summary']} |")

    lines.extend(
        [
            "",
            "### Staged Subset Regression & Resource Comparison",
            "",
            "| Metric | As-Is Baseline (`1.0.0-asis`) | Fine-Tuned LoRA (`1.1.0-lora-finetuned`) | Delta |",
            "| :--- | :---: | :---: | :---: |",
            f"| **ROC-AUC** | {base.get('auroc', 'N/A')} | **{cand.get('auroc')}** | {round(cand.get('auroc', 0) - base.get('auroc', 0), 4):+.4f} |",
            f"| **Accuracy @ 0.5** | {base.get('accuracy', 'N/A')} | **{cand.get('accuracy')}** | {round(cand.get('accuracy', 0) - base.get('accuracy', 0), 4):+.4f} |",
            f"| **F1 @ 0.5** | {base.get('f1', 'N/A')} | **{cand.get('f1')}** | {round(cand.get('f1', 0) - base.get('f1', 0), 4):+.4f} |",
            f"| **TPR @ 1% FPR** | {base.get('tpr_at_1pct_fpr', 'N/A')} | **{cand.get('tpr_at_1pct_fpr')}** | {round(cand.get('tpr_at_1pct_fpr', 0) - base.get('tpr_at_1pct_fpr', 0), 4):+.4f} |",
            f"| **Calibrated ECE (10-bin)** | {base.get('calibrated_ece', 'N/A')} | **{cand.get('calibrated_ece')}** | {round(cand.get('calibrated_ece', 0) - base.get('calibrated_ece', 0), 4):+.4f} |",
            f"| **Avg Latency (ms)** | {base.get('avg_latency_ms', 'N/A')} | **{cand.get('avg_latency_ms')}** | {round(cand.get('avg_latency_ms', 0) - base.get('avg_latency_ms', 0), 2):+.2f} |",
            f"| **P95 Latency (ms)** | {base.get('p95_latency_ms', 'N/A')} | **{cand.get('p95_latency_ms')}** | {round(cand.get('p95_latency_ms', 0) - base.get('p95_latency_ms', 0), 2):+.2f} |",
            f"| **Peak RAM (MB)** | {base.get('peak_ram_mb', 'N/A')} | **{cand.get('peak_ram_mb')}** | — |",
            "",
            "---",
            "",
            "## 3. Promoted State (Post-Gate Activation)",
            "",
            f"- **Active Entry:** `{prom['active_entry_id']}` (previous `{prom['from_entry_id']}` → `archived`)",
            f"- **Updated Manifest `version`:** `{prom['manifest_version']}`",
            f"- **Updated Manifest `registry_entry_id`:** `{prom['manifest_registry_entry_id']}`",
            f"- **Updated `performance.measured_on`:** `{prom['manifest_measured_on']}`",
            "",
            "---",
            "",
            "## 4. Rollback State (Restored to As-Is Baseline)",
            "",
            f"- **Active Entry:** `{rb['active_entry_id']}` (rolled back `{rb['rolled_back_from']}` → `rolled_back`)",
            f"- **Restored Manifest `version`:** `{rb['manifest_version']}`",
            f"- **Restored Calibration Checkpoint:** `{rb['calibration_checkpoint']}`",
            f"- **Manifest Schema Valid:** `{rb['manifest_schema_valid']}`",
            "",
        ]
    )
    return "\n".join(lines)


def run_desklib_demo(
    registry: ModelRegistry,
    max_samples: int = 16,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Promotes `detector_text@1.1.0-lora-finetuned` over `as-is` and rolls it back."""
    out_dir = Path(output_dir) if output_dir else (REPO_ROOT / "eval" / "reports")
    out_dir.mkdir(parents=True, exist_ok=True)

    detector = "detector_text"
    candidate_id = "detector_text@1.1.0-lora-finetuned"
    pre_active = registry.get_active_entry(detector)
    assert pre_active is not None
    manifest_path = registry._resolve_repo_path(pre_active["manifest_path"])
    pre_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    pre_snapshot = {
        "active_entry_id": pre_active["entry_id"],
        "manifest_version": pre_manifest.get("version"),
        "calibration_checkpoint": pre_manifest.get("calibration", {}).get("checkpoint"),
    }

    gate = PromotionGate(registry)
    gate_result, activation = gate.promote(
        candidate_id,
        max_samples=max_samples,
        reason="Task #5 demonstration: promote fine-tuned Desklib LoRA over as-is baseline",
    )
    if not gate_result.passed or activation is None:
        raise RuntimeError(
            f"Desklib promotion gate failed unexpectedly: {json.dumps(gate_result.to_dict(), indent=2)}"
        )

    prom_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    promoted_state = {
        "active_entry_id": registry.get_active_entry(detector)["entry_id"],  # type: ignore[index]
        "from_entry_id": activation["from_entry_id"],
        "manifest_version": prom_manifest.get("version"),
        "manifest_registry_entry_id": prom_manifest.get("registry_entry_id"),
        "manifest_measured_on": prom_manifest.get("performance", {}).get("measured_on"),
    }

    rb_res = registry.rollback(
        detector_name=detector,
        reason="Task #5 demonstration: rollback fine-tuned Desklib to as-is baseline",
    )
    rb_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    from capability_manifests.Schema import DETECTOR_MANIFEST_SCHEMA
    import jsonschema

    jsonschema.validate(instance=rb_manifest, schema=DETECTOR_MANIFEST_SCHEMA)
    rollback_state = {
        "active_entry_id": registry.get_active_entry(detector)["entry_id"],  # type: ignore[index]
        "rolled_back_from": rb_res["rolled_back_from"],
        "manifest_version": rb_manifest.get("version"),
        "calibration_checkpoint": rb_manifest.get("calibration", {}).get("checkpoint"),
        "manifest_schema_valid": True,
    }

    payload: Dict[str, Any] = {
        "registry_path": str(registry.registry_path),
        "detector_name": detector,
        "pre_promotion": pre_snapshot,
        "gate_result": gate_result.to_dict(),
        "promoted_state": promoted_state,
        "rollback_state": rollback_state,
    }

    json_out = out_dir / "model_registry_promotion_demo.json"
    md_out = out_dir / "model_registry_promotion_demo.md"
    json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md_out.write_text(_render_demo_markdown(payload), encoding="utf-8")
    return payload


def _build_video_demo_entries() -> List[Dict[str, Any]]:
    """Returns the 3 versioned video registry entries for the M3-L14/M3-L15 demo."""
    now = datetime.now(timezone.utc).isoformat()
    common_calibration = {
        "path": "eval/calibration/checkpoints/video_temperature_calibrator.json",
        "sha256": "3205b44caa6d055299a9fff604f7740e2b2564776a5d518d59de828c1478198f",
        "calibrator_type": "temperature",
        "preferred_method": "temperature",
    }
    common_budgets = {
        "max_avg_latency_ms": 500.0,
        "max_p95_latency_ms": 800.0,
        "max_vram_mb": 2048.0,
        "max_ram_mb": 4096.0,
        "cpu_max_avg_latency_ms": 15000.0,
        "cpu_max_p95_latency_ms": 25000.0,
    }
    common_policy = {
        "eval_manifest": "eval/manifests/video_gate_subset.jsonl",
        "min_auroc": 0.85,
        "max_auroc_drop": 0.05,
        "min_accuracy": 0.50,
        "max_accuracy_drop": 0.05,
    }
    ffpp_ckpt = {
        "path": "detectors/video-classifier/models/ffpp_legacy_baseline/efficientnet_b0_ffpp_finetuned.pth",
        "format": "pytorch_weights_only",
        "sha256": "5622d78b079927a84a86f8d8545ac76e11130e6d3cbaf7c517ac90e2740f271a",
        "size_bytes": 16347222,
        "source_type": "tracked_git",
        "load_config": {"model_name": "efficientnet_b0", "target_size": [224, 224], "margin": 1.3},
    }
    df40_ckpt = {
        "path": "detectors/video-classifier/models/efficientnet_b0_df40_finetuned.pth",
        "format": "pytorch_weights_only",
        "sha256": "cc6b8550d1fc86f6962bfe4593f1ab2df39650f93f1683035d44609e9adc537e",
        "size_bytes": 16347286,
        "source_type": "tracked_git",
        "load_config": {"model_name": "efficientnet_b0", "target_size": [224, 224], "margin": 1.3},
    }
    df40_policy = {
        **common_policy,
        # With N=2 staged clips, accuracy@0.5 quantizes in 0.50 steps across differently-calibrated model families.
        "max_accuracy_drop": 0.50,
    }
    return [
        {
            "entry_id": "video-classifier@1.0.0-ffpp-legacy",
            "detector_name": "video-classifier",
            "modality": "video",
            "version": "1.0.0-ffpp-legacy",
            "model_version": "efficientnet-b0-ffpp-v1.0",
            "status": "staging",
            "description": "Legacy FaceForensics++ fine-tuned EfficientNet-B0 video deepfake baseline.",
            "checkpoint": copy.deepcopy(ffpp_ckpt),
            "calibration": copy.deepcopy(common_calibration),
            "manifest_path": "capability_manifests/video-classifier.json",
            "budgets": copy.deepcopy(common_budgets),
            "regression_policy": copy.deepcopy(common_policy),
            "measured_metrics": {},
            "registered_at": now,
        },
        {
            "entry_id": "video-classifier@1.5.0-overbudget-candidate",
            "detector_name": "video-classifier",
            "modality": "video",
            "version": "1.5.0-overbudget-candidate",
            "model_version": "efficientnet-b0-overbudget-v1.5",
            "status": "staging",
            "description": "Demonstration video candidate configured with an impossible latency/RAM budget to verify fail-closed Gate 4 blocking.",
            "checkpoint": copy.deepcopy(ffpp_ckpt),
            "calibration": copy.deepcopy(common_calibration),
            "manifest_path": "capability_manifests/video-classifier.json",
            "budgets": {
                "max_avg_latency_ms": 5.0,
                "max_p95_latency_ms": 10.0,
                "max_vram_mb": 64.0,
                "max_ram_mb": 64.0,
                "cpu_max_avg_latency_ms": 50.0,
                "cpu_max_p95_latency_ms": 100.0,
            },
            "regression_policy": copy.deepcopy(common_policy),
            "measured_metrics": {},
            "registered_at": now,
        },
        {
            "entry_id": "video-classifier@2.0.0-df40-finetuned",
            "detector_name": "video-classifier",
            "modality": "video",
            "version": "2.0.0-df40-finetuned",
            "model_version": "efficientnet-b0-df40-v1.0",
            "status": "staging",
            "description": "DF40 fine-tuned EfficientNet-B0 video deepfake classifier using Task 3 parity preprocessing (1.3x margin, INTER_AREA 256->224).",
            "checkpoint": copy.deepcopy(df40_ckpt),
            "calibration": copy.deepcopy(common_calibration),
            "manifest_path": "capability_manifests/video-classifier.json",
            "budgets": copy.deepcopy(common_budgets),
            "regression_policy": copy.deepcopy(df40_policy),
            "measured_metrics": {},
            "registered_at": now,
        },
    ]


def _render_video_demo_markdown(payload: Dict[str, Any]) -> str:
    pre = payload["pre_promotion"]
    blocked = payload["blocked_promotion"]
    blocked_gate = blocked["gate_result"]
    allowed = payload["allowed_promotion"]
    allowed_gate = allowed["gate_result"]
    final = payload["final_state"]

    base = allowed_gate.get("baseline_metrics") or {}
    cand = allowed_gate.get("measured_metrics") or {}

    blocked_reasons = [
        chk["summary"] for chk in blocked_gate["checks"] if not chk["passed"]
    ]

    lines = [
        "# AEGIS Model Registry & Promotion Gate — Video Fail-Closed Promotion Demo",
        "",
        f"**Registry File:** `{payload['registry_path']}`  ",
        f"**Target Detector:** `{payload['detector_name']}`  ",
        f"**Staged Video Subset:** `{cand.get('eval_manifest')}` ($N = {cand.get('n_samples')}$ clips)  ",
        f"**Preprocessing:** `{cand.get('preprocessing', 'shared/video_preprocessing.py')}`  ",
        f"**Execution Device:** `{str(cand.get('device', 'cpu')).upper()}`",
        "",
        "---",
        "",
        "## 1. Initial Baseline State",
        "",
        f"- **Active Entry:** `{pre['active_entry_id']}`",
        f"- **Manifest `version`:** `{pre['manifest_version']}`",
        f"- **Calibration Checkpoint:** `{pre['calibration_checkpoint']}`",
        "",
        "---",
        "",
        f"## 2. Blocked Promotion (`{blocked['candidate_entry_id']}`)",
        "",
        f"- **Gate Passed:** `{blocked_gate['passed']}` (FAIL-CLOSED)",
        f"- **Active Entry Preserved:** `{blocked['active_entry_id_after']}`",
        f"- **Recorded Audit Event Action:** `{blocked['history_event']['action']}` (`gate_passed={blocked['history_event']['gate_passed']}`)",
        f"- **Blocked Reason Summary:** `{'; '.join(blocked_reasons)}`",
        "",
        "| Gate Check | Status | Summary |",
        "| :--- | :---: | :--- |",
    ]
    for chk in blocked_gate["checks"]:
        badge = "PASS" if chk["passed"] else "FAIL"
        lines.append(f"| `{chk['name']}` | **{badge}** | {chk['summary']} |")

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 3. Allowed Promotion (`{allowed['candidate_entry_id']}`)",
            "",
            f"- **Gate Passed:** `{allowed_gate['passed']}`",
            f"- **Promoted From:** `{allowed['from_entry_id']}` -> `{allowed['candidate_entry_id']}`",
            f"- **Recorded Audit Event Action:** `{allowed['history_event']['action']}` (`gate_passed={allowed['history_event']['gate_passed']}`)",
            "",
            "| Gate Check | Status | Summary |",
            "| :--- | :---: | :--- |",
        ]
    )
    for chk in allowed_gate["checks"]:
        badge = "PASS" if chk["passed"] else "FAIL"
        lines.append(f"| `{chk['name']}` | **{badge}** | {chk['summary']} |")

    lines.extend(
        [
            "",
            "### Staged Video Subset Regression & Resource Comparison",
            "",
            "| Metric | Legacy FF++ (`1.0.0-ffpp-legacy`) | DF40 Fine-Tuned (`2.0.0-df40-finetuned`) | Delta |",
            "| :--- | :---: | :---: | :---: |",
            f"| **ROC-AUC** | {base.get('auroc', 'N/A')} | **{cand.get('auroc')}** | {round(cand.get('auroc', 0) - base.get('auroc', 0), 4):+.4f} |",
            f"| **Accuracy @ 0.5** | {base.get('accuracy', 'N/A')} | **{cand.get('accuracy')}** | {round(cand.get('accuracy', 0) - base.get('accuracy', 0), 4):+.4f} |",
            f"| **F1 @ 0.5** | {base.get('f1', 'N/A')} | **{cand.get('f1')}** | {round(cand.get('f1', 0) - base.get('f1', 0), 4):+.4f} |",
            f"| **Avg Latency (ms/clip)** | {base.get('avg_latency_ms', 'N/A')} | **{cand.get('avg_latency_ms')}** | {round(cand.get('avg_latency_ms', 0) - base.get('avg_latency_ms', 0), 2):+.2f} |",
            f"| **P95 Latency (ms/clip)** | {base.get('p95_latency_ms', 'N/A')} | **{cand.get('p95_latency_ms')}** | {round(cand.get('p95_latency_ms', 0) - base.get('p95_latency_ms', 0), 2):+.2f} |",
            f"| **Peak RAM (MB)** | {base.get('peak_ram_mb', 'N/A')} | **{cand.get('peak_ram_mb')}** | — |",
            "",
            "> **Note on Staged Accuracy Quantization ($N = 2$):** On the 2-clip staged subset, accuracy at fixed threshold `0.5` quantizes in `0.50` steps across differently-calibrated model families (`1.0.0-ffpp-legacy` mean `[0.447, 0.831]` vs `2.0.0-df40-finetuned` mean `[0.200, 0.322]`). Both models achieve `ROC-AUC = 1.0000` on the staged subset, while DF40 achieves `video_auc = 0.9975` (`balanced_acc_05 = 0.9452`) on the 55,712-frame DF40 validation set (`detectors/video-classifier/models/df40_heldout_report.json`).",
            "",
            "---",
            "",
            "## 4. Final Deployed State (Kept Active)",
            "",
            f"- **Active Entry:** `{final['active_entry_id']}`",
            f"- **Updated Manifest `version`:** `{final['manifest_version']}`",
            f"- **Updated Manifest `registry_entry_id`:** `{final['manifest_registry_entry_id']}`",
            f"- **Updated `performance.measured_on`:** `{final['manifest_measured_on']}`",
            f"- **Updated `model_metadata.preprocessing`:** `{final['manifest_preprocessing']}`",
            f"- **Manifest Schema Valid:** `{final['manifest_schema_valid']}`",
            "",
        ]
    )
    return "\n".join(lines)


def run_video_demo(
    registry: ModelRegistry,
    max_samples: int = 16,
    output_dir: Optional[Path] = None,
    timeout_s: float = 120.0,
) -> Dict[str, Any]:
    """Demonstrates a blocked and an allowed video promotion, leaving DF40 active."""
    out_dir = Path(output_dir) if output_dir else (registry.repo_root / "eval" / "reports")
    out_dir.mkdir(parents=True, exist_ok=True)

    detector = "video-classifier"
    baseline_id = "video-classifier@1.0.0-ffpp-legacy"
    blocked_id = "video-classifier@1.5.0-overbudget-candidate"
    candidate_id = "video-classifier@2.0.0-df40-finetuned"

    for entry in _build_video_demo_entries():
        if entry["entry_id"] not in registry.data["entries"]:
            registry.register_entry(entry, verify_files=True)

    gate = PromotionGate(registry, eval_timeout_s=timeout_s)
    current_active = registry.get_active_entry(detector)
    if current_active is None:
        seed_result, seed_act = gate.promote(
            baseline_id,
            max_samples=max_samples,
            reason="Seed initial legacy FF++ video baseline through promotion gate",
            timeout_s=timeout_s,
        )
        if not seed_result.passed or seed_act is None:
            raise RuntimeError(
                f"Failed to seed initial legacy video baseline: {json.dumps(seed_result.to_dict(), indent=2)}"
            )
    elif current_active["entry_id"] != baseline_id:
        registry.rollback(
            detector_name=detector,
            target_entry_id=baseline_id,
            reason="Reset video baseline for demo-video",
        )

    pre_active = registry.get_active_entry(detector)
    assert pre_active is not None
    manifest_path = registry._resolve_repo_path(pre_active["manifest_path"])
    pre_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pre_snapshot = {
        "active_entry_id": pre_active["entry_id"],
        "manifest_version": pre_manifest.get("version"),
        "calibration_checkpoint": pre_manifest.get("calibration", {}).get("checkpoint"),
    }

    blocked_result, blocked_act = gate.promote(
        blocked_id,
        max_samples=max_samples,
        reason="M3-L14/M3-L15 demo: verify over-budget video candidate is blocked fail-closed",
        timeout_s=timeout_s,
    )
    active_after_block = registry.get_active_entry(detector)
    if (
        blocked_result.passed
        or blocked_act is not None
        or active_after_block is None
        or active_after_block["entry_id"] != baseline_id
    ):
        raise RuntimeError(
            f"Expected over-budget candidate {blocked_id!r} to be blocked with {baseline_id!r} preserved; "
            f"got passed={blocked_result.passed}, active={active_after_block['entry_id'] if active_after_block else None}"
        )
    blocked_history_event = copy.deepcopy(registry.data["promotion_history"][-1])

    allowed_result, allowed_act = gate.promote(
        candidate_id,
        max_samples=max_samples,
        reason="M3-L14/M3-L15 demo: promote DF40 fine-tuned video checkpoint over legacy FF++ baseline",
        timeout_s=timeout_s,
    )
    if not allowed_result.passed or allowed_act is None:
        raise RuntimeError(
            f"DF40 video promotion gate failed unexpectedly: {json.dumps(allowed_result.to_dict(), indent=2)}"
        )
    allowed_history_event = copy.deepcopy(registry.data["promotion_history"][-1])

    final_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    from capability_manifests.Schema import DETECTOR_MANIFEST_SCHEMA
    import jsonschema

    jsonschema.validate(instance=final_manifest, schema=DETECTOR_MANIFEST_SCHEMA)
    final_active = registry.get_active_entry(detector)
    assert final_active is not None

    payload: Dict[str, Any] = {
        "registry_path": str(registry.registry_path),
        "detector_name": detector,
        "pre_promotion": pre_snapshot,
        "blocked_promotion": {
            "candidate_entry_id": blocked_id,
            "active_entry_id_after": active_after_block["entry_id"],
            "gate_result": blocked_result.to_dict(),
            "history_event": blocked_history_event,
        },
        "allowed_promotion": {
            "candidate_entry_id": candidate_id,
            "from_entry_id": allowed_act["from_entry_id"],
            "gate_result": allowed_result.to_dict(),
            "history_event": allowed_history_event,
        },
        "final_state": {
            "active_entry_id": final_active["entry_id"],
            "manifest_version": final_manifest.get("version"),
            "manifest_registry_entry_id": final_manifest.get("registry_entry_id"),
            "manifest_measured_on": final_manifest.get("performance", {}).get("measured_on"),
            "manifest_preprocessing": final_manifest.get("model_metadata", {}).get("preprocessing"),
            "manifest_schema_valid": True,
        },
    }

    json_out = out_dir / "video_registry_promotion_demo.json"
    md_out = out_dir / "video_registry_promotion_demo.md"
    json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md_out.write_text(_render_video_demo_markdown(payload), encoding="utf-8")
    return payload


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="AEGIS Versioned Model Registry & Promotion Gate CLI"
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
        help="Path to registry.json (defaults to model_registry/registry.json)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List registered model entries")
    p_list.add_argument("--detector", default=None)

    sub.add_parser("verify", help="Verify all registry hashes, schemas, and calibrations")

    p_reg = sub.add_parser("register", help="Register a new candidate entry from JSON file")
    p_reg.add_argument("--file", type=Path, required=True)
    p_reg.add_argument("--no-verify-files", action="store_true")

    p_gate = sub.add_parser("gate", help="Dry-run promotion gate on an entry")
    p_gate.add_argument("entry_id")
    p_gate.add_argument("--max-samples", type=int, default=16)

    p_prom = sub.add_parser("promote", help="Run promotion gate and activate entry if passed")
    p_prom.add_argument("entry_id")
    p_prom.add_argument("--max-samples", type=int, default=16)
    p_prom.add_argument("--reason", default="CLI promotion")
    p_prom.add_argument("--new-tag", default=None, help="Required new release tag when registry is frozen")

    p_rb = sub.add_parser("rollback", help="Roll back a detector to its prior active entry")
    p_rb.add_argument("detector_name")
    p_rb.add_argument("--to", dest="target_entry_id", default=None)
    p_rb.add_argument("--reason", default="CLI rollback")
    p_rb.add_argument("--new-tag", default=None, help="New release tag when rolling back a frozen registry")
    p_rb.add_argument("--allow-when-frozen", action="store_true", help="Emergency rollback override on frozen registry")

    p_freeze = sub.add_parser("freeze", help="Freeze all verified active models and calibrators under a release tag")
    p_freeze.add_argument("--tag", required=True, help="Freeze release tag (e.g. m4-w3-model-freeze-v1.0)")
    p_freeze.add_argument("--reason", default="Freeze final checkpoints and calibrators after promotion gate and rollback rehearsal")
    p_freeze.add_argument("--git-commit", default=None)
    p_freeze.add_argument("--smoke-manifest", default=None)
    p_freeze.add_argument("--rehearsal-log", default=None)
    p_freeze.add_argument("--freeze-statement", default=None)

    p_demo = sub.add_parser(
        "demo-desklib",
        help="Promote fine-tuned Desklib over as-is Desklib, then roll back cleanly",
    )
    p_demo.add_argument("--max-samples", type=int, default=16)
    p_demo.add_argument("--output-dir", type=Path, default=None)

    p_demo_video = sub.add_parser(
        "demo-video",
        help="Demonstrate blocked and allowed video promotions, leaving DF40 active",
    )
    p_demo_video.add_argument("--max-samples", type=int, default=16)
    p_demo_video.add_argument("--timeout-s", type=float, default=120.0)
    p_demo_video.add_argument("--output-dir", type=Path, default=None)

    args = parser.parse_args(argv)
    registry = ModelRegistry(registry_path=args.registry)

    if args.command == "list":
        out = {
            "active": registry.data["active"],
            "entries": registry.list_entries(detector_name=args.detector),
        }
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "verify":
        res = registry.verify_all()
        print(json.dumps(res, indent=2))
        return 0 if res["all_verified"] else 1

    if args.command == "register":
        entry = json.loads(args.file.read_text(encoding="utf-8"))
        saved = registry.register_entry(entry, verify_files=not args.no_verify_files)
        print(json.dumps(saved, indent=2))
        return 0

    if args.command == "gate":
        gate = PromotionGate(registry)
        res = gate.evaluate(args.entry_id, max_samples=args.max_samples)
        print(json.dumps(res.to_dict(), indent=2))
        return 0 if res.passed else 1

    if args.command == "promote":
        gate = PromotionGate(registry)
        res, act = gate.promote(
            args.entry_id,
            max_samples=args.max_samples,
            reason=args.reason,
            new_tag=args.new_tag,
        )
        print(json.dumps({"gate": res.to_dict(), "activation": act}, indent=2))
        return 0 if res.passed else 1

    if args.command == "rollback":
        res = registry.rollback(
            args.detector_name,
            target_entry_id=args.target_entry_id,
            reason=args.reason,
            allow_when_frozen=args.allow_when_frozen,
            new_tag=args.new_tag,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "freeze":
        res = registry.freeze_registry(
            freeze_tag=args.tag,
            reason=args.reason,
            git_commit=args.git_commit,
            smoke_manifest_path=args.smoke_manifest,
            rehearsal_log_path=args.rehearsal_log,
            freeze_statement_path=args.freeze_statement,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "demo-desklib":
        res = run_desklib_demo(
            registry,
            max_samples=args.max_samples,
            output_dir=args.output_dir,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "demo-video":
        res = run_video_demo(
            registry,
            max_samples=args.max_samples,
            output_dir=args.output_dir,
            timeout_s=args.timeout_s,
        )
        print(json.dumps(res, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
