"""Rules tests for case version 3.0 (New map.pdf: 6 places + 3 doors; see game/content.py).

Run:  cd moon_game && python3 -m unittest discover -s tests -v

Hardware-style events go through GameEngine.scan() exactly as the serial bridge does (device id
"esp32-N" + card UID); simulator events use "sim:bot_N" + "SIM:<place or door>".
Resident questions are tested with the keyword fallback (no API key in tests); the server uses
the same engine.npc_answer() with topics from Claude in production.
"""

import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from game import content as C                       # noqa: E402
from game.engine import GameEngine                  # noqa: E402
from game import dialogue as D                      # noqa: E402

UIDS = {loc: f"04A1B2C3{i:02X}" for i, loc in enumerate(C.CARD_IDS)}


def make_engine(tmp):
    eng = GameEngine(tmp)
    for card, uid in UIDS.items():
        eng.register_uid(uid, card)
    start(eng)
    return eng


def start(eng):
    eng.new_game("en")
    eng.start_introduction()
    eng.set_player_name("Tester")
    eng.finish_introduction()
    r = eng.continue_huddle(None)                  # the kickoff huddle: the player skips their turn
    eng.report_done(r["script"]["move"])


def tap(eng, dev, card, done=True):
    """Place a reader on a card, then lift it (like a person tapping a card)."""
    r = eng.scan(dev, UIDS[card])
    eng.tag_removed(dev)
    if done and r.get("status") in ("moved", "returned"):
        eng.report_done(r["seq"])
    return r


def back(eng, dev, view=None):
    """Bring the partner back to the Town Square (free): part 1 of the huddle, then the player's turn
    (view, or Skip), then part 2. The part-2 result is returned as r["huddle2"]."""
    r = tap(eng, dev, "square")
    if r.get("status") == "returned":
        r["huddle2"] = eng.continue_huddle(view)
        eng.report_done(r["huddle2"]["script"]["move"])
    return r


def trip(eng, dev, card):
    """Go out from the square to one place, then come back."""
    r = tap(eng, dev, card)
    back(eng, dev)
    return r


def trip_any(eng, dev, card):
    """A trip that may go to an already searched place (confirmed on screen), then back to the square."""
    r = eng.scan(dev, UIDS[card])
    eng.tag_removed(dev)
    if r.get("status") == "needs_confirm":
        r = eng.confirm_repeat(r["pending_id"], True)
    eng.report_done(r["seq"])
    back(eng, dev)
    return r


# Four trips that find neither the Theater photo (E5) nor the Bell Tower log (E6): Nora is home afterwards
FOUR_TRIPS_NO_KEY_CLUES = ("bakery", "warehouse", "bakery", "warehouse")


def tap_confirm(eng, dev, card):
    """Go back to an already-searched place and confirm on screen."""
    r = eng.scan(dev, UIDS[card])
    eng.tag_removed(dev)
    r = eng.confirm_repeat(r["pending_id"], True)
    eng.report_done(r["seq"])
    return r


def ask_npc(eng, text):
    """What the server does for a question while a door is open (keyword topics, no model)."""
    npc = eng.state["visit"]["npc"]
    return eng.npc_answer(D.classify_rules(npc, text), "")


def request_text(system, messages):
    """Everything a partner model is sent, as one string."""
    content = messages[0]["content"]
    parts = [b["text"] for b in system] + ([content] if isinstance(content, str) else [b["text"] for b in content])
    return "".join(parts)


