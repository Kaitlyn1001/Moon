"""Deterministic game master for "Who Stole the Moon?".

This module owns every rule-state change: locations, remaining moves, unlocked evidence,
phase, final answer and result. AI-generated dialogue can never call into here to change
state; only validated scan events and explicit player UI actions can.

Every public method takes the engine lock, so state changes are atomic, and saves the
state to disk afterwards so a page refresh or server restart restores the same game.
"""

import json
import os
import re
import threading
import time
import uuid

from . import content as C

PHASES = ["setup", "introduction", "investigation", "final_discussion",
          "answer_confirmation", "reveal", "ended"]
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
    "bindings": {"esp32-1": "bot_1", "esp32-2": "bot_2", "esp32-3": "bot_3", "esp32-4": "bot_4"},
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
            "moves_remaining": C.TOTAL_MOVES,
            "move_seq": 0,
            "bots": {b: {"location": C.START_LOCATION} for b in C.BOT_IDS},
            "unlocked": {"E0": {"bot": None, "move": 0, "location": "square", "at": _now()}},
            "selected_bot_id": "bot_1",
            "reporting": None,
            "pending_confirm": None,
            "device_tags": {},
            "notices": {"six_moves": False, "out_of_moves": False},
            "prev_phase": None,
            "final_answer": None,
            "result": None,
            "transcript": [],
            "hypotheses": [],
            "events": [],
            "current_script_id": None,
            "restored_needs_check": False,
            "player_name": None,
            "awaiting_name": False,
            "visit": None,                 # {"id", "npc", "bot_id", "questions_left"} while a door is open
            "trip": None,                  # the current / last trip out from the square (see _commit_move)
            "huddles": [],                 # the Detective's summary of each square huddle, shown under its clue
            "huddle_wait": None,           # {"move", "returner", "kickoff"}: the team waits to hear the player's view
            "nora": {"confessed": False, "pressed_without_evidence": 0, "home_announced": False},
            "content_updated": False,
            "created": _now(),
        }

    # ------------------------------------------------------------------ helpers
    @property
    def lang(self):
        return self.state.get("language", "en")

    def N(self, key, **kw):
        table = C.NARRATION.get(self.lang, C.NARRATION["en"])
        return table.get(key, C.NARRATION["en"][key]).format(**kw)

    def L(self, key, **kw):
        """Fixed resident / door lines."""
        return C.NPC_LINES["en"][key].format(**kw)

    def nora_home(self):
        # Word of her return reaches the team at the square huddle after the 4th trip
        return bool(self.state["nora"].get("home_announced"))

    def away_bot(self, except_bot=None):
        """The partner who is out with the player (not at the square), if any."""
        for b in C.BOT_IDS:
            if b != except_bot and self.state["bots"][b]["location"] != C.HUB:
                return b
        return None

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

    def add_line(self, speaker, text, kind="line", script_id=None, idx=None):
        """Record a displayed/spoken line. Lines from a cancelled script are dropped.
        script_id/idx: which script line it is, so a paused discussion can take back unspoken lines."""
        with self.lock:
            if script_id and script_id != self.state["current_script_id"]:
                return False
            entry = {"t": round(_now(), 3), "speaker": speaker, "text": text, "kind": kind}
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
                "moves_remaining": st["moves_remaining"], "move_seq": st["move_seq"],
                "total_moves": C.TOTAL_MOVES,
                "bots": {b: {"location": st["bots"][b]["location"],
                             "legal_destinations": C.ADJACENCY[st["bots"][b]["location"]]} for b in C.BOT_IDS},
                "unlocked": unlocked,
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
                "away_bot": self.away_bot(),
                "visit": ({**st["visit"], "npc_name": C.NPCS[st["visit"]["npc"]]["en"]} if st.get("visit") else None),
                "nora_home": self.nora_home(),
                "content_updated": bool(st.get("content_updated")),
                "can_submit": st["move_seq"] >= 1 and st["phase"] in ("investigation", "final_discussion"),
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
        """Player confirmed the four bots stand on the square. Returns the intro script."""
        with self.lock:
            if self.state["phase"] != "setup":
                return {"ok": False, "error": "wrong_phase"}
            self.state["phase"] = "introduction"
            self.state["awaiting_name"] = True
            sid = self._new_script_id()
            # Part 1: the partners introduce themselves, then the player is asked for their name.
            # The game waits for the answer (set_player_name) before part 2.
            items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("opening")}]
            for b in C.BOT_IDS:
                items.append({"speaker": b, "kind": "llm", "mode": "intro"})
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
            e0 = C.evidence_public("E0", self.lang)
            items = [{"speaker": "narrator", "kind": "fixed",
                      "text": self.N("welcome_named", name=name) if name else self.N("welcome_anon")}]
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("e0_intro", title=e0["title"], text=e0["text"])})
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("people")})
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("map_note")})
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("first_move_warning")})
            # First huddle: the Detective asks the player first; the rest waits for their answer
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("kickoff")})
            items.append({"speaker": C.DISCUSSION_LEADER, "kind": "llm", "mode": "huddle_ask"})
            self._log("player_name", name=name)
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "name": name, "script": {"id": sid, "purpose": "intro2", "items": items}}

    def finish_introduction(self):
        with self.lock:
            if self.state["phase"] != "introduction" or self.state.get("awaiting_name"):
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
            res = {"ok": False, "status": code, "message": msg, "bot_id": bot_id,
                   "moves_remaining": self.state["moves_remaining"]}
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
            return {"ok": True, "status": "square_spot", "message": "", "bot_id": bot_id,
                    "moves_remaining": st["moves_remaining"]}
        # 3. phase (knocking on a door never costs a visit, so it also works after visits run out)
        if st["paused"]:
            return self._reject("paused", device_id, uid, source, bot_id)
        is_door = loc in C.DOORS
        here0 = st["bots"][bot_id]["location"]
        is_return = loc == C.HUB and here0 != C.HUB
        if is_door or is_return:
            # Knocking and walking back to the square never cost a trip
            if st["phase"] not in ("investigation", "final_discussion"):
                return self._reject("wrong_phase", device_id, uid, source, bot_id)
        else:
            if st["phase"] == "final_discussion" or (st["phase"] == "investigation" and st["moves_remaining"] <= 0):
                st["device_tags"][device_id] = uid
                return self._reject("no_moves", device_id, uid, source, bot_id)
            if st["phase"] != "investigation":
                return self._reject("wrong_phase", device_id, uid, source, bot_id)
        # 4. de-duplicate: the same reader still resting on the same card
        if st["device_tags"].get(device_id) == uid:
            self._log("scan_duplicate", device=device_id, uid=uid, source=source)
            return {"ok": False, "status": "duplicate", "message": "", "bot_id": bot_id,
                    "moves_remaining": st["moves_remaining"]}
        st["device_tags"][device_id] = uid
        # 5. busy states
        if self._reporting_active():
            return self._reject("busy", device_id, uid, source, bot_id)
        if st["pending_confirm"]:
            return self._reject("confirm_pending", device_id, uid, source, bot_id)
        if is_door:
            return self._knock(bot_id, loc, source)
        if st.get("huddle_wait") and not is_return:
            return self._reject("huddle_wait", device_id, uid, source, bot_id)
        bname = C.bot_name(bot_id, self.lang)
        here = st["bots"][bot_id]["location"]
        if is_return:
            return self._commit_return(bot_id, source)
        # 6. same place as now: no move
        if loc == here:
            res = {"ok": False, "status": "already_here", "bot_id": bot_id, "location": loc,
                   "message": self.N("already_here", bot=bname, loc=C.loc_name(loc, self.lang)),
                   "moves_remaining": st["moves_remaining"]}
            self._log("scan_same_place", bot=bot_id, location=loc, source=source)
            self._save()
            self._emit({"type": "scan_result", **res, "source": source})
            return res
        # 7. the team works from the square: one partner out at a time, and back to the square in between
        if here != C.HUB:
            return self._reject("go_back_first", device_id, uid, source, bot_id,
                                bot=bname, loc=C.loc_name(here, self.lang))
        other = self.away_bot(except_bot=bot_id)
        if other:
            return self._reject("one_out", device_id, uid, source, bot_id,
                                other=C.bot_name(other, self.lang),
                                loc=C.loc_name(st["bots"][other]["location"], self.lang))
        if loc not in C.ADJACENCY[here]:
            dests = "、".join(C.loc_name(d, self.lang) for d in C.ADJACENCY[here]) if self.lang == "zh" else \
                ", ".join(C.loc_name(d, self.lang) for d in C.ADJACENCY[here])
            return self._reject("illegal", device_id, uid, source, bot_id, dests=dests)
        # 8. already investigated place: ask first
        if loc in self.visited_locations():
            pid = uuid.uuid4().hex[:8]
            st["pending_confirm"] = {"id": pid, "bot_id": bot_id, "device_id": device_id,
                                     "location": loc, "from": here, "created": _now()}
            self._log("repeat_confirm_asked", bot=bot_id, location=loc, source=source)
            self._save()
            res = {"ok": False, "status": "needs_confirm", "pending_id": pid, "bot_id": bot_id, "location": loc,
                   "message": self.N("repeat_confirm"), "moves_remaining": st["moves_remaining"]}
            self._emit({"type": "scan_result", **res, "source": source})
            self._emit({"type": "state"})
            return res
        # 9. commit
        return self._commit_move(bot_id, loc, source, repeat=False)

    def _commit_move(self, bot_id, loc, source, repeat):
        st = self.state
        lang = self.lang
        st["visit"] = None                       # walking away closes any open door
        st["bots"][bot_id]["location"] = loc
        st["moves_remaining"] -= 1
        st["move_seq"] += 1
        seq = st["move_seq"]
        eid = C.LOCATIONS[loc]["evidence"]
        new_evidence = None
        if not repeat and eid not in st["unlocked"]:
            st["unlocked"][eid] = {"bot": bot_id, "move": seq, "location": loc, "at": _now(), "stage": 1}
            new_evidence = eid
        st["reporting"] = {"move": seq, "since": _now()}
        st["trip"] = {"move": seq, "bot": bot_id, "location": loc, "new_evidence": new_evidence,
                      "evidence": eid, "repeat": repeat, "doors": [], "returned": False}
        sid = self._new_script_id()
        bname = C.bot_name(bot_id, lang)
        ev = C.evidence_public(eid, lang, st["unlocked"].get(eid, {}).get("stage", 1))
        items = []
        if new_evidence:
            items.append({"speaker": "narrator", "kind": "fixed",
                          "text": self.N("arrive_new", bot=bname, loc=C.loc_name(loc, lang), title=ev["title"])})
            # The finder reads the fixed clue text itself, so no key fact can be dropped,
            # then adds one interpretation line generated by its model.
            items.append({"speaker": bot_id, "kind": "fixed", "text": ev["text"], "evidence_id": eid})
            # The others are back at the square: they weigh in at the huddle when the partner returns
            items.append({"speaker": bot_id, "kind": "llm", "mode": "discovery", "evidence_id": eid})
        else:
            items.append({"speaker": "narrator", "kind": "fixed",
                          "text": self.N("arrive_repeat", bot=bname, loc=C.loc_name(loc, lang), title=ev["title"])})
        if seq <= 2:
            # Playtest: the player didn't realise the partner goes back to the square for the team talk.
            # One line, the only next step said here (a resident's door, if there is one, then the square).
            npc = next((n for n, v in C.NPCS.items() if v["location"] == loc), None)
            text = self.N("trip_reminder_door", npc=C.NPCS[npc]["en"]) if npc else self.N("trip_reminder")
            items.append({"speaker": bot_id, "kind": "fixed", "text": text})
        self._log("move_committed", bot=bot_id, location=loc, seq=seq, moves_remaining=st["moves_remaining"],
                  evidence=new_evidence, repeat=repeat, source=source)
        self._save()
        res = {"ok": True, "status": "moved", "bot_id": bot_id, "location": loc, "seq": seq,
               "new_evidence": new_evidence, "repeat": repeat, "moves_remaining": st["moves_remaining"],
               "message": items[0]["text"],
               "script": {"id": sid, "purpose": "move", "move": seq, "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def confirm_repeat(self, pending_id, accept):
        with self.lock:
            st = self.state
            p = st["pending_confirm"]
            if not p or p["id"] != pending_id:
                return {"ok": False, "status": "no_pending"}
            st["pending_confirm"] = None
            bname = C.bot_name(p["bot_id"], self.lang)
            if not accept:
                self._log("repeat_cancelled", bot=p["bot_id"], location=p["location"])
                self._save()
                self._emit({"type": "state"})
                return {"ok": True, "status": "cancelled",
                        "message": self.N("repeat_cancelled", bot=bname, loc=C.loc_name(st["bots"][p["bot_id"]]["location"], self.lang))}
            # Re-validate: nothing may have changed the rules since the question was asked
            if (st["phase"] != "investigation" or st["paused"] or st["moves_remaining"] <= 0
                    or st["bots"][p["bot_id"]]["location"] != p["from"] or self._reporting_active()):
                self._save()
                self._emit({"type": "state"})
                return {"ok": False, "status": "stale"}
            return self._commit_move(p["bot_id"], p["location"], "confirm", repeat=True)

    @staticmethod
    def _huddle_cast(seq, returner):
        """Who talks in a huddle besides the returner and the Detective, rotated each trip so the
        same pair doesn't always open: [first opinion, challenger, (third voice)]."""
        cands = [b for b in C.BOT_IDS if b not in (returner, C.DISCUSSION_LEADER)]
        k = seq % len(cands)
        return cands[k:] + cands[:k]

    def _commit_return(self, bot_id, source):
        """The partner who was out walks back to the square: the whole team huddles.

        Part 1: narrator → (Nora's return, after the 4th trip) → the returning partner recaps the
        trip → another partner questions them about it → they answer → the Detective asks the player.
        The team then waits for the player (huddle_wait) → continue_huddle() is part 2.
        After Nora's confession the return is the finale instead (see _finale_items).
        """
        st = self.state
        lang = self.lang
        if st.get("visit"):
            st["visit"] = None                   # walking away closes any open door
        st["bots"][bot_id]["location"] = C.HUB
        trip = st.get("trip") or {}
        if trip.get("bot") == bot_id:
            trip["returned"] = True
        seq = st["move_seq"]
        st["reporting"] = {"move": seq, "since": _now(), "kind": "huddle"}
        sid = self._new_script_id()
        bname = C.bot_name(bot_id, lang)
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("return_square", bot=bname)}]
        if st["nora"]["confessed"] and not st.get("result"):
            # Nora has confessed: the team hears it, reacts, the Detective closes the case, and the
            # reveal follows (report_done) — no more "where next?"
            items += self._finale_items(bot_id)
            st["finale_pending"] = True
            st["huddle_wait"] = None
            self._log("returned_to_square", bot=bot_id, seq=seq, moves_remaining=st["moves_remaining"],
                      source=source, finale=True)
            self._save()
            res = {"ok": True, "status": "returned", "bot_id": bot_id, "location": C.HUB, "seq": seq,
                   "moves_remaining": st["moves_remaining"], "message": items[0]["text"],
                   "script": {"id": sid, "purpose": "finale", "move": seq, "items": items}}
            self._emit({"type": "scan_result", **res, "source": source})
            self._emit({"type": "state"})
            return res
        if seq >= C.NORA_RETURNS_AFTER_MOVE and not st["nora"]["home_announced"]:
            st["nora"]["home_announced"] = True
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.L("nora_returns")})
            self._log("nora_returns", after_move=seq)
        # Part 1: the returning partner recaps, another partner digs into what happened, then the
        # Detective asks the player what they think. The team waits (huddle_wait) for the player's
        # answer or Skip → continue_huddle().
        prober = self._huddle_cast(seq, bot_id)[-1]
        items.append({"speaker": bot_id, "kind": "llm", "mode": "huddle_recap"})
        items.append({"speaker": prober, "kind": "llm", "mode": "huddle_probe", "target": bot_id})
        items.append({"speaker": bot_id, "kind": "llm", "mode": "huddle_probe_reply", "target": prober})
        items.append({"speaker": C.DISCUSSION_LEADER, "kind": "llm", "mode": "huddle_ask"})
        st["huddle_wait"] = {"move": seq, "returner": bot_id, "kickoff": False}
        left = st["moves_remaining"]
        self._log("returned_to_square", bot=bot_id, seq=seq, moves_remaining=left, source=source)
        self._save()
        res = {"ok": True, "status": "returned", "bot_id": bot_id, "location": C.HUB, "seq": seq,
               "moves_remaining": left, "message": items[0]["text"],
               "script": {"id": sid, "purpose": "huddle", "move": seq, "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def continue_huddle(self, player_view=None):
        """Part 2 of a huddle, after the player said what they think (or skipped): a real exchange —
        one partner reacts and proposes, a second pushes back on that partner, the first answers,
        a third voice (when there is one) takes a side; the Detective sums up the disagreement last."""
        with self.lock:
            st = self.state
            w = st.get("huddle_wait")
            if not w:
                return {"ok": False, "error": "no_huddle"}
            st["huddle_wait"] = None
            view = (player_view or "").strip() or None
            leader = C.DISCUSSION_LEADER
            seq = w["move"]
            items = []
            cast = self._huddle_cast(seq, w.get("returner"))
            if w.get("kickoff"):
                huddle = {"evidence": "E0", "move": 0, "kickoff": True}
            else:
                trip = st.get("trip") or {}
                huddle = {"evidence": trip.get("evidence") or "E0", "move": seq,
                          "place": trip.get("location"), "partner": trip.get("bot")}
            first, challenger = cast[0], cast[1]
            items.append({"speaker": first, "kind": "llm", "mode": "huddle_opinion", "player_question": view})
            items.append({"speaker": challenger, "kind": "llm", "mode": "huddle_challenge", "player_question": view,
                          "target": first})
            items.append({"speaker": first, "kind": "llm", "mode": "huddle_rebut", "target": challenger})
            if len(cast) > 2:
                items.append({"speaker": cast[2], "kind": "llm", "mode": "huddle_third", "player_question": view})
            items.append({"speaker": leader, "kind": "llm", "mode": "huddle_summary", "player_question": view,
                          "huddle": huddle})
            left = st["moves_remaining"]
            if w.get("kickoff"):
                items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("first_question")})
            else:
                if left > 0 and st["nora"]["confessed"] and not st["notices"].get("submit_hint"):
                    st["notices"]["submit_hint"] = True
                    items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("submit_hint")})
                if left <= 0:
                    items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("out_of_moves")})
                    st["notices"]["out_of_moves"] = True
                elif left == 1:
                    items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("one_trip_left")})
                else:
                    items.append({"speaker": "narrator", "kind": "fixed", "text": self.N("trips_left", n=left)})
            st["reporting"] = {"move": seq, "since": _now(), "kind": "huddle2"}
            sid = self._new_script_id()
            self._log("huddle_continued", move=seq, player_spoke=bool(view))
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": "huddle2", "move": seq, "items": items}}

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
                       "speaker": C.DISCUSSION_LEADER, "text": text, "at": _now()})
            self._save()
            self._emit({"type": "state"})
            return True

    def _finale_items(self, returner):
        """Back at the square after Nora's confession: the returner tells the team, two partners react,
        the Detective closes the case. The reveal itself comes from report_done()."""
        items = [{"speaker": returner, "kind": "llm", "mode": "confession_recap"}]
        reactors = [b for b in C.BOT_IDS if b not in (returner, C.DISCUSSION_LEADER)][:2]
        for b in reactors:
            items.append({"speaker": b, "kind": "llm", "mode": "confession_reaction"})
        items.append({"speaker": C.DISCUSSION_LEADER, "kind": "llm", "mode": "case_closed"})
        return items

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
                # Out of trips and everyone is back at the square: on to the final discussion
                if (st["moves_remaining"] <= 0 and st["reporting"] is None and self.away_bot() is None
                        and not st.get("huddle_wait")):
                    st["phase"] = "final_discussion"
                    if not st["notices"]["out_of_moves"]:
                        st["notices"]["out_of_moves"] = True
                        follow.append(self.N("out_of_moves"))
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
            return {"ok": False, "status": "duplicate", "message": "", "bot_id": bot_id,
                    "moves_remaining": st["moves_remaining"]}
        sid = self._new_script_id()
        if here != info["location"]:
            st["last_knock"] = {"bot": bot_id, "door": door, "t": _now(), "seq": st["move_seq"]}
            res = {"ok": False, "status": "knock_wrong_place", "bot_id": bot_id, "location": door,
                   "message": self.L("knock_wrong_place", door=C.loc_name(door, "en"), loc=C.loc_name(info["location"], "en")),
                   "moves_remaining": st["moves_remaining"]}
            self._log("knock_refused", bot=bot_id, door=door, at=here, source=source)
            self._save()
            self._emit({"type": "scan_result", **res, "source": source})
            return res
        # The partner standing at this place goes to the door with the player: three people talk
        bname = C.bot_name(bot_id, "en")
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.L("knock_go", bot=bname, door=C.loc_name(door, "en"))},
                 {"speaker": "narrator", "kind": "sfx", "sfx": "knock", "text": ""}]
        if npc == "nora" and not self.nora_home():
            st["visit"] = None
            st["nora"]["note_seen"] = True
            st["last_knock"] = {"bot": bot_id, "door": door, "t": _now(), "seq": st["move_seq"]}
            items.append({"speaker": "narrator", "kind": "fixed", "text": self.L("knock_away_nora")})
            # The partner beside the player says what now (playtest: the visit just stopped there)
            items.append({"speaker": bot_id, "kind": "fixed", "text": self.L(f"nora_away_{bot_id}")})
            status = "knock_no_answer"
        else:
            visits = st.setdefault("visits_count", {})
            st["visit"] = {"id": uuid.uuid4().hex[:8], "npc": npc, "bot_id": bot_id,
                           "questions_left": C.QUESTIONS_PER_VISIT, "asked": 0,
                           "earlier_visits": visits.get(npc, 0)}
            visits[npc] = visits.get(npc, 0) + 1
            # Order at the door: the resident opens and greets → the partner answers and says why
            # the team is here → the narrator says how many questions the player has.
            # The door opens (sound, once), then the resident speaks
            items.append({"speaker": "narrator", "kind": "sfx", "sfx": "door_open", "text": ""})
            if npc == "nora" and st["nora"]["confessed"]:
                greet_key = "greet_nora_after"
            else:
                greet_key = f"greet_{npc}_{'again' if st['visit']['earlier_visits'] else 'first'}"
            items.append({"speaker": npc, "kind": "fixed", "text": self.L(greet_key)})
            # The partner answers the greeting, then tells the resident the player has two questions
            items.append({"speaker": bot_id, "kind": "llm", "mode": "visit_greet"})
            who = f"{st['player_name']} has" if st.get("player_name") else "We have"
            items.append({"speaker": bot_id, "kind": "fixed",
                          "text": self.L("visit_invite_again" if st["visit"]["earlier_visits"] else "visit_invite",
                                         who=who, npc=info["en"])})
            status = "knock_open"
        trip = st.get("trip")
        if trip and trip.get("bot") == bot_id and not trip.get("returned"):
            trip.setdefault("doors", []).append({"npc": npc, "status": "away" if status == "knock_no_answer" else "opened"})
        self._log("knock", bot=bot_id, npc=npc, status=status, source=source)
        self._save()
        res = {"ok": True, "status": status, "bot_id": bot_id, "npc": npc, "location": door,
               "moves_remaining": st["moves_remaining"], "message": [i["text"] for i in items if i.get("text")][-1],
               "script": {"id": sid, "purpose": "knock", "items": items}}
        self._emit({"type": "scan_result", **res, "source": source})
        self._emit({"type": "state"})
        return res

    def npc_persona(self):
        """Which knowledge block the open resident may use (Nora's changes after she confesses)."""
        v = self.state.get("visit")
        if not v:
            return None
        if v["npc"] == "nora":
            return "nora_after" if self.state["nora"]["confessed"] else "nora_before"
        return v["npc"]

    def npc_answer(self, topics, model_reply, partner_question=None):
        """Apply one question to the open resident. The program — not the model — decides unlocks,
        Nora's fixed lie / denial and her confession. Returns the script to play.
        partner_question: the partner at the door asked this one (the player asked them to)."""
        with self.lock:
            st = self.state
            v = st.get("visit")
            if not v:
                return {"ok": False, "error": "no_visit"}
            npc, bot_id = v["npc"], v["bot_id"]
            topics = set(topics or [])
            items = []
            if partner_question:
                items.append({"speaker": bot_id, "kind": "fixed", "text": partner_question})
            reply = (model_reply or "").strip()
            extra = []
            challenge = bool(topics & {"last_night", "did_you_move", "accusation"})
            if npc == "ben":
                if topics & {"cart", "last_night"} and self.e1_stage() == 1:
                    st["unlocked"]["E1"]["stage"] = 2
                    st["unlocked"]["E1"]["stage2_by"] = bot_id
                    self._log("evidence_stage", evidence="E1", stage=2)
                    extra.append({"speaker": "narrator", "kind": "fixed", "text": self.N("e1_unlocked")})
                if not reply:
                    reply = self._npc_fallback("ben", topics)
            elif npc == "iris":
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
                elif challenge:
                    if "E5" in st["unlocked"] and "E6" in st["unlocked"]:
                        nora["confessed"] = True
                        reply = self.L("nora_confession")
                        self._log("nora_confessed")
                    else:
                        # Her own words about what was actually asked (playtest: the fixed denial ignored
                        # the question), but the fixed story must be in it: home all evening.
                        fixed = self.L("nora_denial") if topics & {"did_you_move", "accusation"} else self.L("nora_lie")
                        if not reply:
                            reply = fixed
                        elif not re.search(r"\bhome\b", reply, re.I):
                            reply = reply + " " + self.L("nora_lie")
                        nora["pressed_without_evidence"] += 1
                        if nora["pressed_without_evidence"] >= 2:
                            # Stop a pointless argument: the partner at the door says what's missing
                            # The hint only mentions what the team has actually found
                            has5, has6 = "E5" in st["unlocked"], "E6" in st["unlocked"]
                            key = "press_hint_e5" if has5 else "press_hint_e6" if has6 else "press_hint"
                            extra.append({"speaker": bot_id, "kind": "fixed", "text": self.L(key)})
                elif not reply:
                    reply = self._npc_fallback("nora", topics)
            items.append({"speaker": npc, "kind": "fixed", "text": reply})
            items.extend(extra)
            v["questions_left"] -= 1
            v["asked"] += 1
            self._log("npc_answer", npc=npc, topics=sorted(topics))
            if v["questions_left"] <= 0:
                items.extend(self._close_visit_items(v))
                st["visit"] = None
            elif not partner_question and not any(i["speaker"] == bot_id for i in extra):
                # The partner at the door adds a quiet word to the player about what was just said
                items.append({"speaker": bot_id, "kind": "llm", "mode": "visit_aside"})
            sid = self._new_script_id()
            self._save()
            self._emit({"type": "state"})
            return {"ok": True, "script": {"id": sid, "purpose": "npc", "items": items}}

    def _npc_fallback(self, npc, topics):
        table = C.NPC_LINES["en"][f"{npc}_fallback"]
        for t in C.NPC_TOPICS[npc]:
            if t in topics and t in table:
                return table[t]
        return table["other"]

    def _close_visit_items(self, v):
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.L("visit_end", npc=C.NPCS[v["npc"]]["en"])}]
        if v.get("asked"):
            # The partner at the door weighs up what was just said
            items.append({"speaker": v["bot_id"], "kind": "llm", "mode": "visit_close"})
        if v["npc"] == "nora" and self.state["nora"]["confessed"] and not self.state.get("result"):
            items.append({"speaker": "narrator", "kind": "fixed",
                          "text": self.L("confessed_go_back", bot=C.bot_name(v["bot_id"], "en"))})
        return items

    def leave_visit(self):
        with self.lock:
            v = self.state.get("visit")
            if not v:
                return {"ok": False}
            self.state["visit"] = None
            sid = self._new_script_id()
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
            if st["phase"] == "investigation" and st["moves_remaining"] <= 0 and self.away_bot() is None:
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
        return {"who": who, "reason": reason}, errors

    def readback(self, ans):
        who = C.WHO_OPTIONS.get(ans.get("who"), (None, "nobody yet"))[1]
        return self.N("answer_readback", who=who)

    @staticmethod
    def grade(ans):
        ok = ans["who"] == C.CORRECT_WHO
        return {"level": "solved" if ok else "wrong", "who_ok": ok}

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
            return self._grade_and_reveal(clean)

    def _grade_and_reveal(self, clean, by_confession=False):
        """Grade a confirmed answer once, switch to the reveal and return its script (lock held).
        by_confession: the case was closed by Nora's confession (the team already reacted)."""
        st = self.state
        g = self.grade(clean)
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
        first = self.N("result_solved") if g["who_ok"] else self.N("result_wrong", who=who_name)
        items = [{"speaker": "narrator", "kind": "fixed", "text": self.N("case_closed")}] if by_confession else []
        items += [{"speaker": "narrator", "kind": "fixed", "text": first},
                  {"speaker": "narrator", "kind": "fixed", "text": C.REVEAL_REASONING[lang][0] + " " + C.REVEAL_REASONING[lang][1]},
                  {"speaker": "narrator", "kind": "fixed", "text": self.N("reveal")}]
        if not by_confession:
            # At most two bots react, one sentence each (after a confession they already did)
            for b in (["bot_1", "bot_3"] if g["who_ok"] else ["bot_2", "bot_4"]):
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
