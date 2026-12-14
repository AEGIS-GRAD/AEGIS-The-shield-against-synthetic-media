"""
AEGIS Detector Calibration Framework
====================================
Subpackage providing:
  - Per-detector probability calibration (Platt scaling, Temperature scaling, Isotonic regression)
  - Calibration metrics (Expected Calibration Error - ECE, MCE, Brier score)
  - Visualisation (publication-quality Reliability Diagrams before & after calibration)
  - Held-out datasets for audio, image, text, and video
"""

from eval.calibration.calibrators import (
    BaseCalibrator,
    CALIBRATOR_SCHEMA_VERSION,
    ISOTONIC_MIN_SAMPLES,
    PlattCalibrator,
    TemperatureCalibrator,
    IsotonicCalibrator,
    get_calibrator,
    is_isotonic_eligible,
)
from eval.calibration.metrics import (
    compute_ece,
    compute_nll,
    compute_calibration_comparison,
    evaluate_calibrator_oof,
)
try:
    from eval.calibration.visualization import (
        plot_reliability_diagram,
    )
except ImportError:
    def plot_reliability_diagram(*args, **kwargs):  # type: ignore[misc]
        raise ImportError(
            "matplotlib is required for plot_reliability_diagram; install matplotlib to generate figures."
        )
from eval.calibration.datasets import (
    CalibrationDataError,
    get_calibration_dataset,
    load_audio_calibration_data,
    load_image_calibration_data,
    load_text_calibration_data,
    load_video_calibration_data,
)

__all__ = [
    "BaseCalibrator",
    "CALIBRATOR_SCHEMA_VERSION",
    "ISOTONIC_MIN_SAMPLES",
    "CalibrationDataError",
    "PlattCalibrator",
    "TemperatureCalibrator",
    "IsotonicCalibrator",
    "get_calibrator",
    "is_isotonic_eligible",
    "compute_ece",
    "compute_nll",
    "compute_calibration_comparison",
    "evaluate_calibrator_oof",
    "plot_reliability_diagram",
    "get_calibration_dataset",
    "load_audio_calibration_data",
    "load_image_calibration_data",
    "load_text_calibration_data",
    "load_video_calibration_data",
]