def said(result, speaker):
    return " ".join(i["text"] for i in result["script"]["items"] if i["speaker"] == speaker)


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.e = make_engine(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def st(self):
        return self.e.public_state()

    # ---------------------------------------------------------------- basics on the new map
    def test_new_game(self):
        s = self.st()
        self.assertEqual(s["moves_remaining"], 8)
        self.assertEqual({b["location"] for b in s["bots"].values()}, {"square"})
        self.assertEqual([e["id"] for e in s["unlocked"]], ["E0"])
        self.assertEqual(s["phase"], "investigation")
        self.assertEqual(sorted(C.LOCATIONS), ["bakery", "bell_tower", "garden", "square", "theater", "warehouse"])
        self.assertNotIn("bridge", C.LOCATIONS)
        self.assertNotIn("small_dock", C.LOCATIONS)
        self.assertEqual(sorted(C.DOORS), ["door_ben", "door_iris", "door_nora"])
        self.assertEqual(len(C.CARD_IDS), 9)
        self.assertEqual(C.EVIDENCE_IDS, ["E0", "E1", "E3", "E4", "E5", "E6"])     # old IDs kept, E2/E7 gone

    def test_duplicate_and_same_place(self):
        r = self.e.scan("esp32-1", UIDS["bakery"])
        self.assertEqual(r["status"], "moved")
        self.e.report_done(r["seq"])
        self.assertEqual(self.e.scan("esp32-1", UIDS["bakery"])["status"], "duplicate")
        self.e.tag_removed("esp32-1")
        self.assertEqual(self.e.scan("esp32-1", UIDS["bakery"])["status"], "already_here")
        self.assertEqual(self.st()["moves_remaining"], 7)

    # ---------------------------------------------------------------- the square is the base
    def test_square_reaches_every_place(self):
        for loc in C.LOCATION_IDS:
            if loc != "square":
                self.assertEqual(trip(self.e, "esp32-1", loc)["status"], "moved", loc)
        self.assertEqual(self.st()["moves_remaining"], 3)
        self.assertEqual(len(self.st()["unlocked"]), 6)

    def test_must_come_back_before_going_on(self):
        tap(self.e, "esp32-1", "bakery")
        r = tap(self.e, "esp32-1", "bell_tower")                     # a road on the map, but not how the team moves
        self.assertEqual(r["status"], "go_back_first")
        self.assertIn("Town Square", r["message"])
        self.assertEqual(self.st()["moves_remaining"], 7)

    def test_only_one_partner_out_at_a_time(self):
        tap(self.e, "esp32-1", "bakery")
        r = tap(self.e, "esp32-2", "garden")
        self.assertEqual(r["status"], "one_out")
        self.assertIn("The Detective", r["message"])
        self.assertEqual(self.st()["moves_remaining"], 7)
        back(self.e, "esp32-1")
        self.assertEqual(tap(self.e, "esp32-2", "garden")["status"], "moved")

    def test_return_is_free_and_starts_a_huddle(self):
        tap(self.e, "esp32-2", "theater")
        r = self.e.scan("esp32-2", UIDS["square"])
        self.assertEqual(r["status"], "returned")
        self.assertEqual(self.st()["moves_remaining"], 7)
        items = r["script"]["items"]
        self.assertIn("walks back with you", items[0]["text"])
        modes = [(i["speaker"], i.get("mode")) for i in items if i["kind"] == "llm"]
        # part 1: the Reporter recaps, the Magician questions her about the trip, she answers,
        # then the Detective asks the player what they think
        self.assertEqual(modes, [("bot_2", "huddle_recap"), ("bot_3", "huddle_probe"),
                                 ("bot_2", "huddle_probe_reply"), ("bot_1", "huddle_ask")])
        self.assertEqual([i.get("target") for i in items if i["kind"] == "llm"][1:3], ["bot_2", "bot_3"])
        self.e.report_done(r["seq"])
        self.assertTrue(self.st()["huddle_wait"])
        # nobody leaves until the player has had their say (or skipped)
        self.e.tag_removed("esp32-2")
        self.assertEqual(self.e.scan("esp32-3", UIDS["garden"])["status"], "huddle_wait")
        self.e.tag_removed("esp32-3")
        # part 2 is an exchange: one partner proposes, another pushes back on them, the first answers;
        # the Detective sums up the disagreement last
        r2 = self.e.continue_huddle("I think the photo clears Ben.")
        llm = [i for i in r2["script"]["items"] if i["kind"] == "llm"]
        self.assertEqual([(i["speaker"], i["mode"]) for i in llm],
                         [("bot_4", "huddle_opinion"), ("bot_3", "huddle_challenge"), ("bot_4", "huddle_rebut"),
                          ("bot_1", "huddle_summary")])
        self.assertEqual((llm[1]["target"], llm[2]["target"]), ("bot_4", "bot_3"))
        self.assertTrue(all(i.get("player_question") == "I think the photo clears Ben."
                            for i in llm if i["mode"] != "huddle_rebut"))
        self.assertIn("7 trips left", r2["script"]["items"][-1]["text"])
        self.assertEqual(self.e.scan("esp32-3", UIDS["garden"])["status"], "busy")
        self.e.tag_removed("esp32-3")
        self.e.report_done(r2["script"]["move"])
        self.assertFalse(self.st()["huddle_wait"])
        self.assertEqual(self.e.scan("esp32-3", UIDS["garden"])["status"], "moved")

    def test_detective_returning_still_sums_up_last(self):
        tap(self.e, "esp32-1", "bakery")
        r = back(self.e, "esp32-1")
        modes = [(i["speaker"], i.get("mode")) for i in r["script"]["items"] + r["huddle2"]["script"]["items"]
                 if i["kind"] == "llm"]
        self.assertEqual(modes[0], ("bot_1", "huddle_recap"))
        self.assertEqual(modes[-1], ("bot_1", "huddle_summary"))
        # recap, probe, reply, ask | opinion, challenge, rebut, third voice, summary
        self.assertEqual(len(modes), 9)
        self.assertIn(("bot_1", "huddle_ask"), modes)

    def test_huddle_summary_is_kept_under_the_trip_clue(self):
        tap(self.e, "esp32-2", "theater")
        r = back(self.e, "esp32-2")["huddle2"]
        item = r["script"]["items"][-2]
        self.assertEqual(item["mode"], "huddle_summary")
        self.assertTrue(self.e.record_huddle(item["huddle"], "Ben and Iris were together at 20:20.", r["script"]["id"]))
        self.assertFalse(self.e.record_huddle(item["huddle"], "again", r["script"]["id"]))      # no duplicates
        h = self.st()["huddles"]
        self.assertEqual((h[0]["evidence"], h[0]["move"], h[0]["place"]), ("E5", 1, "theater"))
        self.e.new_game()
        self.assertEqual(self.st()["huddles"], [])

    def test_kickoff_summary_goes_under_the_first_clue(self):
        self.e.new_game()
        self.e.start_introduction()
        r = self.e.set_player_name("Mia")
        self.assertEqual(r["script"]["items"][-1]["mode"], "huddle_ask")          # the player is asked first
        self.e.finish_introduction()
        self.assertTrue(self.st()["huddle_wait"])
        r = self.e.continue_huddle("Let's start at the bakery.")
        item = next(i for i in r["script"]["items"] if i.get("mode") == "huddle_summary")
        self.assertEqual(item["huddle"]["evidence"], "E0")
        self.assertTrue(item["huddle"]["kickoff"])

    def test_trip_report_has_no_remote_responder(self):
        r = tap(self.e, "esp32-2", "theater")
        speakers = {i["speaker"] for i in r["script"]["items"]}
        self.assertEqual(speakers, {"narrator", "bot_2"})
        llm = [i for i in r["script"]["items"] if i["kind"] == "llm"]
        self.assertEqual(llm[-1]["mode"], "discovery")                       # asks the player
        # early trips end with ONE next step: the resident's door here (the Theater: Iris), then the square
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["trip_reminder_door"].format(npc="Iris"))
        self.assertNotIn("knock", " ".join(i.get("text", "") for i in r["script"]["items"][:-1]))
        back(self.e, "esp32-2")
        r = tap(self.e, "esp32-2", "bell_tower")                              # no resident there
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["trip_reminder"])
        back(self.e, "esp32-2")
        r = tap(self.e, "esp32-2", "garden")                                  # third trip: no reminder
        self.assertNotIn("Town Square", " ".join(i.get("text", "") for i in r["script"]["items"]))
        self.assertNotIn("knock", C.EVIDENCE["E1"]["text_en"])                # the clue is only the clue

    def test_huddle_context_knows_the_trip(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben")
        self.e.leave_visit()
        back(self.e, "esp32-1")
        ctx = D.build_context(self.e, "bot_1", "huddle_summary")
        self.assertEqual(ctx["last_trip"]["place"], "Bakery")
        self.assertIn("Ben", ctx["last_trip"]["doors"][0])
        self.assertTrue(ctx["last_trip"]["back_at_square"])

    # ---------------------------------------------------------------- the new map (New map.pdf)
    def test_map_roads_exactly_as_printed(self):
        want = {frozenset(e) for e in [("square", "bakery"), ("square", "bell_tower"), ("square", "warehouse"),
                                       ("square", "garden"), ("square", "theater"), ("bakery", "bell_tower"),
                                       ("bell_tower", "warehouse"), ("warehouse", "garden"), ("garden", "theater")]}
        self.assertEqual({frozenset(e) for e in C.MAP_EDGES}, want)
        self.assertEqual(len(C.MAP_EDGES), 9)
        for a, b in C.MAP_EDGES:                                   # two-way
            self.assertIn(b, C.ROADS[a])
            self.assertIn(a, C.ROADS[b])
        self.assertEqual(sorted(C.ADJACENCY["square"]), ["bakery", "bell_tower", "garden", "theater", "warehouse"])
        for loc in C.LOCATION_IDS:
            if loc != "square":
                self.assertEqual(C.ADJACENCY[loc], ["square"])
        self.assertEqual(set(C.MAP_POS), set(C.LOCATION_IDS))
        x, y = C.MAP_POS["square"]                                 # layout as in the PDF
        self.assertTrue(C.MAP_POS["bakery"][0] < x and C.MAP_POS["bakery"][1] < y)
        self.assertTrue(C.MAP_POS["bell_tower"][0] > x and C.MAP_POS["bell_tower"][1] < y)
        self.assertTrue(C.MAP_POS["warehouse"][0] > x)
        self.assertTrue(C.MAP_POS["garden"][0] > x and C.MAP_POS["garden"][1] > y)
        self.assertTrue(C.MAP_POS["theater"][0] < x and C.MAP_POS["theater"][1] > y)
        self.assertEqual(C.loc_name("bell_tower"), "Bell Tower")

    def test_removed_places_never_search_or_use_a_trip(self):
        self.e.config["retired_cards"] = {"047AD710CE2A81": "bridge", "C9A79829": "small_dock"}
        for uid in ("047AD710CE2A81", "C9A79829", "SIM:BRIDGE", "SIM:SMALL_DOCK"):
            r = self.e.scan("esp32-1", uid)
            self.e.tag_removed("esp32-1")
            self.assertEqual(r["status"], "retired_card", uid)
            self.assertIn("isn't a place we can search", r["message"])
        s = self.st()
        self.assertEqual(s["moves_remaining"], 8)
        self.assertEqual({b["location"] for b in s["bots"].values()}, {"square"})
        self.assertEqual([e["id"] for e in s["unlocked"]], ["E0"])
        self.assertNotIn("E2", C.EVIDENCE)
        self.assertNotIn("E7", C.EVIDENCE)

    def test_old_bridge_and_dock_cards_move_to_retired_on_load(self):
        self.e.config["nfc_registry"]["047AD710CE2A81"] = "bridge"
        self.e.config["nfc_registry"]["C9A79829"] = "small_dock"
        self.e.save_config()
        e2 = GameEngine(self.tmp)
        self.assertEqual(e2.config["retired_cards"], {"047AD710CE2A81": "bridge", "C9A79829": "small_dock"})
        self.assertEqual(len(e2.config["nfc_registry"]), len(C.CARD_IDS))       # the 9 real cards are kept
        self.assertEqual(e2.config["bindings"]["esp32-4"], "bot_4")
        e2.save_config()
        e3 = GameEngine(self.tmp)                                                 # still known after a save
        start(e3)
        self.assertEqual(e3.scan("esp32-2", "C9A79829")["status"], "retired_card")
        self.assertEqual(e3.public_state()["moves_remaining"], 8)

    def test_four_square_spots_any_partner_any_spot(self):
        spots = ["0400000000AA01", "0400000000AA02", "0400000000AA03"]
        for u in spots:
            self.assertTrue(self.e.register_uid(u, "square")["ok"])
        squares = [u for u, l in self.e.config["nfc_registry"].items() if l == "square"]
        self.assertEqual(len(squares), 4)                                  # the old square card is kept too
        # bots standing on any square spot, crossing over: nothing happens, nothing is said
        for dev, u in (("esp32-1", spots[2]), ("esp32-2", spots[0]), ("esp32-3", UIDS["square"]), ("esp32-4", spots[1]),
                       ("esp32-1", spots[0]), ("esp32-2", spots[2])):
            r = self.e.scan(dev, u)
            self.e.tag_removed(dev)
            self.assertEqual(r["status"], "square_spot")
            self.assertEqual(r["message"], "")
        self.assertEqual(self.st()["moves_remaining"], 8)
        # out to a place, then back onto a different square spot than it left from: a normal return + huddle
        tap(self.e, "esp32-4", "bakery")
        r = self.e.scan("esp32-4", spots[2])
        self.assertEqual(r["status"], "returned")
        self.assertEqual(self.st()["bots"]["bot_4"]["location"], "square")
        # a fifth square card replaces the oldest; one spot can be forgotten on its own
        self.e.register_uid("0400000000AA04", "square")
        squares = [u for u, l in self.e.config["nfc_registry"].items() if l == "square"]
        self.assertEqual(len(squares), 4)
        self.assertNotIn(UIDS["square"], squares)
        self.e.clear_registration("square", "0400000000AA04")
        self.assertEqual(len([l for l in self.e.config["nfc_registry"].values() if l == "square"]), 3)
        self.assertEqual(self.e.config["nfc_registry"][UIDS["bakery"]], "bakery")
        # other places still keep exactly one card
        self.e.register_uid("0400000000BB01", "bakery")
        self.assertEqual(len([l for l in self.e.config["nfc_registry"].values() if l == "bakery"]), 1)

    def test_square_spot_registered_by_scanning(self):
        self.e.start_registration("square")
        self.assertEqual(self.e.scan("esp32-2", "0400000000CC01")["status"], "registered")
        self.assertEqual(self.e.config["nfc_registry"][UIDS["square"]], "square")    # first spot still there
        self.assertEqual(self.e.config["nfc_registry"]["0400000000CC01"], "square")

    def test_the_bridge_is_still_in_the_story(self):
        e6 = C.EVIDENCE["E6"]["text_en"]
        self.assertIn("across the bridge", e6)
        self.assertIn("not a place we can search", e6)
        self.assertIn("at least ten minutes' walk from the Theater", e6)
        self.assertIn("这座桥不设搜查点，距剧院至少步行十分钟", C.EVIDENCE["E6"]["text_zh"])
        self.assertIn("Ben and Iris", C.EVIDENCE["E5"]["text_en"])
        self.assertNotIn("dock", C.PUBLIC_SETTING["en"].lower())
        self.assertNotIn("dock_crate", C.NPC_TOPICS["iris"])

    def test_doors_belong_to_their_place_and_are_free(self):
        for place, door in (("bakery", "door_ben"), ("theater", "door_iris"), ("garden", "door_nora")):
            with self.subTest(door=door):
                start(self.e)
                r = tap(self.e, "esp32-1", door)                      # at the square: not here
                self.assertEqual(r["status"], "knock_wrong_place")
                left = self.st()["moves_remaining"]
                tap(self.e, "esp32-1", place)
                self.assertEqual(self.st()["moves_remaining"], left - 1)
                r = self.e.scan("esp32-1", UIDS[door])
                self.assertIn(r["status"], ("knock_open", "knock_no_answer"))
                self.assertEqual(self.st()["moves_remaining"], left - 1)  # knocking is free
                self.assertEqual(self.e.scan("esp32-1", UIDS[door])["status"], "duplicate")   # no double knock
                self.e.tag_removed("esp32-1")
                self.e.leave_visit()
                other = {"door_ben": "door_iris", "door_iris": "door_nora", "door_nora": "door_ben"}[door]
                self.assertEqual(tap(self.e, "esp32-1", other)["status"], "knock_wrong_place")

    def test_repeat_place_needs_confirm(self):
        trip(self.e, "esp32-2", "garden")
        r = tap(self.e, "esp32-2", "garden")
        self.assertEqual(r["status"], "needs_confirm")
        self.assertEqual(self.st()["moves_remaining"], 7)
        r = self.e.confirm_repeat(r["pending_id"], True)
        self.assertTrue(r["repeat"])
        self.assertIsNone(r["new_evidence"])
        self.e.report_done(r["seq"])
        self.assertEqual(self.st()["moves_remaining"], 6)

    def test_unknown_tag_and_device(self):
        self.assertEqual(self.e.scan("esp32-1", "DEADBEEF")["status"], "unknown_card")
        self.assertEqual(self.e.scan("esp32-9", UIDS["bakery"])["status"], "unknown_device")
        self.assertEqual(self.st()["moves_remaining"], 8)

    def test_two_devices_at_once(self):
        results = []
        barrier = threading.Barrier(2)

        def go(dev, loc):
            barrier.wait()
            results.append(self.e.scan(dev, UIDS[loc]))
        ts = [threading.Thread(target=go, args=a) for a in (("esp32-1", "bakery"), ("esp32-2", "garden"))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual([r["status"] for r in results].count("moved"), 1)
        self.assertEqual(self.st()["moves_remaining"], 7)

    def test_eight_trips_then_final_discussion(self):
        for loc in ("bakery", "warehouse", "garden", "theater", "bell_tower"):
            self.assertEqual(trip(self.e, "esp32-1", loc)["status"], "moved")
        self.assertEqual(len(self.st()["unlocked"]), 6)
        for loc in ("bakery", "theater"):                                # trips 6 and 7: repeats
            self.assertEqual(trip_any(self.e, "esp32-1", loc)["status"], "moved")
        r = self.e.scan("esp32-4", UIDS["garden"])                    # 8th: a repeat place → confirm
        r = self.e.confirm_repeat(r["pending_id"], True)
        self.e.report_done(r["seq"])
        self.assertEqual(self.st()["phase"], "investigation")         # still out: can knock on Nora's door
        self.assertEqual(tap(self.e, "esp32-4", "door_nora")["status"], "knock_open")
        self.e.leave_visit()
        r = self.e.scan("esp32-4", UIDS["square"])                    # coming back is free even at 0
        self.assertEqual(r["status"], "returned")
        self.e.report_done(r["seq"])
        self.assertEqual(self.st()["phase"], "investigation")         # the player's turn comes first
        r2 = self.e.continue_huddle("It has to be Nora.")
        self.assertIn("last trip", r2["script"]["items"][-1]["text"])
        self.e.report_done(r2["script"]["move"])
        self.assertEqual(self.st()["phase"], "final_discussion")
        self.e.tag_removed("esp32-4")
        self.assertEqual(self.e.scan("esp32-4", UIDS["warehouse"])["status"], "no_moves")
        self.assertEqual(self.st()["moves_remaining"], 0)

    def test_sim_same_rules(self):
        r = self.e.scan("sim:bot_1", "SIM:BAKERY")
        self.assertEqual(r["status"], "moved")
        self.e.report_done(r["seq"])
        self.assertEqual(self.e.scan("sim:bot_1", "SIM:BAKERY")["status"], "duplicate")
        self.e.tag_removed("sim:bot_1")
        self.assertEqual(self.e.scan("sim:bot_1", "SIM:WAREHOUSE")["status"], "go_back_first")

    def test_restore_does_not_replay(self):
        r = self.e.scan("esp32-1", UIDS["bakery"])
        self.e.report_done(r["seq"])
        e2 = GameEngine(self.tmp)
        self.assertEqual(e2.public_state()["moves_remaining"], 7)
        self.assertTrue(e2.public_state()["restored_needs_check"])
        self.assertEqual(e2.scan("esp32-1", UIDS["bakery"], "hardware-sync")["status"], "already_here")

    def test_old_case_save_is_not_reused(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.state["content_version"] = "1.0"
        self.e._save()
        e2 = GameEngine(self.tmp)
        s = e2.public_state()
        self.assertTrue(s["content_updated"])
        self.assertEqual(s["phase"], "setup")
        self.assertEqual([e["id"] for e in s["unlocked"]], ["E0"])
        self.assertEqual(len(e2.config["nfc_registry"]), len(C.CARD_IDS))   # cards kept

    def test_unknown_place_card_is_dropped(self):
        self.e.config["nfc_registry"]["C9A79829"] = "dock"
        self.e.save_config()
        e2 = GameEngine(self.tmp)
        self.assertNotIn("C9A79829", e2.config["nfc_registry"])
        start(e2)
        self.assertEqual(e2.scan("esp32-1", "C9A79829")["status"], "unknown_card")

    def test_registration_accepts_doors_and_never_moves_a_card(self):
        self.e.start_registration("door_ben")
        self.assertEqual(self.e.scan("esp32-1", UIDS["garden"])["status"], "already_registered")
        self.e.tag_removed("esp32-1")
        self.assertEqual(self.e.scan("esp32-1", "04D0000001")["status"], "registered")
        self.assertEqual(self.e.config["nfc_registry"]["04D0000001"], "door_ben")

    def test_intro_waits_for_name(self):
        self.e.new_game()
        r = self.e.start_introduction()
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["ask_name"])
        self.assertFalse(self.e.finish_introduction()["ok"])
        self.assertIn("Mia", self.e.set_player_name("Mia")["script"]["items"][0]["text"])
        self.assertTrue(self.e.finish_introduction()["ok"])

    def test_no_card_talk_in_narration(self):
        for k, v in C.NARRATION["en"].items():
            self.assertNotIn("scan", v.lower(), k)
            self.assertNotIn(" card", v.lower(), k)

    # ---------------------------------------------------------------- doors and visits
    def test_knock_needs_partner_at_the_place(self):
        r = tap(self.e, "esp32-1", "door_ben")             # Detective is still at the square
        self.assertEqual(r["status"], "knock_wrong_place")
        self.assertIsNone(self.st()["visit"])
        self.assertEqual(self.st()["moves_remaining"], 8)

    def test_knock_costs_no_visit_and_allows_two_questions(self):
        tap(self.e, "esp32-1", "bakery")
        r = self.e.scan("esp32-1", UIDS["door_ben"])        # set down on the door and left there
        self.assertEqual(r["status"], "knock_open")
        kinds = [i["kind"] for i in r["script"]["items"]]
        self.assertIn("sfx", kinds)                                  # knock sound
        # the partner standing at the bakery goes along and greets Ben
        self.assertIn("The Detective goes with you", r["script"]["items"][0]["text"])
        # order at the door: the resident greets first, then the partner, then how many questions
        order = [(i["speaker"], i.get("mode")) for i in r["script"]["items"] if i["kind"] != "sfx"]
        # the partner (not the narrator) tells Ben the player has two questions
        self.assertEqual(order[1:], [("ben", None), ("bot_1", "visit_greet"), ("bot_1", None)])
        self.assertEqual(r["script"]["items"][-1]["text"], "Tester has two quick questions for you, Ben.")
        self.assertEqual(r["script"]["items"][3]["text"], C.NPC_LINES["en"]["greet_ben_first"])   # after knock + door
        self.assertEqual(self.st()["moves_remaining"], 7)
        self.assertEqual(self.st()["visit"]["questions_left"], 2)
        r = ask_npc(self.e, "Did you complain about the festival?")
        self.assertEqual(r["script"]["items"][-1]["mode"], "visit_aside")   # partner's quiet word
        r = ask_npc(self.e, "What happened to your cart?")
        self.assertIsNone(self.st()["visit"])                       # door closes after two questions
        self.assertIn("closes the door", said(r, "narrator"))
        # the same reader still resting on the door card does not knock again
        self.assertEqual(self.e.scan("esp32-1", UIDS["door_ben"])["status"], "duplicate")

    def test_no_double_knock_while_door_is_open(self):
        tap(self.e, "esp32-1", "bakery")
        self.assertEqual(tap(self.e, "esp32-1", "door_ben")["status"], "knock_open")
        # reader lifted and put back on the same door while it is still open: ignored, silently
        r = tap(self.e, "esp32-1", "door_ben")
        self.assertEqual(r["status"], "duplicate")
        self.assertEqual(r["message"], "")

    def test_no_repeated_note_when_nora_is_away(self):
        tap(self.e, "esp32-2", "garden")
        self.assertEqual(tap(self.e, "esp32-2", "door_nora")["status"], "knock_no_answer")
        self.assertEqual(tap(self.e, "esp32-2", "door_nora")["status"], "duplicate")

    def test_second_visit_greeting(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben")
        self.e.leave_visit()
        r = tap(self.e, "esp32-1", "door_ben")
        self.assertIn(C.NPC_LINES["en"]["greet_ben_again"], [i.get("text") for i in r["script"]["items"]])

    def test_leaving_and_moving_close_the_door(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben")
        self.assertTrue(self.e.leave_visit()["ok"])
        self.assertIsNone(self.st()["visit"])
        tap(self.e, "esp32-1", "door_ben")
        back(self.e, "esp32-1")
        self.assertIsNone(self.st()["visit"])

    # ---------------------------------------------------------------- acceptance tests 1-11
    def test_A01_bakery_alone_never_names_nora(self):
        r = tap(self.e, "esp32-1", "bakery")
        fixed = " ".join(i.get("text", "") for i in r["script"]["items"] if i["kind"] == "fixed")
        self.assertNotIn("Nora", fixed)
        self.assertNotIn("Nora", C.EVIDENCE["E1"]["text_en"] + C.EVIDENCE["E1"]["text2_en"])
        tap(self.e, "esp32-1", "door_ben")
        r = ask_npc(self.e, "Who borrowed your cart last night?")
        self.assertEqual(self.e.e1_stage(), 2)                      # testimony unlocked
        self.assertNotIn("Nora", said(r, "ben"))
        e1 = next(e for e in self.st()["unlocked"] if e["id"] == "E1")
        self.assertNotIn("Nora", e1["text"])
        self.assertIn("never saw their face", e1["text"])

    def test_A02_photo_alone_does_not_name_the_mover(self):
        tap(self.e, "esp32-3", "theater")
        e5 = C.EVIDENCE["E5"]["text_en"]
        self.assertNotIn("Nora", e5)
        self.assertNotIn("bridge", e5.lower())
        ctx = D.build_context(self.e, "bot_1", "answer", "Who did it?")
        self.assertNotIn("E6", [e["id"] for e in ctx["unlocked_evidence"]])

    def test_A03_log_alone_shows_no_face(self):
        tap(self.e, "esp32-4", "bell_tower")
        e6 = C.EVIDENCE["E6"]["text_en"]
        self.assertIn("could not be seen", e6)
        for name in ("Nora", "Ben", "Iris"):
            self.assertNotIn(name, e6)

    def test_A04_photo_and_log_rule_out_ben_and_iris(self):
        e5, e6 = C.EVIDENCE["E5"]["text_en"], C.EVIDENCE["E6"]["text_en"]
        self.assertIn("20:20", e5)
        self.assertIn("20:20", e6)
        self.assertIn("Ben and Iris", e5)
        self.assertIn("crescent-shaped frame", e6)                  # it really was the lantern
        self.assertIn("one person moved the lantern alone", C.PUBLIC_SETTING["en"])
        self.assertIn("ten minutes", " ".join(C.REVEAL_REASONING["en"]))

    def test_A05_nora_away_until_fourth_move(self):
        tap(self.e, "esp32-2", "garden")
        r = tap(self.e, "esp32-2", "door_nora")
        self.assertEqual(r["status"], "knock_no_answer")
        self.assertIn("out of town", r["script"]["items"][-2]["text"])            # the note on the door
        self.assertEqual((r["script"]["items"][-1]["speaker"], r["script"]["items"][-1]["text"]),
                         ("bot_2", C.NPC_LINES["en"]["nora_away_bot_2"]))      # then the partner: back to the square
        self.assertIn("square", r["script"]["items"][-1]["text"])
        self.assertIsNone(self.st()["visit"])
        back(self.e, "esp32-2")
        trip(self.e, "esp32-1", "bakery")
        trip(self.e, "esp32-1", "warehouse")
        self.assertFalse(self.st()["nora_home"])                    # 3 trips done
        tap(self.e, "esp32-3", "theater")                          # 4th trip: still out
        self.assertFalse(self.st()["nora_home"])
        r = back(self.e, "esp32-3")                                 # word reaches the huddle
        self.assertTrue(self.st()["nora_home"])
        self.assertIn("Nora has just come back home", " ".join(i.get("text", "") for i in r["script"]["items"]))
        tap_confirm(self.e, "esp32-2", "garden")
        self.assertEqual(tap(self.e, "esp32-2", "door_nora")["status"], "knock_open")

    def _nora_home(self, *also):
        """Four trips (Nora is home afterwards), plus any extra places; then the Caretaker goes to the Garden."""
        for loc in FOUR_TRIPS_NO_KEY_CLUES + also:
            trip_any(self.e, "esp32-1", loc)
        tap(self.e, "esp32-2", "garden")

    def test_A06_no_confession_without_photo_and_log(self):
        self._nora_home()
        for _ in range(3):
            tap(self.e, "esp32-2", "door_nora")
            for q in ("Was it you who moved the lantern?", "Where were you last night?"):
                r = ask_npc(self.e, q)
                self.assertNotIn("it was me", said(r, "nora").lower())
        self.assertFalse(self.e.state["nora"]["confessed"])
        self.assertIn("home", said(r, "nora"))
        # repeated pressing without evidence: the partner at the door says what's missing
        self.assertTrue(any(i["text"] == C.NPC_LINES["en"]["press_hint"] for i in r["script"]["items"]))   # nothing found yet

    def test_A06b_evidence_but_unrelated_question_no_confession(self):
        self._nora_home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "Do you have a warehouse key?")
        self.assertFalse(self.e.state["nora"]["confessed"])

    def test_A07_confession_with_evidence_and_natural_challenge(self):
        phrasings = ["Where were you really at twenty past eight last night?",
                     "Your story doesn't add up, Nora.",
                     "Be honest with us. Did you take the lantern to the warehouse?",
                     "We think you're the one who wheeled it over the bridge. Admit it."]
        for q in phrasings:
            with self.subTest(q=q):
                start(self.e)
                self._nora_home("theater", "bell_tower")
                tap(self.e, "esp32-2", "door_nora")
                r = ask_npc(self.e, q)
                self.assertTrue(self.e.state["nora"]["confessed"], q)
                self.assertIn("it was me", said(r, "nora").lower())

    def test_A08_correct_answer_without_ever_asking_nora(self):
        trip(self.e, "esp32-3", "theater")
        trip(self.e, "esp32-4", "bell_tower")
        self.assertTrue(self.e.open_answer()["ok"])
        r = self.e.submit_answer({"who": "nora", "reason": "photo plus log"}, confirmed=True)
        self.assertEqual(r["result"]["level"], "solved")
        self.assertFalse(r["result"]["nora_confessed"])
        self.assertEqual(r["result"]["answer"]["reason"], "photo plus log")

    def test_A08b_ben_or_iris_lose_and_reveal_explains(self):
        for who in ("ben", "iris"):
            with self.subTest(who=who):
                start(self.e)
                tap(self.e, "esp32-1", "bakery")
                self.e.open_answer()
                r = self.e.submit_answer({"who": who}, confirmed=True)
                self.assertEqual(r["result"]["level"], "wrong")
                self.assertTrue(r["result"]["timeline"])
                self.assertIn("Theater photo", " ".join(r["result"]["reasoning"]))
                self.assertEqual(r["result"]["missed_key"], ["E5", "E6"])

    def test_A08c_answer_must_be_confirmed_and_named(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.open_answer()
        r = self.e.submit_answer({"who": "nora"}, confirmed=False)
        self.assertFalse(r["ok"])
        self.assertIn("Nora", r["readback"])
        self.assertIsNone(self.st()["result"])
        self.assertEqual(self.e.submit_answer({"who": "unclear"}, confirmed=True)["fields"], ["who"])
        self.assertEqual(self.e.submit_answer({"who": "nora"}, confirmed=True)["result"]["level"], "solved")
        self.assertFalse(self.e.submit_answer({"who": "ben"}, confirmed=True)["ok"])    # only once

    def test_A09_confession_is_permanent(self):
        self._nora_home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "Was it you?")
        r = ask_npc(self.e, "So you moved it?")
        self.assertNotIn(C.NPC_LINES["en"]["nora_denial"], said(r, "nora"))
        self.assertIn("it was me", said(r, "nora").lower())
        tap(self.e, "esp32-2", "door_nora")
        r = ask_npc(self.e, "Where were you last night?")
        self.assertNotIn(C.NPC_LINES["en"]["nora_lie"], said(r, "nora"))
        self.assertEqual(self.e.npc_persona(), "nora_after")

    def test_confession_is_remembered_after_long_talk(self):
        self._nora_home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        r = ask_npc(self.e, "It was you, wasn't it?")
        for it in r["script"]["items"]:                            # what the page plays gets recorded
            if it["kind"] == "fixed":
                self.e.add_line(it["speaker"], it["text"])
        self.e.leave_visit()
        for i in range(40):                                        # lots of talk pushes it out of recent_dialogue
            self.e.add_line("bot_1", f"filler {i}")
        ctx = D.build_context(self.e, "bot_1", "huddle_summary")
        self.assertIn("ADMITTED", ctx["nora_status"])
        self.assertIn("it was me", " ".join(x["said"] for x in ctx["resident_statements"]).lower())

    def test_partners_remember_the_whole_game(self):
        self.e.add_line("bot_3", "Remember the frayed rope, Lin: it's my favourite clue.")
        for i in range(400):                                       # a very long game
            self.e.add_line("bot_1", f"filler {i}")
        ctx = D.build_context(self.e, "bot_2", "answer", "What did the Magician say at the start?")
        self.assertIn("favourite clue", " ".join(ctx["whole_game_dialogue"]))
        self.assertEqual(len(ctx["recent_dialogue"]), 12)

    def test_recap_question_detection(self):
        for q in ("What do we know right now?", "what do we have so far", "Can you recap?",
                  "Sum it up for me", "Catch me up", "What have we found?"):
            self.assertTrue(D.RECAP_RE.search(q), q)
        for q in ("Where should we go next?", "Was it you?", "Who borrowed the cart?"):
            self.assertFalse(D.RECAP_RE.search(q), q)
        self.assertIn("recap", D.MAX_SENTENCES)

    def test_A10_new_game_clears_evidence_and_confession(self):
        self._nora_home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "It was you, wasn't it?")
        self.assertTrue(self.e.state["nora"]["confessed"])
        self.e.new_game()
        s = self.st()
        self.assertEqual([e["id"] for e in s["unlocked"]], ["E0"])
        self.assertFalse(self.e.state["nora"]["confessed"])
        self.assertFalse(s["nora_home"])
        self.assertIsNone(s["visit"])
        self.assertEqual(s["transcript"], [])
        self.assertEqual(len(self.e.config["nfc_registry"]), len(C.CARD_IDS))

    def test_A11_partners_only_see_unlocked_facts(self):
        tap(self.e, "esp32-1", "bakery")
        system, messages, ctx = D.build_request(self.e, {}, None, "bot_2", "answer", "Who did it?")
        blob = request_text(system, messages)
        for eid in ("E3", "E4", "E5", "E6"):
            self.assertNotIn(C.EVIDENCE[eid]["text_en"], blob, eid)
        self.assertNotIn("20:20", blob)
        self.assertNotIn(C.CASE_TRUTH["en"], blob)
        self.assertNotIn(C.EVIDENCE["E1"]["text2_en"], blob)       # Ben not asked yet
        self.assertNotIn("case_truth_revealed", ctx)

    def test_clue_times_are_public_and_backstage_times_are_not(self):
        self.assertIn("20:20", C.EVIDENCE["E5"]["text_en"])
        self.assertIn("not when the lantern was taken down", C.EVIDENCE["E6"]["text_en"])
        self.assertIn("around eight", C.EVIDENCE["E1"]["text2_en"])
        for eid in ("E0", "E3", "E4"):
            self.assertNotRegex(C.EVIDENCE[eid]["text_en"], r"\d\d:\d\d", eid)
        self.assertIn("at least ten minutes to walk from the Theater to the Bridge", C.PUBLIC_SETTING["en"])
        self.assertIn("20:15", " ".join(C.TIMELINE["en"]))
        for loc in ("theater", "bell_tower", "bakery", "garden", "warehouse"):
            trip(self.e, "esp32-1", loc)
        for mode in ("answer", "huddle_summary", "huddle_opinion", "final_discussion"):
            system, messages, ctx = D.build_request(self.e, {}, None, "bot_2", mode, "When was it taken?")
            blob = request_text(system, messages)
            for t in ("19:50", "20:00", "20:10", "20:15", "20:30"):
                self.assertNotIn(t, blob, (mode, t))

    def test_npc_models_never_get_the_truth(self):
        for k, v in C.NPC_KNOWLEDGE.items():
            if k != "nora_after":
                self.assertNotIn("20:20", v, k)
                self.assertNotIn("to repair it", v, k)
        self.assertNotIn("Nora", C.NPC_KNOWLEDGE["ben"])

    def test_partners_know_unsearched_places_and_repeat_visits(self):
        tap(self.e, "esp32-1", "bakery")
        ctx = D.build_context(self.e, "bot_1", "answer", "Where next?")
        self.assertIn("Bell Tower", ctx["places_not_yet_searched"])
        self.assertNotIn("Bakery", ctx["places_not_yet_searched"])
        tap(self.e, "esp32-1", "door_ben")
        self.assertEqual(self.e.state["visit"]["earlier_visits"], 0)
        self.e.leave_visit()
        tap(self.e, "esp32-1", "door_ben")
        self.assertEqual(self.e.state["visit"]["earlier_visits"], 1)

    def test_prompt_is_laid_out_for_caching(self):
        """Stable parts first with cache breakpoints; the full chunks of dialogue never change once written."""
        for i in range(45):
            self.e.add_line("bot_2", f"line {i}")
        system, messages, _ = D.build_request(self.e, {}, None, "bot_1", "answer", "Where next?")
        self.assertEqual(system[1]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        self.assertIn(C.VOICES["bot_1"], system[0]["text"])                # the role comes first
        self.assertIn(C.STYLE_RULES, system[1]["text"])
        content = messages[0]["content"]
        n = len(self.e.state["transcript"]) // D.TRANSCRIPT_CHUNK
        self.assertEqual(len(content), n + 1)                      # full chunks + the changing tail
        self.assertIn("cache_control", content[n - 1])
        self.assertNotIn("cache_control", content[-1])
        self.assertIn("Where next?", content[-1]["text"])
        marks = sum("cache_control" in b for b in system + content)
        self.assertLessEqual(marks, 4)
        # the next line appended later leaves the earlier chunks byte-identical (cache hits)
        before = [b["text"] for b in content[:n]]
        self.e.add_line("bot_3", "one more line")
        _, messages2, _ = D.build_request(self.e, {}, None, "bot_1", "chime")
        self.assertEqual([b["text"] for b in messages2[0]["content"][:n]], before)
        self.assertEqual(system[1]["text"], D.build_request(self.e, {}, None, "bot_1", "chime")[0][1]["text"])
        # nothing in the whole game is lost: every line is in the request
        blob = request_text(system, messages)
        self.assertIn("line 0", blob)
        self.assertIn("line 44", blob)

    def test_pause_takes_back_lines_that_were_never_spoken(self):
        tap(self.e, "esp32-2", "theater")
        r = back(self.e, "esp32-2", "I think the photo clears Ben")["huddle2"]
        sid, items = r["script"]["id"], r["script"]["items"]
        # the page prepared every line ahead (recorded with their places), then the player paused at line 2
        self.e.state["current_script_id"] = sid
        for i, it in enumerate(items):
            self.e.add_line(it["speaker"], f"line {i}", script_id=sid, idx=i)
            if it.get("mode") == "huddle_summary":
                self.e.record_huddle(it["huddle"], f"line {i}", sid)
        before = len(self.e.state["transcript"])
        res = self.e.drop_unspoken(sid, 2)
        self.assertEqual(res["dropped"], len(items) - 2)
        said = [t["text"] for t in self.e.state["transcript"]]
        self.assertIn("line 0", said); self.assertIn("line 1", said)            # heard (the 2nd was cut off)
        self.assertNotIn("line 2", said)
        self.assertEqual(len(self.e.state["transcript"]), before - (len(items) - 2))
        self.assertEqual(self.st()["huddles"], [])                                 # the summary was never heard
        self.assertEqual((self.st()["moves_remaining"], [e["id"] for e in self.st()["unlocked"]]), (7, ["E0", "E5"]))
        self.assertEqual(tap(self.e, "esp32-3", "garden")["status"], "moved")      # the next card still works

    def test_knock_then_door_sound_then_resident(self):
        tap(self.e, "esp32-1", "bakery")
        items = tap(self.e, "esp32-1", "door_ben")["script"]["items"]
        kinds = [i.get("sfx") or i["speaker"] for i in items]
        self.assertEqual(kinds[1:4], ["knock", "door_open", "ben"])       # once each; Ben speaks after the door opens
        self.assertEqual(kinds.count("knock"), 1)
        self.e.leave_visit()
        back(self.e, "esp32-1")
        tap(self.e, "esp32-1", "garden")
        items = tap(self.e, "esp32-1", "door_nora")["script"]["items"]     # Nora is away: no door opens
        self.assertIn("knock", [i.get("sfx") for i in items])
        self.assertNotIn("door_open", [i.get("sfx") for i in items])
        for f in ("knock", "door_open", "garden", "river"):
            self.assertTrue(os.path.exists(os.path.join(os.path.dirname(__file__), "..", "web", "sfx", f + ".mp3")), f)

    def test_truth_only_in_reveal(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.open_answer()
        self.e.submit_answer({"who": "nora"}, True)
        self.assertIn("case_truth_revealed", D.build_context(self.e, "bot_1", "reveal_reaction"))
        self.assertNotIn("case_truth_revealed", D.build_context(self.e, "bot_1", "answer"))


class NoraFollowUpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.e = make_engine(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def st(self):
        return self.e.public_state()

    def _home(self, *also):
        for loc in FOUR_TRIPS_NO_KEY_CLUES + also:
            trip_any(self.e, "esp32-1", loc)
        tap(self.e, "esp32-2", "garden")

    def test_hint_only_mentions_what_was_found(self):
        self._home("theater")                                      # E5 only
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "Was it you?")
        r = ask_npc(self.e, "Where were you last night?")
        texts = [i.get("text") for i in r["script"]["items"]]
        self.assertIn(C.NPC_LINES["en"]["press_hint_e5"], texts)
        self.assertFalse(self.e.state["nora"]["confessed"])

    def test_confession_closes_the_case_back_at_the_square(self):
        self._home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "It was you, wasn't it?")
        r = self.e.leave_visit()
        self.assertIn("Bring The Reporter back to the Town Square", " ".join(i.get("text", "") for i in r["script"]["items"]))
        r = self.e.scan("esp32-2", UIDS["square"])
        self.e.tag_removed("esp32-2")
        self.assertEqual(r["script"]["purpose"], "finale")
        modes = [(i["speaker"], i["mode"]) for i in r["script"]["items"] if i["kind"] == "llm"]
        self.assertEqual(modes[0], ("bot_2", "confession_recap"))
        self.assertEqual(modes[-1], ("bot_1", "case_closed"))
        self.assertEqual([m for _, m in modes].count("confession_reaction"), 2)
        self.assertFalse(self.st()["huddle_wait"])                   # nobody asks "where next?"
        done = self.e.report_done(r["seq"])
        self.assertEqual(done["reveal"]["result"]["level"], "solved")
        self.assertTrue(done["reveal"]["result"]["by_confession"])
        self.assertEqual(self.st()["phase"], "reveal")
        self.assertEqual(self.e.finish_reveal()["ok"], True)

    def test_nora_answers_the_question_but_keeps_her_story(self):
        self._home()                                               # no photo, no log
        tap(self.e, "esp32-2", "door_nora")
        r = self.e.npc_answer(["did_you_move"], "A note in my garden? Lots of people walk past my fence.")
        self.assertIn("Lots of people walk past", said(r, "nora"))
        self.assertIn("home", said(r, "nora"))                     # the fixed lie is always in it
        r = self.e.npc_answer(["other"], "Fine, it was me, I took it to the warehouse.")   # a model slipping
        self.assertNotIn("it was me", said(r, "nora").lower())
        self.assertFalse(self.e.state["nora"]["confessed"])

    def test_partner_asks_for_the_player(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben")
        r = self.e.npc_answer(["cart"], "", partner_question="Ben, who usually borrows your cart?")
        items = r["script"]["items"]
        self.assertEqual((items[0]["speaker"], items[0]["text"]), ("bot_1", "Ben, who usually borrows your cart?"))
        self.assertEqual(items[1]["speaker"], "ben")
        self.assertEqual(self.e.state["visit"]["questions_left"], 1)  # it used one of the two questions
        self.assertNotIn("visit_aside", [i.get("mode") for i in items])

    def test_after_confession_she_answers_the_actual_question(self):
        self._home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "Was it you?")
        r = self.e.npc_answer(["accusation"], "I panicked. I thought I'd be called a thief.")
        self.assertIn("I panicked", said(r, "nora"))
        tap(self.e, "esp32-2", "door_nora")
        r = self.e.npc_answer(["did_you_move"], "It wasn't me, I was home.")   # a model slipping back
        self.assertEqual(said(r, "nora"), C.NPC_LINES["en"]["nora_after_did"])


class ParsingTest(unittest.TestCase):
    def test_talking_to_the_partner_at_the_door(self):
        self.assertEqual(D.addressed_partner_at_start("Detective, what do you think?"), "bot_1")
        self.assertEqual(D.addressed_partner_at_start("Hey reporter, thoughts?"), "bot_2")
        self.assertIsNone(D.addressed_partner_at_start("The detective says you lied"))
        self.assertIsNone(D.addressed_partner_at_start("Was it you?"))
        self.assertEqual(D.addressed_partner_at_start("what do you think, reporter?"), "bot_2")

    def test_handing_the_question_to_the_partner(self):
        for q in ("do you have anything to ask Ben, reporter?", "You ask her.", "I don't know what to ask",
                  "Magician, can you ask him something?", "your turn", "what should I ask Nora?"):
            self.assertTrue(D.delegates_question(q), q)
        for q in ("Do you have a warehouse key?", "Did you ask Ben for the cart?", "Where were you last night?",
                  "Can you tell me about the rope?"):
            self.assertFalse(D.delegates_question(q), q)

    def test_trimming_keeps_the_question_and_the_suggestion(self):
        line = D.clean_line("Leave it to me, KC. Hmph. Locks. Ben, who else knew where the key was?", "visit_partner_ask", "en")
        self.assertTrue(line.endswith("who else knew where the key was?"), line)
        long = ("Two camps. " + "The Reporter wants Nora, and the Magician wants the cart at the Warehouse today. " * 4
                + "My suggestion: the Magician goes with you to the Garden.")
        self.assertIn("My suggestion", D.clean_line(long, "huddle_summary", "en"))
        self.assertEqual(D.clean_line("Hmph. I'm the Caretaker. I check hinges and wheels.", "intro", "en"),
                         "Hmph. I'm the Caretaker. I check hinges and wheels.")

    def test_stage_directions_are_never_read_aloud(self):
        for raw in ("*sighs* Well… it didn't grow legs and walk away.", "[angry] Hold on. We can't accuse her.",
                    "(laughs softly) Aha! Perhaps we've been asking the wrong question.",
                    "Hang on—that doesn't match what you said before. (frustrated)"):
            line = D.clean_line(raw, "answer", "en")
            self.assertNotRegex(line, r"[\[\]()*]|sighs|angry|laughs|frustrated", raw)
        self.assertEqual(D.clean_line("Wait—yes. That changes things.", "answer", "en"), "Wait—yes. That changes things.")
        self.assertIn("(Ben's account)", D.clean_line("The clue (Ben's account) says eight.", "answer", "en"))

    def test_each_partner_has_its_own_emotions(self):
        eng = GameEngine(tempfile.mkdtemp())
        for b, word in (("bot_1", "Hold on."), ("bot_2", "Seriously?"), ("bot_3", "Aha!"), ("bot_4", "Easy now.")):
            system, _, _ = D.build_request(eng, {}, None, b, "answer", "Hi")
            self.assertIn(word, system[0]["text"], b)
            self.assertIn("情绪与口语表达", system[0]["text"], b)            # the section in the role prompt

    def test_every_partner_has_a_distinct_voice(self):
        self.assertEqual(set(C.VOICES), set(C.BOT_IDS))
        system, _, _ = D.build_request(GameEngine(tempfile.mkdtemp()), {}, None, "bot_3", "answer", "Hi")
        self.assertIn(C.VOICES["bot_3"], " ".join(b["text"] for b in system))

    def test_final_answer_parsing(self):
        self.assertEqual(D.parse_answer_rules("It was Nora")["who"], "nora")
        self.assertEqual(D.parse_answer_rules("I think the baker did it")["who"], "ben")
        self.assertEqual(D.parse_answer_rules("Not Ben, it was Iris")["who"], "iris")
        self.assertEqual(D.parse_answer_rules("maybe Ben or Iris")["who"], "unclear")
        # playtest: naming one person and explaining with the other two
        self.assertEqual(D.parse_answer_rules("It was Nora. The photo shows Ben and Iris at the theater at 8:20.")["who"], "nora")
        self.assertEqual(D.parse_answer_rules("Ben and Iris were at the theater so it must be Nora")["who"], "nora")
        self.assertEqual(D.parse_answer_rules("I think it was Iris, because Ben and Nora were busy")["who"], "iris")

    def test_name_extraction(self):
        for s, name in [("I'm Ziyi", "Ziyi"), ("my name is ziyi ning", "Ziyi Ning"), ("Kai", "Kai"),
                        ("hmm I don't know what to say here", "")]:
            self.assertEqual(D.extract_name(s), name, s)

    def test_topic_fallback(self):
        self.assertIn("cart", D.classify_rules("ben", "Who borrowed your cart?"))
        self.assertIn("keys", D.classify_rules("iris", "Does anyone else have a key?"))
        self.assertEqual(D.classify_rules("nora", "Lovely garden you have"), ["other"])

    def test_formal_prompts_loaded(self):
        for b in C.BOT_IDS:
            text, src, formal = D.resolve_prompt(b, {})
            self.assertTrue(formal, b)


if __name__ == "__main__":
    unittest.main()
