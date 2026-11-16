"""Rules tests for case version 2.1 (see game/content.py).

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
        self.assertIn("small_dock", C.LOCATIONS)
        self.assertEqual(len(C.LOCATIONS), 8)
        self.assertEqual(sorted(C.DOORS), ["door_ben", "door_iris", "door_nora"])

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
        self.assertEqual(self.st()["moves_remaining"], 1)
        self.assertEqual(len(self.st()["unlocked"]), 8)

    def test_must_come_back_before_going_on(self):
        tap(self.e, "esp32-1", "bakery")
        r = tap(self.e, "esp32-1", "bridge")                         # a road on the map, but not how the team moves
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
        # part 1: the Reporter recaps, then the Detective asks the player what they think
        self.assertEqual(modes, [("bot_2", "huddle_recap"), ("bot_1", "huddle_ask")])
        self.e.report_done(r["seq"])
        self.assertTrue(self.st()["huddle_wait"])
        # nobody leaves until the player has had their say (or skipped)
        self.e.tag_removed("esp32-2")
        self.assertEqual(self.e.scan("esp32-3", UIDS["garden"])["status"], "huddle_wait")
        self.e.tag_removed("esp32-3")
        # part 2 reacts to the player's view; the Detective sums up last
        r2 = self.e.continue_huddle("I think the photo clears Ben.")
        modes = [(i["speaker"], i.get("mode")) for i in r2["script"]["items"] if i["kind"] == "llm"]
        self.assertEqual(modes, [("bot_3", "huddle_opinion"), ("bot_4", "huddle_opinion"), ("bot_1", "huddle_summary")])
        self.assertTrue(all(i.get("player_question") == "I think the photo clears Ben."
                            for i in r2["script"]["items"] if i["kind"] == "llm"))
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
        self.assertEqual(len(modes), 6)          # recap, ask, three opinions, summary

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
        self.assertEqual(r["script"]["items"][-1]["mode"], "discovery")       # ends by asking the player

    def test_huddle_context_knows_the_trip(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben")
        self.e.leave_visit()
        back(self.e, "esp32-1")
        ctx = D.build_context(self.e, "bot_1", "huddle_summary")
        self.assertEqual(ctx["last_trip"]["place"], "Bakery")
        self.assertIn("Ben", ctx["last_trip"]["doors"][0])
        self.assertTrue(ctx["last_trip"]["back_at_square"])

    def test_dock_is_a_red_herring_iris_explains(self):
        trip(self.e, "esp32-2", "small_dock")
        self.assertIn("E7", [e["id"] for e in self.st()["unlocked"]])
        self.assertNotIn("Nora", C.EVIDENCE["E7"]["text_en"])
        tap(self.e, "esp32-3", "theater")
        tap(self.e, "esp32-3", "door_iris")
        r = ask_npc(self.e, "Is that crate at the dock yours?")
        self.assertIn("backdrop cloth", said(r, "iris"))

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
        for loc in ("bakery", "bridge", "warehouse", "garden", "theater", "bell_tower", "small_dock"):
            self.assertEqual(trip(self.e, "esp32-1", loc)["status"], "moved")
        self.assertEqual(len(self.st()["unlocked"]), 8)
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
        self.assertEqual(r["script"]["items"][2]["text"], C.NPC_LINES["en"]["greet_ben_first"])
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
        self.assertIn("out of town", r["script"]["items"][-1]["text"])
        self.assertIsNone(self.st()["visit"])
        back(self.e, "esp32-2")
        trip(self.e, "esp32-1", "bakery")
        trip(self.e, "esp32-1", "bridge")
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
        for loc in ("bakery", "bridge", "warehouse", "small_dock") + also:
            trip(self.e, "esp32-1", loc)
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
                self.assertIn("E5", " ".join(r["result"]["reasoning"]))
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
        r = back(self.e, "esp32-2")["huddle2"]
        self.assertIn(C.NARRATION["en"]["submit_hint"], [i.get("text") for i in r["script"]["items"]])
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
        blob = "".join(b["text"] for b in system) + messages[0]["content"]
        for eid in ("E2", "E3", "E4", "E5", "E6"):
            self.assertNotIn(C.EVIDENCE[eid]["text_en"], blob, eid)
        self.assertNotIn("20:20", blob)
        self.assertNotIn(C.CASE_TRUTH["en"], blob)
        self.assertNotIn(C.EVIDENCE["E1"]["text2_en"], blob)       # Ben not asked yet
        self.assertNotIn("case_truth_revealed", ctx)

    def test_clue_times_are_public_and_backstage_times_are_not(self):
        self.assertIn("20:20", C.EVIDENCE["E5"]["text_en"])
        self.assertIn("not when the lantern was taken down", C.EVIDENCE["E6"]["text_en"])
        self.assertIn("around eight", C.EVIDENCE["E1"]["text2_en"])
        e7 = C.EVIDENCE["E7"]["text_en"]
        self.assertNotIn("19:", e7)
        self.assertIn("strong wind", e7)
        for eid in ("E0", "E2", "E3", "E4", "E7"):
            self.assertNotRegex(C.EVIDENCE[eid]["text_en"], r"\d\d:\d\d", eid)
        self.assertIn("at least ten minutes to walk from the Theater to the Bridge", C.PUBLIC_SETTING["en"])
        self.assertIn("20:15", " ".join(C.TIMELINE["en"]))
        for loc in ("theater", "bell_tower", "bakery", "garden", "warehouse", "bridge", "small_dock"):
            trip(self.e, "esp32-1", loc)
        for mode in ("answer", "huddle_summary", "huddle_opinion", "final_discussion"):
            system, messages, ctx = D.build_request(self.e, {}, None, "bot_2", mode, "When was it taken?")
            blob = "".join(b["text"] for b in system) + messages[0]["content"]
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

    def _home(self, *also):
        for loc in ("bakery", "bridge", "warehouse", "small_dock") + also:
            trip(self.e, "esp32-1", loc)
        tap(self.e, "esp32-2", "garden")

    def test_hint_only_mentions_what_was_found(self):
        self._home("theater")                                      # E5 only
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "Was it you?")
        r = ask_npc(self.e, "Where were you last night?")
        texts = [i.get("text") for i in r["script"]["items"]]
        self.assertIn(C.NPC_LINES["en"]["press_hint_e5"], texts)
        self.assertFalse(self.e.state["nora"]["confessed"])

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
