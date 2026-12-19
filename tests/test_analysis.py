"""Fall detection and safety rules, driven by synthetic poses (no camera or model needed)."""
import copy
import unittest
from datetime import datetime

import numpy as np

from eldercam.analysis import SceneAnalyzer, in_time_window, point_in_polygon, pose_info
from eldercam.config import DEFAULTS
from eldercam.tracker import Track, Tracker
from eldercam.detector import Person

W, H = 640, 480
NOON = datetime(2026, 1, 1, 12, 0)


def kp(points):
    k = np.zeros((17, 3), np.float32)
    for i, (x, y) in points.items():
        k[i] = (x, y, 0.9)
    return k


STANDING = ((280, 60, 360, 400), kp({0: (320, 80), 1: (315, 75), 2: (325, 75), 3: (308, 80), 4: (332, 80),
                                     5: (300, 120), 6: (340, 120), 7: (295, 180), 8: (345, 180),
                                     9: (295, 230), 10: (345, 230), 11: (305, 230), 12: (335, 230),
                                     13: (305, 310), 14: (335, 310), 15: (305, 390), 16: (335, 390)}))
SITTING = ((280, 140, 400, 400), kp({0: (320, 160), 5: (300, 200), 6: (340, 200), 11: (305, 300), 12: (335, 300),
                                     13: (380, 305), 14: (390, 305), 15: (380, 390), 16: (390, 390)}))
LYING = ((150, 380, 490, 450), kp({0: (165, 410), 1: (162, 405), 2: (168, 405), 5: (200, 400), 6: (200, 430),
                                   11: (320, 400), 12: (320, 430), 13: (400, 405), 14: (400, 430),
                                   15: (475, 405), 16: (475, 430)}))
HANDS_UP = (STANDING[0], STANDING[1].copy())
HANDS_UP[1][9] = (300, 30, 0.9)
HANDS_UP[1][10] = (340, 30, 0.9)


def settings(**overrides):
    s = copy.deepcopy(DEFAULTS)
    for path, value in overrides.items():
        d = s
        *parents, last = path.split("__")
        for p in parents:
            d = d[p]
        d[last] = value
    return s


class Sim:
    """Feeds poses at 10 fps and collects event types."""

    def __init__(self, cfg=None, now=NOON):
        self.a = SceneAnalyzer(cfg or settings())
        self.t = 1000.0
        self.now = now
        self.events = []

    def run(self, pose, seconds, tid=1):
        for _ in range(int(seconds * 10)):
            tracks = [] if pose is None else [Track(tid, pose[0], 0.9, pose[1], self.t, self.t)]
            res = self.a.update(tracks, self.t, W, H, self.now, 0.1)
            self.events += [e.type for e in res.events]
            self.t += 0.1
        return self


class PostureTests(unittest.TestCase):
    def test_postures(self):
        cfg = DEFAULTS["fall"]
        for pose, expected in ((STANDING, "standing"), (SITTING, "sitting"), (LYING, "lying")):
            self.assertEqual(pose_info(Track(1, pose[0], 0.9, pose[1]), cfg).posture, expected)

    def test_hands_up(self):
        self.assertTrue(pose_info(Track(1, HANDS_UP[0], 0.9, HANDS_UP[1]), DEFAULTS["fall"]).hands_up)
        self.assertFalse(pose_info(Track(1, STANDING[0], 0.9, STANDING[1]), DEFAULTS["fall"]).hands_up)


