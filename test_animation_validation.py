"""Regression tests for animation sampler input invariants."""
import unittest

import numpy as np

from g_glb_v5 import _sanitize_animation_samples


class AnimationSampleTests(unittest.TestCase):
    def test_sorts_samples_by_time(self):
        t, v = _sanitize_animation_samples([2.0, 0.0, 1.0],
                                           [[20.0], [0.0], [10.0]])
        np.testing.assert_array_equal(t, [0.0, 1.0, 2.0])
        np.testing.assert_array_equal(v[:, 0], [0.0, 10.0, 20.0])

    def test_last_source_key_wins_duplicate_timestamp(self):
        t, v = _sanitize_animation_samples([0.0, 1.0, 1.0, 2.0],
                                           [[0.0], [10.0], [11.0], [20.0]])
        np.testing.assert_array_equal(t, [0.0, 1.0, 2.0])
        np.testing.assert_array_equal(v[:, 0], [0.0, 11.0, 20.0])

    def test_drops_nonfinite_and_sentinel_keys(self):
        t, v = _sanitize_animation_samples(
            [0.0, float("nan"), 1.0, -1e31, 2.0],
            [[0.0], [1.0], [float("inf")], [3.0], [2.0]])
        np.testing.assert_array_equal(t, [0.0, 2.0])
        np.testing.assert_array_equal(v[:, 0], [0.0, 2.0])

    def test_rejects_mismatched_shapes(self):
        t, v = _sanitize_animation_samples([0.0, 1.0], [[0.0]])
        self.assertIsNone(t)
        self.assertIsNone(v)

    def test_rejects_empty_after_filtering(self):
        t, v = _sanitize_animation_samples([float("nan")], [[1.0]])
        self.assertIsNone(t)
        self.assertIsNone(v)


if __name__ == "__main__":
    unittest.main()
