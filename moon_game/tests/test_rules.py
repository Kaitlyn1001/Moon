import io
"""Rules tests for case version 4.0 (New map.pdf: 6 places + 3 doors; two partners out at once, walking on along
the roads, tiredness, pats and phone calls; see game/content.py).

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


class FixedLegs:
    """Stands in for the engine's random generator: every partner tires after exactly `n` stops."""
    def __init__(self, n):
        self.n = n

    def randint(self, a, b):
        return self.n


def make_engine(tmp, tire_after=99):
    eng = GameEngine(tmp)
    eng.rng = FixedLegs(tire_after)              # most tests: nobody gets tired
    for card, uid in UIDS.items():
        eng.register_uid(uid, card)
    start(eng)
    return eng


def start(eng):
    eng.new_game("en")
    eng.start_introduction()
    eng.set_player_name("Tester")
    eng.skip_practice()                            # the placement practice has its own tests
    eng.finish_introduction()
    while eng.state.get("huddle_wait"):            # the kickoff huddle: the player skips both turns
        r = eng.continue_huddle(None)
        eng.report_done(r["script"]["move"])


def tap(eng, dev, card, done=True, choice="player"):
    """Place a reader on a card, then lift it (like a person tapping a card). At a door the partner first asks who
    asks; the helper answers with `choice` and returns the knock (choice=None: stop at the question)."""
    r = eng.scan(dev, UIDS[card])
    eng.tag_removed(dev)
    if done and r.get("status") in ("moved", "returned"):
        eng.report_done(r["seq"])
    if r.get("status") == "door_ask" and choice:
        r = {**eng.set_visit_choice(choice), "asked_first": r}
    return r


def identify_photo(eng):
    """What asking Ben or Iris about the woman in the red scarf does (tested for real in test_photo_two_stages)."""
    eng.state["unlocked"]["E5"]["stage"] = 2


def back(eng, dev, view=None):
    """Bring the partner back to the Town Square (free): part 1 of the huddle, then the player's turn
    (view, or Skip), then part 2. The part-2 result is returned as r["huddle2"]."""
    r = tap(eng, dev, "square")
    if r.get("status") == "returned" and eng.state.get("huddle_wait"):
        r["huddle2"] = eng.continue_huddle(view)              # two plans, then "which one?" (or a follow-up)
        eng.report_done(r["huddle2"]["script"]["move"])
        n = 3
        while eng.state.get("huddle_wait") and n < 6:
            r[f"huddle{n}"] = eng.continue_huddle(None)       # the player leaves it to the leader
            eng.report_done(r[f"huddle{n}"]["script"]["move"])
            n += 1
    return r


def trip(eng, dev, card):
    """Go out from the square to one place, then come back."""
    r = tap(eng, dev, card)
    back(eng, dev)
    return r


def three_clues(also=()):
    """Places for trips that find three new clues (Nora comes home after the third): `also` first, then filled up
    with places that hold neither the Theater photo (E5) nor the Bell Tower log (E6)."""
    places = list(also)
    for p in ("bakery", "warehouse", "garden"):
        if len(places) < C.NORA_RETURNS_AFTER_CLUES and p not in places:
            places.append(p)
    return places