class FallTests(unittest.TestCase):
    def test_fall_alert_waits_for_two_seconds_on_the_floor(self):
        sim = Sim().run(STANDING, 3).run(LYING, 2)
        self.assertNotIn("fall", sim.events)
        sim.run(LYING, 0.2)
        self.assertEqual(sim.events, ["fall"])

    def test_fast_fall_alerts_once(self):
        sim = Sim().run(STANDING, 3).run(LYING, 6)
        self.assertEqual(sim.events.count("fall"), 1)
        self.assertNotIn("on_floor", sim.events)

    def test_sitting_then_lying_is_not_a_fall(self):
        sim = Sim().run(STANDING, 3).run(SITTING, 3).run(LYING, 6)
        self.assertNotIn("fall", sim.events)

    def test_lying_on_floor_too_long_alerts(self):
        sim = Sim(settings(fall__floor_alert_s=8)).run(SITTING, 2).run(LYING, 10)
        self.assertEqual(sim.events, ["on_floor"])

    def test_lying_in_bed_zone_is_resting(self):
        bed = {"id": "b", "name": "Bed", "type": "bed", "enabled": True,
               "points": [[0.1, 0.7], [0.9, 0.7], [0.9, 1.0], [0.1, 1.0]]}
        sim = Sim(settings(zones=[bed], fall__floor_alert_s=8)).run(STANDING, 3).run(LYING, 15)
        self.assertEqual(sim.events, [])

    def test_recovery_after_fall(self):
        sim = Sim().run(STANDING, 3).run(LYING, 5).run(STANDING, 7)
        self.assertEqual(sim.events, ["fall", "recovered"])
        self.assertFalse(sim.a.person_down)

    def test_drop_then_vanish_is_a_fall(self):
        sim = Sim().run(STANDING, 3).run(LYING, 0.3).run(None, 5)
        self.assertIn("fall", sim.events)

    def test_walking_out_of_view_is_not_a_fall(self):
        sim = Sim().run(STANDING, 3).run(None, 6)
        self.assertEqual(sim.events, [])

    def test_false_alarm_suppresses_repeat(self):
        sim = Sim(settings(fall__floor_alert_s=5)).run(STANDING, 3).run(LYING, 4)
        self.assertEqual(sim.events, ["fall"])
        sim.a.dismiss_fall(1)
        sim.run(LYING, 10)
        self.assertEqual(sim.events, ["fall"])
        sim.run(STANDING, 7).run(LYING, 3)
        self.assertEqual(sim.events, ["fall", "fall"])

    def test_dismissed_fall_does_not_mute_another_person(self):
        sim = Sim().run(STANDING, 3).run(LYING, 3)
        sim.a.dismiss_fall(1)
        sim.run(STANDING, 3, tid=2).run(LYING, 3, tid=2)
        self.assertEqual(sim.events, ["fall", "fall"])

    def test_another_person_remaining_upright_does_not_resolve_the_fall(self):
        sim = Sim().run(STANDING, 3).run(LYING, 3)
        sim.run(STANDING, 7, tid=2)
        self.assertEqual(sim.events, ["fall"])
        self.assertTrue(sim.a.person_down)


class OtherRules(unittest.TestCase):
    def test_help_gesture(self):
        sim = Sim().run(HANDS_UP, 4)
        self.assertEqual(sim.events, ["help_gesture"])

    def test_inactivity(self):
        sim = Sim(settings(inactivity__minutes=0.2)).run(SITTING, 20)
        self.assertEqual(sim.events, ["inactivity"])

    def test_bed_exit_at_night(self):
        bed = {"id": "b", "name": "Bed", "type": "bed", "enabled": True,
               "points": [[0.1, 0.7], [0.9, 0.7], [0.9, 1.0], [0.1, 1.0]]}
        night = datetime(2026, 1, 1, 2, 30)
        sim = Sim(settings(zones=[bed]), now=night).run(LYING, 65).run(STANDING, 10)
        self.assertIn("bed_exit", sim.events)

    def test_danger_zone(self):
        zone = {"id": "d", "name": "Stairs", "type": "danger", "enabled": True,
                "points": [[0.4, 0.7], [0.6, 0.7], [0.6, 0.9], [0.4, 0.9]]}
        sim = Sim(settings(zones=[zone])).run(STANDING, 3)
        self.assertEqual(sim.events, ["danger_zone"])

    def test_visitor(self):
        a = SceneAnalyzer(settings())
        events = []
        for i in range(120):
            t = 1000 + i * 0.1
            tracks = [Track(1, STANDING[0], 0.9, STANDING[1]), Track(2, SITTING[0], 0.9, SITTING[1])]
            events += [e.type for e in a.update(tracks, t, W, H, NOON, 0.1).events]
        self.assertEqual(events, ["visitor"])

    def test_geometry_helpers(self):
        square = [[0, 0], [1, 0], [1, 1], [0, 1]]
        self.assertTrue(point_in_polygon(0.5, 0.5, square))
        self.assertFalse(point_in_polygon(1.5, 0.5, square))
        self.assertTrue(in_time_window(datetime(2026, 1, 1, 23, 0), "22:00", "06:30"))
        self.assertTrue(in_time_window(datetime(2026, 1, 1, 5, 0), "22:00", "06:30"))
        self.assertFalse(in_time_window(datetime(2026, 1, 1, 12, 0), "22:00", "06:30"))


class TrackerTests(unittest.TestCase):
    def test_keeps_identity_through_fall(self):
        tr = Tracker()
        boxes = [(280, 60, 360, 400), (270, 200, 400, 420), (200, 330, 450, 450), (150, 380, 490, 450)]
        ids = [tr.update([Person(b, 0.9, np.zeros((17, 3), np.float32))], i * 0.1)[0].id for i, b in enumerate(boxes)]
        self.assertEqual(len(set(ids)), 1)

    def test_two_people_get_two_ids(self):
        tr = Tracker()
        people = [Person((0, 0, 50, 150), 0.9, np.zeros((17, 3))), Person((400, 0, 450, 150), 0.9, np.zeros((17, 3)))]
        self.assertEqual({t.id for t in tr.update(people, 0)}, {1, 2})


if __name__ == "__main__":
    unittest.main()
