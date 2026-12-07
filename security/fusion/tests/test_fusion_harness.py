"""
Integration tests for FeedFusionEngine against the real-byte attack fixtures.

Month 4 Cyber Task 6 (M2-L13): these tests used to pass ``hash_chain_ok=True`` /
``prnu_ok=False`` and a hand-picked AI score per scenario, so they could only ever
agree with themselves. Every integrity flag below is now computed from the stream
bytes by security/stream_integrity/byte_integrity.py. The AI content score is not
under test here: tampered scenarios are checked across low, neutral and high scores
to prove the integrity branch alone decides INTEGRITY_UNKNOWN.
"""

import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from security.fusion.feed_fusion import FeedFusionEngine
from security.stream_integrity.byte_integrity import analyze_fixture, ensure_real_fixtures, load_index

AI_SCORES_NOT_UNDER_TEST = (0.05, 0.5, 0.95)
TAMPERED = ["splice_carried", "splice_forged", "replay_carried", "replay_forged",
            "reorder_carried", "reorder_forged", "prnu_splice"]


class TestFusionHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="aegis_real_fixtures_")
        cls.fixtures = ensure_real_fixtures(os.path.join(cls._tmp.name, "tampered_streams"))
        cls.index = load_index(cls.fixtures)
        cls.integrity = {name: analyze_fixture(cls.fixtures, row) for name, row in cls.index.items()}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _fuse(self, name, ai_score):
        s = self.integrity[name]
        anomalies = [a for f in s.frames for a in f.anomalies]
        return FeedFusionEngine().fuse(
            hash_chain_ok=s.hash_chain_ok,
            integrity_anomalies=anomalies,
            prnu_ok=s.prnu_ok,
            prnu_pce=s.prnu_pce_min_checked or 0.0,
            ai_score=ai_score,
            stateful=False,
        )

    def test_clean_stream_integrity_computed_from_bytes_is_intact(self):
        s = self.integrity["clean"]
        self.assertTrue(s.frames_match_manifest)
        self.assertTrue(s.hash_chain_ok and s.sequence_ok and s.prnu_ok, s.summary())
        for ai in AI_SCORES_NOT_UNDER_TEST:
            self.assertNotEqual(self._fuse("clean", ai).verdict, "INTEGRITY_UNKNOWN")
        self.assertEqual(self._fuse("clean", 0.05).verdict, "AUTHENTIC")

    def test_every_tampered_stream_fails_integrity_at_its_first_tampered_frame(self):
        for name in TAMPERED:
            with self.subTest(scenario=name):
                s, row = self.integrity[name], self.index[name]
                self.assertFalse(s.integrity_ok, s.summary())
                first = min(p for p in (s.first_chain_break, s.first_sequence_anomaly, s.first_prnu_failure)
                            if p is not None)
                self.assertEqual(first, int(row["first_tampered_position"]))
                for ai in AI_SCORES_NOT_UNDER_TEST:
                    self.assertEqual(self._fuse(name, ai).verdict, "INTEGRITY_UNKNOWN")

    def test_carried_metadata_is_caught_by_sequence_checks_and_forged_is_not(self):
        for kind in ("splice", "replay", "reorder"):
            with self.subTest(kind=kind):
                self.assertFalse(self.integrity[f"{kind}_carried"].sequence_ok)
                self.assertTrue(self.integrity[f"{kind}_forged"].sequence_ok)

    def test_forged_metadata_is_caught_by_the_hash_chain(self):
        for name in ("splice_forged", "replay_forged", "reorder_forged"):
            with self.subTest(scenario=name):
                s = self.integrity[name]
                self.assertFalse(s.hash_chain_ok)
                self.assertEqual(s.first_chain_break, int(self.index[name]["segment_start"]))

    def test_relinked_prnu_splice_is_caught_only_by_prnu(self):
        s = self.integrity["prnu_splice"]
        self.assertTrue(s.hash_chain_ok, "the attacker re-linked the chain, so it must verify")
        self.assertTrue(s.sequence_ok)
        self.assertFalse(s.prnu_ok)
        self.assertEqual(s.first_prnu_failure, int(self.index["prnu_splice"]["segment_start"]))
        self.assertEqual(s.num_prnu_failures, int(self.index["prnu_splice"]["segment_length"]))

    def test_auth_bypass_bytes_are_intact_so_mtls_must_refuse_it(self):
        s = self.integrity["auth_bypass"]
        self.assertTrue(s.integrity_ok, "stream checks cannot see a credential attack; mTLS must")


if __name__ == "__main__":
    unittest.main()
