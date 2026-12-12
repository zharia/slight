"""Tests for robust benchmark regression classification."""
import unittest

from scripts.compare_benchmark_commits import classify_comparison


class ClassificationTests(unittest.TestCase):
    def test_single_cloud_outlier_does_not_create_regression(self):
        status, median_change, _, spread = classify_comparison(
            [0.2, 27.0, 0.8],
            [0.00001, 0.020, 0.00004],
            threshold_percent=10.0,
            minimum_absolute_ms=0.0005,
        )
        self.assertEqual(status, "pass")
        self.assertAlmostEqual(median_change, 0.8)
        self.assertGreater(spread, 20.0)

    def test_consistent_slowdown_is_regression(self):
        status, median_change, _, _ = classify_comparison(
            [12.0, 15.0, 13.0],
            [0.01, 0.012, 0.011],
            threshold_percent=10.0,
            minimum_absolute_ms=0.0005,
        )
        self.assertEqual(status, "regression")
        self.assertAlmostEqual(median_change, 13.0)

    def test_moderate_slowdown_is_advisory(self):
        status, _, _, _ = classify_comparison(
            [6.0, 7.0, 5.5],
            [0.002, 0.002, 0.002],
            threshold_percent=10.0,
            minimum_absolute_ms=0.0005,
        )
        self.assertEqual(status, "advisory")

    def test_absolute_floor_suppresses_tiny_timing_change(self):
        status, _, median_absolute_change, _ = classify_comparison(
            [20.0, 21.0, 22.0],
            [0.0001, 0.0001, 0.0001],
            threshold_percent=10.0,
            minimum_absolute_ms=0.0005,
        )
        self.assertEqual(status, "pass")
        self.assertLess(median_absolute_change, 0.0005)


if __name__ == "__main__":
    unittest.main()