def ask_npc(eng, text):
    """What the server does for a question while a door is open (keyword topics, no model)."""
    npc = eng.state["visit"]["npc"]
    return eng.npc_answer(D.classify_rules(npc, text), "", question=text)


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
    def test_three_partners_no_caretaker(self):
        self.assertEqual(C.BOT_IDS, ["bot_1", "bot_2", "bot_3"])
        self.assertNotIn("bot_4", C.BOTS)
        self.assertNotIn("Caretaker", " ".join(C.VOICES.values()) + C.PUBLIC_SETTING["en"] + C.NARRATION["en"]["opening"])
        self.assertEqual(self.e.scan("esp32-4", UIDS["bakery"])["status"], "unknown_device")
        self.assertEqual(D.detect_addressed_bot("caretaker, what do you think?"), None)

    def test_new_game(self):
        s = self.st()
        self.assertEqual((s["places_searched"], s["places_total"], s["active"]), (0, 5, None))
        self.assertNotIn("moves_remaining", s)                     # no trip budget any more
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
        self.assertEqual(self.st()["places_searched"], 1)

    # ---------------------------------------------------------------- the square is the base
    def test_square_reaches_every_place(self):
        for loc in C.LOCATION_IDS:
            if loc != "square":
                self.assertEqual(trip(self.e, "esp32-1", loc)["status"], "moved", loc)
        self.assertEqual(len(self.st()["unlocked"]), 6)
        self.assertEqual(self.st()["places_searched"], 5)

    def test_walk_on_along_the_roads(self):
        tap(self.e, "esp32-1", "bakery")
        r = tap(self.e, "esp32-1", "bell_tower")                     # Bakery-Bell Tower: walk on, no return first
        self.assertEqual(r["status"], "moved")
        self.assertEqual(self.st()["places_searched"], 2)
        r = tap(self.e, "esp32-1", "theater")                        # no road Bell Tower-Theater
        self.assertEqual(r["status"], "illegal")
        self.assertIn("Bakery", r["message"])
        self.assertEqual(self.st()["bots"]["bot_1"]["location"], "bell_tower")
        self.assertEqual(tap(self.e, "esp32-1", "warehouse")["status"], "moved")

    def test_two_partners_out_at_most(self):
        tap(self.e, "esp32-1", "bakery")
        self.assertEqual(tap(self.e, "esp32-2", "garden")["status"], "moved")
        self.assertEqual(self.st()["active"], "bot_2")               # the player goes with the one just set out
        r = tap(self.e, "esp32-3", "theater")
        self.assertEqual(r["status"], "two_out")
        self.assertIn("The Detective", r["message"])
        self.assertEqual(self.st()["bots"]["bot_3"]["location"], "square")
        back(self.e, "esp32-1")
        self.assertEqual(tap(self.e, "esp32-3", "theater")["status"], "moved")

    def test_shake_to_go_back_to_the_other_partner(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-2", "garden")
        r = tap(self.e, "esp32-1", "bell_tower")                     # the player is with the Reporter now
        self.assertEqual(r["status"], "pat_first")
        self.assertIn("shake", r["message"])
        self.assertEqual(self.e.focus("bot_3")["status"], "at_square")        # see wake_square
        self.assertEqual(self.e.focus("bot_2")["status"], "already_active")
        r = self.e.focus("bot_1")
        self.assertEqual(r["status"], "focused")
        self.assertEqual([(i["speaker"], i["mode"]) for i in r["script"]["items"]], [("bot_1", "resume")])
        self.assertEqual(self.st()["active"], "bot_1")
        self.assertEqual(tap(self.e, "esp32-1", "bell_tower")["status"], "moved")
        self.assertEqual(tap(self.e, "esp32-2", "theater")["status"], "pat_first")
    def test_partner_tires_rests_and_recovers(self):
        self.e.rng = FixedLegs(2)
        r = tap(self.e, "esp32-2", "bakery")
        self.assertNotIn("tired", [i.get("mode") for i in r["script"]["items"]])
        r = tap(self.e, "esp32-2", "bell_tower")                    # second stop: tired
        self.assertIn("tired", [i.get("mode") for i in r["script"]["items"]])
        self.assertEqual(r["script"]["items"][-1]["text"], self.e.N("tip_tired", bot="The Reporter",
                                                                    others="The Detective or The Magician"))
        self.assertTrue(self.st()["bots"]["bot_2"]["tired"])
        r = tap(self.e, "esp32-2", "warehouse")
        self.assertEqual(r["status"], "resting")                    # it stays put
        self.assertEqual(self.st()["bots"]["bot_2"]["location"], "bell_tower")
        tap(self.e, "esp32-3", "theater")                           # the player helps someone else meanwhile
        r = self.e.focus("bot_2")                                   # comes back: rested
        self.assertTrue(r["was_tired"])
        self.assertFalse(self.st()["bots"]["bot_2"]["tired"])
        self.assertEqual(tap(self.e, "esp32-2", "warehouse")["status"], "moved")

    def test_tired_partner_can_still_come_back_to_the_square(self):
        self.e.rng = FixedLegs(1)
        tap(self.e, "esp32-3", "garden")
        self.assertTrue(self.st()["bots"]["bot_3"]["tired"])
        r = back(self.e, "esp32-3")
        self.assertEqual(r["status"], "returned")
        self.assertFalse(self.st()["bots"]["bot_3"]["tired"])       # rested at the square
        self.assertIsNone(self.st()["active"])

    def test_no_phone_calls(self):
        tap(self.e, "esp32-1", "bakery")
        r = tap(self.e, "esp32-2", "theater")                       # both out: the player passes news on in person
        self.assertNotIn("sfx", [i["kind"] for i in r["script"]["items"]])
        self.assertFalse(hasattr(self.e, "phone_call"))
        self.assertFalse(hasattr(D, "detect_call"))

    def test_after_waking_the_square_the_reaction_and_the_plan_come_from_different_partners(self):
        """Playtest 2026-12-02: "I forgot" got "no worries" and the first plan from the same partner."""
        self.e.rng = FixedLegs(1)
        tap(self.e, "esp32-3", "garden")                            # the Magician rests at the Garden
        r = self.e.wake_square("bot_1")
        self.e.report_done(r["script"]["move"])
        r2 = self.e.continue_huddle("I forgot")
        items = [i for i in r2["script"]["items"] if i.get("mode")]
        modes = [i["mode"] for i in items]
        self.assertEqual(modes[:2], ["huddle_react", "huddle_opinion"])
        self.assertNotEqual(items[0]["speaker"], items[1]["speaker"])
        for a, b in zip(items, items[1:]):
            self.assertNotEqual(a["speaker"], b["speaker"], modes)   # nobody says two lines in a row

    def test_the_first_clue_found_points_at_the_case_file_board_once(self):
        r = tap(self.e, "esp32-2", "bakery")
        tips = [i for i in r["script"]["items"] if i.get("open_board")]
        self.assertEqual(len(tips), 1)
        self.assertEqual((tips[0]["speaker"], tips[0]["text"]), ("bot_2", C.BOARD_TIP["bot_2"]))
        modes = [i.get("mode") for i in r["script"]["items"]]
        self.assertLess(r["script"]["items"].index(tips[0]), modes.index("discovery"))   # the question stays last
        r = tap(self.e, "esp32-1", "theater")
        self.assertFalse([i for i in r["script"]["items"] if i.get("open_board")])     # only once a game
        for t in C.BOARD_TIP.values():
            self.assertNotRegex(t.lower(), r"\bscan|\bnfc|\btag\b|\bcard\b")

    def test_shaking_a_partner_at_the_square_wakes_the_team(self):
        self.e.rng = FixedLegs(1)
        tap(self.e, "esp32-2", "bakery")                            # tired right away: rests at the Bakery
        r = self.e.wake_square("bot_3")                             # the player walks back alone and shakes the Magician
        self.assertEqual(r["status"], "woken")
        self.assertEqual(set(r["awake"]), {"bot_1", "bot_3"})
        self.assertEqual([(i["speaker"], i["mode"]) for i in r["script"]["items"]], [("bot_3", "square_greet")])
        self.assertIsNone(self.st()["active"])
        self.e.report_done(r["script"]["move"])
        self.assertTrue(self.st()["huddle_wait"])                   # the player tells them what happened
        r2 = self.e.continue_huddle("The Reporter is resting at the Bakery; Ben's cart is gone.")
        # news first: a reaction and one follow-up question, then the team waits for the answer
        self.assertEqual([i["mode"] for i in r2["script"]["items"]], ["huddle_react", "huddle_followup"])
        self.e.report_done(r2["script"]["move"])
        self.assertTrue(self.st()["huddle_wait"])
        r2 = self.e.continue_huddle("Behind the bakery, the cart spot was empty.")
        self.assertEqual(r2["script"]["items"][-1]["mode"], "huddle_choose")
        self.assertNotIn("bot_2", {i["speaker"] for i in r2["script"]["items"]})
        self.e.report_done(r2["script"]["move"])
        r3 = self.e.continue_huddle("The Magician's plan.")
        self.e.report_done(r3["script"]["move"])
        self.assertEqual(tap(self.e, "esp32-3", "theater")["status"], "moved")
        self.assertEqual(self.e.wake_square("bot_2")["status"], "wrong_phase")   # not at the square
    def test_huddle_leaves_out_the_partner_still_out(self):
        tap(self.e, "esp32-1", "bakery")                            # the Detective stays out
        tap(self.e, "esp32-2", "theater")
        r = back(self.e, "esp32-2")
        items = r["script"]["items"] + r["huddle2"]["script"]["items"] + r["huddle3"]["script"]["items"]
        self.assertNotIn("bot_1", {i["speaker"] for i in items})
        summary = [i for i in items if i.get("mode") == "huddle_summary"][0]
        self.assertEqual(summary["speaker"], "bot_3")               # someone at the square sums up instead
        self.assertEqual(self.st()["bots"]["bot_1"]["location"], "bakery")
    def test_return_starts_a_short_huddle_where_the_player_speaks_twice(self):
        tap(self.e, "esp32-2", "theater")
        r = self.e.scan("esp32-2", UIDS["square"])
        self.assertEqual(r["status"], "returned")
        items = r["script"]["items"]
        self.assertIn("walks back with you", items[0]["text"])
        # part 1: the Reporter says what she found, the Detective asks the player — then the team waits
        # ...another partner reacts to the news first, then the Detective asks the player
        self.assertEqual([(i["speaker"], i.get("mode")) for i in items if i["kind"] == "llm"],
                         [("bot_2", "huddle_recap"), ("bot_3", "huddle_react"), ("bot_1", "huddle_ask")])
        self.e.report_done(r["seq"])
        self.assertTrue(self.st()["huddle_wait"])
        self.e.tag_removed("esp32-2")
        # part 2: two partners propose two different plans, the Detective asks the player to choose — waits again
        r2 = self.e.continue_huddle("I think Ben is innocent.")
        llm = [i for i in r2["script"]["items"] if i["kind"] == "llm"]
        first, second = llm[0]["speaker"], llm[1]["speaker"]
        self.assertEqual((first, second), ("bot_3", "bot_2"))     # three partners: the returner proposes too
        self.assertEqual([(i["speaker"], i["mode"]) for i in llm],
                         [(first, "huddle_opinion"), (second, "huddle_challenge"), ("bot_1", "huddle_choose")])
        self.assertEqual(llm[1]["target"], first)
        self.e.report_done(r2["script"]["move"])
        self.assertTrue(self.st()["huddle_wait"])
        # part 3: the player chooses; the Detective wraps up in a sentence — and that's it
        r3 = self.e.continue_huddle("Let's do the Magician's plan.")
        self.assertEqual([(i["speaker"], i.get("mode")) for i in r3["script"]["items"]], [("bot_1", "huddle_summary"), ("narrator", None)])
        self.assertEqual(r3["script"]["items"][-1]["text"], C.NARRATION["en"]["next_step"])
        self.e.report_done(r3["script"]["move"])
        self.assertFalse(self.st()["huddle_wait"])
        self.assertEqual(self.e.scan("esp32-3", UIDS["garden"])["status"], "moved")
        total = len(llm) + 3 + 1
        self.assertLessEqual(total, 7)                              # was up to 9 lines with one turn for the player
    def test_setting_a_partner_down_ends_the_talk_without_nagging(self):
        tap(self.e, "esp32-2", "theater")
        back_r = self.e.scan("esp32-2", UIDS["square"])
        self.e.tag_removed("esp32-2")
        self.e.report_done(back_r["seq"])
        self.assertTrue(self.st()["huddle_wait"])
        r = tap(self.e, "esp32-3", "garden")                         # the player just moves on
        self.assertEqual(r["status"], "moved")
        self.assertFalse(self.st()["huddle_wait"])

    def test_detective_returning_still_sums_up_last(self):
        tap(self.e, "esp32-1", "bakery")
        r = back(self.e, "esp32-1")
        modes = [(i["speaker"], i.get("mode")) for i in r["script"]["items"] + r["huddle2"]["script"]["items"]
                 + r["huddle3"]["script"]["items"] if i["kind"] == "llm"]
        self.assertEqual(modes[0], ("bot_1", "huddle_recap"))
        self.assertEqual(modes[-1], ("bot_1", "huddle_summary"))
        self.assertEqual(len(modes), 7)                   # recap, react, ask | plan, other plan, choose | wrap-up
    def test_huddle_summary_is_kept_under_the_trip_clue(self):
        tap(self.e, "esp32-2", "theater")
        r = back(self.e, "esp32-2")["huddle3"]
        item = r["script"]["items"][0]
        self.assertEqual(item["mode"], "huddle_summary")
        self.assertTrue(self.e.record_huddle(item["huddle"], "Ben and Iris were together at 20:20.", r["script"]["id"]))
        self.assertFalse(self.e.record_huddle(item["huddle"], "again", r["script"]["id"]))      # no duplicates
        h = self.st()["huddles"]
        self.assertEqual((h[0]["evidence"], h[0]["move"], h[0]["place"]), ("E5", r["script"]["move"], "theater"))
        self.e.new_game()
        self.assertEqual(self.st()["huddles"], [])
    def test_kickoff_summary_goes_under_the_first_clue(self):
        self.e.new_game()
        self.e.start_introduction()
        self.e.set_player_name("Mia")
        r = self.e.skip_practice()
        self.assertEqual(r["script"]["items"][-1]["mode"], "kickoff_ask")         # the player is asked first
        self.assertEqual(r["script"]["items"][-2]["text"], C.NARRATION["en"]["anything_unclear"])
        self.e.finish_introduction()
        self.assertTrue(self.st()["huddle_wait"])
        r = self.e.continue_huddle("I'm not sure, what do you think?")
        self.assertEqual(r["script"]["items"][-1]["mode"], "huddle_choose")
        r = self.e.continue_huddle("The first plan.")
        item = next(i for i in r["script"]["items"] if i.get("mode") == "huddle_summary")
        self.assertEqual(item["huddle"]["evidence"], "E0")
        self.assertTrue(item["huddle"]["kickoff"])
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["next_step"])

    def _fresh_kickoff(self):
        self.e.new_game(); self.e.start_introduction(); self.e.set_player_name("Mia")
        self.e.skip_practice(); self.e.finish_introduction()
        return self.e

    def test_the_player_names_a_place_and_that_is_the_plan(self):
        """Author, 2026-11-25: when the player says where to go, go there; no debate, no second check."""
        self._fresh_kickoff()
        r = self.e.continue_huddle("Let's start at the bakery.")
        self.assertEqual([i.get("mode") for i in r["script"]["items"]], ["huddle_go"])
        self.assertTrue(r["script"]["items"][0]["huddle"]["kickoff"])
        self.assertFalse(self.st()["huddle_wait"])
        self.e.report_done(r["script"]["move"])
        tap(self.e, "esp32-2", "theater")
        r = self.e.scan("esp32-2", UIDS["square"]); self.e.tag_removed("esp32-2"); self.e.report_done(r["seq"])
        r = self.e.continue_huddle("The Magician and I go to the bell tower")
        self.assertEqual([i.get("mode") for i in r["script"]["items"]], ["huddle_go"])
        self.assertEqual(r["script"]["items"][0]["huddle"]["evidence"], "E5")      # kept under the trip's clue
        # a question about a place is not a decision
        r = self._fresh_kickoff().continue_huddle("Should we go to the garden?")
        self.assertNotIn("huddle_go", [i.get("mode") for i in r["script"]["items"]])
        rules = D.MODE_INSTRUCTIONS["en"]["huddle_opinion"] + D.MODE_INSTRUCTIONS["en"]["huddle_challenge"]
        self.assertIn("never argue against a place you proposed before", rules)

    def test_the_name_is_used_rarely(self):
        self.assertNotIn("by name if you know it", str(D.MODE_INSTRUCTIONS))
        self.assertIn("Use the player's name rarely", io.open(D.__file__, encoding="utf-8").read())
        D._recent_lines = []
        self.assertEqual(D.limit_name("Right, Lyn. Which plan?", "Lyn"), "Right, Lyn. Which plan?")   # first time: kept
        self.assertEqual(D.limit_name("Lyn, does a note sound odd?", "Lyn"), "Does a note sound odd?")
        self.assertEqual(D.limit_name("What do you make of it, Lyn?", "Lyn"), "What do you make of it?")
        self.assertEqual(D.limit_name("Right, Lyn. Which parts do we know?", "Lyn"), "Right. Which parts do we know?")
        self.assertEqual(D.limit_name("I'm the Magician, and this is Lyn.", "Lyn"), "I'm the Magician, and this is Lyn.")
        for _ in range(5):
            D.limit_name("A line without it.", "Lyn")
        self.assertEqual(D.limit_name("Lyn, look here.", "Lyn"), "Lyn, look here.")               # long enough ago
        D._recent_lines = []

    def test_kickoff_with_no_idea_just_starts(self):
        self.e.new_game()
        self.e.start_introduction()
        self.e.set_player_name("Mia")
        self.e.skip_practice()
        self.e.finish_introduction()
        r = self.e.continue_huddle("idk")
        self.assertEqual([(i["speaker"], i.get("mode")) for i in r["script"]["items"]],
                         [("bot_1", "kickoff_start"), ("narrator", None)])
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["next_step"])
        self.assertFalse(self.st()["huddle_wait"])
        self.assertTrue(D.RULES_QUESTION_RE.search("how do I move?"))
        self.assertFalse(D.RULES_QUESTION_RE.search("I think the bakery"))
        self.assertNotIn("Five places lie", " ".join(C.NARRATION["en"][k] for k in ("next_step", "anything_unclear")))
        self.assertIn("Five places lie", C.NARRATION["en"]["places_intro"])
    def test_stage_two_news_is_answered_not_taken_as_a_choice(self):
        tap(self.e, "esp32-2", "theater")
        r = self.e.scan("esp32-2", UIDS["square"]); self.e.tag_removed("esp32-2"); self.e.report_done(r["seq"])
        r = self.e.continue_huddle("I'm not sure yet."); self.e.report_done(r["script"]["move"])
        self.assertEqual(r["script"]["items"][-1]["mode"], "huddle_choose")
        r = self.e.continue_huddle("wait, we also found the lantern already")      # news, not a choice
        self.assertEqual([i["mode"] for i in r["script"]["items"]], ["huddle_react", "huddle_choose"])
        self.e.report_done(r["script"]["move"])
        r = self.e.continue_huddle("the first one")
        self.assertEqual(r["script"]["items"][0]["mode"], "huddle_summary")
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["next_step"])
        self.assertTrue(C.NARRATION["en"]["next_step"].startswith("When you're ready, set that partner down"))

    def test_opening_lists_the_places_a_second_apart(self):
        items = self.e._intro_rest_items()
        places = [i for i in items if i.get("gap_ms") == 1000]
        self.assertEqual([i["text"] for i in places][1:], ["The Bakery.", "The Bell Tower.", "The Repair Shop.",
                                                          "The Garden.", "The Theater."])

    def test_a_decision_gets_a_short_answer(self):
        import re
        for t in ("ok", "lets go back to the town square", "ok maybe let me go to find the reporter first"):
            self.assertTrue(re.search(C.DECISION_RE, t, re.I), t)
        self.assertFalse(re.search(C.DECISION_RE, "who has a key?", re.I) and "?" not in "who has a key?")
        self.assertIn("ack", D.MAX_WORDS)
        self.assertNotIn("Our clues so far", D.fallback_line(self.e, "bot_3", "answer"))

    def test_after_a_clue_the_question_to_the_player_comes_last(self):
        r = tap(self.e, "esp32-2", "theater")
        self.assertEqual({i["speaker"] for i in r["script"]["items"]}, {"narrator", "bot_2"})
        self.assertEqual(r["script"]["items"][-1]["mode"], "discovery")       # nothing after "what do you think?"
        self.assertNotIn("knock", C.EVIDENCE["E1"]["text_en"])                # the clue is only the clue
        # tired (or the festival warning): the clue thought is brief and the LAST line holds the question
        self.e.rng = FixedLegs(1)
        back(self.e, "esp32-2")
        r = tap(self.e, "esp32-2", "garden")
        modes = [i.get("mode") for i in r["script"]["items"] if i["kind"] == "llm"]
        self.assertEqual(modes, ["discovery_brief", "tired"])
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
        for loc in C.LOCATION_IDS:                                 # moves follow the roads, nothing else
            self.assertEqual(sorted(C.ADJACENCY[loc]), sorted(C.ROADS[loc]))
        self.assertEqual(sorted(C.ADJACENCY["bell_tower"]), ["bakery", "square", "warehouse"])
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
        self.assertEqual((s["places_searched"], s["places_total"], s["active"]), (0, 5, None))
        self.assertNotIn("moves_remaining", s)                     # no trip budget any more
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
        self.assertEqual(e2.config["bindings"], {"esp32-1": "bot_1", "esp32-2": "bot_2", "esp32-3": "bot_3"})
        e2.save_config()
        e3 = GameEngine(self.tmp)                                                 # still known after a save
        start(e3)
        self.assertEqual(e3.scan("esp32-2", "C9A79829")["status"], "retired_card")
        self.assertEqual(e3.public_state()["places_searched"], 0)

    def test_four_square_spots_any_partner_any_spot(self):
        spots = ["0400000000AA01", "0400000000AA02", "0400000000AA03"]
        for u in spots:
            self.assertTrue(self.e.register_uid(u, "square")["ok"])
        squares = [u for u, l in self.e.config["nfc_registry"].items() if l == "square"]
        self.assertEqual(len(squares), 4)                                  # the old square card is kept too
        # bots standing on any square spot, crossing over: nothing happens, nothing is said
        for dev, u in (("esp32-1", spots[2]), ("esp32-2", spots[0]), ("esp32-3", UIDS["square"]), ("esp32-3", spots[1]),
                       ("esp32-1", spots[0]), ("esp32-2", spots[2])):
            r = self.e.scan(dev, u)
            self.e.tag_removed(dev)
            self.assertEqual(r["status"], "square_spot")
            self.assertEqual(r["message"], "")
        self.assertEqual(self.st()["move_seq"], 0)
        # out to a place, then back onto a different square spot than it left from: a normal return + huddle
        tap(self.e, "esp32-3", "bakery")
        r = self.e.scan("esp32-3", spots[2])
        self.assertEqual(r["status"], "returned")
        self.assertEqual(self.st()["bots"]["bot_3"]["location"], "square")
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
        for w in ("theater", "Theater", "剧院"):                      # no hint of the Theater clue before it's found
            self.assertNotIn(w, e6 + C.EVIDENCE["E6"]["text_zh"])
        self.assertIn("red scarf", C.EVIDENCE["E5"]["text_en"])
        self.assertNotIn("Iris", C.EVIDENCE["E5"]["text_en"])            # stage 1: the woman is not named
        self.assertIn("next to Iris", C.EVIDENCE["E5"]["text2_en"])
        self.assertNotIn("both say", C.EVIDENCE["E5"]["text2_en"])   # no claim about who was asked
        self.assertNotIn("ten minutes", C.PUBLIC_SETTING["en"])
        self.assertNotIn("dock", C.PUBLIC_SETTING["en"].lower())
        self.assertNotIn("dock_crate", C.NPC_TOPICS["iris"])
    def test_doors_belong_to_their_place_and_are_free(self):
        for place, door in (("bakery", "door_ben"), ("theater", "door_iris"), ("garden", "door_nora")):
            with self.subTest(door=door):
                start(self.e)
                r = tap(self.e, "esp32-1", door)                      # at the square: not here
                self.assertEqual(r["status"], "knock_wrong_place")
                tap(self.e, "esp32-1", place)
                r = self.e.scan("esp32-1", UIDS[door])
                self.assertEqual(r["status"], "door_ask")                       # who asks? before knocking
                self.assertEqual(self.e.scan("esp32-1", UIDS[door])["status"], "duplicate")   # no double ask
                r = self.e.set_visit_choice("player")
                self.assertIn(r["status"], ("knock_open", "knock_no_answer"))
                self.assertEqual(self.st()["bots"]["bot_1"]["location"], place)   # knocking is not a move
                self.assertEqual(self.e.scan("esp32-1", UIDS[door])["status"], "duplicate")   # no double knock
                self.e.tag_removed("esp32-1")
                self.e.leave_visit()
                other = {"door_ben": "door_iris", "door_iris": "door_nora", "door_nora": "door_ben"}[door]
                self.assertEqual(tap(self.e, "esp32-1", other)["status"], "knock_wrong_place")

    def test_repeat_place_just_recaps(self):
        trip(self.e, "esp32-2", "garden")
        r = tap(self.e, "esp32-2", "garden")                       # no trip budget: nothing to confirm
        self.assertEqual(r["status"], "moved")
        self.assertTrue(r["repeat"])
        self.assertIsNone(r["new_evidence"])
        self.assertEqual(r["script"]["items"][0], {"speaker": "bot_2", "kind": "fixed", "text": C.PASSING_LINE["bot_2"]})
        self.assertEqual(len(r["script"]["items"]), 1)
        self.assertEqual(self.st()["places_searched"], 1)
        self.assertFalse(self.st()["reporting"])
        # passing through the Garden on the way to Nora's door: the knock is not "busy"
        self.assertNotEqual(self.e.scan("esp32-2", UIDS["door_nora"])["status"], "busy")

    def test_unknown_tag_and_device(self):
        self.assertEqual(self.e.scan("esp32-1", "DEADBEEF")["status"], "unknown_card")
        self.assertEqual(self.e.scan("esp32-9", UIDS["bakery"])["status"], "unknown_device")
        self.assertEqual(self.st()["move_seq"], 0)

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
        self.assertEqual(self.st()["places_searched"], 1)

    def test_festival_warning_then_time_up_then_final_discussion(self):
        # time passes with every walk to a place (not with the number of places searched)
        walks = 0
        for loc in ("bakery", "warehouse", "garden", "theater", "bell_tower"):
            r = trip(self.e, "esp32-1", loc)
            walks += 1
        self.assertFalse(self.st()["time_up"])                     # all five searched, but time is left
        r = tap(self.e, "esp32-1", "garden")                        # 6th walk: the festival starts soon
        self.assertEqual(r["script"]["items"][-1]["mode"], "time_warning")
        self.assertTrue(self.st()["time_warning"])
        self.assertEqual(tap(self.e, "esp32-1", "door_nora")["status"], "knock_open")   # Nora came home after 3
        self.e.leave_visit()
        back(self.e, "esp32-1")
        tap(self.e, "esp32-3", "bakery")
        tap(self.e, "esp32-3", "bell_tower")
        r = tap(self.e, "esp32-3", "warehouse")                     # 9th walk: time is up
        self.assertEqual(r["script"]["items"][-1]["mode"], "time_up")
        self.assertTrue(self.st()["time_up"])
        self.assertEqual(tap(self.e, "esp32-3", "garden")["status"], "no_moves")   # nobody walks on now
        self.assertEqual(tap(self.e, "esp32-2", "theater")["status"], "no_moves")
        r = self.e.scan("esp32-3", UIDS["square"])                   # coming back still works
        self.e.tag_removed("esp32-3")
        modes = [i.get("mode") for i in r["script"]["items"] if i["kind"] != "sfx"]
        self.assertEqual(modes, [None, "huddle_recap", "final_sum_up", None])  # no questions to the player
        self.assertEqual(r["script"]["items"][-1]["text"], C.NARRATION["en"]["time_final"])
        self.assertNotIn("?", C.NARRATION["en"]["time_final"] + C.NARRATION["en"]["final_urge"])
        self.assertFalse(self.st()["huddle_wait"])
        self.e.report_done(r["seq"])
        self.assertEqual(self.st()["phase"], "final_discussion")

    def test_partners_only_know_what_they_saw_heard_or_were_told(self):
        tap(self.e, "esp32-2", "bell_tower")                         # the Reporter finds the log
        tap(self.e, "esp32-3", "theater")                            # the Magician, elsewhere, finds the photo
        ctx = D.build_context(self.e, "bot_3", "answer", "what now?")
        self.assertEqual([e["id"] for e in ctx["unlocked_evidence"]], ["E0", "E5"])
        self.assertEqual(ctx["clues_you_havent_heard_about"], 1)
        self.assertNotIn("watchman", " ".join(ctx["whole_game_dialogue"]))      # wasn't there to hear it
        self.e.add_line("player", "The Reporter found a log at the bell tower: the cart crossed the bridge at 20:20.",
                        kind="player")                               # the player tells the Magician
        ctx = D.build_context(self.e, "bot_3", "answer", "and?")
        # a mention only tells him something was found at the Bell Tower; the log itself he hasn't seen
        self.assertNotIn("E6", [e["id"] for e in ctx["unlocked_evidence"]])
        self.assertEqual([m["found_at"] for m in ctx["clues_only_mentioned_by_the_player"]], ["Bell Tower"])
        self.assertNotIn("E5", [e["id"] for e in D.build_context(self.e, "bot_1", "answer", "?")["unlocked_evidence"]])
        back(self.e, "esp32-3")                                      # at the square the Magician tells the Detective
        det = {e["id"] for e in D.build_context(self.e, "bot_1", "answer", "?")["unlocked_evidence"]}
        self.assertIn("E5", det)                                    # what the Magician saw himself
        self.assertNotIn("E6", det)                                 # only heard of, never seen: the Reporter still has it
        self.assertIn("Never solve the case for the player", C.STYLE_RULES)
        self.assertNotIn("20:20", C.STYLE_RULES)

    def test_photo_two_stages(self):
        for npc, door, q in (("iris", "door_iris", "Who is the woman in the red scarf in the photo?"),
                             ("ben", "door_ben", "Who's the lady next to you in the picture?")):
            with self.subTest(npc=npc):
                start(self.e)
                place = "theater" if npc == "iris" else "bakery"
                tap(self.e, "esp32-1", "theater")
                e5 = next(e for e in self.st()["unlocked"] if e["id"] == "E5")
                self.assertNotIn("Iris", e5["text"])                       # stage 1: the woman is unknown
                if place != "theater":
                    back(self.e, "esp32-1")
                    tap(self.e, "esp32-1", place)
                tap(self.e, "esp32-1", door)
                r = ask_npc(self.e, q)
                self.assertTrue(self.e.e5_identified())
                self.assertIn("red scarf", said(r, npc))
                self.assertIn(C.NARRATION["en"]["e5_unlocked"], [i.get("text") for i in r["script"]["items"]])
                e5 = next(e for e in self.st()["unlocked"] if e["id"] == "E5")
                self.assertIn("next to Iris", e5["text"])

    def test_early_accusation_of_nora_needs_evidence_that_holds(self):
        self._nora_home("theater", "bell_tower", identify=False)
        self.e.leave_visit() if self.e.state.get("visit") else None
        self.assertEqual(self.st()["accuse_mode"], "early")
        self.assertTrue(self.e.open_answer()["ok"])
        self.assertEqual(self.e.submit_answer({"who": "nora", "reason": ""}, True)["fields"], ["reason"])
        # a hunch is not evidence: the reason doesn't hold, Nora denies, the chance is used up
        self.assertTrue(self.e.reason_holds("ben and iris were at the rehearsal when the cart crossed the bridge"))
        self.assertFalse(self.e.reason_holds("we found the rope and the lantern"))
        r = self.e.submit_answer({"who": "nora", "reason": "She seems nervous and the rope was frayed"}, True)
        self.assertEqual(r["result"], "weak")
        self.assertIn(C.NPC_LINES["en"]["nora_denial"], [i.get("text") for i in r["script"]["items"]])
        self.assertEqual(self.st()["phase"], "investigation")
        self.assertEqual(self.st()["accuse_mode"], "none")
        self.assertEqual(self.e.open_answer()["error"], "early_used")
    def test_early_accusation_right_then_believe(self):
        self._nora_home("theater", "bell_tower")
        self.assertTrue(self.e.open_answer()["ok"])
        r = self.e.submit_answer({"who": "nora", "reason": "The rehearsal photo puts Ben and Iris on stage while "
                                  "the bell tower saw the cart cross the bridge at 20:30."}, True)
        self.assertTrue(r["decision"])
        self.assertEqual([i["speaker"] for i in r["script"]["items"]][1:], ["narrator", "nora", "narrator"])
        self.assertEqual(r["script"]["items"][0]["mode"], "accuse_support")
        self.assertIn("only wanted to fix it", r["script"]["items"][2]["text"])
        self.assertEqual(self.st()["phase"], "nora_decision")
        r = self.e.decide(True)
        self.assertEqual(r["result"]["level"], "solved")
        self.assertEqual(r["script"]["items"][0]["text"], C.NARRATION["en"]["result_believe"])
        self.assertEqual(self.st()["phase"], "reveal")

    def test_police_loses_with_the_reasons_shown(self):
        self._nora_home("theater", "warehouse")
        self.e.open_answer()
        r = self.e.submit_answer({"who": "nora", "reason": "Only Iris and Nora have keys, and the light was on at "
                                  "20:40 while Iris was on stage."}, True)   # the second route: keys + light
        self.assertTrue(r["decision"])
        r = self.e.decide(False)
        self.assertEqual(r["result"]["level"], "police")
        self.assertIn("soft cloth", r["script"]["items"][0]["text"])
        self.assertTrue(r["result"]["reasoning"])

    def test_wrong_early_accusation_silences_that_resident(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.open_answer()
        r = self.e.submit_answer({"who": "ben", "reason": "his cart"}, True)
        self.assertEqual(r["result"], "wrong")
        self.assertEqual(r["script"]["items"][0]["mode"], "accuse_support")
        self.assertIn("won't say a single word", r["script"]["items"][1]["text"])
        self.assertEqual(self.st()["phase"], "investigation")              # the game goes on
        self.assertEqual(self.st()["offended"], "ben")
        r = tap(self.e, "esp32-1", "door_ben")
        self.assertIn("without a word", r["script"]["items"][-1]["text"])
        self.assertIsNone(self.st()["visit"])                              # no questions
        # his account of the cart can't be had any more, so it isn't needed to finish
        self.assertNotIn(("E1", 2), self.e.required_clues()[1])

    def test_all_clues_then_final_accusation(self):
        for loc in ("bakery", "theater", "bell_tower", "warehouse", "garden"):
            trip(self.e, "esp32-1", loc)
        self.assertFalse(self.e.all_clues_found())                          # Ben's account and the woman still open
        self.e.state["unlocked"]["E1"]["stage"] = 2
        tap(self.e, "esp32-1", "theater")
        tap(self.e, "esp32-1", "door_iris")
        r = ask_npc(self.e, "Who is the woman in the red scarf?")
        self.assertTrue(self.e.all_clues_found())
        self.assertIn(C.NARRATION["en"]["all_found"], [i.get("text") for i in r["script"]["items"]])
        self.e.leave_visit()
        r = tap(self.e, "esp32-1", "square")                                # straight to the sum-up, no questions
        self.assertIn(C.NARRATION["en"]["final_urge"], [i.get("text") for i in r["script"]["items"]])
        self.assertFalse(self.st()["huddle_wait"])
        self.assertEqual(self.st()["accuse_mode"], "final")
        self.e.open_answer()
        r = self.e.submit_answer({"who": "iris"}, True)
        self.assertEqual(r["result"]["level"], "wrong")
        self.assertEqual(r["script"]["items"][0]["mode"], "accuse_support")    # a partner stands by the player
        self.assertEqual((r["script"]["items"][1]["speaker"], r["script"]["items"][1]["text"]),
                         ("iris", C.NPC_LINES["en"]["fool_iris"]))
    def test_tired_tip_when_the_other_partner_is_out(self):
        self.e.rng = FixedLegs(1)
        tap(self.e, "esp32-1", "bakery")                              # the Detective tires: first tip
        r = tap(self.e, "esp32-2", "garden")                          # the Reporter, out too, tires
        self.assertNotIn("Tip: the Reporter stays", r["script"]["items"][-1].get("text", ""))   # the tired tip is said once
        self.e.state["notices"]["tip_tired"] = False
        back(self.e, "esp32-2")
        r = tap(self.e, "esp32-2", "theater")
        self.assertEqual(r["script"]["items"][-1]["text"],
                         self.e.N("tip_tired_two", bot="The Reporter", other="The Detective"))

    def test_tips_come_when_they_are_needed(self):
        self.assertNotIn("shake", C.NARRATION["en"]["first_move_warning"])        # not all rules up front
        tap(self.e, "esp32-1", "bakery")
        r = tap(self.e, "esp32-2", "garden")                         # first time two partners are out
        self.assertIn("give the Detective a shake", r["script"]["items"][0]["text"])
        r = tap(self.e, "esp32-3", "theater")
        self.assertEqual(r["status"], "two_out")

    def test_sim_same_rules(self):
        r = self.e.scan("sim:bot_1", "SIM:BAKERY")
        self.assertEqual(r["status"], "moved")
        self.e.report_done(r["seq"])
        self.assertEqual(self.e.scan("sim:bot_1", "SIM:BAKERY")["status"], "duplicate")
        self.e.tag_removed("sim:bot_1")
        self.assertEqual(self.e.scan("sim:bot_1", "SIM:WAREHOUSE")["status"], "illegal")   # no Bakery-Repair Shop road

    def test_restore_does_not_replay(self):
        r = self.e.scan("esp32-1", UIDS["bakery"])
        self.e.report_done(r["seq"])
        e2 = GameEngine(self.tmp)
        self.assertEqual(e2.public_state()["places_searched"], 1)
        self.assertEqual(e2.public_state()["active"], "bot_1")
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
        self.assertFalse(self.e.finish_introduction()["ok"])          # the placement practice comes first
        self.e.skip_practice()
        self.assertTrue(self.e.finish_introduction()["ok"])

    def test_placement_practice_in_the_opening(self):
        self.e.new_game()
        r = self.e.start_introduction()
        # background, then the name question; nobody introduces themselves before the name
        self.assertEqual([i["speaker"] for i in r["script"]["items"]], ["narrator", "narrator", "narrator"])
        self.assertEqual(r["script"]["items"][1].get("scene"), "square_day")     # the morning picture from here
        r = self.e.set_player_name("Mia")
        items = r["script"]["items"]
        self.assertEqual([(i["speaker"], i.get("mode")) for i in items[1:4]],
                         [("bot_1", "intro"), ("bot_2", "intro"), ("bot_3", "intro")])   # after the name
        self.assertEqual(items[-1]["speaker"], "bot_1")
        self.assertIn("OK, Mia.", items[-1]["text"])
        self.assertIn("Theater", items[-1]["text"])
        self.assertEqual(self.st()["practice"], "to_place")
        # the wrong partner, then the wrong place: the Detective says what to do, nothing moves
        r = tap(self.e, "esp32-2", "theater")
        self.assertEqual(r["status"], "practice_hint")
        self.assertIn("I'm the Detective", r["script"]["items"][0]["text"])
        r = tap(self.e, "esp32-1", "bakery")
        self.assertEqual(r["status"], "practice_hint")
        self.assertEqual(self.st()["bots"]["bot_1"]["location"], "square")
        # the Detective at the Theater: no clue found, no walk counted
        r = tap(self.e, "esp32-1", "theater")
        self.assertEqual(r["status"], "practice")
        self.assertEqual(r["script"]["items"][0]["text"], C.NARRATION["en"]["practice_done"])
        self.assertEqual(self.st()["bots"]["bot_1"]["location"], "theater")
        self.assertEqual([e["id"] for e in self.st()["unlocked"]], ["E0"])
        self.assertEqual(self.st()["move_seq"], 0)
        self.assertFalse(self.e.finish_introduction()["ok"])
        # back on the square: the rest of the opening, then the kickoff as before
        r = tap(self.e, "esp32-1", "square")
        self.assertEqual(r["status"], "practice_finished")
        self.assertEqual(r["script"]["items"][0]["text"], C.NARRATION["en"]["practice_back"])
        self.assertEqual(r["script"]["items"][-1]["mode"], "kickoff_ask")
        self.assertEqual(self.st()["bots"]["bot_1"]["location"], "square")
        self.assertIsNone(self.st()["practice"])
        self.assertTrue(self.e.finish_introduction()["ok"])
        self.assertTrue(self.st()["huddle_wait"])
        self.assertEqual(self.st()["places_searched"], 0)

    def test_practice_can_be_skipped(self):
        self.e.new_game()
        self.e.start_introduction()
        self.e.set_player_name("")
        r = self.e.skip_practice()
        self.assertEqual(r["script"]["items"][-1]["mode"], "kickoff_ask")
        self.assertTrue(self.e.finish_introduction()["ok"])

    def test_no_card_talk_in_narration(self):
        for k, v in C.NARRATION["en"].items():
            v = " ".join(v) if isinstance(v, list) else v
            self.assertNotIn("scan", v.lower(), k)
            self.assertNotIn(" card", v.lower(), k)

    # ---------------------------------------------------------------- doors and visits
    def test_knock_needs_partner_at_the_place(self):
        r = tap(self.e, "esp32-1", "door_ben")             # Detective is still at the square
        self.assertEqual(r["status"], "knock_wrong_place")
        self.assertIsNone(self.st()["visit"])
        self.assertEqual(self.st()["move_seq"], 0)

    def test_the_partner_asks_who_asks_before_knocking(self):
        """Author, 2026-12-02: at the door the partner first asks who asks, then knocks."""
        tap(self.e, "esp32-1", "bakery")
        r = self.e.scan("esp32-1", UIDS["door_ben"])        # set down on the door and left there
        self.assertEqual(r["status"], "door_ask")
        self.assertIn("The Detective walks with you", r["script"]["items"][0]["text"])
        self.assertEqual(r["script"]["items"][1], {"speaker": "bot_1", "kind": "fixed",
                                                   "text": C.NPC_LINES["en"]["door_ask"].format(npc="Ben")})
        self.assertNotIn("sfx", [i["kind"] for i in r["script"]["items"]])      # nobody has knocked yet
        self.assertFalse(self.st()["visit"]["knocked"])
        r = self.e.door_not_a_choice()                       # "what?": asked once more
        self.assertEqual(r["script"]["items"][0]["text"], C.NPC_LINES["en"]["door_ask_again"].format(npc="Ben"))
        r = self.e.set_visit_choice("player")
        self.assertEqual(r["status"], "knock_open")
        items = r["script"]["items"]
        self.assertEqual(items[0]["text"], C.NPC_LINES["en"]["door_choice_player"])    # "I'll knock."
        self.assertEqual([i.get("sfx") for i in items if i["kind"] == "sfx"], ["knock", "door_open"])
        order = [(i["speaker"], i.get("mode")) for i in items if i["kind"] != "sfx"]
        # then Ben greets, the partner answers and tells Ben about the two questions
        self.assertEqual(order[1:], [("ben", None), ("bot_1", "visit_greet"), ("bot_1", None)])
        self.assertEqual(items[-1]["text"], "Tester has two quick questions for you, Ben.")
        self.assertTrue(self.st()["visit"]["knocked"])
        self.assertEqual(self.st()["visit"]["choice"], "player")
        r = ask_npc(self.e, "Did you complain about the festival?")
        self.assertEqual(r["script"]["items"][-1]["mode"], "visit_aside")
        r = ask_npc(self.e, "What happened to your cart?")
        self.assertIsNone(self.st()["visit"])                       # door closes after two questions
        self.assertEqual([i.get("sfx") for i in r["script"]["items"] if i["kind"] == "sfx"], ["door_close"])
        self.assertIn("closes the door", said(r, "narrator"))
        self.assertEqual(self.e.scan("esp32-1", UIDS["door_ben"])["status"], "duplicate")

    def test_door_choice_one_each_and_partner_asks_both(self):
        self.assertEqual(D.visit_choice("one each"), "each")
        self.assertEqual(D.visit_choice("i asked one and you ask one is okay"), "each")   # playtest: read as "you ask both"
        self.assertEqual(D.visit_choice("you ask both"), "partner")
        self.assertEqual(D.visit_choice("I'll ask"), "player")
        self.assertIsNone(D.visit_choice("Where were you last night?"))
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben", choice=None)
        r = self.e.set_visit_choice("each")
        self.assertEqual(r["script"]["items"][0]["text"], C.NPC_LINES["en"]["door_choice_each"])
        self.assertIn("We have two quick questions", r["script"]["items"][-1]["text"])
        r = ask_npc(self.e, "Who borrowed your cart?")
        self.assertNotIn("visit_aside", [i.get("mode") for i in r["script"]["items"]])   # the partner asks next
        r = self.e.npc_answer(["last_night"], "", partner_question="Ben, where did you go afterwards?")
        self.assertIsNone(self.st()["visit"])
        self.e.leave_visit()
        tap(self.e, "esp32-1", "door_ben", choice=None)
        self.e.set_visit_choice("partner")
        self.assertEqual(self.st()["visit"]["choice"], "partner")

    def test_walking_away_before_knocking(self):
        tap(self.e, "esp32-1", "bakery")
        tap(self.e, "esp32-1", "door_ben", choice=None)
        r = self.e.leave_visit()
        self.assertEqual([i["kind"] for i in r["script"]["items"]], ["fixed"])          # no door closes
        self.assertIsNone(self.st()["visit"])
        self.assertEqual(self.e.state.get("visits_count", {}).get("ben", 0), 0)       # never knocked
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
        tap(self.e, "esp32-3", "bell_tower")
        e6 = C.EVIDENCE["E6"]["text_en"]
        self.assertIn("could not be seen", e6)
        for name in ("Nora", "Ben", "Iris"):
            self.assertNotIn(name, e6)

    def test_A04_photo_and_log_rule_out_ben_and_iris(self):
        e5, e6, e3 = C.EVIDENCE["E5"]["text2_en"], C.EVIDENCE["E6"]["text_en"], C.EVIDENCE["E3"]["text_en"]
        self.assertIn("20:40", e5)                                  # photo at the end of the rehearsal...
        self.assertIn("Rehearsal 20:20 to 20:40", e5)               # ...that covers 20:20 to 20:40
        self.assertIn("nobody left", e5)
        self.assertIn("20:30", e6)                                  # the cart crossed inside that window
        self.assertIn("next to Iris", e5)
        self.assertIn("crescent-shaped frame", e6)                  # it really was the lantern
        self.assertIn("20:40", e3)                                  # the light in the repair shop
        self.assertIn("one person moved the lantern alone", C.PUBLIC_SETTING["en"])
        self.assertIn("Only Iris and Nora have keys", " ".join(C.REVEAL_REASONING["en"]))

    def test_A05_nora_away_until_fourth_move(self):
        tap(self.e, "esp32-2", "garden")
        r = tap(self.e, "esp32-2", "door_nora")
        self.assertEqual(r["status"], "knock_no_answer")
        self.assertIn("out of town", r["script"]["items"][-2]["text"])            # the note on the door
        self.assertEqual((r["script"]["items"][-1]["speaker"], r["script"]["items"][-1]["text"]),
                         ("bot_2", C.NPC_LINES["en"]["nora_away_bot_2"]))      # then the partner says what now
        self.assertIsNone(self.st()["visit"])
        back(self.e, "esp32-2")
        trip(self.e, "esp32-1", "bakery")
        self.assertFalse(self.st()["nora_home"])                    # 2 clues found
        r = tap(self.e, "esp32-3", "theater")                       # 3rd clue: word comes that she's home
        self.assertTrue(self.st()["nora_home"])
        self.assertNotIn("come back home", " ".join(i.get("text", "") for i in r["script"]["items"]))   # never announced
        back(self.e, "esp32-3")
        tap(self.e, "esp32-2", "garden")
        self.assertEqual(tap(self.e, "esp32-2", "door_nora")["status"], "knock_open")

    def _nora_home(self, *also, identify=True):
        """Trips that find three clues (Nora is home afterwards), the places in `also` among them; then the
        Reporter goes to the Garden. identify: the woman in the rehearsal photo is known to be Iris."""
        for loc in three_clues(also):
            trip(self.e, "esp32-1", loc)
        if identify and "theater" in also:
            identify_photo(self.e)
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
        ask_npc(self.e, "Do you have a repair shop key?")
        self.assertFalse(self.e.state["nora"]["confessed"])

    def test_A07b_evidence_put_to_nora_at_her_door_makes_her_explain(self):
        """Author, 2026-11-25: roughly the evidence is enough (the playtest's own words)."""
        self._nora_home("theater", "bell_tower")
        tap(self.e, "esp32-2", "door_nora")
        r = ask_npc(self.e, "ok nora, the bell tower recorded someone pushing the cart and the latern through the "
                            "bridge at 20:30 last night, and by that time ben and iris were at theater rehearsal")
        self.assertTrue(r.get("decision"))
        self.assertEqual(self.st()["phase"], "nora_decision")
        modes = [i.get("mode") for i in r["script"]["items"]]
        self.assertIn("accuse_support", modes)
        self.assertIn(C.NPC_LINES["en"]["nora_explains"], [i.get("text") for i in r["script"]["items"]])
        self.assertEqual(self.e.decide(True)["result"]["level"], "solved")

    def test_A07_nora_never_confesses_at_her_door(self):
        """Ending of 2026-11-24: without enough evidence she keeps her story at the door."""
        for q in ("Where were you really at twenty past eight last night?", "Your story doesn't add up, Nora.",
                  "The rope was frayed and we found the lantern. Admit it!"):
            with self.subTest(q=q):
                start(self.e)
                self._nora_home("theater", "bell_tower")
                tap(self.e, "esp32-2", "door_nora")
                r = ask_npc(self.e, q)
                self.assertFalse(self.e.state["nora"]["confessed"], q)
                self.assertIn("home", said(r, "nora"))
    def test_A08_final_accusation_of_nora_needs_no_reason(self):
        trip(self.e, "esp32-3", "theater")
        self.e.accuse_state()["final_ready"] = True
        self.assertTrue(self.e.open_answer()["ok"])
        r = self.e.submit_answer({"who": "nora", "reason": ""}, confirmed=True)
        self.assertTrue(r["decision"])
        r = self.e.decide(True)
        self.assertEqual(r["result"]["level"], "solved")
        self.assertFalse(r["result"]["nora_confessed"])
    def test_A08b_ben_or_iris_lose_and_reveal_explains(self):
        for who in ("ben", "iris"):
            with self.subTest(who=who):
                start(self.e)
                tap(self.e, "esp32-1", "bakery")
                self.e.accuse_state()["final_ready"] = True
                self.e.open_answer()
                r = self.e.submit_answer({"who": who}, confirmed=True)
                self.assertEqual(r["result"]["level"], "wrong")
                self.assertEqual(r["script"]["items"][0]["mode"], "accuse_support")
                self.assertEqual(r["script"]["items"][1]["speaker"], who)   # "what a fool"
                self.assertTrue(r["result"]["timeline"])
                self.assertIn("rehearsal photo", " ".join(r["result"]["reasoning"]).lower())
                self.assertEqual(r["result"]["missed_key"], ["E5", "E6"])
    def test_A08c_answer_must_be_confirmed_and_named(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.open_answer()
        r = self.e.submit_answer({"who": "ben"}, confirmed=False)
        self.assertFalse(r["ok"])
        self.assertIn("only get one accusation", r["readback"])             # the early one says so
        self.assertIsNone(self.st()["result"])
        self.assertEqual(self.e.submit_answer({"who": "unclear"}, confirmed=True)["fields"], ["who"])
        self.e.cancel_answer()
        self.e.accuse_state()["final_ready"] = True
        self.e.open_answer()
        self.assertIn("final answer", self.e.submit_answer({"who": "nora"}, confirmed=False)["readback"])
        self.assertTrue(self.e.submit_answer({"who": "nora"}, confirmed=True)["decision"])
        self.assertEqual(self.e.decide(True)["result"]["level"], "solved")
        self.assertFalse(self.e.decide(False)["ok"])                         # only once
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

    def test_A10_new_game_clears_evidence_and_accusations(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.open_answer()
        self.e.submit_answer({"who": "ben", "reason": "cart"}, True)
        self.assertEqual(self.st()["offended"], "ben")
        self.e.new_game()
        s = self.st()
        self.assertEqual([e["id"] for e in s["unlocked"]], ["E0"])
        self.assertIsNone(s["offended"])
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
        self.assertIn("20:40", C.EVIDENCE["E5"]["text_en"])
        self.assertIn("not when the lantern was taken down", C.EVIDENCE["E6"]["text_en"])
        self.assertIn("around ten past eight", C.EVIDENCE["E1"]["text2_en"])
        self.assertIn("20:30", C.EVIDENCE["E0"]["text_en"])          # found gone at 20:30 (known at the start)
        self.assertNotRegex(C.EVIDENCE["E4"]["text_en"], r"\d\d:\d\d")
        self.assertIn("at 21:00 someone called", C.PUBLIC_SETTING["en"])
        self.assertIn("20:50", " ".join(C.TIMELINE["en"]))
        for loc in ("theater", "bell_tower", "bakery", "garden", "warehouse"):
            trip(self.e, "esp32-1", loc)
        for mode in ("answer", "huddle_summary", "huddle_opinion", "final_discussion"):
            system, messages, ctx = D.build_request(self.e, {}, None, "bot_2", mode, "When was it taken?")
            blob = request_text(system, messages)
            for t in ("20:00", "20:10", "20:50"):                     # backstage-only times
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
        self.assertEqual([e["id"] for e in self.st()["unlocked"]], ["E0", "E5"])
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
        for f in ("knock", "door_open", "garden"):
            self.assertTrue(os.path.exists(os.path.join(os.path.dirname(__file__), "..", "web", "sfx", f + ".mp3")), f)

    def test_truth_only_in_reveal(self):
        tap(self.e, "esp32-1", "bakery")
        self.e.accuse_state()["final_ready"] = True
        self.e.open_answer()
        self.e.submit_answer({"who": "nora"}, True)
        self.assertNotIn("case_truth_revealed", D.build_context(self.e, "bot_1", "reveal_reaction"))   # deciding
        self.e.decide(True)
        self.assertIn("case_truth_revealed", D.build_context(self.e, "bot_1", "reveal_reaction"))
        self.assertNotIn("case_truth_revealed", D.build_context(self.e, "bot_1", "answer"))

    def test_clue_cards_and_timeline(self):
        """The case-file board (2026-12-01): seven cards; pictures shown big when a clue is found; the bakery
        picture only after Ben's account; card positions on the 8:00-9:00 timeline are kept, never checked."""
        self.assertEqual(C.CARD_IDS_ALL, ["E0", "E1", "E3", "E3L", "E4", "E5", "E6"])
        self.assertEqual(C.cards_with_pictures("E1", 1), [])
        self.assertEqual(C.cards_with_pictures("E1", 2), ["E1"])
        r = tap(self.e, "esp32-1", "warehouse")
        shown = [i.get("show_cards") for i in r["script"]["items"] if i.get("show_cards")]
        self.assertEqual(shown, [["E3", "E3L"]])                   # the lantern, then the light at 20:40
        cards = {c["id"]: c for c in self.st()["cards"]}
        self.assertIn("20:40", cards["E3L"]["text"])
        self.assertNotIn("20:40", cards["E3"]["text"])
        for c in C.clue_cards("E5", "en", 1) + C.clue_cards("E0") + C.clue_cards("E3"):
            self.assertTrue(os.path.exists(os.path.join(os.path.dirname(__file__), "..", "web", "clues", c["img"])), c["img"])
        self.assertTrue(self.e.place_card("E3L", 4)["ok"])           # 8:40
        self.assertEqual(self.st()["timeline"], {"E3L": 4})
        self.assertFalse(self.e.place_card("E6", 2)["ok"])          # not found yet
        self.assertFalse(self.e.place_card("E3", 9)["ok"])          # no such mark
        self.e.place_card("E3L", None)                              # back into the tray
        self.assertEqual(self.st()["timeline"], {})

    def test_belief_parsing(self):
        for t in ("I believe her", "I trust her, she only wanted to fix it", "let her go"):
            self.assertIs(D.parse_belief(t), True, t)
        for t in ("Hand her to the police", "I don't believe her", "she's lying, call the police"):
            self.assertIs(D.parse_belief(t), False, t)
        self.assertIsNone(D.parse_belief("hmm"))
class NoraFollowUpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.e = make_engine(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def st(self):
        return self.e.public_state()

    def _home(self, *also, identify=True):
        for loc in three_clues(also):
            trip(self.e, "esp32-1", loc)
        if identify and "theater" in also:
            identify_photo(self.e)
        tap(self.e, "esp32-2", "garden")

    def test_hint_only_mentions_what_was_found(self):
        self._home("theater")                                      # E5 only
        tap(self.e, "esp32-2", "door_nora")
        ask_npc(self.e, "Was it you?")
        r = ask_npc(self.e, "Where were you last night?")
        texts = [i.get("text") for i in r["script"]["items"]]
        self.assertIn(C.NPC_LINES["en"]["press_hint_e5"], texts)
        self.assertFalse(self.e.state["nora"]["confessed"])

    def test_nora_answers_the_question_but_keeps_her_story(self):
        self._home()                                               # no photo, no log
        tap(self.e, "esp32-2", "door_nora")
        r = self.e.npc_answer(["did_you_move"], "A note in my garden? Lots of people walk past my fence.")
        self.assertIn("Lots of people walk past", said(r, "nora"))
        self.assertIn("home", said(r, "nora"))                     # the fixed lie is always in it
        r = self.e.npc_answer(["other"], "Fine, it was me, I took it to the repair shop.")   # a model slipping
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

class CheatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.e = make_engine(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_cheat_collects_everything_and_urges_the_final_accusation(self):
        trip(self.e, "esp32-1", "bakery")                          # one partner is still out
        r = self.e.cheat_all_clues()
        self.assertTrue(r["ok"])
        self.assertTrue(self.e.all_clues_found())
        self.assertEqual(self.e.accuse_mode(), "final")
        self.assertTrue(self.e.nora_home())
        self.assertTrue(all(self.e.state["bots"][b]["location"] == C.HUB for b in C.BOT_IDS))
        items = r["script"]["items"]
        self.assertEqual(items[1]["mode"], "final_sum_up")
        self.assertEqual(items[-1]["text"], self.e.N("final_urge"))
        self.assertEqual(self.e.public_state()["places_searched"], 5)
        self.e.report_done(r["script"]["move"])                    # the page finished the talk
        self.assertFalse(self.e.state["reporting"])

    def test_no_cheat_during_the_opening(self):
        self.e.state["phase"] = "introduction"
        self.assertFalse(self.e.cheat_all_clues()["ok"])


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
        for q in ("Do you have a repair shop key?", "Did you ask Ben for the cart?", "Where were you last night?",
                  "Can you tell me about the rope?"):
            self.assertFalse(D.delegates_question(q), q)

    def test_trimming_keeps_the_question_and_the_suggestion(self):
        line = D.clean_line("Leave it to me, KC. Hmph. Locks. Ben, who else knew where the key was?", "visit_partner_ask", "en")
        self.assertTrue(line.endswith("who else knew where the key was?"), line)
        long = ("Two camps. " + "The Reporter wants Nora, and the Magician wants the cart at the Repair Shop today. " * 4
                + "Which plan do you want, Lin?")
        self.assertIn("Which plan", D.clean_line(long, "huddle_choose", "en"))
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
        for b, word in (("bot_1", "Hold on."), ("bot_2", "Seriously?"), ("bot_3", "Aha!")):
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
