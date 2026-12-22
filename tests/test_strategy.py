"""Unit tests for the signal, nonce, tagging and scoring helpers."""

import importlib.util
import json
import math
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "tools"))

os.environ.setdefault("RACE_COMMIT8", "0123abcd")

import bind  # noqa: E402
import bot  # noqa: E402
import benchmark  # noqa: E402


class SignalTests(unittest.TestCase):
    def test_rising_series_gives_positive_gap(self):
        closes = [100.0 * (1.001 ** i) for i in range(200)]
        self.assertGreater(bot.signal_gap(closes), 0.0)

    def test_falling_series_gives_negative_gap(self):
        closes = [100.0 * (0.999 ** i) for i in range(200)]
        self.assertLess(bot.signal_gap(closes), 0.0)

    def test_hysteresis_keeps_direction_near_zero(self):
        self.assertEqual(bot.target_direction(0.0001, -1), -1)
        self.assertEqual(bot.target_direction(-0.0001, 1), 1)
        self.assertEqual(bot.target_direction(0.01, -1), 1)
        self.assertEqual(bot.target_direction(-0.01, 1), -1)
        self.assertEqual(bot.target_direction(0.0001, 0), 1)
        self.assertEqual(bot.target_direction(-0.0001, 0), -1)


class BindTests(unittest.TestCase):
    def test_nonce_shape_and_determinism(self):
        nonce = bind.bind_nonce("account-1", "agt_example")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind.bind_nonce("account-1", "agt_example"))
        self.assertNotEqual(nonce, bind.bind_nonce("account-2", "agt_example"))

    def test_predicted_json_document(self):
        document = json.loads((ROOT / "PREDICTED.json").read_text(encoding="utf-8"))
        self.assertTrue(document["handle"])
        order = document["order"]
        self.assertRegex(order["client_order_id"], r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(order["asset_class"], "crypto")
        self.assertTrue(document["receipt"]["signature"])
        self.assertLess(len((ROOT / "PREDICTED.json").read_bytes()), 16384)


class ScoringTests(unittest.TestCase):
    def test_cash_par_scores_zero(self):
        self.assertAlmostEqual(benchmark.mppm_gamma10([0.0, 0.0]), 0.0, places=12)

    def test_steady_gain_beats_volatile_gain(self):
        steady = benchmark.mppm_gamma10([0.001, 0.001])
        volatile = benchmark.mppm_gamma10([0.01, -0.008])
        self.assertGreater(steady, volatile)

    def test_ruin_split_hits_floor(self):
        self.assertEqual(benchmark.mppm_gamma10([-1.0, 0.0]), -100.0)

    def test_tag_format(self):
        tag = f"mf1.{bot.COMMIT8}.7"
        self.assertRegex(tag, r"^mf1\.[0-9a-f]{8}\.[0-9]+$")

    def test_gross_exposure_cap(self):
        self.assertLessEqual(bot.WEIGHT * len(bot.UNIVERSE), 0.36)
        self.assertTrue(math.isfinite(bot.EQUITY_FLOOR))


if __name__ == "__main__":
    unittest.main()
