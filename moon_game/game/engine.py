"""Deterministic game master for "Who Stole the Moon?".

This module owns every rule-state change: locations, remaining moves, unlocked evidence,
phase, final answer and result. AI-generated dialogue can never call into here to change
state; only validated scan events and explicit player UI actions can.

Every public method takes the engine lock, so state changes are atomic, and saves the
state to disk afterwards so a page refresh or server restart restores the same game.
"""

import json
import os
import random
import re
import threading
import time
import uuid

from . import content as C

PHASES = ["setup", "introduction", "investigation", "final_discussion",
          "answer_confirmation", "reveal", "ended", "nora_decision"]
REPORT_TIMEOUT_S = 150          # a report that never signals "done" stops blocking scans after this
KNOCK_COOLDOWN_S = 10         # the same partner can't knock on the same door again within this time
SIM_UID_PREFIX = "SIM:"         # simulated cards: "SIM:bakery" (unknown sim card: "SIM:UNKNOWN")
SIM_DEVICE_PREFIX = "sim:"      # simulated readers: "sim:bot_1" (unknown sim reader: "sim:unknown")
# Nora's own (model) words are checked: before the program decides she confesses she may not admit
# anything, and afterwards she may not take it back.
ADMIT_RE = re.compile(r"\b(it was me|i did it|i'm the one|i am the one|i (took|moved|carried|wheeled|pushed|borrowed|"
                      r"repaired|mended|hid)\b|i only wanted)", re.I)
DENY_RE = re.compile(r"\b(wasn'?t me|not me|didn'?t (take|move|touch|do)|never (took|moved|touched))", re.I)


def _now():
    return time.time()


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


DEFAULT_CONFIG = {
    # device_id (the name the board reports, e.g. "esp32-1") -> bot_id
    "bindings": {"esp32-1": "bot_1", "esp32-2": "bot_2", "esp32-3": "bot_3"},
    # NFC tag UID (hex) -> location_id. Filled in by scanning cards in Settings.
    "nfc_registry": {},
    # Cards of places removed from the map (Bridge, Small Dock): UID -> old place. Only used to say
    # "not a place we can search"; they never start a search or use a trip.
    "retired_cards": {},
    "language": "en",   # the product is English; Chinese text is kept in content.py only as data
}


