"""
End-to-end tests for the live surveillance pipeline with feed-integrity fusion,
on the real-byte attack fixtures (Month 4 Cyber Task 6, M2-L13).
==============================================================================
Before Month 4 these tests passed integrity constants chosen per scenario
(``hash_chain_ok=False`` for every frame of a tampered stream, ``prnu_pce=18.4``
for prnu_splice, ``prnu_pce=120.0`` for clean). They checked the fusion arithmetic
against the answer they had just supplied. Every per-frame integrity signal below
is now computed from the stream bytes by security/stream_integrity/byte_integrity.py,
the way the gateway computes it, and fed to the pipeline frame by frame.

Checked:
1. Buffering/stride logic (zero frames; makes no integrity claim).
2. No window of the genuine camera stream raises an integrity alarm.
3. For all 7 tampered scenarios, every window containing a frame whose bytes
   fail integrity is INTEGRITY_UNKNOWN, whatever the AI score. The first such
   window is the first one that reaches the first tampered frame, so detection
   latency stays below one stride.
4. Windows whose frames all pass integrity are not integrity alarms, so the
   pipeline adds no false integrity positives of its own.
5. The narrative names the signal that failed (hash chain, PRNU, sequence).

The AI verdict on the clean clip is NOT asserted as AUTHENTIC. The edge model
scores this real broadcast footage about 0.9 synthetic (docs/LIMITATIONS.md M3-L23).
That is recorded as a strict expected failure, so it flips the day the model is
fixed.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

# Ensure repository root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from live_pipeline.live_pipeline import FusedAlert, LiveSurveillancePipeline  # noqa: E402
from security.stream_integrity.byte_integrity import (  # noqa: E402
    ensure_real_fixtures,
    iter_stream_integrity,
    load_index,
)

WINDOW, STRIDE = 16, 8
TAMPERED = ["splice_carried", "splice_forged", "replay_carried", "replay_forged",
            "reorder_carried", "reorder_forged", "prnu_splice"]


def _frame_bad(fi) -> bool:
    return (not fi.chain_ok) or (not fi.prnu_ok) or bool(fi.anomalies)


def _run_scenario(fixtures: Path, row: dict):
    """Feeds a fixture through the pipeline. Returns [(alert, frames_in_window)]."""
    fps = float(row["fps"])
    pipeline = LiveSurveillancePipeline(backend="onnx_int8", window_size=WINDOW, stride=STRIDE, fps=fps)
    seen, out = [], []
    for frame, fi in iter_stream_integrity(fixtures / row["stream_path"], fixtures / row["manifest_path"], fps):
        seen.append(fi)
        alert = pipeline.push_frame(
            frame=frame,
            sequence_number=fi.sequence_number,
            timestamp_ms=fi.timestamp_ms,
            hash_chain_ok=fi.chain_ok,
            prnu_ok=fi.prnu_ok,
            prnu_pce=fi.fusion_pce,
        )
        if alert is not None:
            out.append((alert, seen[-WINDOW:]))
    return out


class TestLiveSurveillanceFusionPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="aegis_real_fixtures_")
        cls.fixtures = ensure_real_fixtures(os.path.join(cls._tmp.name, "tampered_streams"))
        cls.index = load_index(cls.fixtures)
        cls.runs = {name: _run_scenario(cls.fixtures, cls.index[name]) for name in ["clean"] + TAMPERED}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_pipeline_streaming_buffer_logic(self):
        """Verifies that the pipeline correctly buffers frames and fires FusedAlert on stride."""
        pipeline = LiveSurveillancePipeline(backend="onnx_int8", window_size=16, stride=8)

        # Generate 15 dummy frames -> should return None (filling window)
        dummy_frame = np.zeros((240, 320, 3), dtype=np.uint8)
        for i in range(1, 16):
            alert = pipeline.push_frame(dummy_frame, sequence_number=i, timestamp_ms=i * 33)
            self.assertIsNone(alert, f"Frame {i} should not trigger window alert before window_size=16")

        # 16th frame -> should produce first FusedAlert
        alert_16 = pipeline.push_frame(dummy_frame, sequence_number=16, timestamp_ms=16 * 33)
        self.assertIsNotNone(alert_16)
        self.assertIsInstance(alert_16, FusedAlert)
        self.assertEqual(alert_16.window_idx, 0)
        self.assertEqual(alert_16.frame_count, 16)
        self.assertEqual(alert_16.start_seq, 1)
        self.assertEqual(alert_16.end_seq, 16)
        self.assertIn(alert_16.verdict, ["AUTHENTIC", "SYNTHETIC", "INTEGRITY_UNKNOWN", "UNCERTAIN"])
        self.assertGreater(len(alert_16.justification_narrative()), 0)

        # Next 7 frames (17 to 23) -> None (stride is 8)
        for i in range(17, 24):
            alert = pipeline.push_frame(dummy_frame, sequence_number=i, timestamp_ms=i * 33)
            self.assertIsNone(alert)

        # 24th frame (16 + 8) -> second FusedAlert
        alert_24 = pipeline.push_frame(dummy_frame, sequence_number=24, timestamp_ms=24 * 33)
        self.assertIsNotNone(alert_24)
        self.assertEqual(alert_24.window_idx, 1)
        self.assertEqual(alert_24.start_seq, 9)
        self.assertEqual(alert_24.end_seq, 24)

    def test_genuine_camera_stream_raises_no_integrity_alarm(self):
        runs = self.runs["clean"]
        self.assertGreater(len(runs), 0, "Pipeline must produce at least one rolling window alert")
        for alert, frames in runs:
            self.assertFalse(any(_frame_bad(fi) for fi in frames))
            self.assertTrue(alert.integrity_ok, alert.justification_narrative())
            self.assertNotEqual(alert.verdict, "INTEGRITY_UNKNOWN")

    @unittest.expectedFailure
    def test_genuine_camera_stream_ai_verdict_is_authentic(self):
        """Known edge-model false positive on real footage (LIMITATIONS M3-L23): strict xfail."""
        alert, _ = self.runs["clean"][-1]
        self.assertEqual(alert.verdict, "AUTHENTIC", f"ai_score={alert.ai_score:.2f}")

    def test_every_window_with_tampered_bytes_is_integrity_unknown(self):
        for name in TAMPERED:
            with self.subTest(scenario=name):
                for alert, frames in self.runs[name]:
                    if any(_frame_bad(fi) for fi in frames):
                        self.assertEqual(alert.verdict, "INTEGRITY_UNKNOWN",
                                         f"window ending at {frames[-1].position}, ai={alert.ai_score:.2f}")
                        self.assertFalse(alert.integrity_ok)
                        self.assertIn("integrity", alert.justification_narrative().lower())
                    else:
                        self.assertTrue(alert.integrity_ok,
                                        f"false integrity alarm at window ending {frames[-1].position}")

    def test_first_alarm_is_the_first_window_reaching_the_first_tampered_frame(self):
        for name in TAMPERED:
            with self.subTest(scenario=name):
                first_tampered = int(self.index[name]["first_tampered_position"])
                alarms = [frames[-1].position for alert, frames in self.runs[name]
                          if alert.verdict == "INTEGRITY_UNKNOWN"]
                self.assertTrue(alarms, f"{name} raised no integrity alarm")
                self.assertGreaterEqual(alarms[0], first_tampered)
                self.assertLess(alarms[0] - first_tampered, STRIDE)

    def test_narrative_names_the_failing_signal(self):
        expect = {"splice_forged": "hash", "replay_forged": "hash", "reorder_forged": "hash",
                  "splice_carried": "anomal", "replay_carried": "anomal", "reorder_carried": "anomal",
                  "prnu_splice": "prnu"}
        for name, word in expect.items():
            with self.subTest(scenario=name):
                narratives = [a.justification_narrative().lower() for a, _ in self.runs[name]
                              if a.verdict == "INTEGRITY_UNKNOWN"]
                self.assertTrue(any(word in n for n in narratives), narratives[:2])

    def test_relinked_prnu_splice_is_flagged_by_prnu_not_the_hash_chain(self):
        for alert, frames in self.runs["prnu_splice"]:
            self.assertTrue(all(fi.chain_ok for fi in frames), "attacker re-linked the chain; it must verify")
            if not alert.integrity_ok:
                self.assertIn("prnu", alert.justification_narrative().lower())
                self.assertNotIn("hash mismatch", alert.justification_narrative().lower())


if __name__ == "__main__":
    unittest.main()
