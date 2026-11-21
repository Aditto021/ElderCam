from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from make_sample import SAMPLE, make_sample
from motion import detect_motion


class MotionTest(unittest.TestCase):
    def test_sample_reports_only_the_moving_section(self):
        intervals = detect_motion(SAMPLE)
        self.assertEqual(len(intervals), 1)
        start, end = intervals[0]
        self.assertAlmostEqual(start, 2.05, delta=0.1)
        self.assertAlmostEqual(end, 4.0, delta=0.1)

    def test_missing_file_has_clear_error(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "existing local video"):
                detect_motion(Path(directory) / "missing.mp4")

    def test_generated_sample_matches_the_same_motion_intervals(self):
        with TemporaryDirectory() as directory:
            sample = Path(directory) / "sample.mp4"
            make_sample(sample)
            self.assertEqual(detect_motion(sample), detect_motion(SAMPLE))