class GameEngine:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        os.makedirs(os.path.join(data_dir, "logs"), exist_ok=True)
        self.state_path = os.path.join(data_dir, "game_state.json")
        self.config_path = os.path.join(data_dir, "game_config.json")
        self.lock = threading.RLock()
        self.scan_gate = threading.Lock()      # one scan is processed at a time; a second gets "retry"
        self.register_target = None            # location_id waiting for a card to be registered
        self.listeners = []                    # callables(event_dict) — server pushes these to the page
        self.rng = random.Random()             # when a partner gets tired (tests seed or replace it)
        self.config = self._load_config()
        self.state = self._load_state()

    # ------------------------------------------------------------------ persistence
    def _load_config(self):
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, encoding="utf-8") as f:
                    saved = json.load(f)
                cfg.update({k: v for k, v in saved.items() if k in cfg and k != "language"})
            except Exception:
                pass
        # Cards registered as places that no longer exist in this case version (e.g. the old
        # Small Dock) are dropped, so they read as "unknown card" instead of crashing the rules.
        reg = cfg.get("nfc_registry", {})
        self.dropped_cards = {u: l for u, l in reg.items() if l not in C.CARD_IDS}
        cfg["nfc_registry"] = {u: l for u, l in reg.items() if l in C.CARD_IDS}
        retired = {u: l for u, l in {**cfg.get("retired_cards", {}), **self.dropped_cards}.items()
                   if l in C.RETIRED_LOCATIONS and u not in cfg["nfc_registry"]}
        cfg["retired_cards"] = retired
        return cfg

    def save_config(self):
        _atomic_write(self.config_path, self.config)

    def _load_state(self):
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    st = json.load(f)
                if st.get("content_version") != C.CONTENT_VERSION:
                    # A game saved under an older case version must never mix old clues with new
                    # ones: start fresh (devices and NFC cards are kept) and tell the player.
                    fresh = self._fresh_state(self.config.get("language", "en"))
                    fresh["content_updated"] = True
                    return fresh
                if st.get("content_version") == C.CONTENT_VERSION:
                    # Restored after a refresh/restart: never replay old events or dialogue
                    st["reporting"] = None
                    st["pending_confirm"] = None
                    st["device_tags"] = {}
                    st["current_script_id"] = None
                    if st["phase"] not in ("setup", "ended"):
                        st["restored_needs_check"] = True
                    return st
            except Exception:
                pass
        return self._fresh_state(self.config.get("language", "en"))

    def _save(self):
        _atomic_write(self.state_path, self.state)

    def _fresh_state(self, lang):
        return {
            "game_id": uuid.uuid4().hex[:10],
            "content_version": C.CONTENT_VERSION,
            "phase": "setup",
            "paused": False,
            "language": lang,
            "move_seq": 0,                 # every move (out, on, back) gets a number; scripts and reports use it
            # steps: places walked to since leaving the square; tire_at: after how many it gets tired;
            # tired: resting where it stands until the player comes back to it
            "bots": {b: {"location": C.START_LOCATION, "steps": 0, "tire_at": None, "tired": False}
                     for b in C.BOT_IDS},
            "active": None,                # the partner out investigating that the player is with right now
            "trips": {},                   # bot -> its current / last outing: places, clues, doors
            "last_trip_bot": None,         # who came back to the square last (their outing is recapped)
            "unlocked": {"E0": {"bot": None, "move": 0, "location": "square", "at": _now()}},
            "selected_bot_id": "bot_1",
            "reporting": None,
            "pending_confirm": None,
            "device_tags": {},
            "notices": {"time_warning": False, "time_up": False},
            "prev_phase": None,
            "final_answer": None,
            "result": None,
            "transcript": [],
            "hypotheses": [],
            # Clues each partner has seen or been told about (author, 2026-11-24: partners apart don't know what the
            # other one found; the player passes news on, and partners at the square share what they know)
            "knows": {b: ["E0"] for b in C.BOT_IDS},
            "events": [],
            "current_script_id": None,
            "restored_needs_check": False,
            "player_name": None,
            "awaiting_name": False,
            "visit": None,                 # {"id", "npc", "bot_id", "questions_left"} while a door is open
            "huddles": [],                 # the Detective's summary of each square huddle, shown under its clue
            "timeline": {},                # card id -> slot on the case-file timeline (0 = 8:00 … 6 = 9:00); a thinking aid
            "huddle_wait": None,           # {"move", "returner", "kickoff"}: the team waits to hear the player's view
            "nora": {"confessed": False, "pressed_without_evidence": 0, "home_announced": False},
            # The ending (author, 2026-11-24): one early accusation; the final one once every clue is in
            "accuse": {"early_used": False, "early": None, "offended": None, "final_ready": False},
            "content_updated": False,
            "created": _now(),
        }

    # ------------------------------------------------------------------ helpers
    @property
    def lang(self):
        return self.state.get("language", "en")

    @staticmethod
    def _mid_the(text):
        """"…bring The Magician back…" -> "…bring the Magician back…" (names start with "The")."""
        return re.sub(r"(?<=[a-z,;:] )The (?=Detective|Reporter|Magician)", "the ", text)

    def N(self, key, **kw):
        table = C.NARRATION.get(self.lang, C.NARRATION["en"])
        return self._mid_the(table.get(key, C.NARRATION["en"][key]).format(**kw))

    def L(self, key, **kw):
        """Fixed resident / door lines."""
        return self._mid_the(C.NPC_LINES["en"][key].format(**kw))

    def nora_home(self):
        # Word of her return reaches the team at the square huddle after the 4th trip
        return bool(self.state["nora"].get("home_announced"))

    def away_bot(self, except_bot=None):
        """The partner the player is out with right now (the active partner, if it is out), if any. While the
        player is with them, only they talk (the others are elsewhere; the player passes news on in person)."""
        a = self.state.get("active")
        if a and a != except_bot and self.state["bots"][a]["location"] != C.HUB:
            return a
        return None

    def out_bots(self, except_bot=None):
        """Partners not at the Town Square (at most C.MAX_OUT)."""
        return [b for b in C.BOT_IDS if b != except_bot and self.state["bots"][b]["location"] != C.HUB]

    def other_out(self, bot_id):
        """The other partner out investigating at the same time, if any."""
        o = self.out_bots(except_bot=bot_id)
        return o[0] if o else None

    def places_searched(self):
        """How many of the five places have been searched (the frayed rope at the square is known at the start)."""
        return sum(1 for e in self.state["unlocked"] if C.EVIDENCE[e]["location"] != C.HUB)

    def at_square(self):
        return [b for b in C.BOT_IDS if self.state["bots"][b]["location"] == C.HUB]

    def _leader(self, returner=None):
        """Who sums up a huddle: the Detective if at the square, else another partner there."""
        here = self.at_square()
        if C.DISCUSSION_LEADER in here:
            return C.DISCUSSION_LEADER
        return next((b for b in here if b != returner), returner)

    def _fresh_legs(self, bot_id):
        """Leaving the square, or rested: count steps again and pick when it will tire (2 or 3 stops)."""
        b = self.state["bots"][bot_id]
        b["steps"], b["tired"] = 0, False
        b["tire_at"] = self.rng.randint(*C.TIRED_STEPS)

    def accuse_state(self):
        return self.state.setdefault("accuse", {"early_used": False, "early": None, "offended": None, "final_ready": False})

    def required_clues(self):
        """Every clue the team can still get: the five places, Ben's account of the cart (unless Ben was wrongly
        accused and won't talk any more) and who the woman in the photo is (Ben or Iris can say)."""
        req = [C.LOCATIONS[l]["evidence"] for l in C.LOCATION_IDS if l != C.HUB]
        stages = [("E5", 2)]
        if self.accuse_state().get("offended") != "ben":
            stages.append(("E1", 2))
        return req, stages

    def all_clues_found(self):
        st = self.state
        req, stages = self.required_clues()
        if any(e not in st["unlocked"] for e in req):
            return False
        return all(st["unlocked"][e].get("stage", 1) >= n for e, n in stages)

    def accuse_mode(self):
        """'final' once every clue is in and the team has talked it over (or time is up); 'early' while the one
        early accusation is unused; otherwise 'none' (keep investigating)."""
        a = self.accuse_state()
        if a.get("final_ready") or self.state["notices"].get("time_up"):
            return "final"
        return "none" if a.get("early_used") else "early"

    REASON_GROUPS = {
        "E5": r"photo|picture|camera|rehears|on stage|theat(er|re)|scarf|ben and iris|iris and ben|alibi",
        "E6": r"bell ?tower|\blog\b|watchman|bridge|20[:.]?30|8[:.]?30|half past|crossed",
        "E3": r"\bkeys?\b|light|lamp|20[:.]?40|8[:.]?40|twenty to nine|repair (shop|house)|workshop|warehouse",
        "E4": r"\bnote\b|paper|rope isn'?t safe|take it down",
        "E0": r"\brope\b|frayed|worn",
    }

    def reason_holds(self, reason):
        """Naming Nora holds when the reason points at roughly enough of what the team has found (author,
        2026-11-25: "70-80 % is enough", the exact words don't matter): it names, in any words, at least two of the
        three clues that decide it, all found: the rehearsal photo (Ben and Iris on stage), the bell tower log (the
        crossing at 20:30), the light in the repair shop (keys, 20:40)."""
        st, t = self.state, (reason or "").lower()
        named = {e for e, rx in self.REASON_GROUPS.items() if e in st["unlocked"] and re.search(rx, t)}
        return len(named & {"E5", "E6", "E3"}) >= 2

    def place_card(self, card, slot):
        """The player put a clue card on the timeline (slot 0-6 = 8:00-9:00) or back in the tray (None)."""
        with self.lock:
            st = self.state
            found = {c["id"] for e in st["unlocked"] for c in C.clue_cards(e, "en", st["unlocked"][e].get("stage", 1))}
            if card not in found:
                return {"ok": False, "error": "unknown_card"}
            tl = st.setdefault("timeline", {})
            if slot is None:
                tl.pop(card, None)
            else:
                try:
                    slot = int(slot)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "bad_slot"}
                if not 0 <= slot < len(C.TIMELINE_SLOTS):
                    return {"ok": False, "error": "bad_slot"}
                tl[card] = slot
            self._log("timeline_card", card=card, slot=slot)
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "timeline": tl}

    def e5_identified(self):
        """The woman in the rehearsal photo is known to be Iris (asked Ben or Iris)."""
        u = self.state["unlocked"].get("E5")
        return bool(u and u.get("stage", 1) >= 2)

    def e1_stage(self):
        u = self.state["unlocked"].get("E1")
        return u.get("stage", 1) if u else 0

    def _log(self, kind, **data):
        ev = {"t": round(_now(), 3), "kind": kind, **data}
        self.state["events"].append(ev)
        self.state["events"] = self.state["events"][-400:]
        try:
            with open(os.path.join(self.data_dir, "logs", f"{self.state['game_id']}.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return ev

    def _emit(self, event):
        for fn in list(self.listeners):
            try:
                fn(event)
            except Exception:
                pass

    def resolve_bot(self, device_id):
        if device_id.startswith(SIM_DEVICE_PREFIX):
            b = device_id[len(SIM_DEVICE_PREFIX):]
            return b if b in C.BOTS else None
        return self.config["bindings"].get(device_id)

    def resolve_location(self, uid):
        uid = (uid or "").strip().upper()
        if uid.startswith(SIM_UID_PREFIX):
            loc = uid[len(SIM_UID_PREFIX):].lower()
            return loc if loc in C.CARD_IDS else None
        loc = self.config["nfc_registry"].get(uid)
        return loc if loc in C.CARD_IDS else None

    def retired_place(self, uid):
        """The old place a card stood for, if it belongs to a place removed from the map (else None)."""
        uid = (uid or "").strip().upper()
        if uid.startswith(SIM_UID_PREFIX):
            old = uid[len(SIM_UID_PREFIX):].lower()
        else:
            old = self.config.get("retired_cards", {}).get(uid)
        return old if old in C.RETIRED_LOCATIONS else None

    def visited_locations(self):
        return {v["location"] for v in self.state["unlocked"].values()}

    def legal_destinations(self, bot_id):
        return C.ADJACENCY[self.state["bots"][bot_id]["location"]]

    def _reporting_active(self):
        r = self.state["reporting"]
        if not r:
            return False
        if _now() - r["since"] > REPORT_TIMEOUT_S:
            self.state["reporting"] = None
            return False
        return True

    def _new_script_id(self):
        sid = uuid.uuid4().hex[:8]
        self.state["current_script_id"] = sid
        return sid

    def _group(self):
        """Who is with the player right now: the partner out with them, or everyone at the Town Square."""
        a = self.away_bot()
        return [a] if a else self.at_square()

    def knows(self, bot_id):
        k = self.state.setdefault("knows", {b: ["E0"] for b in C.BOT_IDS})
        return set(k.get(bot_id, ["E0"]))

    def learn(self, bots, eids):
        k = self.state.setdefault("knows", {b: ["E0"] for b in C.BOT_IDS})
        for b in bots:
            have = k.setdefault(b, ["E0"])
            for e in eids:
                if e in self.state["unlocked"] and e not in have:
                    have.append(e)

    def hear_of(self, bots, eids):
        """The player mentioned these clues: the partners listening know something was found, not what it says."""
        h = self.state.setdefault("heard_of", {})
        for b in bots:
            have = h.setdefault(b, [])
            for e in eids:
                if e in self.state["unlocked"] and e not in have and e not in self.knows(b):
                    have.append(e)

    def heard_of(self, bot_id):
        return [e for e in self.state.get("heard_of", {}).get(bot_id, []) if e not in self.knows(bot_id)]

    def _is_choice(self, text):
        """Does the player's answer to "which plan?" choose one (a place named in the plans, "the first", "ok"...)?"""
        if re.search(C.CHOICE_RE, text, re.I):
            return True
        plans = " ".join(t["text"] for t in self.state["transcript"][-6:] if t["speaker"] in C.BOTS)
        for l in C.LOCATION_IDS:
            name = C.LOCATIONS[l]["en"]
            if re.search(re.escape(name), text, re.I) and re.search(re.escape(name), plans, re.I):
                return True
        return False

    def _brings_news(self, text):
        """The player is telling the team something they found (a clue mentioned, or a few words of report)."""
        return bool(text) and (any(re.search(rx, text, re.I) for rx in C.CLUE_MENTIONS.values())
                               or bool(re.search(r"\b(found|find|saw|see|discovered|learned|said|says|told)\b", text, re.I)))

    def pool_knowledge(self, bots):
        """Partners together at the square tell each other what they know."""
        allk = set()
        for b in bots:
            allk |= self.knows(b)
        self.learn(bots, sorted(allk))
        heard = self.state["nora"].get("confession_known_by") or []
        if any(b in heard for b in bots):
            self.state["nora"]["confession_known_by"] = sorted(set(heard) | set(bots))

    def knows_confession(self, bot_id):
        n = self.state["nora"]
        return bool(n.get("confessed")) and bot_id in (n.get("confession_known_by") or C.BOT_IDS)

    def heard_by(self, bot_id, entry):
        """Was this transcript line said where bot_id could hear it? (lines from before tracking: yes)"""
        h = entry.get("heard")
        return h is None or bot_id in h

    def add_line(self, speaker, text, kind="line", script_id=None, idx=None):
        """Record a displayed/spoken line. Lines from a cancelled script are dropped.
        script_id/idx: which script line it is, so a paused discussion can take back unspoken lines."""
        with self.lock:
            if script_id and script_id != self.state["current_script_id"]:
                return False
            entry = {"t": round(_now(), 3), "speaker": speaker, "text": text, "kind": kind}
            heard = set(self._group())
            if speaker in C.BOTS:
                heard.add(speaker)
            entry["heard"] = sorted(heard)
            if speaker == "player":
                # The player passes news on: the partners listening learn the clues the player mentions
                self.hear_of(entry["heard"], [e for e, rx in C.CLUE_MENTIONS.items() if re.search(rx, text, re.I)])
            if script_id and idx is not None:
                entry["sid"], entry["idx"] = script_id, int(idx)
            self.state["transcript"].append(entry)
            self.state["transcript"] = self.state["transcript"][-3000:]   # the whole game is kept
            self._log("dialogue", speaker=speaker, text=text)
            self._save()
            return True

    # ------------------------------------------------------------------ public view
    def public_state(self):
        """State for the player's screen. Never contains the case truth before the reveal."""
        with self.lock:
            st = self.state
            lang = self.lang
            unlocked = []
            for eid in C.EVIDENCE_IDS:
                if eid in st["unlocked"]:
                    u = st["unlocked"][eid]
                    e = C.evidence_public(eid, lang, u.get("stage", 1))
                    e["found_by"] = u["bot"]
                    e["found_by_name"] = C.bot_name(u["bot"], lang) if u["bot"] else ("开局公开" if lang == "zh" else "Known at start")
                    e["move"] = u["move"]
                    unlocked.append(e)
            out = {
                "game_id": st["game_id"], "content_version": st["content_version"],
                "phase": st["phase"], "paused": st["paused"], "language": lang,
                "move_seq": st["move_seq"],
                "places_searched": self.places_searched(), "places_total": len(C.LOCATION_IDS) - 1,
                "time_warning": bool(st["notices"].get("time_warning")),
                "time_up": bool(st["notices"].get("time_up")),
                "active": self.away_bot(),
                "bots": {b: {"location": st["bots"][b]["location"],
                             "tired": bool(st["bots"][b].get("tired")),
                             "legal_destinations": C.ADJACENCY[st["bots"][b]["location"]]} for b in C.BOT_IDS},
                "unlocked": unlocked,
                # The case-file board: the found clues as cards (found order), and where the player put them
                "cards": [c for e in sorted(unlocked, key=lambda x: (x.get("move") or 0, C.EVIDENCE_IDS.index(x["id"])))
                          for c in C.clue_cards(e["id"], lang, e.get("stage", 1))],
                "timeline": st.get("timeline", {}),
                "visited": sorted(self.visited_locations()),
                "selected_bot_id": st["selected_bot_id"],
                "reporting": bool(self._reporting_active()),
                "pending_confirm": st["pending_confirm"],
                "final_answer": st["final_answer"],
                "result": st["result"],
                "transcript": st["transcript"][-80:],
                "restored_needs_check": st["restored_needs_check"],
                "player_name": st.get("player_name"),
                "awaiting_name": bool(st.get("awaiting_name")),
                "huddles": st.get("huddles", []),
                "huddle_wait": bool(st.get("huddle_wait")),
                "practice": st.get("practice"),
                "away_bot": self.away_bot(),
                "visit": ({**st["visit"], "npc_name": C.NPCS[st["visit"]["npc"]]["en"]} if st.get("visit") else None),
                "nora_home": self.nora_home(),
                "content_updated": bool(st.get("content_updated")),
                "accuse_mode": self.accuse_mode(),
                "offended": (st.get("accuse") or {}).get("offended"),
                "all_clues": self.all_clues_found(),
                "can_submit": (st["move_seq"] >= 1 and st["phase"] in ("investigation", "final_discussion")
                               and self.accuse_mode() != "none"),
                "register_target": self.register_target,
            }
            return out

    # ------------------------------------------------------------------ game lifecycle
    def new_game(self, lang=None):
        with self.lock:
            lang = lang or self.config.get("language", "en")
            self.state = self._fresh_state(lang)
            self.register_target = None
            self._log("new_game", language=lang)
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    def set_language(self, lang):
        with self.lock:
            if lang not in ("zh", "en"):
                return {"ok": False}
            self.state["language"] = lang
            self.config["language"] = lang
            self.save_config()
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    def start_introduction(self):
        """Player confirmed the partners stand on the square. Returns the intro script."""
        with self.lock:
            if self.state["phase"] != "setup":
                return {"ok": False, "error": "wrong_phase"}
            self.state["phase"] = "introduction"
            self.state["awaiting_name"] = True
            sid = self._new_script_id()
            # Part 1: the background, then the player is asked for their name. The game waits for the
            # answer (set_player_name); the partners introduce themselves after it (author, 2026-11-24).
            # places_flash: every place light on the table comes on for two seconds as the first words start
            items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("opening"), "places_flash": True},
                     {"speaker": "narrator", "kind": "fixed", "text": self.N("opening_morning"), "scene": "square_day"}]
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("ask_name")})
            self._log("phase", phase="introduction")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": "intro", "items": items}}

    def set_player_name(self, name):
        """The player introduced themselves (or skipped). Returns intro part 2."""
        with self.lock:
            st = self.state
            if st["phase"] != "introduction" or not st.get("awaiting_name"):
                return {"ok": False, "error": "not_waiting_for_name"}
            name = (name or "").strip()[:24]
            st["player_name"] = name or None
            st["awaiting_name"] = False
            sid = self._new_script_id()
            items = [{"speaker": "narrator", "kind": "fixed",
                      "text": self.N("welcome_named", name=name) if name else self.N("welcome_anon")}]
            for b in C.BOT_IDS:
                items.append({"speaker": b, "kind": "llm", "mode": "intro"})
            # Placement practice: the Detective asks to be set down at the Theater (see _practice_scan).
            # The rest of the opening plays once he is back on the square (or the player skips).
            st["practice"] = "to_place"
            items.append({"speaker": C.DISCUSSION_LEADER, "kind": "fixed",
                          "text": self.N("practice_ask", name=name, place=C.loc_name(C.PRACTICE_PLACE, "en"))
                          if name else self.N("practice_ask_anon", place=C.loc_name(C.PRACTICE_PLACE, "en"))})
            self._log("player_name", name=name)
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "name": name, "script": {"id": sid, "purpose": "intro2", "items": items}}

    def _intro_rest_items(self):
        """The opening after the placement practice: first clue, residents, map note, rules, kickoff."""
        e0 = C.evidence_public("E0", self.lang)
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("e0_intro", title=e0["title"], text=e0["say"]),
                  "show_cards": C.cards_with_pictures("E0")}]
        parts = C.NARRATION["en"]["people_parts"]
        for text, who in zip(parts, (None, "nora", "ben", "iris", None)):
            it = {"speaker": "narrator", "kind": "fixed", "text": text, "gap_ms": 400 if who or text == parts[0] else None}
            if who:
                it["npc_light"] = who          # that resident's light comes on as they are named and stays on
            elif text == parts[-1]:
                it["npc_lights_off"] = True    # after all three are named, the three go out together
            items.append({k: v for k, v in it.items() if v is not None})
        items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("map_note")})
        items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("places_intro"), "gap_ms": 1000})
        for loc in ("bakery", "bell_tower", "warehouse", "garden", "theater"):
            # The place's LED on the table fades in and out as it is named (author, 2026-12-01)
            items.append({"speaker": "narrator", "kind": "fixed", "text": f"The {C.loc_name(loc, 'en')}.", "gap_ms": 1000,
                          "place_light": loc})
        items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("first_move_warning")})
        # First huddle: the Detective asks the player first; the rest waits for their answer
        items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("anything_unclear")})
        items.append({"speaker": C.DISCUSSION_LEADER, "kind": "fixed", "mode": "kickoff_ask", "text": self.N("kickoff_ask")})
        return items

    def _practice_scan(self, bot_id, loc, source):
        """A card read during the placement practice. Only the Detective counts; nothing is searched,
        no clue, no walk is counted. Wrong partner / wrong place: he says what to do (fixed lines)."""
        st = self.state
        leader = C.DISCUSSION_LEADER
        place = C.PRACTICE_PLACE
        stage = st["practice"]
        items, status = [], "practice_hint"
        if stage == "to_place":
            if bot_id == leader and loc == place:
                st["bots"][leader]["location"] = place
                st["practice"] = "back"
                items.append({"speaker": leader, "kind": "fixed", "text": self.N("practice_done")})
                status = "practice"
            elif bot_id != leader:
                items.append({"speaker": leader, "kind": "fixed",
                              "text": self.N("practice_wrong_bot", bot=C.bot_name(bot_id, "en"), place=C.loc_name(place, "en"))})
            elif loc == C.HUB:
                return {"ok": True, "status": "square_spot", "message": "", "bot_id": bot_id}
            else:
                items.append({"speaker": leader, "kind": "fixed",
                              "text": self.N("practice_wrong_place", loc=C.loc_name(loc, "en"), place=C.loc_name(place, "en"))})
        else:  # "back": set the Detective back on the square
            if bot_id == leader and loc == C.HUB:
                st["bots"][leader]["location"] = C.HUB
                st["practice"] = None
                items.append({"speaker": leader, "kind": "fixed", "text": self.N("practice_back")})
                items.extend(self._intro_rest_items())
                status = "practice_finished"
            elif bot_id != leader:
                if loc == C.HUB:
                    return {"ok": True, "status": "square_spot", "message": "", "bot_id": bot_id}
                items.append({"speaker": leader, "kind": "fixed", "text": self.N("practice_wrong_back")})
            elif loc == place:
                return {"ok": False, "status": "duplicate", "message": "", "bot_id": bot_id}
            else:
                items.append({"speaker": leader, "kind": "fixed", "text": self.N("practice_wrong_back")})
        sid = self._new_script_id()
        self._log("practice", bot=bot_id, location=loc, status=status, stage=st["practice"], source=source)
        self._save()
        res = {"ok": status != "practice_hint", "status": status, "bot_id": bot_id, "location": loc,
               "message": items[0]["text"],
               "script": {"id": sid, "purpose": "intro3" if status == "practice_finished" else "practice", "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def skip_practice(self):
        """The player skipped the placement practice (e.g. a bot isn't connected): the opening goes on."""
        with self.lock:
            st = self.state
            if st["phase"] != "introduction" or not st.get("practice"):
                return {"ok": False, "error": "no_practice"}
            st["practice"] = None
            st["bots"][C.DISCUSSION_LEADER]["location"] = C.HUB
            sid = self._new_script_id()
            self._log("practice_skipped")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": "intro3", "items": self._intro_rest_items()}}

    def finish_introduction(self):
        with self.lock:
            if self.state["phase"] != "introduction" or self.state.get("awaiting_name") or self.state.get("practice"):
                return {"ok": False, "error": "wrong_phase"}
            self.state["phase"] = "investigation"
            self.state["huddle_wait"] = {"move": 0, "returner": None, "kickoff": True}
            self._log("phase", phase="investigation")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    def confirm_restored(self):
        with self.lock:
            self.state["restored_needs_check"] = False
            self._save()
            return {"ok": True}

    def set_paused(self, paused):
        with self.lock:
            self.state["paused"] = bool(paused)
            self._log("pause" if paused else "resume")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    def select_bot(self, bot_id):
        with self.lock:
            if bot_id not in C.BOTS:
                return {"ok": False}
            self.state["selected_bot_id"] = bot_id
            self._save()
            return {"ok": True}

    # ------------------------------------------------------------------ NFC pipeline
    def tag_removed(self, device_id):
        with self.lock:
            self.state["device_tags"].pop(device_id, None)
            return {"ok": True}

    def scan(self, device_id, uid, source="hardware"):
        """The one entry point for every card read — real hardware and the simulator alike.

        Order: identify device -> identify card -> check phase -> de-duplicate -> check the
        bot's current place -> adjacency -> confirm a repeat place -> atomic commit -> script.
        """
        if not self.scan_gate.acquire(blocking=False):
            return self._reject("retry", device_id, uid, source)
        try:
            with self.lock:
                return self._scan_locked(device_id, (uid or "").strip().upper(), source)
        finally:
            self.scan_gate.release()

    def _reject(self, code, device_id, uid, source, bot_id=None, **fmt):
        with self.lock:
            msg = self.N(code, **fmt) if code in C.NARRATION[self.lang] else code
            ev = self._log("scan_rejected", code=code, device=device_id, uid=uid, source=source, bot=bot_id)
            self._save()
            res = {"ok": False, "status": code, "message": msg, "bot_id": bot_id}
            self._emit({"type": "scan_result", **res, "source": source})
            return res

    def _scan_locked(self, device_id, uid, source):
        st = self.state
        # 1. device
        bot_id = self.resolve_bot(device_id)
        # Registration mode (Settings): the next card read from any reader is registered
        if self.register_target and not device_id.startswith(SIM_DEVICE_PREFIX) and uid:
            loc = self.register_target
            other = self.config["nfc_registry"].get(uid)
            if other and other != loc:
                # Never silently move a card from one place to another (playtest: one card was
                # tapped repeatedly and overwrote three places). Clear it first if it's really wrong.
                st["device_tags"][device_id] = uid
                msg = (f"这张卡已经登记为 {C.loc_name(other, self.lang)}。请换成 {C.loc_name(loc, self.lang)} 的卡，或先清除它。"
                       if self.lang == "zh" else
                       f"This card is already registered as {C.loc_name(other, self.lang)}. Use the {C.loc_name(loc, self.lang)} card, or clear it first.")
                self._log("nfc_register_refused", uid=uid, location=loc, already=other, device=device_id)
                res = {"ok": False, "status": "already_registered", "uid": uid, "location": loc, "message": msg}
                self._emit({"type": "scan_result", **res, "source": source})
                return res
            self.config["nfc_registry"] = self._registry_with(uid, loc)
            self.register_target = None
            self.save_config()
            st["device_tags"][device_id] = uid
            self._log("nfc_registered", uid=uid, location=loc, device=device_id)
            self._save()
            res = {"ok": True, "status": "registered", "uid": uid, "location": loc,
                   "message": f"{C.loc_name(loc, self.lang)} ← {uid}"}
            self._emit({"type": "scan_result", **res, "source": source})
            return res
        if bot_id is None:
            return self._reject("unknown_device", device_id, uid, source)
        # 2. card
        loc = self.resolve_location(uid)
        if loc is None:
            st["device_tags"][device_id] = uid
            old = self.retired_place(uid)
            if old:
                # A card from an earlier map (Bridge, Small Dock): never a search, never a trip
                return self._reject("retired_card", device_id, uid, source, bot_id, loc=C.RETIRED_LOCATIONS[old])
            return self._reject("unknown_card", device_id, uid, source, bot_id)
        # A partner already at the square stepping onto another of the square's spots (or the table being
        # tidied before a game): nothing happens, nothing is said, in any phase
        if loc == C.HUB and st["bots"][bot_id]["location"] == C.HUB:
            st["device_tags"][device_id] = uid
            self._log("scan_square_spot", bot=bot_id, uid=uid, source=source)
            return {"ok": True, "status": "square_spot", "message": "", "bot_id": bot_id}
        # 3. phase (knocking and walking back to the square also work in the final discussion)
        if st["paused"]:
            return self._reject("paused", device_id, uid, source, bot_id)
        if st["phase"] == "introduction" and st.get("practice") and loc not in C.DOORS:
            if st["device_tags"].get(device_id) == uid:
                return {"ok": False, "status": "duplicate", "message": "", "bot_id": bot_id}
            st["device_tags"][device_id] = uid
            return self._practice_scan(bot_id, loc, source)
        is_door = loc in C.DOORS
        here0 = st["bots"][bot_id]["location"]
        is_return = loc == C.HUB and here0 != C.HUB
        if is_door or is_return:
            if st["phase"] not in ("investigation", "final_discussion"):
                return self._reject("wrong_phase", device_id, uid, source, bot_id)
        else:
            if st["phase"] == "final_discussion" or st["notices"].get("time_up"):
                st["device_tags"][device_id] = uid
                return self._reject("no_moves", device_id, uid, source, bot_id)
            if st["phase"] != "investigation":
                return self._reject("wrong_phase", device_id, uid, source, bot_id)
        # 4. de-duplicate: the same reader still resting on the same card
        if st["device_tags"].get(device_id) == uid:
            self._log("scan_duplicate", device=device_id, uid=uid, source=source)
            return {"ok": False, "status": "duplicate", "message": "", "bot_id": bot_id}
        st["device_tags"][device_id] = uid
        # 5. busy states
        if self._reporting_active():
            return self._reject("busy", device_id, uid, source, bot_id)
        bname = C.bot_name(bot_id, self.lang)
        here = st["bots"][bot_id]["location"]
        active = self.away_bot()
        if is_return:
            return self._commit_return(bot_id, source)
        # 6. the player is with one partner at a time: to act with the other one, shake it first
        if here != C.HUB and active and active != bot_id:
            return self._reject("pat_first", device_id, uid, source, bot_id,
                                active=C.bot_name(active, self.lang), bot=bname)
        if is_door:
            return self._knock(bot_id, loc, source)
        if st.get("huddle_wait"):
            # The player has decided and is moving on (playtest: the narrator kept repeating "the team wants to hear
            # what you think"): the talk ends here and the move goes ahead
            st["huddle_wait"] = None
            self._log("huddle_ended_by_move", bot=bot_id)
        # 7. same place as now: no move
        if loc == here:
            res = {"ok": False, "status": "already_here", "bot_id": bot_id, "location": loc,
                   "message": self.N("already_here", bot=bname, loc=C.loc_name(loc, self.lang))}
            self._log("scan_same_place", bot=bot_id, location=loc, source=source)
            self._save()
            self._emit({"type": "scan_result", **res, "source": source})
            return res
        # 8. going out from the square: at most C.MAX_OUT partners out at once
        if here == C.HUB:
            out = self.out_bots(except_bot=bot_id)
            if len(out) >= C.MAX_OUT:
                return self._reject("two_out", device_id, uid, source, bot_id,
                                    a=C.bot_name(out[0], self.lang), b=C.bot_name(out[1], self.lang))
        elif st["bots"][bot_id].get("tired"):
            # A tired partner rests where it stands (it can still be brought back to the square)
            return self._reject("resting", device_id, uid, source, bot_id, bot=bname, loc=C.loc_name(here, self.lang))
        # 9. only along a road on the map
        if loc not in C.ADJACENCY[here]:
            dests = ", ".join(C.loc_name(d, self.lang) for d in C.ADJACENCY[here])
            return self._reject("illegal", device_id, uid, source, bot_id, dests=dests)
        # 10. commit (an already searched place only repeats its clue; there is no trip budget any more)
        return self._commit_move(bot_id, loc, source, repeat=loc in self.visited_locations())

    def _commit_move(self, bot_id, loc, source, repeat):
        """A partner walks to a place (out from the square, or on from another place). The player is now with
        them. Script: arrival, the clue read word for word + one thought, then (in this order, each only when it
        applies) the festival warning / time up or the partner getting tired — whichever line comes last holds the
        question to the player, and then the script stops so the player can talk."""
        st = self.state
        lang = self.lang
        st["visit"] = None                       # walking away closes any open door
        b = st["bots"][bot_id]
        if b["location"] == C.HUB:
            self._fresh_legs(bot_id)
            st["trips"][bot_id] = {"bot": bot_id, "places": [], "clues": [], "doors": [], "returned": False}
        trip = st["trips"].setdefault(bot_id, {"bot": bot_id, "places": [], "clues": [], "doors": [], "returned": False})
        b["location"] = loc
        b["steps"] = b.get("steps", 0) + 1
        st["active"] = bot_id
        st["move_seq"] += 1
        st["place_moves"] = st.get("place_moves", 0) + 1     # walks to a place (returns not counted)
        seq = st["move_seq"]
        eid = C.LOCATIONS[loc]["evidence"]
        new_evidence = None
        if not repeat and eid not in st["unlocked"]:
            st["unlocked"][eid] = {"bot": bot_id, "move": seq, "location": loc, "at": _now(), "stage": 1}
            new_evidence = eid
            trip["clues"].append(eid)
        trip["places"].append(loc)
        self.learn([bot_id], [eid])             # it sees the clue here (again, on a repeat visit)
        st["reporting"] = {"move": seq, "since": _now()}
        sid = self._new_script_id()
        bname = C.bot_name(bot_id, lang)
        ev = C.evidence_public(eid, lang, st["unlocked"].get(eid, {}).get("stage", 1))
        items = []
        other_out = self.other_out(bot_id)
        if other_out and not st["notices"].get("tip_two_out"):
            # The first time two partners are out: how to go back to the other one (said when it's needed)
            st["notices"]["tip_two_out"] = True
            items.append({"speaker": "narrator", "kind": "fixed",
                          "text": self.N("tip_two_out", bot=bname, other=C.bot_name(other_out, lang),
                                         loc=C.loc_name(st["bots"][other_out]["location"], lang))})
        if new_evidence:
            items.append({"speaker": "narrator", "kind": "fixed",
                          "text": self.N("arrive_new", bot=bname, loc=C.loc_name(loc, lang), title=ev["title"])})
            # The finder reads the fixed clue text itself, so no key fact can be dropped,
            # then adds one interpretation line generated by its model.
            items.append({"speaker": bot_id, "kind": "fixed", "text": ev["say"], "evidence_id": eid,
                          "show_cards": C.cards_with_pictures(eid, ev.get("stage", 1))})
            if not st["notices"].get("board_tip"):
                # The first clue found out there: the finder points at the case-file board; the page opens it
                st["notices"]["board_tip"] = True
                items.append({"speaker": bot_id, "kind": "fixed", "text": C.BOARD_TIP.get(bot_id, C.BOARD_TIP["bot_1"]),
                              "open_board": True})
            items.append({"speaker": bot_id, "kind": "llm", "mode": "discovery", "evidence_id": eid})
        else:
            # Passing through a searched place (e.g. the Garden on the way to Nora's door): one short line, and the
            # next card (the door) is not blocked by "still reporting"
            items.append({"speaker": bot_id, "kind": "fixed", "text": C.PASSING_LINE.get(bot_id, "Let's keep going.")})
            st["reporting"] = None
        n = self.places_searched()
        if n >= C.NORA_RETURNS_AFTER_CLUES and not st["nora"]["home_announced"]:
            # She is home from now on; nobody announces it (author, 2026-11-24): the team finds out at her door
            st["nora"]["home_announced"] = True
            self._log("nora_returns", after_clues=n)
        time_up = False
        last = None                      # a line after the discovery that ends with the question to the player
        walks = st["place_moves"]        # time passes with every walk (no counter on screen; partners say it)
        if walks >= C.TIME_UP_MOVES and not st["notices"].get("time_up"):
            st["notices"]["time_up"] = st["notices"]["time_warning"] = True
            last = "time_up"
            time_up = True
        elif walks >= C.TIME_WARNING_MOVES and not st["notices"].get("time_warning"):
            st["notices"]["time_warning"] = True
            last = "time_warning"
        if not time_up and b["steps"] >= (b.get("tire_at") or C.TIRED_STEPS[1]):
            b["tired"] = True
            last = "tired"                # tired wins over the festival warning: it also says the time is short
            self._log("tired", bot=bot_id, steps=b["steps"])
        # The last clue: "that's everything, back to the square" is the one next step (playtest 2026-12-09: "I'll rest
        # here, wake the others" + the tip + "let's head back" contradicted each other)
        finishing = bool(new_evidence) and self.all_clues_found() and not st["notices"].get("all_found") \
            and self.accuse_mode() != "final"
        if finishing and last in ("tired", "time_warning"):
            last = None
            if new_evidence:
                items[-1]["mode"] = "discovery_brief"
        if last:
            if new_evidence:
                items[-1]["mode"] = "discovery_brief"     # its thought only; the question comes in the last line
            items.append({"speaker": bot_id, "kind": "llm", "mode": last,
                          "festival_soon": bool(st["notices"].get("time_warning"))})
        if last == "tired" and not st["notices"].get("tip_tired"):
            # The first time a partner tires: how to carry on (the player has no piece of their own)
            st["notices"]["tip_tired"] = True
            if other_out:              # two are out: no one else can go out, so go back to the other one
                text = self.N("tip_tired_two", bot=bname, other=C.bot_name(other_out, lang))
            else:
                others = [C.bot_name(x, lang) for x in self.at_square()]
                text = self.N("tip_tired", bot=bname, others=" or ".join(others) or "a partner")
            items.append({"speaker": "narrator", "kind": "fixed", "text": text})
        if new_evidence:
            self._all_found_line(bot_id, items)
        self._log("move_committed", bot=bot_id, location=loc, seq=seq, evidence=new_evidence, repeat=repeat,
                  steps=b["steps"], tired=b["tired"], source=source)
        self._save()
        res = {"ok": True, "status": "moved", "bot_id": bot_id, "location": loc, "seq": seq,
               "new_evidence": new_evidence, "repeat": repeat, "tired": b["tired"],
               "message": items[0]["text"],
               "script": {"id": sid, "purpose": "move", "move": seq, "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def focus(self, bot_id, source="shake"):
        """The player goes back to a partner who is out (shaking it, or picked on screen). A tired partner
        has rested by now. It greets the player and picks up where they left off."""
        with self.lock:
            st = self.state
            if st["phase"] not in ("investigation", "final_discussion") or bot_id not in C.BOTS:
                return {"ok": False, "status": "wrong_phase"}
            if st["bots"][bot_id]["location"] == C.HUB:
                return {"ok": False, "status": "at_square"}       # see wake_square()
            if self.away_bot() == bot_id:
                return {"ok": False, "status": "already_active"}
            if self._reporting_active():
                return {"ok": False, "status": "busy", "message": self.N("busy")}
            st["huddle_wait"] = None                 # shaking a partner out there ends any talk at the square
            was_tired = bool(st["bots"][bot_id].get("tired"))
            prev = self.away_bot()
            st["active"] = bot_id
            st["visit"] = None
            if was_tired:
                self._fresh_legs(bot_id)
            self.interrupt()
            sid = self._new_script_id()
            items = [{"speaker": bot_id, "kind": "llm", "mode": "resume"}]
            self._log("focus", bot=bot_id, source=source, was_tired=was_tired, previous=prev)
            self._save()
            res = {"ok": True, "status": "focused", "bot_id": bot_id, "was_tired": was_tired,
                   "script": {"id": sid, "purpose": "focus", "items": items}}
            self._emit({"type": "focus", **res, "source": source})
            self._emit({"type": "state"})
            return res

    def confirm_repeat(self, pending_id, accept):
        """Version 4.0 has no trip budget, so going back to a searched place is never asked about."""
        return {"ok": False, "status": "no_pending"}

    def _huddle_cast(self, seq, returner):
        """Who talks in a huddle besides the returner and the leader: only partners at the square (one may still be
        out investigating), rotated each time so the same pair doesn't always open: [first opinion, challenger,
        (third voice)]. With few partners at the square the returner fills in."""
        leader = self._leader(returner)
        cands = [b for b in self.at_square() if b not in (returner, leader)]
        if cands:
            k = seq % len(cands)
            cands = cands[k:] + cands[:k]
        while len(cands) < 2:
            cands.append(returner if returner and returner not in cands else leader)
        return cands

    def _commit_return(self, bot_id, source):
        """A partner walks back to the Town Square: a short talk with the partners there (a partner still out takes
        no part). Back at the square it is rested. Part 1: the returner says in a sentence or two what happened,
        the leader asks the player → the team waits (huddle_wait stage 1) → continue_huddle(). After Nora's
        confession the return is the finale instead."""
        st = self.state
        lang = self.lang
        if st.get("visit") and st["visit"].get("bot_id") == bot_id:
            st["visit"] = None                   # walking away closes the door it was at
        st["bots"][bot_id]["location"] = C.HUB
        st["bots"][bot_id].update(steps=0, tired=False, tire_at=None)
        if st.get("active") == bot_id:
            st["active"] = None                  # the player is back at the square with the team
        trip = st["trips"].get(bot_id)
        if trip:
            trip["returned"] = True
        st["last_trip_bot"] = bot_id
        st["move_seq"] += 1
        seq = st["move_seq"]
        st["reporting"] = {"move": seq, "since": _now(), "kind": "huddle"}
        sid = self._new_script_id()
        bname = C.bot_name(bot_id, lang)
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("return_square", bot=bname)}]
        if st["nora"]["confessed"] and not st.get("result"):
            self.pool_knowledge(self.at_square())
            items += self._finale_items(bot_id)
            st["finale_pending"] = True
            st["huddle_wait"] = None
            self._log("returned_to_square", bot=bot_id, seq=seq, source=source, finale=True)
            self._save()
            res = {"ok": True, "status": "returned", "bot_id": bot_id, "location": C.HUB, "seq": seq,
                   "message": items[0]["text"],
                   "script": {"id": sid, "purpose": "finale", "move": seq, "items": items}}
            self._emit({"type": "scan_result", **res, "source": source})
            self._emit({"type": "state"})
            return res
        self.pool_knowledge(self.at_square())   # the returner tells the others what it found, and hears theirs
        if st["notices"].get("time_up") or self.all_clues_found():
            items.append({"speaker": bot_id, "kind": "llm", "mode": "huddle_recap"})
            leader = self._leader(bot_id)
            items.append({"speaker": leader, "kind": "llm", "mode": "final_sum_up"})
            if self.all_clues_found():
                self.accuse_state()["final_ready"] = True
                items.append({"speaker": leader, "kind": "fixed", "text": self.N("final_urge")})
            else:
                items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("time_final")})
            self._log("returned_to_square", bot=bot_id, seq=seq, source=source, final=True)
            self._save()
            res = {"ok": True, "status": "returned", "bot_id": bot_id, "location": C.HUB, "seq": seq,
                   "message": items[0]["text"],
                   "script": {"id": sid, "purpose": "huddle", "move": seq, "items": items}}
            self._emit({"type": "scan_result", **res, "source": source})
            self._emit({"type": "state"})
            return res
        items.append({"speaker": bot_id, "kind": "llm", "mode": "huddle_recap"})
        # The others react to the news first (playtest: they went straight to "let's go to X next")
        leader = self._leader(bot_id)
        reactor = next((b for b in self._huddle_cast(seq, bot_id) if b not in (bot_id, leader)), None)
        if reactor:
            items.append({"speaker": reactor, "kind": "llm", "mode": "huddle_react", "target": bot_id})
        items.append({"speaker": leader, "kind": "llm", "mode": "huddle_ask"})
        st["huddle_wait"] = {"move": seq, "returner": bot_id, "kickoff": False, "stage": 1}
        self._log("returned_to_square", bot=bot_id, seq=seq, source=source)
        self._save()
        res = {"ok": True, "status": "returned", "bot_id": bot_id, "location": C.HUB, "seq": seq,
               "message": items[0]["text"],
               "script": {"id": sid, "purpose": "huddle", "move": seq, "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def wake_square(self, bot_id, source="shake"):
        """The player came back to the Town Square on their own (the partner they were with stays out, maybe
        resting) and shook a partner there: everyone at the square wakes up. One of them asks where the others
        are and what was found; the player tells them (huddle_wait stage 1), then the short talk goes on."""
        with self.lock:
            st = self.state
            if st["phase"] != "investigation" or bot_id not in C.BOTS or st["bots"][bot_id]["location"] != C.HUB:
                return {"ok": False, "status": "wrong_phase"}
            if self._reporting_active() or st.get("huddle_wait") or st.get("visit"):
                return {"ok": False, "status": "busy", "message": self.N("busy")}
            self.interrupt()
            st["active"] = None                  # the player is at the square now
            st["move_seq"] += 1
            seq = st["move_seq"]
            st["reporting"] = {"move": seq, "since": _now(), "kind": "huddle"}
            sid = self._new_script_id()
            items = [{"speaker": bot_id, "kind": "llm", "mode": "square_greet"}]
            st["huddle_wait"] = {"move": seq, "returner": None, "kickoff": False, "stage": 1, "wake": True}
            self._log("square_woken", bot=bot_id, source=source)
            self._save()
            res = {"ok": True, "status": "woken", "bot_id": bot_id, "awake": self.at_square(),
                   "script": {"id": sid, "purpose": "huddle", "move": seq, "items": items}}
            self._emit({"type": "focus", **res, "source": source})
            self._emit({"type": "state"})
            return res

    def _huddle_cast(self, seq, returner):
        """The two partners at the square (besides the leader) who each propose a plan, rotated each time; with
        few partners at the square the returner fills in."""
        leader = self._leader(returner)
        cands = [b for b in self.at_square() if b not in (returner, leader)]
        if cands:
            k = seq % len(cands)
            cands = cands[k:] + cands[:k]
        if returner and returner not in cands:
            cands.append(returner)
        while len(cands) < 2:
            cands.append(leader)
        return cands

    def _huddle_info(self, w, returner, seq, leader):
        """Where the talk's decision is kept in the case file: under the returning partner's last clue."""
        if w.get("kickoff"):
            return {"evidence": "E0", "move": 0, "kickoff": True, "speaker": leader}
        trip = (self.state["trips"].get(returner) or {}) if returner else {}
        clues, places = trip.get("clues") or [], trip.get("places") or []
        return {"evidence": clues[-1] if clues else (C.LOCATIONS[places[-1]]["evidence"] if places else "E0"),
                "move": seq, "place": places[-1] if places else None, "partner": returner, "speaker": leader}

    def continue_huddle(self, player_view=None):
        """The player spoke (or skipped).
        Stage 1 → 2: two partners each propose a different plan (the second pushes back on the first), then the
        leader asks the player to choose; the team waits again.
        Stage 2 → end: the leader wraps up in a sentence or two with the player's choice."""
        with self.lock:
            st = self.state
            w = st.get("huddle_wait")
            if not w:
                return {"ok": False, "error": "no_huddle"}
            view = (player_view or "").strip() or None
            returner = w.get("returner")
            leader = self._leader(returner)
            seq = w["move"]
            items = []
            names = "|".join(re.escape(C.LOCATIONS[l]["en"]) for l in C.LOCATION_IDS)
            no_idea = not view or (bool(re.search(C.NO_IDEA_RE, view, re.I)) and not re.search(names, view, re.I))
            # "Let's go to the Bell Tower" / "the Magician and I go to the Garden": decided, no debate (author 2026-11-25)
            goes = bool(view) and bool(re.search(names + r"|repair (house|shop)|warehouse", view, re.I)) and bool(
                re.search(r"\b(go|goes|going|head|visit|check|search|look|walk|let'?s|want|take)\b", view, re.I)) \
                and not view.rstrip().endswith("?") \
                and w.get("stage", 1) in (1, 2) and not st["notices"].get("time_up") and not self.all_clues_found()
            if goes:
                st["huddle_wait"] = None
                huddle = self._huddle_info(w, returner, seq, leader)
                items.append({"speaker": leader, "kind": "llm", "mode": "huddle_go", "player_question": view, "huddle": huddle})
                purpose = "huddle3"
            elif w.get("kickoff") and w.get("stage", 1) == 1 and no_idea:
                # The player has no idea yet (playtest): skip the debate and simply start
                st["huddle_wait"] = None
                items.append({"speaker": leader, "kind": "llm", "mode": "kickoff_start", "player_question": view,
                              "huddle": {"evidence": "E0", "move": 0, "kickoff": True, "speaker": leader}})
                items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("next_step")})
                purpose = "huddle3"
            elif (w.get("stage", 1) == 1 and not w.get("followed_up") and not w.get("kickoff")
                  and self._brings_news(view)):
                # The player brought news (playtest: "we also found the lantern" got no "where?"): one partner reacts,
                # another asks one follow-up question; the team waits for the answer before anyone proposes a plan
                first, second = self._huddle_cast(seq, returner)[:2]
                items.append({"speaker": first, "kind": "llm", "mode": "huddle_react", "player_question": view})
                items.append({"speaker": second if second != first else leader, "kind": "llm", "mode": "huddle_followup",
                              "player_question": view})
                w["followed_up"] = True
                purpose = "huddle2"
            elif w.get("stage") == 2 and view and not self._is_choice(view):
                # Not a choice but news or a question (playtest: it was taken as "the Magician's plan" and ignored)
                first = self._huddle_cast(seq, returner)[0]
                items.append({"speaker": first, "kind": "llm", "mode": "huddle_react", "player_question": view})
                items.append({"speaker": leader, "kind": "llm", "mode": "huddle_choose"})
                purpose = "huddle2"
            elif w.get("stage", 1) == 1 and not st["notices"].get("time_up") and not self.all_clues_found():
                first, second = self._huddle_cast(seq, returner)[:2]
                if w.get("wake") and view and not w.get("followed_up") and second != first:
                    # The player just told the partners at the square what happened: one reacts to it first, and the
                    # OTHER one proposes (playtest 2026-12-02: one partner said both lines, which sounded odd)
                    items.append({"speaker": second, "kind": "llm", "mode": "huddle_react", "player_question": view})
                items.append({"speaker": first, "kind": "llm", "mode": "huddle_opinion", "player_question": view})
                items.append({"speaker": second, "kind": "llm", "mode": "huddle_challenge", "player_question": view,
                              "target": first})
                items.append({"speaker": first if second == leader else leader, "kind": "llm", "mode": "huddle_choose"})
                w["stage"] = 2
                purpose = "huddle2"
            else:
                st["huddle_wait"] = None
                huddle = self._huddle_info(w, returner, seq, leader)
                # Nothing left to search: no "where next" plans; the leader sums up what fits, then asks for the call
                final_talk = self.all_clues_found() and not st["notices"].get("time_up") and not w.get("kickoff")
                items.append({"speaker": leader, "kind": "llm", "mode": "final_sum_up" if final_talk else "huddle_summary",
                              "player_question": view, "huddle": huddle})
                if st["notices"].get("time_up"):
                    items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("time_final")})
                elif self.all_clues_found():
                    # Everything that can be found is in: the Detective (or the leader) urges the final accusation
                    self.accuse_state()["final_ready"] = True
                    items.append({"speaker": leader, "kind": "fixed", "text": self.N("final_urge")})
                    self._log("final_ready")
                else:
                    if st["nora"]["confessed"] and not st["notices"].get("submit_hint"):
                        st["notices"]["submit_hint"] = True
                        items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("submit_hint")})
                    items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("next_step")})
                purpose = "huddle3"
            st["reporting"] = {"move": seq, "since": _now(), "kind": purpose}
            sid = self._new_script_id()
            self._log("huddle_continued", move=seq, player_spoke=bool(view), stage=w.get("stage"))
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": purpose, "move": seq, "items": items}}

    def record_huddle(self, info, text, script_id=None):
        """Keep the Detective's huddle summary so the case file can show it under the trip's clue."""
        with self.lock:
            if script_id and script_id != self.state["current_script_id"]:
                return False
            info = info or {}
            eid = info.get("evidence") if info.get("evidence") in C.EVIDENCE else "E0"
            hs = self.state.setdefault("huddles", [])
            if any(h["move"] == info.get("move") and h["evidence"] == eid for h in hs):
                return False                       # a replayed script doesn't add it twice
            hs.append({"evidence": eid, "move": int(info.get("move") or 0), "kickoff": bool(info.get("kickoff")),
                       "place": info.get("place"), "partner": info.get("partner"),
                       "speaker": info.get("speaker") or C.DISCUSSION_LEADER, "text": text, "at": _now(),
                       "heard": self.at_square()})
            self._save()
            self._emit({"type": "state"})
            return True

    def _finale_items(self, returner):
        """Back at the square after Nora's confession: the returner tells the team, two partners react,
        the Detective closes the case. The reveal itself comes from report_done()."""
        leader = self._leader(returner)
        items = [{"speaker": returner, "kind": "llm", "mode": "confession_recap"}]
        reactors = [b for b in self.at_square() if b not in (returner, leader)][:2]
        for b in reactors:
            items.append({"speaker": b, "kind": "llm", "mode": "confession_reaction"})
        items.append({"speaker": leader, "kind": "llm", "mode": "case_closed"})
        return items

    def cheat_all_clues(self):
        """Developer cheat (gear menu, author 2026-12-12; a full game is long): every clue found at once, Ben's account
        and who the woman in the photo is included, Nora home, all partners back at the Town Square, then the square
        talk that ends every game with all clues in (the leader sums up, then the final accusation is urged)."""
        with self.lock:
            st = self.state
            if st["phase"] != "investigation" or st.get("practice") or st.get("awaiting_name"):
                return {"ok": False, "error": "not_now", "message": "The cheat works once the opening is over."}
            if st.get("paused"):
                return {"ok": False, "error": "paused", "message": "The game is paused. Resume first."}
            lang = self.lang
            st["move_seq"] += 1
            seq = st["move_seq"]
            finder = C.BOT_IDS[0]
            for loc in C.LOCATION_IDS:
                if loc == C.HUB:
                    continue
                eid = C.LOCATIONS[loc]["evidence"]
                if eid not in st["unlocked"]:
                    st["unlocked"][eid] = {"bot": finder, "move": seq, "location": loc, "at": _now(), "stage": 1,
                                           "cheat": True}
            for eid in ("E1", "E5"):
                if eid == "E1" and self.accuse_state().get("offended") == "ben":
                    continue                       # Ben won't talk any more: his account stays out (as in a real game)
                if st["unlocked"][eid].get("stage", 1) < 2:
                    st["unlocked"][eid]["stage"] = 2
                    st["unlocked"][eid]["stage2_by"] = finder
            st["nora"]["home_announced"] = True
            for b in C.BOT_IDS:
                st["bots"][b]["location"] = C.HUB
                st["bots"][b].update(steps=0, tired=False, tire_at=None)
            for t in st["trips"].values():
                t["returned"] = True
            st["active"] = None
            st["visit"] = None
            st["huddle_wait"] = None
            st["pending_confirm"] = None
            self.learn(C.BOT_IDS, list(st["unlocked"]))
            st["reporting"] = {"move": seq, "since": _now(), "kind": "huddle"}
            sid = self._new_script_id()
            leader = self._leader()
            items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("cheat_all")},
                     {"speaker": leader, "kind": "llm", "mode": "final_sum_up"}]
            if self.all_clues_found():
                self.accuse_state()["final_ready"] = True
                items.append({"speaker": leader, "kind": "fixed", "text": self.N("final_urge")})
            self._log("cheat_all_clues", seq=seq)
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "status": "returned", "location": C.HUB, "seq": seq,
                    "script": {"id": sid, "purpose": "huddle", "move": seq, "items": items}}

    def report_done(self, move_seq):
        """The page finished (or the player interrupted) the report for a committed move or huddle.
        After the confession finale this also closes the case and returns the reveal script."""
        with self.lock:
            st = self.state
            r = st["reporting"]
            if r and r["move"] == move_seq:
                st["reporting"] = None
            if st.get("finale_pending") and st["reporting"] is None and st["phase"] in ("investigation", "final_discussion"):
                st["finale_pending"] = False
                st["prev_phase"] = st["phase"]
                reason = "Nora confessed once the team had the theater photo and the bell tower log."
                out = self._grade_and_reveal({"who": C.CORRECT_WHO, "reason": reason}, by_confession=True)
                return {"ok": True, "narration": [], "reveal": out}
            follow = []
            if st["phase"] == "investigation":
                # Time is up and everyone is back at the square: on to the final discussion
                if (st["notices"].get("time_up") and st["reporting"] is None and not self.out_bots()
                        and not st.get("huddle_wait")):
                    st["phase"] = "final_discussion"
                    self._log("phase", phase="final_discussion")
            for t in follow:
                st["transcript"].append({"t": round(_now(), 3), "speaker": "narrator", "text": t, "kind": "line"})
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "narration": follow}

    def replay_info(self, bot_id=None):
        """Fixed text for replaying a clue at a bot's place. Never costs a move."""
        with self.lock:
            bot_id = bot_id or self.state["selected_bot_id"]
            loc = self.state["bots"][bot_id]["location"]
            eid = C.LOCATIONS[loc]["evidence"]
            if eid not in self.state["unlocked"]:
                return {"ok": False}
            e = C.evidence_public(eid, self.lang, self.state["unlocked"][eid].get("stage", 1))
            return {"ok": True, "evidence": e, "bot_id": bot_id}

    # ------------------------------------------------------------------ resident visits
    def _knock(self, bot_id, door, source):
        """A partner standing at a resident's place was set down at their door card."""
        st = self.state
        npc = C.DOORS[door]
        info = C.NPCS[npc]
        here = st["bots"][bot_id]["location"]
        # Never knock twice by accident (a reader resting on the door card, or flickering on it):
        # - the same partner at the same resident's door while the door is already open
        # - the same partner at the same door within KNOCK_COOLDOWN_S of the last knock
        v = st.get("visit")
        last = st.get("last_knock") or {}
        if (v and v["npc"] == npc and v["bot_id"] == bot_id) or \
                (last.get("bot") == bot_id and last.get("door") == door and last.get("seq") == st["move_seq"]
                 and _now() - last.get("t", 0) < KNOCK_COOLDOWN_S):
            self._log("knock_duplicate", bot=bot_id, door=door, source=source)
            return {"ok": False, "status": "duplicate", "message": "", "bot_id": bot_id}
        sid = self._new_script_id()
        if here != info["location"]:
            st["last_knock"] = {"bot": bot_id, "door": door, "t": _now(), "seq": st["move_seq"]}
            res = {"ok": False, "status": "knock_wrong_place", "bot_id": bot_id, "location": door,
                   "message": self.L("knock_wrong_place", door=C.loc_name(door, "en"), loc=C.loc_name(info["location"], "en"))}
            self._log("knock_refused", bot=bot_id, door=door, at=here, source=source)
            self._save()
            self._emit({"type": "scan_result", **res, "source": source})
            return res
        # The partner standing at this place walks to the door with the player and, before knocking, asks who asks
        # (author, 2026-12-02). The knock itself comes with the answer (set_visit_choice → _knock_items).
        bname = C.bot_name(bot_id, "en")
        st["visit"] = {"id": uuid.uuid4().hex[:8], "npc": npc, "bot_id": bot_id, "door": door,
                       "questions_left": C.QUESTIONS_PER_VISIT, "asked": 0, "knocked": False, "choice": None,
                       "asks_before": 0, "earlier_visits": st.setdefault("visits_count", {}).get(npc, 0)}
        st["active"] = bot_id                    # going to a door with a partner means the player is with it
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.L("door_walk", bot=bname, door=C.loc_name(door, "en"))},
                 {"speaker": bot_id, "kind": "fixed", "text": self.L("door_ask", npc=info["en"])}]
        self._log("door_ask", bot=bot_id, npc=npc, source=source)
        self._save()
        res = {"ok": True, "status": "door_ask", "bot_id": bot_id, "npc": npc, "location": door,
               "message": items[-1]["text"], "script": {"id": sid, "purpose": "door_ask", "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def _knock_items(self, v):
        """The knock, once the player has said who asks: the partner's word, the knock, and what happens at the door.
        Returns (items, status); the visit ends here if nobody answers or the resident shuts the door."""
        st = self.state
        npc, bot_id = v["npc"], v["bot_id"]
        info = C.NPCS[npc]
        items = [{"speaker": bot_id, "kind": "fixed", "text": self.L(f"door_choice_{v['choice']}")},
                 {"speaker": "narrator", "kind": "sfx", "sfx": "knock", "text": ""}]
        v["knocked"] = True
        if npc == "nora" and not self.nora_home():
            st["visit"] = None
            st["nora"]["note_seen"] = True
            st["last_knock"] = {"bot": bot_id, "door": v.get("door"), "t": _now(), "seq": st["move_seq"]}
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.L("knock_away_nora")})
            # The partner beside the player says what now (playtest: the visit just stopped there)
            items.append({"speaker": bot_id, "kind": "fixed", "text": self.L(f"nora_away_{bot_id}")})
            status = "knock_no_answer"
        else:
            visits = st.setdefault("visits_count", {})
            visits[npc] = visits.get(npc, 0) + 1
            # Order at the door: the resident opens and greets → the partner answers and says why
            # the team is here → the narrator says how many questions the player has.
            # The door opens (sound, once), then the resident speaks
            items.append({"speaker": "narrator", "kind": "sfx", "sfx": "door_open", "text": ""})
            if npc == self.accuse_state().get("offended"):
                # Wrongly accused: they open, see who it is, and shut the door without a word
                st["visit"] = None
                items.append({"speaker": "narrator", "kind": "fixed", "text": self.L("offended_door", npc=info["en"])})
                self._log("knock_offended", bot=bot_id, npc=npc)
                return items, "knock_no_answer"
            if npc == "nora" and st["nora"]["confessed"]:
                greet_key = "greet_nora_after"
            else:
                greet_key = f"greet_{npc}_{'again' if st['visit']['earlier_visits'] else 'first'}"
            items.append({"speaker": npc, "kind": "fixed", "text": self.L(greet_key)})
            # The partner answers the greeting, then tells the resident the player has two questions
            items.append({"speaker": bot_id, "kind": "llm", "mode": "visit_greet"})
            who = f"{st['player_name']} has" if st.get("player_name") and v["choice"] == "player" else "We have"
            items.append({"speaker": bot_id, "kind": "fixed",
                          "text": self.L("visit_invite_again" if v["earlier_visits"] else "visit_invite",
                                         who=who, npc=info["en"])})
            status = "knock_open"
        trip = st["trips"].get(bot_id)
        if trip and not trip.get("returned"):
            trip.setdefault("doors", []).append({"npc": npc, "status": "away" if status == "knock_no_answer" else "opened"})
        self._log("knock", bot=bot_id, npc=npc, status=status, choice=v["choice"])
        return items, status

    def npc_persona(self):
        """Which knowledge block the open resident may use (Nora's changes after she confesses)."""
        v = self.state.get("visit")
        if not v:
            return None
        if v["npc"] == "nora":
            return "nora_after" if self.state["nora"]["confessed"] else "nora_before"
        return v["npc"]

    def npc_answer(self, topics, model_reply, partner_question=None, question=None):
        """Apply one question to the open resident. The program — not the model — decides unlocks,
        Nora's fixed lie / denial and her confession. Returns the script to play.
        partner_question: the partner at the door asked this one (the player asked them to)."""
        with self.lock:
            st = self.state
            v = st.get("visit")
            if not v:
                return {"ok": False, "error": "no_visit"}
            npc, bot_id = v["npc"], v["bot_id"]
            if not v.get("choice"):
                v["choice"] = "partner" if partner_question else "player"
            topics = set(topics or [])
            items = []
            if partner_question:
                items.append({"speaker": bot_id, "kind": "fixed", "text": partner_question})
            reply = (model_reply or "").strip()
            extra = []
            challenge = bool(topics & {"last_night", "did_you_move", "accusation"})
            # Confession needs a real confrontation (playtest: "where were you last night?" was enough): an outright
            # accusation, or a question about last night / moving it that puts the evidence to her
            asked = question if question is not None else (partner_question or "")
            confronted = "accusation" in topics or (bool(topics & {"last_night", "did_you_move"})
                                                    and bool(re.search(C.EVIDENCE_PRESS_RE, asked or "", re.I)))
            if npc == "ben":
                if topics & {"cart", "last_night"} and self.e1_stage() == 1:
                    st["unlocked"]["E1"]["stage"] = 2
                    st["unlocked"]["E1"]["stage2_by"] = bot_id
                    self._log("evidence_stage", evidence="E1", stage=2)
                    extra.append({"speaker": "narrator", "kind": "fixed", "text": self.N("e1_unlocked"),
                                  "show_cards": C.cards_with_pictures("E1", 2)})
                cart_now = bool(extra)
                self._maybe_identify_photo(npc, topics, bot_id, extra)
                if not reply:
                    reply = self._npc_fallback("ben", topics)
                if cart_now and not re.search(r"\bcart\b", reply, re.I):
                    # His account goes into the case file now, so he must actually say it (playtest 2026-12-09: he
                    # only talked about the rehearsal, then the partner quoted "you said the key went out…")
                    reply = reply.rstrip() + " " + C.NPC_LINES["en"]["ben_cart_too"]
            elif npc == "iris":
                self._maybe_identify_photo(npc, topics, bot_id, extra)
                if not reply:
                    reply = self._npc_fallback("iris", topics)
            else:  # nora
                nora = st["nora"]
                if reply and not nora["confessed"] and ADMIT_RE.search(reply):
                    reply = ""                   # a model must never let her confess: only the program can
                if nora["confessed"]:
                    # She answers normally now; the fixed line is only a guard against taking it back
                    if not reply or DENY_RE.search(reply):
                        reply = self.L("nora_after_did")
                elif confronted and self.accuse_mode() != "none" and self.reason_holds(asked):
                    # The evidence put to her at her door holds (author, 2026-11-25: "70-80 % is enough"): she gives
                    # in and explains; the player then decides whether to believe her (same ending as an accusation)
                    a = self.accuse_state()
                    a["early_used"] = True
                    a["early"] = {"who": C.CORRECT_WHO, "reason": asked, "result": "right", "at_door": True}
                    self._log("nora_confronted", reason=asked)
                    res = self._nora_explains({"who": C.CORRECT_WHO, "reason": asked},
                                              support_by=bot_id, support_text=asked)
                    res["script"]["items"] = items + res["script"]["items"]
                    return res
                elif challenge:
                    # She never admits it at her door (author, 2026-11-24): only a proper accusation makes her
                    # explain (see accuse / _nora_explains)
                    # Her own words about what was actually asked (playtest: the fixed denial ignored
                    # the question), but the fixed story must be in it: home all evening.
                    fixed = self.L("nora_denial") if topics & {"did_you_move", "accusation"} else self.L("nora_lie")
                    if not reply:
                        reply = fixed
                    elif not re.search(r"\bhome\b", reply, re.I):
                        reply = reply + " " + self.L("nora_lie")
                    nora["pressed_without_evidence"] += 1
                    both = self.e5_identified() and "E6" in st["unlocked"]
                    if nora["pressed_without_evidence"] >= (1 if both else 2):
                        # Stop a pointless argument: the partner at the door says what's missing
                        # The hint only mentions what the team has actually found
                        has5, has6 = "E5" in st["unlocked"], "E6" in st["unlocked"]
                        if both:
                            key = "press_hint_both"
                        elif has5 and not self.e5_identified():
                            key = "press_hint_e5_who"         # the woman in the photo is still unknown
                        elif has5:
                            key = "press_hint_e5"
                        else:
                            key = "press_hint_e6" if has6 else "press_hint"
                        extra.append({"speaker": bot_id, "kind": "fixed", "text": self.L(key)})
                elif not reply:
                    reply = self._npc_fallback("nora", topics)
            items.append({"speaker": npc, "kind": "fixed", "text": reply})
            items.extend(extra)
            self._all_found_line(bot_id, items)
            v["questions_left"] -= 1
            v["asked"] += 1
            self._log("npc_answer", npc=npc, topics=sorted(topics))
            if v["questions_left"] <= 0:
                items.extend(self._close_visit_items(v))
                st["visit"] = None
            elif not partner_question and v.get("choice") not in ("each", "partner") \
                    and not any(i["speaker"] == bot_id for i in extra):
                # The partner at the door adds a quiet word to the player about what was just said
                items.append({"speaker": bot_id, "kind": "llm", "mode": "visit_aside"})
            sid = self._new_script_id()
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": "npc", "items": items}}

    def _maybe_identify_photo(self, npc, topics, bot_id, extra):
        """Ben or Iris says who the woman in the red scarf is: the photo clue's second stage."""
        st = self.state
        if "E5" not in st["unlocked"] or self.e5_identified():
            return
        if topics & {"photo_woman", "theater_camera"} or (npc == "iris" and "last_night" in topics):
            st["unlocked"]["E5"]["stage"] = 2
            st["unlocked"]["E5"]["stage2_by"] = bot_id
            self._log("evidence_stage", evidence="E5", stage=2, npc=npc)
            extra.append({"speaker": "narrator", "kind": "fixed", "text": self.N("e5_unlocked")})

    def _npc_fallback(self, npc, topics):
        table = C.NPC_LINES["en"][f"{npc}_fallback"]
        for t in C.NPC_TOPICS[npc]:
            if t in topics and t in table:
                return table[t]
        return table["other"]

    def set_visit_choice(self, choice):
        """How the open visit's two questions are asked: "player" (both by the player), "each" (the player first,
        then the partner) or "partner" (the partner asks both). Returns the partner's short reply."""
        with self.lock:
            v = self.state.get("visit")
            if not v or choice not in ("player", "each", "partner"):
                return {"ok": False}
            v["choice"] = choice
            sid = self._new_script_id()
            self._log("visit_choice", choice=choice)
            if not v.get("knocked", True):
                # The answer to "who asks?" before the door: now the partner knocks
                items, status = self._knock_items(v)
                self._save()
                self._emit({"type": "state"})
                return {"ok": True, "choice": choice, "status": status, "npc": v["npc"], "bot_id": v["bot_id"],
                        "script": {"id": sid, "purpose": "visit_choice", "items": items}}
            self._save()
            self._emit({"type": "state"})
            items = [{"speaker": v["bot_id"], "kind": "fixed", "text": self.L(f"visit_choice_{choice}")}]
            return {"ok": True, "choice": choice, "script": {"id": sid, "purpose": "visit_choice", "items": items}}

    def _close_visit_items(self, v):
        items = [{"speaker": "narrator", "kind": "sfx", "sfx": "door_close", "text": ""},
                 {"speaker": "narrator", "kind": "fixed", "text": self.L("visit_end", npc=C.NPCS[v["npc"]]["en"])}]
        if v.get("asked"):
            # The partner at the door weighs up what was just said
            items.append({"speaker": v["bot_id"], "kind": "llm", "mode": "visit_close"})
        if v["npc"] == "nora" and self.state["nora"]["confessed"] and not self.state.get("result"):
            items.append({"speaker": "narrator", "kind": "fixed",
                          "text": self.L("confessed_go_back", bot=C.bot_name(v["bot_id"], "en"))})
        return items

    def door_not_a_choice(self):
        """Before knocking the player said something that isn't who asks: the partner asks once more; the second time
        the player simply asks both (asking straight away counts as "I'll ask both")."""
        with self.lock:
            v = self.state.get("visit")
            if not v or v.get("knocked", True):
                return {"ok": False}
            v["asks_before"] = v.get("asks_before", 0) + 1
            if v["asks_before"] >= 2:
                return self.set_visit_choice("player")
            sid = self._new_script_id()
            self._save()
            return {"ok": True, "script": {"id": sid, "purpose": "door_ask", "items": [
                {"speaker": v["bot_id"], "kind": "fixed", "text": self.L("door_ask_again", npc=C.NPCS[v["npc"]]["en"])}]}}

    def leave_visit(self):
        with self.lock:
            v = self.state.get("visit")
            if not v:
                return {"ok": False}
            self.state["visit"] = None
            sid = self._new_script_id()
            if not v.get("knocked", True):
                # Walked away before knocking: no door to close
                items = [{"speaker": v["bot_id"], "kind": "fixed", "text": self.L("door_leave_unknocked")}]
                self._log("visit_left", npc=v["npc"], knocked=False)
                self._save()
                self._emit({"type": "state"})
                return {"ok": True, "script": {"id": sid, "purpose": "npc", "items": items}}
            items = self._close_visit_items(v)
            self._log("visit_left", npc=v["npc"])
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": "npc", "items": items}}

    def interrupt(self):
        """Player started talking: cancel whatever script is pending. Committed moves stay."""
        with self.lock:
            self.state["current_script_id"] = None
            r = self.state["reporting"]
            self._save()
            return {"ok": True, "reporting_move": r["move"] if r else None}

    def drop_unspoken(self, script_id, from_idx):
        """The discussion was paused: lines of that script from `from_idx` on were prepared ahead but never
        played, so nobody heard them. Take them out of the record (and a huddle summary among them), so
        the partners don't remember things that were never said. Clues, positions and trips are untouched."""
        with self.lock:
            st = self.state
            gone = [t for t in st["transcript"] if t.get("sid") == script_id and t.get("idx", -1) >= int(from_idx)]
            if not gone:
                return {"ok": True, "dropped": 0}
            st["transcript"] = [t for t in st["transcript"] if t not in gone]
            texts = {t["text"] for t in gone}
            st["huddles"] = [h for h in st.get("huddles", []) if h["text"] not in texts]
            self._log("unspoken_dropped", script=script_id, count=len(gone))
            self._save()
            return {"ok": True, "dropped": len(gone)}

    def new_script(self):
        with self.lock:
            sid = self._new_script_id()
            self._save()
            return sid

    def record_hypothesis(self, text):
        with self.lock:
            self.state["hypotheses"].append({"t": round(_now(), 3), "text": text})
            self.state["hypotheses"] = self.state["hypotheses"][-30:]
            self._save()

    # ------------------------------------------------------------------ final answer
    def open_answer(self):
        with self.lock:
            st = self.state
            if st["move_seq"] < 1:
                return {"ok": False, "error": "need_one_move"}
            if self.accuse_mode() == "none":
                return {"ok": False, "error": "early_used"}
            if st["phase"] not in ("investigation", "final_discussion"):
                return {"ok": False, "error": "wrong_phase"}
            if self._reporting_active():
                return {"ok": False, "error": "reporting"}
            st["prev_phase"] = st["phase"]
            st["huddle_wait"] = None                 # deciding now ends any huddle that was waiting
            st["phase"] = "answer_confirmation"
            self._log("phase", phase="answer_confirmation")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    def cancel_answer(self):
        with self.lock:
            st = self.state
            if st["phase"] != "answer_confirmation":
                return {"ok": False}
            st["phase"] = st["prev_phase"] or "investigation"
            if st["phase"] == "investigation" and st["notices"].get("time_up") and not self.out_bots():
                st["phase"] = "final_discussion"
            self._log("phase", phase=st["phase"])
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    # Final question (v2.0): "Who moved the moon lantern?" — Nora / Ben / Iris, plus an optional
    # "Which clue made you choose?" that is only recorded, never scored.
    def validate_answer(self, ans):
        who = ans.get("who")
        reason = str(ans.get("reason") or "").strip()[:600]
        errors = [] if who in C.WHO_OPTIONS else ["who"]
        if self.accuse_mode() == "early" and who == C.CORRECT_WHO and not reason:
            errors.append("reason")              # naming Nora early needs a reason
        return {"who": who, "reason": reason}, errors

    def readback(self, ans):
        who = C.WHO_OPTIONS.get(ans.get("who"), (None, "nobody yet"))[1]
        key = "answer_readback_early" if self.accuse_mode() == "early" else "answer_readback"
        return self.N(key, who=who)

    @staticmethod
    def grade(ans, level=None):
        ok = ans["who"] == C.CORRECT_WHO
        return {"level": level or ("solved" if ok else "wrong"), "who_ok": ok}

    def submit_answer(self, ans, confirmed):
        """Only an explicitly confirmed, fully structured answer is graded — exactly once."""
        with self.lock:
            st = self.state
            if st["phase"] != "answer_confirmation":
                return {"ok": False, "error": "wrong_phase"}
            clean, errors = self.validate_answer(ans)
            if errors:
                return {"ok": False, "error": "invalid", "fields": errors}
            if not confirmed:
                return {"ok": False, "error": "not_confirmed", "readback": self.readback(clean)}
            if self.accuse_mode() == "early":
                return self._early_accusation(clean)
            if clean["who"] != C.CORRECT_WHO:
                # The final accusation is wrong: the accused calls the player a fool; the case is lost
                return self._grade_and_reveal(clean, level="wrong",
                                              lead=[self._support_item(clean),
                                                    {"speaker": clean["who"], "kind": "fixed",
                                                     "text": self.L(f"fool_{clean['who']}")}])
            return self._nora_explains(clean)

    def _all_found_line(self, bot_id, items):
        """The moment the last clue that can still be found is in, the partner with the player says so (once)."""
        st = self.state
        if self.all_clues_found() and not st["notices"].get("all_found") and self.accuse_mode() != "final":
            st["notices"]["all_found"] = True
            items.append({"speaker": bot_id, "kind": "fixed", "text": self.N("all_found")})
            self._log("all_clues_found")

    def _back_to_play(self):
        st = self.state
        st["phase"] = st.get("prev_phase") or "investigation"
        if st["phase"] not in ("investigation", "final_discussion"):
            st["phase"] = "investigation"

    def _early_accusation(self, clean):
        """The one accusation before every clue is in (lock held)."""
        st = self.state
        a = self.accuse_state()
        a["early_used"] = True
        who = clean["who"]
        sid = self._new_script_id()
        if who != C.CORRECT_WHO:
            a["offended"] = who
            a["early"] = {**clean, "result": "wrong"}
            self._back_to_play()
            name = C.WHO_OPTIONS[who][1]
            items = [self._support_item(clean), {"speaker": "narrator", "kind": "fixed", "text": self.N("early_wrong", who=name)}]
            self._log("early_accusation", who=who, result="wrong")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "early": True, "result": "wrong", "script": {"id": sid, "purpose": "early", "items": items}}
        if not self.reason_holds(clean["reason"]):
            a["early"] = {**clean, "result": "weak"}
            self._back_to_play()
            items = [self._support_item(clean), {"speaker": "narrator", "kind": "fixed", "text": self.N("early_weak")},
                     {"speaker": "nora", "kind": "fixed", "text": self.L("nora_denial")},
                     {"speaker": "narrator", "kind": "fixed", "text": self.N("early_weak_after")}]
            self._log("early_accusation", who=who, result="weak", reason=clean["reason"])
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "early": True, "result": "weak", "script": {"id": sid, "purpose": "early", "items": items}}
        a["early"] = {**clean, "result": "right"}
        self._log("early_accusation", who=who, result="right", reason=clean["reason"])
        return self._nora_explains(clean)

    def _support_item(self, clean, bot_id=None, text=None):
        """At an accusation at least one partner stands by the player (author, 2026-11-25): the partner with the
        player, or else the leader at the square."""
        b = bot_id or self.away_bot() or self._leader()
        name = C.WHO_OPTIONS.get(clean.get("who"), ("", ""))[1]
        return {"speaker": b, "kind": "llm", "mode": "accuse_support",
                "player_question": text or f"I accuse {name}. {clean.get('reason') or ''}".strip()}

    def _nora_explains(self, clean, support_by=None, support_text=None):
        """Nora was named and the case holds: she explains she only wanted to repair the lantern. The player then
        decides whether to believe her (decide)."""
        st = self.state
        st["final_answer"] = clean
        st["visit"] = None
        st["huddle_wait"] = None
        st["phase"] = "nora_decision"
        self._log("phase", phase="nora_decision")
        sid = self._new_script_id()
        items = [self._support_item(clean, support_by, support_text),
                 {"speaker": "narrator", "kind": "fixed", "text": self.N("nora_named")},
                 {"speaker": "nora", "kind": "fixed", "text": self.L("nora_explains")},
                 {"speaker": "narrator", "kind": "fixed", "text": self.N("decide_prompt")}]
        self._save()
        self._emit({"type": "state"})
        return {"ok": True, "decision": True, "script": {"id": sid, "purpose": "decision", "items": items}}

    def decide(self, believe):
        """Believe Nora (she only wanted to repair it: the case is solved) or hand her to the police (lost)."""
        with self.lock:
            st = self.state
            if st["phase"] != "nora_decision":
                return {"ok": False, "error": "wrong_phase"}
            clean = dict(st.get("final_answer") or {"who": C.CORRECT_WHO, "reason": ""})
            clean["believed"] = bool(believe)
            self._log("nora_decision", believe=bool(believe))
            return self._grade_and_reveal(clean, level="solved" if believe else "police")

    def _grade_and_reveal(self, clean, by_confession=False, level=None, lead=None):
        """Grade a confirmed answer once, switch to the reveal and return its script (lock held).
        level: "solved" (believed Nora), "police" (named Nora but handed her over), "wrong" (named Ben/Iris).
        lead: lines said before the narrator (the wrongly accused resident).
        by_confession: the case was closed by Nora's confession (the team already reacted)."""
        st = self.state
        g = self.grade(clean, level)
        lang = "en"
        found = [e for e in C.EVIDENCE_IDS if e in st["unlocked"]]
        missed_key = [e for e in ("E5", "E6") if e not in st["unlocked"]]
        who_name = C.WHO_OPTIONS[clean["who"]][1]
        result = {**g, "answer": clean, "who_name": who_name, "correct_who": "Nora",
                  "found": found, "missed_key": missed_key,
                  "nora_confessed": st["nora"]["confessed"], "by_confession": by_confession,
                  "reasoning": C.REVEAL_REASONING[lang], "timeline": C.TIMELINE[lang],
                  "evidence_titles": {e: C.evidence_public(e, lang, st["unlocked"].get(e, {}).get("stage", 1))["title"]
                                      for e in C.EVIDENCE_IDS}}
        st["final_answer"] = clean
        st["result"] = result
        st["visit"] = None
        st["huddle_wait"] = None
        st["phase"] = "reveal"
        self._log("answer_submitted", answer=clean, level=g["level"], by_confession=by_confession)
        self._log("phase", phase="reveal")
        sid = self._new_script_id()
        first = (self.N("result_believe") if g["level"] == "solved" else self.N("result_police") if g["level"] == "police"
                 else self.N("result_wrong", who=who_name))
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("case_closed")}] if by_confession else []
        items = list(lead or []) + items
        items += [{"speaker": "narrator", "kind": "fixed", "text": first},
                  {"speaker": "narrator", "kind": "fixed", "text": C.REVEAL_REASONING[lang][0] + " " + C.REVEAL_REASONING[lang][1]},
                  {"speaker": "narrator", "kind": "fixed", "text": self.N("reveal")}]
        if not by_confession:
            # At most two bots react, one sentence each (after a confession they already did)
            for b in (["bot_1", "bot_3"] if g["level"] == "solved" else ["bot_2", "bot_3"]):
                items.append({"speaker": b, "kind": "llm", "mode": "reveal_reaction"})
        self._save()
        self._emit({"type": "state"})
        return {"ok": True, "result": result, "script": {"id": sid, "purpose": "reveal", "items": items}}

    def finish_reveal(self):
        with self.lock:
            if self.state["phase"] != "reveal":
                return {"ok": False}
            self.state["phase"] = "ended"
            self._log("phase", phase="ended")
            self._save()
            self._emit({"type": "state"})
            return {"ok": True}

    # ------------------------------------------------------------------ settings
    def set_binding(self, device_id, bot_id):
        with self.lock:
            b = {k: v for k, v in self.config["bindings"].items() if v != bot_id and k != device_id}
            if bot_id:
                b[device_id] = bot_id
            self.config["bindings"] = b
            self.save_config()
            return {"ok": True, "bindings": b}

    def start_registration(self, location):
        with self.lock:
            if location is not None and location not in C.CARD_IDS:
                return {"ok": False}
            self.register_target = location
            self._emit({"type": "state"})
            return {"ok": True}

    def register_uid(self, uid, location):
        with self.lock:
            uid = uid.strip().upper()
            if location not in C.CARD_IDS or not re.fullmatch(r"[0-9A-F]{4,20}", uid):
                return {"ok": False}
            self.config["nfc_registry"] = self._registry_with(uid, location)
            self.save_config()
            return {"ok": True}

    def _registry_with(self, uid, location):
        """The registry after giving `uid` to `location`. Most places have one card (a new one replaces it); the
        Town Square keeps up to C.MULTI_CARD cards (one per standing spot), the oldest dropped when full."""
        reg = {k: v for k, v in self.config["nfc_registry"].items() if k != uid}
        limit = C.MULTI_CARD.get(location, 1)
        same = [k for k, v in reg.items() if v == location]
        for k in same[:max(0, len(same) - limit + 1)]:
            reg.pop(k)
        reg[uid] = location
        self.config.setdefault("retired_cards", {}).pop(uid, None)
        return reg

    def clear_registration(self, location, uid=None):
        """Forget all cards of `location`, or only the card `uid` (e.g. one of the Town Square spots)."""
        with self.lock:
            uid = (uid or "").strip().upper()
            self.config["nfc_registry"] = {k: v for k, v in self.config["nfc_registry"].items()
                                           if not (v == location and (not uid or k == uid))}
            self.save_config()
            return {"ok": True}
