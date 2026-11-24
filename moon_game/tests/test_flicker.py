"""A reader flickering on a card (card gone / back several times a second) must count as one
placement, not many. Uses a fake board on a virtual serial port."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from game.engine import GameEngine                      # noqa: E402
from game import hardware                               # noqa: E402
from game.hardware import HardwareBridge, Board         # noqa: E402
from test_serial_bridge import FakeBoard, wait_for      # noqa: E402


@unittest.skipUnless(hasattr(os, "openpty"), "needs a Unix pseudo-terminal (not available on Windows)")
class FlickerTest(unittest.TestCase):
    def test_flicker_on_a_door_card_knocks_once(self):
        tmp = tempfile.mkdtemp()
        try:
            eng = GameEngine(tmp)
            eng.register_uid("04AA0001", "bakery")
            eng.register_uid("04AA0002", "door_ben")
            eng.new_game(); eng.start_introduction(); eng.set_player_name("T"); eng.skip_practice(); eng.finish_introduction(); eng.report_done(eng.continue_huddle(None)["script"]["move"])
            br = HardwareBridge(eng, lambda e: None)
            fake = FakeBoard("esp32-1")
            b = Board(fake.path)
            br.boards[fake.path] = b
            threading.Thread(target=br._run_board, args=(b,), daemon=True).start()
            self.assertTrue(wait_for(lambda: b.device_id == "esp32-1"))
            fake.send("NFC 04AA0001")                                   # set down at the bakery
            self.assertTrue(wait_for(lambda: eng.state["move_seq"] == 1))
            eng.report_done(1)
            fake.send("NFC NONE"); time.sleep(hardware.REMOVE_GRACE_S + 0.3)   # really lifted
            fake.send("NFC 04AA0002")                                   # set down on Ben's door
            self.assertTrue(wait_for(lambda: eng.state.get("visit") is not None))
            knocks = lambda: sum(1 for ev in eng.state["events"] if ev["kind"] == "knock")
            for _ in range(6):                                           # flicker for ~2 seconds
                fake.send("NFC NONE"); time.sleep(0.15)
                fake.send("NFC 04AA0002"); time.sleep(0.15)
            time.sleep(hardware.REMOVE_GRACE_S + 0.3)
            self.assertEqual(knocks(), 1)
            br.stop = True
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
