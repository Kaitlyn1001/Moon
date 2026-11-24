"""Serial bridge test with a fake ESP32 on a virtual serial port (pty) — no real board needed.

Checks the bridge speaks the firmware's line protocol: it asks ID?, learns the board name,
and turns "NFC <uid>" / "NFC NONE" lines into the same engine.scan()/tag_removed() calls.
"""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from game.engine import GameEngine          # noqa: E402
from game.hardware import HardwareBridge, Board   # noqa: E402


class FakeBoard:
    def __init__(self, name):
        self.master, slave = os.openpty()
        self.path = os.ttyname(slave)
        self.name = name
        self.received = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        buf = b""
        while True:
            try:
                data = os.read(self.master, 256)
            except OSError:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.decode().strip()
                self.received.append(line)
                if line == "ID?":
                    self.send(f"ID:{self.name}")
                elif line == "INFO?":
                    self.send(f"OK INFO id={self.name} nfc=0x24 imu=ok pixels=24")

    def send(self, line):
        os.write(self.master, (line + "\r\n").encode())


def wait_for(cond, timeout=5):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(hasattr(os, "openpty"), "needs a Unix pseudo-terminal (not available on Windows)")
class BridgeTest(unittest.TestCase):
    def test_bridge_protocol(self):
        tmp = tempfile.mkdtemp()
        try:
            eng = GameEngine(tmp)
            eng.register_uid("04AABBCC", "bakery")
            eng.new_game(); eng.start_introduction(); eng.set_player_name('T'); eng.skip_practice(); eng.finish_introduction(); eng.report_done(eng.continue_huddle(None)['script']['move'])
            events = []
            br = HardwareBridge(eng, events.append)
            fake = FakeBoard("esp32-1")
            b = Board(fake.path)
            br.boards[fake.path] = b
            threading.Thread(target=br._run_board, args=(b,), daemon=True).start()
            self.assertTrue(wait_for(lambda: b.device_id == "esp32-1"), "board not identified")
            self.assertTrue(wait_for(lambda: b.imu_ok is True))
            fake.send("IMU 0.010 0.020 0.990 0.1 0.2 0.3 10.0 20.0 30.0")
            self.assertTrue(wait_for(lambda: b.imu is not None))
            fake.send("NFC 04AABBCC")
            self.assertTrue(wait_for(lambda: eng.state["move_seq"] == 1), "scan did not reach the engine")
            self.assertEqual(eng.state["bots"]["bot_1"]["location"], "bakery")
            fake.send("NFC NONE")
            self.assertTrue(wait_for(lambda: "esp32-1" not in eng.state["device_tags"]))
            # commands go out on the wire
            self.assertTrue(br.ring("esp32-1", "TALK", (1, 2, 3)))
            self.assertTrue(wait_for(lambda: "RING TALK 1 2 3" in fake.received))
            br.stop = True
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
