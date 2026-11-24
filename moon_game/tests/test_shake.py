"""Shake-to-interrupt detection (game/hardware.py ShakeDetector) with simulated gyro data at the boards'
rate of about 10 IMU lines a second. Only a quick back-and-forth counts; lifting, tilting, carrying,
setting a bot down or knocking the table must not. These are simulations: calibrate on the real bots in
the Bot console → Shake to interrupt."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from game.hardware import ShakeDetector, SHAKE_DEFAULTS   # noqa: E402

RATE = 10.0


def run(samples, params=None):
    """samples: list of (gx, gy, gz) at RATE per second. Returns the times of detected shakes."""
    d = ShakeDetector(lambda: params or SHAKE_DEFAULTS)
    return [i / RATE for i, g in enumerate(samples) if d.feed(g, i / RATE)]


def still(seconds):
    return [(1.5, -0.6, 3.0)] * int(seconds * RATE)


def shake(seconds, hz=3.0, amp=300.0, axis=(0.2, 1.0, 0.1)):
    """A wrist shake: rotation swinging back and forth around one tilted axis."""
    out = []
    for i in range(int(seconds * RATE)):
        s = amp * math.sin(2 * math.pi * hz * i / RATE + 0.4)
        out.append(tuple(s * a for a in axis))
    return out


class ShakeTest(unittest.TestCase):
    def test_a_shake_is_detected_once(self):
        hits = run(still(1) + shake(1.0) + still(1))
        self.assertEqual(len(hits), 1)
        self.assertLess(hits[0], 2.0)

    def test_shakes_at_different_speeds_and_axes(self):
        for hz in (2.0, 3.0, 4.0):
            for axis in ((1, 0, 0), (0, 0, 1), (0.6, 0.6, 0.5)):
                with self.subTest(hz=hz, axis=axis):
                    self.assertEqual(len(run(still(0.5) + shake(1.2, hz=hz, axis=axis) + still(1))), 1)

    def test_lifting_tilting_carrying_and_setting_down_are_not_a_shake(self):
        lift = [(0, 220, 0), (0, 260, 0), (0, 180, 0), (0, 40, 0)]                  # one way, then stops
        tilt = [(120, 0, 0)] * 5 + [(-60, 0, 0)] * 2                               # slow tilt and slow return
        carry = [(30 * math.sin(i / 3), 20, 10) for i in range(40)]                # gentle sway while walking
        set_down = [(0, -230, 0), (0, -150, 0), (0, 60, 0), (0, 10, 0)]             # turn, then a small settle
        knock = [(5, 8, 4), (40, 30, 10), (6, 5, 3)]                                 # table knock: barely rotates
        for name, s in (("lift", lift), ("tilt", tilt), ("carry", carry), ("set down", set_down), ("knock", knock)):
            with self.subTest(name):
                self.assertEqual(run(still(1) + s + still(1)), [])
        self.assertEqual(run(still(1) + lift + still(0.5) + carry + set_down + still(1)), [])   # a whole move

    def test_continuous_shaking_counts_once_per_cooldown(self):
        hits = run(still(0.5) + shake(3.0) + still(1))
        self.assertEqual(len(hits), 2)                       # 3 s of shaking, 2 s cooldown
        self.assertGreaterEqual(hits[1] - hits[0], SHAKE_DEFAULTS["cooldown"])

    def test_settings_change_the_detection(self):
        gentle = still(0.5) + shake(1.2, amp=150) + still(1)
        self.assertEqual(run(gentle), [])                    # below the default strength
        self.assertEqual(len(run(gentle, {**SHAKE_DEFAULTS, "gyro": 100})), 1)
        self.assertEqual(run(still(0.5) + shake(1.2) + still(1), {**SHAKE_DEFAULTS, "enabled": False}), [])


if __name__ == "__main__":
    unittest.main()

