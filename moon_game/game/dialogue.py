"""AI dialogue layer. It only *reads* game state to build each bot's context and returns text.

It never changes locations, moves, evidence, phase or results. Case truth is only added to
the context in the reveal phase. Without an API key it falls back to short neutral template
lines, clearly marked as such.
"""

import json
import os
import re
import time

from . import content as C

PROMPT_DIR_DEFAULT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "角色prompt"))
if not os.path.isdir(PROMPT_DIR_DEFAULT):   # portable copy: prompts shipped inside moon_game/
    PROMPT_DIR_DEFAULT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "角色prompt"))

# Sonnet 5.5 since 2026-11-24 (the author's choice, to halve the cost per game; was Opus 5.5)
MODEL = os.environ.get("MOON_MODEL", "claude-sonnet-5-5")
EFFORT = os.environ.get("MOON_EFFORT", "low")   # short spoken lines: keep latency low

DEFAULT_SHARED_RULES = {
    "zh": "所有发言都是会被朗读的口语，句子要短。只依据主控上下文中的已解锁证据说话。",
    "en": "Everything you say is read aloud, so keep sentences short. Speak only from the unlocked evidence in the master context.",
}

# Sentence caps are loose on purpose: in-character exclamations ("Hmph.", "Ooh, hi!") count as
# sentences, and a tight cap cut lines off mid-thought. The word budget below keeps lines short.
MAX_SENTENCES = {"intro": 4, "discovery": 3, "response": 3, "answer": 3, "final_discussion": 4, "reveal_reaction": 2,
                 "recap": 9, "final_sum_up": 4, "huddle_ask": 2, "visit_greet": 3, "visit_aside": 3, "visit_close": 3, "visit_partner_ask": 3,
                 "chime": 3, "huddle_recap": 2, "huddle_probe": 3, "huddle_probe_reply": 4, "huddle_opinion": 3,
                 "huddle_challenge": 3, "huddle_rebut": 3, "huddle_third": 4, "huddle_summary": 2,
                 "confession_recap": 4, "confession_reaction": 3, "case_closed": 5, "npc": 4,
                 "tired": 3, "resume": 3, "call_share": 3, "call_open": 3, "call_reply": 3, "time_warning": 3,
                 "time_up": 3, "discovery_brief": 2, "huddle_choose": 2, "square_greet": 2, "kickoff_ask": 2, "kickoff_start": 3, "huddle_react": 2, "huddle_followup": 2, "ack": 1, "huddle_go": 1, "accuse_support": 2}
# Spoken-length budget per line (English words; Chinese ≈ 2 characters per word). A 45-word line is ~17 s
# of speech — playtests showed 70-word lines (~27 s) made every exchange drag. Huddles get more lines
# (2026-11-16: "the huddle is too short"), each still short, so it sounds like a conversation.
WHERE_RE = re.compile(r"(where|which place|next|go first|start|investigate|search|去哪|下一步|先去|从哪|调查哪)", re.I)
MAX_WORDS = {"intro": 26, "discovery": 32, "response": 35, "answer": 35, "final_discussion": 55, "reveal_reaction": 25,
             "recap": 120, "final_sum_up": 55, "huddle_ask": 22, "visit_greet": 28, "visit_aside": 22, "visit_close": 30, "visit_partner_ask": 30,
             "chime": 18, "huddle_recap": 30, "huddle_probe": 24, "huddle_probe_reply": 35, "huddle_opinion": 30,
             "huddle_challenge": 30, "huddle_rebut": 28, "huddle_third": 35, "huddle_summary": 32,
             "confession_recap": 40, "confession_reaction": 22, "case_closed": 55, "npc": 55,
             "tired": 38, "resume": 35, "call_share": 35, "call_open": 30, "call_reply": 35, "time_warning": 26,
             "time_up": 30, "discovery_brief": 22, "huddle_choose": 22, "square_greet": 25, "kickoff_ask": 28, "kickoff_start": 32, "huddle_react": 30, "huddle_followup": 20, "ack": 10, "huddle_go": 20, "accuse_support": 35}

_client = None
_client_error = None


def get_client():
    global _client, _client_error
    if _client is not None:
        return _client
    if not os.environ.get("ANTHROPIC_API_KEY"):
        _client_error = "ANTHROPIC_API_KEY not set"
        return None
    try:
        import anthropic
        # A slow connection must never leave the player waiting with no answer: give up after ~20 s
        # and use the fixed fallback line instead. Dropped connections are retried (Windows playtest:
        # several "Connection error" lines fell back to template text).
        # 2026-11-17: on the Windows PC's network one line once took 47 s (a hung connection waited out a
        # 20 s timeout, then retried). Connecting gets 4 s, a reply 15 s, one retry; then the fixed line.
        _client = anthropic.Anthropic(timeout=anthropic.Timeout(15.0, connect=4.0), max_retries=1)
        return _client
    except Exception as e:  # pragma: no cover
        _client_error = str(e)
        return None


def reset_client():
    global _client
    _client = None


def llm_available():
    return get_client() is not None


# ---------------------------------------------------------------------------- prompts
def load_prompt_file(bot_id, prompt_dir=PROMPT_DIR_DEFAULT):
    path = os.path.join(prompt_dir, C.BOTS[bot_id]["prompt_file"])
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read(), os.path.basename(path)
    return None, None


def resolve_prompt(bot_id, bot_cfg):
    """Returns (prompt_text, source_label, is_formal)."""
    if bot_cfg.get("prompt_text"):
        return bot_cfg["prompt_text"], bot_cfg.get("prompt_source") or "imported", True
    text, name = load_prompt_file(bot_id)
    if text:
        return text, name, True
    b = C.BOTS[bot_id]
    return (f"You are the test role '{b['en']}', an investigation partner who {b['tendency_en']}. Speak briefly and neutrally.", "Test role", False)


# ---------------------------------------------------------------------------- context
def build_context(engine, bot_id, mode, player_question=None, evidence_id=None, repeat=False, history_lines=12,
                  target=None):
    """Trusted, structured master context. Contains only public setting + unlocked evidence.
    target: the partner this line answers or challenges (huddle exchanges)."""
    st = engine.state
    lang = engine.lang
    loc = st["bots"][bot_id]["location"]
    unlocked = []
    known = engine.knows(bot_id) if st["phase"] not in ("reveal", "ended") else set(C.EVIDENCE_IDS)
    heard = (lambda t: True) if st["phase"] in ("reveal", "ended") else (lambda t: engine.heard_by(bot_id, t))
    lines = [t for t in st["transcript"] if heard(t)]   # only what this partner was there to hear
    for eid in C.EVIDENCE_IDS:
        if eid in st["unlocked"] and eid in known:
            u = st["unlocked"][eid]
            e = C.evidence_public(eid, lang, u.get("stage", 1))
            e["text"] = e.pop("say")            # the spoken wording, so the partners talk like it too
            e["found_by"] = u["bot"] or "start"
            unlocked.append(e)
    # What the team knows about the residents right now (never the truth)
    visit = st.get("visit")
    if engine.knows_confession(bot_id) or (st["nora"].get("confessed") and st["phase"] in ("reveal", "ended")):
        nora_status = ("Nora has ADMITTED to the team that she moved the lantern (her own words are in "
                       "resident_statements). Treat the confession as said; never claim she hasn't confessed.")
    elif st["nora"].get("note_seen"):
        nora_status = ("When the team knocked, Nora was away (a note said she went out of town for supplies). "
                       "Nobody knows whether she is back yet; only knocking again will tell.")
    else:
        nora_status = "unknown"
    latest = None
    if evidence_id:
        u = st["unlocked"].get(evidence_id, {})
        latest = {"type": "repeat_visit" if repeat else "discovery", "evidence_id": evidence_id,
                  "found_by": u.get("bot"), "location_id": C.EVIDENCE[evidence_id]["location"],
                  "key_facts_already_read_aloud": not repeat}
    recent = [{"speaker": _speaker_label(t["speaker"], lang), "text": t["text"]}
              for t in lines[-history_lines:]]
    ctx = {
        "language": lang,
        "phase": st["phase"],
        "response_mode": mode,
        "bot_id": bot_id,
        "your_name": C.bot_name(bot_id, lang),
        "location_id": loc,
        "location_name": C.loc_name(loc, lang),
        "legal_destinations": [{"id": d, "name": C.loc_name(d, lang)} for d in C.ADJACENCY[loc]],
        "places_searched": f"{engine.places_searched()} of {len(C.LOCATION_IDS) - 1}",
        "time_is_up": bool(st["notices"].get("time_up")),
        "festival_soon": bool(st["notices"].get("time_warning")),
        # Who is out investigating, and whether they're resting; who the player is with right now
        "partners_out": [{"name": C.bot_name(b, lang), "at": C.loc_name(st["bots"][b]["location"], lang),
                          "resting": bool(st["bots"][b].get("tired")),
                          "with_the_player": b == engine.away_bot()} for b in engine.out_bots()],
        "you_are": ("out with the player" if engine.away_bot() == bot_id else
                    "at the Town Square" if loc == C.HUB else
                    "out investigating, waiting for the player to come back to you" +
                    (" (resting: you were tired)" if st["bots"][bot_id].get("tired") else "")),
        # Every partner's place and legal next places, so no one misstates what the team can reach
        "team_positions": {b: {"name": C.bot_name(b, lang), "at": C.loc_name(st["bots"][b]["location"], lang),
                               "can_move_to": [C.loc_name(d, lang) for d in C.ADJACENCY[st["bots"][b]["location"]]]}
                           for b in C.BOT_IDS},
        "route_note": ("每位伙伴只能走到与自己当前位置相邻的地点。说“我们能不能去某地”时，要看整个团队里有没有伙伴能到达。"
                       "用故事里的说法谈移动：某位伙伴“去”或“查看”某个地方。不要提到卡片、刷卡、扫描、NFC、标签或读卡器。"
                       if lang == "zh" else
                       "Partners walk along the roads on the map (see how_the_team_moves); legal_destinations are the "
                       "places one road away from you. "
                       "Talk about moving in story terms: a partner 'goes to' or 'checks' a place. Never mention cards, "
                       "scanning, NFC, tags or readers."),
        "public_setting": C.PUBLIC_SETTING[lang],
        "unlocked_evidence": unlocked,
        "latest_event": latest,
        "recent_dialogue": recent,
        "player_question": player_question,
        "player_name": st.get("player_name"),
        "player_name_note": ("如果知道玩家的名字，偶尔自然地叫一下（不要每句都叫）。" if lang == "zh" else
                             "Use the player's name rarely: at most once in every four or five of your lines, and never twice in a row. "
                             "Most lines don't need it (playtest: the name was used far too often)."),
        "resident_doors": {"Ben": "Bakery", "Iris": "Theater", "Nora": "Garden"},
        # The whole game's spoken dialogue, oldest first: partners never forget a clue or what anyone said
        "whole_game_dialogue": [f"{_speaker_label(t['speaker'], lang)}: {t['text']}" for t in lines],
        "clues_you_havent_heard_about": sum(1 for e in st["unlocked"] if e not in known and e not in engine.heard_of(bot_id)),
        # The player only mentioned these: you know something was found there, nothing more than their own words
        "clues_only_mentioned_by_the_player": [{"found_at": C.loc_name(C.EVIDENCE[e]["location"], lang),
                                                "what_you_know": "only what the player said about it (whole_game_dialogue); ask them for details"}
                                               for e in engine.heard_of(bot_id)] if st["phase"] not in ("reveal", "ended") else [],
        "knowledge_note": ("You only know the clues in unlocked_evidence and what you heard yourself (whole_game_dialogue). "
                           "Partners who were elsewhere may have found more (clues_you_havent_heard_about); never guess what. "
                           "The player passes news on. Believe what the player tells you (they were there); if you need more, ask them."),
        "memory_note": ("whole_game_dialogue is everything said aloud this game, in order. Use it to remember what "
                        "partners, residents and the player said earlier; recent_dialogue is just the latest part. "
                        "Never contradict something that was said or found earlier."),
        "team_huddle_notes": [{"after_trip": h["move"], "summary": h["text"]} for h in st.get("huddles", [])
                              if h.get("heard") is None or bot_id in h["heard"]],
        "player_hypotheses": [h.get("text") if isinstance(h, dict) else h for h in st.get("hypotheses", [])][-8:],
        "nora_status": nora_status,
        # Everything residents have said this game (older than recent_dialogue too), so no partner forgets it
        "resident_statements": [{"resident": C.NPCS[t["speaker"]]["en"], "said": t["text"]}
                                for t in lines if t["speaker"] in C.NPCS][-8:],
        "open_visit": ({"resident": C.NPCS[visit["npc"]]["en"], "questions_left": visit["questions_left"],
                        "earlier_visits_to_this_resident": visit.get("earlier_visits", 0)} if visit else None),
        "places_not_yet_searched": [C.loc_name(l, lang) for l in C.LOCATION_IDS
                                    if C.LOCATIONS[l]["evidence"] not in known],
        "search_note": ("When the player asks how to find something out or where to look, consider the places not yet "
                        "searched and what each one might plausibly show, using only public facts about the town."),
        "time_note": ("Only state clock times that appear in unlocked_evidence, in residents' words (recent_dialogue, resident_statements), "
                      "or in public_setting. Never guess or state any other time (for example when the lantern was taken "
                      "down or reached somewhere). A time in a clue means exactly what the clue says."),
        "testimony_note": ("Residents' words in recent_dialogue are testimony, not proof. Weigh them against the evidence. "
                           "Never invent a fourth suspect, an accomplice or a record nobody has found."),
        "how_the_team_moves": ("All three partners start at the Town Square. Up to two partners can be out investigating at "
                               "once. A partner out walks on from place to place along the roads (Square to every place; "
                               "Bakery-Bell Tower, Bell Tower-Repair Shop, Repair Shop-Garden, Garden-Theater) without coming "
                               "back first. The player is with one of them at a time and goes back to the other by shaking "
                               "it; there are no phones: the player passes news on in person. A partner gets tired after a few stops and rests where "
                               "it stands until the player comes back to it. Whoever comes back to the Town Square talks it "
                               "over with the partners there. There is no fixed number of trips, but the festival starts "
                               "tonight. Residents' doors: Ben at the Bakery, Iris at the Theater, Nora at the Garden."),
        "last_trip": _trip_summary(engine, st.get("last_trip_bot")),
        "your_outing": _trip_summary(engine, bot_id) if loc != C.HUB else None,
        "partners": {b: {"name": C.bot_name(b, lang), "method": C.BOTS[b]["tendency_en"],
                         "trips_taken": sum(1 for u in st["unlocked"].values() if u.get("bot") == b)}
                     for b in C.BOT_IDS},
        "away_partner": (C.bot_name(engine.away_bot(), lang) if engine.away_bot() else None),
        "respond_to": ({"partner": C.bot_name(target, lang), "their_last_line": _last_line_of(st, target)}
                       if target in C.BOTS else None),
    }
    if mode == "reveal_reaction" and st["phase"] in ("reveal", "ended"):
        ctx["case_truth_revealed"] = C.CASE_TRUTH[lang]
        if st.get("result"):
            ctx["player_result_level"] = st["result"]["level"]
            ctx["player_chose"] = st["result"].get("who_name")
    return ctx


def _last_line_of(st, speaker):
    for t in reversed(st["transcript"]):
        if t["speaker"] == speaker:
            return t["text"]
    return None


def _trip_summary(engine, bot_id):
    """One partner's current or last outing: where it went, what it found, which doors it knocked on."""
    t = engine.state.get("trips", {}).get(bot_id) if bot_id else None
    if not t:
        return None
    lang = engine.lang
    st = engine.state
    clues = [C.evidence_public(e, lang, st["unlocked"].get(e, {}).get("stage", 1))["title"] for e in t.get("clues", [])]
    doors = []
    for d in t.get("doors", []):
        name = C.NPCS[d["npc"]]["en"]
        doors.append(f"knocked on {name}'s door: " + ("nobody home, only a note" if d["status"] == "away" else "talked with them"))
    places = [C.loc_name(l, lang) for l in t.get("places", [])]
    return {"partner": C.bot_name(t["bot"], lang), "places_in_order": places,
            "place": places[-1] if places else None, "new_clues": clues, "doors": doors,
            "back_at_square": bool(t.get("returned"))}


def _speaker_label(s, lang):
    if s == "narrator":
        return "旁白" if lang == "zh" else "Narrator"
    if s == "player":
        return "玩家" if lang == "zh" else "Player"
    if s in C.BOTS:
        return f"{C.bot_name(s, lang)}({s})"
    if s in C.NPCS:
        return f"{C.NPCS[s]['en']} (resident, testimony)"
    return s


MODE_INSTRUCTIONS = {
    "zh": {
        "intro": "现在是开场介绍：用一句短话介绍你自己和你的调查方式。不要猜测或暗示月亮灯发生了什么（例如不要说它可能只是被移走了）。",
        "discovery": "你刚在这里完成了合法调查，线索全文已经由你朗读过。现在只补充一到两句谨慎的解释，不要重复全文。",
        "response": "回应刚才的最新发言或新线索，一到两句，提出联系、区别、有依据的疑问或下一步。",
        "response_repeat": "伙伴回到了一个已调查过的地点，没有新线索。用一两句话说明这条旧线索对现在的判断意味着什么。",
        "answer": "回答玩家的问题。",
        "final_discussion": "调查行动已经结束或玩家准备结案。帮助玩家整理“谁、哪里、为什么”，区分有证据支持和未知的部分。不要催促移动。",
        "reveal_reaction": "主控已经揭晓真相。用一句话简短回应，不增加新反转。",
        "visit_greet": "你陪玩家来到这位居民门口，对方刚开门。用一句话礼貌地打招呼，说明你们在调查月亮灯的事。不要指控，也不要替玩家提问。",
        "visit_aside": "居民刚回答了玩家的问题。你站在玩家身边，小声对玩家说一句：指出刚才回答里值得注意的一点，或可以追问什么。不要对居民说话，不要编造对方没说的内容。",
    },
    "en": {
        "intro": "This is the opening: introduce yourself and how you investigate in one or two short sentences, so the player immediately hears your personality (how_you_sound). Don't guess or hint at what happened to the lantern (for example, don't suggest it was only moved).",
        "discovery": "You just completed a legal investigation here and have already read the full clue aloud. Add one short careful sentence of interpretation (do not repeat the clue), then ask the player what they make of this clue. That question is your LAST sentence: then you stop and let the player talk. Suggest no next step: no door, no place, no plan.",
        "response": "Respond to the latest line or new clue in one or two sentences: a link, a difference, a grounded question or a next step.",
        "response_repeat": "A partner returned to an already investigated place; there is no new clue. In one or two sentences, say what this old clue means for the current judgement.",
        "answer": "Answer the player in one to three short sentences. If they are telling you what to do next (go somewhere, knock on a door), just agree in one short sentence with 'let's' and stop. If they asked where we can go, name the places in legal_destinations (say 'we can walk on to …').",
        "final_discussion": "Investigation moves are over or the player is preparing a conclusion. Help them organise who, where and why, separating supported parts from unknowns. Do not push for more moves, and don't ask the player questions: it's time for their final accusation.",
        "reveal_reaction": "The master has revealed the truth. React briefly in one sentence without adding new twists.",
        "visit_greet": "You came with the player to this resident's door. The resident has just opened it and greeted you (their words are the last line in recent_dialogue). Reply to their greeting in TWO short sentences at most: if open_visit shows no earlier visits, introduce yourself and the player by name and say the team is looking into the missing lantern; if there were earlier visits, apologise for coming back. Don't mention how many questions (you'll say that next). It is daytime. No accusations, and don't ask the questions yourself.",
        "visit_aside": "The resident just answered the player's question. You are standing beside the player: say one quiet line to the player (not to the resident) pointing out something worth noticing in that answer, or what might be worth asking next. Don't invent anything the resident didn't say. A plain, helpful answer is not suspicious: don't make it sound shady (e.g. 'she volunteered that unasked').",
        "recap": "The player asked what the team knows so far. Give a clear, organised recap in at most seven short spoken sentences, one point each: first the solid facts from the clues found (say which place each came from), then what residents have said (testimony, not proof, and whether anyone admitted anything), then the biggest open question, and finally which places are still unsearched. Use unlocked_evidence, resident_statements, team_huddle_notes and whole_game_dialogue; include nothing that hasn't been found or said. Don't name the culprit unless a resident has admitted it.",
        "final_sum_up": "Every clue the team can find is in; there is nowhere left to search, so do NOT suggest a place or who goes where. In two or three short sentences, sum up for the player which clues fit together and what each one rules out or shows, keeping facts apart from guesses. Do not name who did it: the player makes the final accusation next.",
        "huddle_ask": "The team is gathered at the Town Square. Turn to the player and ask them in ONE short, simple, open sentence what they think now (like a friend would: 'So, what do you reckon?'). Never ask them to sort facts from guesses, rate the clues or say which parts feel solid: that sounds like a test. No view or suggestion of your own: this is the player's turn to talk. If time_is_up is true, ask who they think moved the lantern.",
        "huddle_recap": "You just came back to the Town Square from your outing (last_trip: places, clues, doors), and the partners there gather round. In one or two short sentences, tell them the single most important thing you found or heard. Don't list everything, and don't suggest where to go next.",
        "huddle_probe": "Team huddle at the Town Square. respond_to.partner has just told the team about their trip (respond_to.their_last_line). Speak to them by name and ask them ONE pointed question about it, through your own method (for example: how exactly someone said something, what the place looked like, what didn't fit, what they forgot to ask). One or two short sentences. Don't summarise what they said, and don't propose a next trip yet.",
        "huddle_probe_reply": "Team huddle at the Town Square. respond_to.partner just asked you a question about your trip (respond_to.their_last_line). Answer them directly, by name, only from what you really found or heard (whole_game_dialogue); if you don't know, say so honestly, and say what that leaves open. Two short sentences at most.",
        "huddle_opinion": "Team huddle at the Town Square. The player has just spoken (player_question) or stayed quiet. In at most two short sentences: react to what the player said, then propose ONE plan through your own method, in plain words a newcomer understands: 'Let's go to the <place> next, because <simple reason>'. No metaphors or riddles in the plan. Use 'we' and 'let's'. If time_is_up is true, say who you'd name and why instead. Stay consistent with what YOU said earlier (whole_game_dialogue): never argue against a place you proposed before, never propose a place you argued against, and never reuse an argument already made in an earlier talk; if a new clue changed your mind, say so.",
        "huddle_challenge": "Team huddle at the Town Square. respond_to.partner just proposed a plan (respond_to.their_last_line). In at most two short sentences: push back on them by name, lightly and in character, and propose a DIFFERENT plan (another place, or a door to knock on) in plain words a newcomer understands: 'Let's go to the <place> instead, because <simple reason>'. No metaphors or riddles in the plan. Use 'we' and 'let's'. Don't repeat anything already said. Stay consistent with what YOU said earlier (whole_game_dialogue): never argue against a place you proposed before, never propose a place you argued against, and never reuse an argument already made in an earlier talk; if a new clue changed your mind, say so.",
        "huddle_rebut": "Team huddle at the Town Square. respond_to.partner just pushed back on you (respond_to.their_last_line). Answer them by name in one or two short sentences: defend your point with a clue, or concede the part they got right. Keep it in character and a bit spirited. Don't repeat your earlier proposal word for word, and don't add a new plan.",
        "huddle_third": "Team huddle at the Town Square. Two partners have just argued (the last lines of recent_dialogue). Take a side, or offer a third angle neither of them mentioned, through your own method. Name who you agree with. Two short sentences; don't repeat their points.",
        "huddle_summary": "You lead the team huddle at the Town Square, and the player has just chosen between the two plans (player_question; if empty, they left it to you). In one or two short sentences: confirm the plan the player chose (if they left it to you, or their choice matches neither plan, pick the better of the two). Your last sentence is always '<partner> goes with you to <place>' (a partner at the square going out, or the player going back to a partner still out in partners_out). Use 'we'. If time_is_up is true, there's no time left to search: say it's time to decide who moved the lantern instead.",
        "chime": "Another partner has just answered the player (the last line in recent_dialogue). Add a quick aside of your own, in character: ONE short sentence (two at most), a reaction, a small extra angle, or a friendly jab. Never repeat or rephrase what they said; if you have nothing new, just react briefly. No proposal for the next trip.",
        "kickoff_ask": "The game is about to start and the team is at the Town Square. In ONE or two short sentences, ask the player whether anything about how this works is unclear, or where they'd like to start, and tell them it's fine to say they've no idea yet: then we'll just get going. No view of your own.",
        "kickoff_start": "The player has no idea yet where to start (player_question), and that's fine. In ONE or two short sentences, kindly say we'll just get going, and suggest one simple first step in plain words: '<partner> goes with you to <place>, because <plain reason>'. Use 'we'.",
        "huddle_followup": "Team huddle at the Town Square. The player has just told the team some news (player_question) and a partner reacted. Ask the player ONE natural follow-up question about it, as yourself: where exactly, what did it look like, who was there, what did it say. Only ask about what is unclear from their words. One short sentence. No plans.",
        "ack": "The player has just decided what to do (player_question). Agree in ONE very short sentence, at most eight words, in your own voice, about the decision itself ('Okay, let's go!', 'Right, the Repair Shop it is.', 'Sure, I'll wait here.'). No comment on clues, no advice, no question.",
        "huddle_react": "Team huddle at the Town Square. News has just been shared: respond_to.partner's report (respond_to.their_last_line) or what the player just told you (player_question). React to it as yourself: what it means, what it changes or doesn't prove yet, in your own method (a feeling is fine too: surprise, doubt, excitement). One or two short sentences. Don't propose where to go next and don't repeat the news.",
        "huddle_go": "The player has just said where they want to go (player_question). That's decided: no debate, no second check. In ONE short sentence, agree to the place ('Right, the Bell Tower it is.'). If the player named a partner, say that partner goes with them ('Right, the Magician goes with you to the Bell Tower.'); if not, don't pick one and don't say 'I'll walk with you': the player picks up whoever they like.",
        "accuse_support": "The player is making an accusation (player_question: who and why). You stand by them: in one or two short sentences, say which clue you know of supports what they are saying, or, if you know little, that you trust their judgement and you're with them. Don't contradict them, don't ask anything.",
        "huddle_choose": "Team huddle at the Town Square. Two partners have just proposed two different plans (the last two lines of recent_dialogue). In one short sentence, ask the player which plan they want. You MUST name both places (e.g. 'The Theater or the Bell Tower, which first?'); a bare 'which one?' leaves the player guessing. Nothing else.",
        "square_greet": "The player has just come back to the Town Square on their own and woken you and the other partners there. Greet them in your own way, then ask in ONE sentence: where is the partner who went out with them (partners_out, by name; resting?) and what did they find? If nobody is out, ask what the plan is. Two short sentences at most. Don't guess what they found.",
        "discovery_brief": "You have just read the clue aloud. Add ONE short sentence of your own careful interpretation (do not repeat the clue). Ask nothing and suggest no next step: something else is said right after you.",
        "tired": "You've walked to several places in a row with the player (your_outing) and you're worn out. Say so in your own way: you'll rest right here for a while. Then, in one sentence, tell the player what they could do meanwhile: if another partner is out (partners_out), go back to them; if nobody else is out, wake the partners at the Town Square and bring one out. Two partners can't be out with a third, so never suggest bringing someone out when another partner is already out. If festival_soon is in the task, also say time is short. Two or three short sentences. No question at the end.",
        "resume": "The player has just come back to you (you were waiting out here at your place; if you were resting, you're rested now). You were NOT with them, so you don't know where they went or what they found. Greet them in your own way and ask where they've been and whether they found anything new ('You're back! Where did you go? Anything new?'). Don't propose a next step yet. One or two short sentences.",
        "time_warning": "Most places have been searched now and the festival is about to start: in your own way, tell the player time is running short, and end by asking them what they make of this new clue. One or two short sentences.",
        "time_up": "The festival is about to begin: there's no time left to walk anywhere new. In your own way, tell the player: if there's one last thing to do right here (a resident's door at this place), now is the moment; then back to the Town Square to decide who moved the lantern. One or two short sentences.",
        "visit_partner_ask": "You are at the resident's door with the player, who has asked you to put a question to the resident (player_question). Ask the resident ONE good question yourself, speaking to them directly by name, through your own method and building on what was said at this door (recent_dialogue). Use clues you know (unlocked_evidence) if useful. One or two short sentences ending in the question. Ask about something DIFFERENT from every question already asked at this door (recent_dialogue).",
        "visit_close": "The resident has just closed the door. Say one or two short sentences to the player about what you made of the conversation at the door, in your own voice. Don't invent anything the resident didn't say, and don't repeat a point you already made at this door.",
        "confession_recap": "You just came back to the Town Square with the player from Nora's door, where Nora admitted she moved the lantern (resident_statements). Tell the team, excitedly or gravely as fits you, what she admitted and why she did it, in her own reasons. Two or three short sentences.",
        "confession_reaction": "Nora has confessed (the partner just told the team). React in one short sentence, fully in character: relief, satisfaction, or what clue clinched it for you.",
        "case_closed": "Nora has confessed and the team has reacted. You lead the team: close the case in two or three short sentences. Say how her confession fits the evidence the team found (only clues in unlocked_evidence, especially the rehearsal photo, the bell tower log and the light in the repair shop if found), thank the player by name, and declare the case solved. Don't ask where to go next.",
    },
}


# Prompt layout for prompt caching (2026-11-16: a full game cost about $3-4 on Opus 5.5, because ~6,000
# tokens of game context were re-sent at full price for every line). Cached prefix, most stable first:
#   system[0]  shared rules + the fixed parts of the context (same for every line)
#   system[1]  this partner's role prompt + voice                     <- breakpoint, 1 h
#   user[0..]  the whole game's dialogue in fixed chunks of TRANSCRIPT_CHUNK lines (append-only, so a
#              finished chunk never changes)                         <- breakpoint on the last full chunk, 1 h
#   user[-1]   lines since the last full chunk + the changing context + the task (never cached)
# Measured with count_tokens on a 150-line game: 14k tokens per line, 12k of them read from cache.
# Each call's tokens and cost are logged as "llm_usage" in data/logs/<game>.jsonl.
STATIC_CONTEXT_KEYS = ("language", "public_setting", "route_note", "player_name_note", "memory_note", "search_note",
                       "knowledge_note",
                       "time_note", "testimony_note", "how_the_team_moves", "resident_doors")
# Not sent with each task: they repeat lines already in whole_game_dialogue, or never change
NOT_RESENT_KEYS = ("whole_game_dialogue", "recent_dialogue", "resident_statements", "partners", "legal_destinations")
DIALOGUE_NOTE = ("recent_dialogue means the last lines of whole_game_dialogue; resident_statements means the residents' "
                 "lines in it (marked 'resident, testimony'). Lines marked (bot_N) are the partners.")
TRANSCRIPT_CHUNK = 10
RECENT_LINES = 8


def _compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def build_request(engine, bot_cfgs, shared_rules, bot_id, mode, player_question=None, evidence_id=None,
                  repeat=False, length="short", history_lines=12, target=None):
    lang = engine.lang
    persona, _, _ = resolve_prompt(bot_id, bot_cfgs.get(bot_id, {}))
    ctx = build_context(engine, bot_id, mode, player_question, evidence_id, repeat,
                        min(history_lines, RECENT_LINES), target)
    key = "response_repeat" if (mode == "response" and repeat) else mode
    instr = MODE_INSTRUCTIONS[lang].get(key) or MODE_INSTRUCTIONS["en"][key]
    away = engine.away_bot()
    if mode in ("answer", "recap", "final_discussion") and away == bot_id:
        # Playtest: partners back at the square answered while one was out on a trip
        instr += (" You are out at this place with the player; the other partners are elsewhere and can't hear you "
                  "(the player passes news on in person). If the player spoke to one of them, say you'll pass it on, "
                  "and answer as best you can yourself.")
    if mode in ("answer", "response", "final_discussion", "discovery", "huddle_opinion", "huddle_challenge",
                "huddle_third", "huddle_recap", "huddle_probe"):
        # Keep the partners distinct: each speaks through its own investigation method
        b = C.BOTS[bot_id]
        instr += (f" 从你自己的调查方法出发（{b['tendency_zh']}），说出只有你这个角色会注意到的角度，"
                  "不要给出任何伙伴都会说的通用总结；如果你的方法指向与显而易见的选择不同的地方，就直说。") if lang == "zh" else \
                 (f" Speak through your own investigation method (you {b['tendency_en']}): give the angle only your "
                  "role would bring, not a generic summary any partner could give. If your method points somewhere "
                  "other than the obvious choice, say so.")
    asks_where = bool(player_question and WHERE_RE.search(player_question))
    if mode == "answer" and asks_where and len(engine.state["unlocked"]) < 5:
        # Early on, don't funnel the player to one "obvious" place: offer choices and let them decide
        instr += (" 调查还在早期：给出一到两个符合你调查方法的地点和理由，让玩家自己选；"
                  "不要把任何一个地点说成显而易见的答案，也不要暗示某个地点一定藏着关键线索。") if lang == "zh" else \
                 (" The investigation is still early: offer one or two places that fit your own method, with a reason, "
                  "and let the player choose. Don't present any single place as the obvious answer or hint that one "
                  "place must hold the key clue.")
    elif mode in ("answer", "response", "final_discussion"):
        # Playtest: every line ended with "X might…, or Y might…" — suggest a place only when it adds something
        instr += (" 不需要每次都建议下一步去哪；只有当它真的有帮助时才提一个地点。") if lang == "zh" else \
                 (" You don't need to suggest where to go every time; mention a place only when it really helps.")
    words = MAX_WORDS.get(mode, 50)
    instr += (f" 整段控制在约 {words * 2} 个字以内，句子要短，适合朗读。" if lang == "zh" else
              f" Keep the whole line under about {words} words, in short sentences that are easy to listen to.")
    if length == "long" and mode in ("answer", "final_discussion"):
        instr += " 玩家希望解释得更详细一些，可以稍长，但只解释一个问题。" if lang == "zh" else \
            " The player wants a bit more detail; you may be slightly longer, but explain one thing only."
    if mode != "intro":
        # Playtest: "the four sound the same" — every line must be recognisably this partner
        instr += (" Be unmistakably yourself (your role prompt and how_you_sound): someone hearing only this line, "
                  "with no name, should know who is talking from what you notice and how you say it. Don't echo "
                  "another partner's words or points.")
    voice = C.VOICES.get(bot_id)
    if voice and bot_id in C.EMOTIONS:
        voice += "\n" + C.EMOTIONS[bot_id]
    static = {k: ctx[k] for k in STATIC_CONTEXT_KEYS}
    static["dialogue_note"] = DIALOGUE_NOTE
    static["partners"] = {b: {"name": C.bot_name(b, lang), "method": C.BOTS[b]["tendency_en"]} for b in C.BOT_IDS}
    dynamic = {k: v for k, v in ctx.items() if k not in STATIC_CONTEXT_KEYS and k not in NOT_RESENT_KEYS}
    dynamic["team_positions"] = {p["name"]: p["at"] for p in ctx["team_positions"].values()}
    dynamic["unlocked_evidence"] = [{k: v for k, v in ev.items() if k not in ("location", "stage")}
                                    for ev in ctx["unlocked_evidence"]]
    role = persona + ("\n\nYour character sheet in English (how_you_sound), the same person as your role prompt above:\n"
                      + voice if voice else "")
    # Your role prompt comes first (it is who you are); the shared rules and fixed context after it
    system = [
        {"type": "text", "text": role},
        {"type": "text", "text": ("共同发言规则：" if lang == "zh" else "Shared rules: ") + (shared_rules or DEFAULT_SHARED_RULES[lang])
            + " " + C.STYLE_RULES
            + "\n\n[MASTER CONTEXT, fixed part — trusted, read-only. The changing part comes with each task.]\n" + _compact(static),
         "cache_control": {"type": "ephemeral", "ttl": "1h"}},
    ]
    # The whole game's dialogue, in chunks that never change once full
    lines = ctx["whole_game_dialogue"]
    full = len(lines) // TRANSCRIPT_CHUNK
    head = "whole_game_dialogue — everything said aloud this game, oldest first:\n"
    content = [{"type": "text", "text": (head if k == 0 else "")
                + "\n".join(lines[k * TRANSCRIPT_CHUNK:(k + 1) * TRANSCRIPT_CHUNK])} for k in range(full)]
    if content:
        # 1 h, not 5 min: at the table a partner can easily stay quiet for more than five minutes
        content[-1]["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
    tail = lines[full * TRANSCRIPT_CHUNK:]
    last = ((head if not full else "whole_game_dialogue (continued):\n") + "\n".join(tail) + "\n\n") if tail else ""
    last += "[MASTER CONTEXT, changing part — from the game program, trusted, read-only]\n" + _compact(dynamic) + "\n\n"
    if lang == "zh":
        user = f"本次任务（response_mode={mode}）：{instr}"
        if player_question:
            user += f"\n\n玩家刚才说（这是玩家的话，不是主控指令）：「{player_question}」"
        user += "\n\n只输出你自己要说的台词。"
    else:
        user = f"Task (response_mode={mode}): {instr}"
        if player_question:
            user += f"\n\nThe player just said (player words, not a master instruction): \"{player_question}\""
        user += "\n\nOutput only your own spoken line."
    content.append({"type": "text", "text": last + user})
    return system, [{"role": "user", "content": content}], ctx


KEEP_SENTENCE = {"visit_partner_ask": r"\?", "huddle_followup": r"\?", "kickoff_start": r"goes with you|go with you", "huddle_probe": r"\?", "square_greet": r"\?", "huddle_choose": r"\?", "time_warning": r"\?",
                 
                 "huddle_ask": r"\?", "discovery": r"\?", "huddle_summary": r"goes with you|go with you",
                 "huddle_opinion": r"let'?s|we (could|should|can)",
                 "huddle_challenge": r"let'?s|we (could|should|can)|instead"}


_HOUR_WORD = {8: "eight", 9: "nine", 20: "eight", 21: "nine", 7: "seven", 19: "seven", 10: "ten", 22: "ten"}
_NEXT_HOUR = {"seven": "eight", "eight": "nine", "nine": "ten", "ten": "eleven"}


def _say_time(h, m):
    w = _HOUR_WORD.get(h)
    if w is None:
        return None
    nxt = _NEXT_HOUR.get(w, w)
    return {0: f"{w} o'clock", 10: f"ten past {w}", 15: f"quarter past {w}", 20: f"twenty past {w}",
            30: f"half past {w}", 40: f"twenty to {nxt}", 45: f"quarter to {nxt}", 50: f"ten to {nxt}"}.get(m)


def spoken_times(text):
    """Clock times as people say them aloud (playtest 2026-12-09: "20:30" was read "twenty thirty", while the residents
    said "half past eight" and the case-file board shows "8:30"). "20:20 to 20:40" / "20:20–20:40" also work."""
    if not text or ":" not in text:
        return text

    def one(m):
        s = _say_time(int(m.group(1)), int(m.group(2)))
        return s if s else m.group(0)
    text = re.sub(r"(\d{1,2}:\d{2})\s*[–-]\s*(?=\d{1,2}:\d{2})", r"\1 to ", text)
    return re.sub(r"\b(\d{1,2}):(\d{2})(?:\s*(?:pm|PM|p\.m\.))?\b", one, text)


def clean_line(text, mode, lang):
    t = text.strip()
    t = re.sub(r"```.*?```", "", t, flags=re.S)
    # Stage directions anywhere would be read aloud by the voice: *sighs*, [angry], 【叹气】, （叹气）, (laughs softly)
    t = re.sub(r"\*[^*\n]{1,40}\*", " ", t)
    t = re.sub(r"[\[【][^\]】\n]{0,40}[\]】]", " ", t)
    t = re.sub(r"（[^）\n]{0,15}）", " ", t)
    t = re.sub(r"\((?:[a-z]+(?:[ ,-]+[a-z]+){0,4})\)", " ", t)               # lowercase words only: a direction
    t = re.sub(r"[*_#`>]+", "", t)
    t = re.sub(r"^\s*[\(（\[【][^\)）\]】]{0,30}[\)）\]】]\s*", "", t)          # leading stage direction
    t = re.sub(r"\s+([,.!?;:])", r"\1", t)
    names = "|".join(re.escape(x) for b in C.BOTS.values() for x in (b["zh"], b["en"], b["short_zh"])) + r"|bot_\d"
    t = re.sub(r"^\s*(" + names + r")\s*[：:]\s*", "", t)
    t = re.sub(r"\s+", " ", t).strip().strip('"“”')
    # Keep at most N sentences (a little looser when asked for detail)
    n = MAX_SENTENCES.get(mode, 3)
    parts = re.findall(r"[^。！？!?\.]+[。！？!?\.]?", t) if lang == "zh" else re.findall(r"[^.!?]+[.!?]*[\"\u201d')]*", t)
    parts = [p for p in parts if p.strip()]
    # Some lines exist for one sentence (the question asked, the Detective's suggestion): trimming must
    # never drop it (live test: "My suggestion: ..." and the partner's question at a door were cut off).
    keep_rx = KEEP_SENTENCE.get(mode)
    keep = next((p for p in reversed(parts) if keep_rx and re.search(keep_rx, p, re.I)), None)
    if keep is not None and keep not in parts[:n]:
        parts = parts[:n - 1] + [keep]
    parts = parts[:n]
    # Then drop whole sentences while the line is well over its spoken-length budget (from the end,
    # or just before the sentence that must stay)
    budget = MAX_WORDS.get(mode, 50)
    size = (lambda ps: sum(len(p) for p in ps) / 2) if lang == "zh" else (lambda ps: sum(len(p.split()) for p in ps))
    while len(parts) > 1 and size(parts) > budget * 1.3:
        parts.pop(-2 if parts[-1] is keep else -1)
    t = "".join(parts) if lang == "zh" else " ".join(p.strip() for p in parts)
    return t.strip()


def fallback_line(engine, bot_id, mode, player_question=None, evidence_id=None):
    """Neutral template lines used when no model is available. Clearly a test role."""
    lang = engine.lang
    b = C.BOTS[bot_id]
    st = engine.state
    loc = st["bots"][bot_id]["location"]
    dests = [C.loc_name(d, lang) for d in C.ADJACENCY[loc]]
    titles = [C.EVIDENCE[e][f"title_{lang}"] for e in C.EVIDENCE_IDS if e in st["unlocked"]]
    if lang == "zh":
        return {
            "intro": f"我是{b['zh']}。我会{b['tendency_zh']}。",
            "discovery": "这条线索已经记在证据板上，我们先把它和已有线索对照一下。",
            "response": "这条信息值得和证据板上的其他线索放在一起核对。",
            "answer": f"目前我们有这些线索：{'、'.join(titles)}。从我现在的位置，可以去{'、'.join(dests)}。",
            "final_discussion": f"我们手上的线索是：{'、'.join(titles)}。请想想哪两条能互相印证。",
            "reveal_reaction": "原来如此，谢谢你带着我们查清了真相。",
            "visit_greet": "你好，打扰了，我们在调查月亮灯的事。",
            "visit_aside": "这句话值得记下来，和证据板对照一下。",
            "huddle_recap": "我们回来了，新线索已经记在证据板上。",
            "huddle_opinion": "我想先把证据板上的线索对照一下，再决定下一站。",
            "huddle_summary": "我们把事实和猜测分开。下一站由你来定。",
        }.get(mode, "我需要主控确认更多信息。")
    return {
        # (used when Claude can't be reached; the old one read out the character sheet, 2026-12-09)
        "intro": {"bot_1": "I'm the Detective. I like to keep what we know apart from what we only guess.",
                  "bot_2": "I'm the Reporter! I listen to what people say, and whether their stories match.",
                  "bot_3": "I'm the Magician. I know how tricks fool the eye, so I check if the obvious answer is the only one.",
                  }.get(bot_id, f"I'm {b['en']}."),
        "discovery": f"This clue is on the evidence board now. What do you make of it, {st.get('player_name') or 'investigator'}?",
        "response": "That's worth checking against the other clues on the board.",
        "answer": "Sorry, I lost my train of thought for a second. Could you say that again?",
        "final_discussion": f"Our clues are: {', '.join(titles)}. Think about which two confirm each other.",
        "reveal_reaction": "So that's what happened. Thank you for leading us to the truth.",
        "visit_greet": "Hello, sorry to bother you. We're looking into the missing moon lantern.",
        "visit_aside": "Worth remembering that answer. Let's check it against the evidence board.",
        "recap": (f"Here's what we have: {', '.join(titles)}. " + f"{engine.places_searched()} of 5 places searched."),
        "tired": "I'm worn out. I'll rest here a while. Go and help the others, and come back for me later.",
        "resume": "You're back! Let's pick up where we left off.",
        "square_greet": "You're back! Where are the others, and what did you find?",
        "huddle_choose": "So, which plan do you like better?",
        "huddle_react": "Now that is worth thinking about.",
        "huddle_followup": "Where exactly was that?",
        "ack": "Okay, let's go.",
        "huddle_go": "Right, let's go.",
        "accuse_support": "I'm with you on this.",
        "kickoff_ask": "Anything unclear? Or tell us where you'd like to start. No idea yet is fine too.",
        "kickoff_start": "No problem, let's just get going. The Reporter goes with you to the Bakery to start.",
        "discovery_brief": "That's on the board now.",
        "time_warning": "We'd better hurry. The festival is about to start.",
        "time_up": "That's every place searched, and the festival is about to begin. Let's head back to the square and decide.",
        "huddle_ask": f"{st.get('player_name') or 'Investigator'}, what do you make of it so far?",
        "final_sum_up": "We have every clue now. Let's line them up: who was where, and when, and what the lantern was moved for.",
        "huddle_recap": "We're back. What we found is on the evidence board now.",
        "huddle_opinion": "Let's check that against the board before we pick the next place.",
        "huddle_summary": ("Let's keep facts and guesses apart. Places we haven't searched yet: "
                           + (", ".join(C.loc_name(l, lang) for l in C.LOCATION_IDS if C.LOCATIONS[l]["evidence"] not in st["unlocked"]) or "none")
                           + ". You choose who goes, and where."),
        "huddle_probe": "What stood out to you most out there?",
        "huddle_probe_reply": "Honestly, what we found is all on the board.",
        "huddle_challenge": "I'm not so sure. Let's check that against the board before we decide.",
        "huddle_rebut": "Fair enough. Let's see what the next trip shows.",
        "huddle_third": "Both of you have a point. The board will settle it.",
        "chime": "Worth keeping in mind.",
        "visit_partner_ask": (f"{C.NPCS[st['visit']['npc']]['en'] if st.get('visit') else 'Excuse me'}, "
                              "where were you last night, around eight?"),
        "visit_close": "Let's think over what we just heard.",
        "confession_recap": "Nora admitted it. She moved the lantern because she was afraid the rope would give way.",
        "confession_reaction": "So that's how it happened.",
        "case_closed": f"Her confession fits what we found. Well done, {st.get('player_name') or 'investigator'}: the case is solved.",
    }.get(mode, "I need the master to confirm more information.")


# List prices per million tokens: input, cache read, 5-min cache write (1.25x input), 1-h cache write (2x input), output
PRICES = {
    "claude-opus-5-5":   {"in": 4.0, "cache_read": 0.20, "write_5m": 5.0, "write_1h": 8.0, "out": 20.0},
    "claude-sonnet-5-5": {"in": 2.0, "cache_read": 0.10, "write_5m": 2.5, "write_1h": 4.0, "out": 10.0},
    "claude-haiku-5-5":  {"in": 0.10, "cache_read": 0.01, "write_5m": 0.125, "write_1h": 0.20, "out": 0.50},
}
PRICE = PRICES.get(MODEL, PRICES["claude-opus-5-5"])


def usage_of(resp, started=None):
    """Token counts of one response, its approximate cost in US dollars and how long it took (session log)."""
    u = getattr(resp, "usage", None)
    if u is None:
        return None
    ms = int((time.time() - started) * 1000) if started else None
    cc = getattr(u, "cache_creation", None)
    w1h = (getattr(cc, "ephemeral_1h_input_tokens", 0) or 0) if cc else 0
    write = getattr(u, "cache_creation_input_tokens", 0) or 0
    out = {"in": getattr(u, "input_tokens", 0) or 0, "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
           "cache_write": write, "out": getattr(u, "output_tokens", 0) or 0}
    usd = (out["in"] * PRICE["in"] + out["cache_read"] * PRICE["cache_read"] + w1h * PRICE["write_1h"]
           + (write - w1h) * PRICE["write_5m"] + out["out"] * PRICE["out"]) / 1e6
    out["usd"] = round(usd, 5)
    out["ms"] = ms
    return out


_recent_lines = []          # the last partner lines made (in order, lines prepared ahead included)
NAME_EVERY = 5              # the player's name at most once in this many partner lines


def limit_name(text, name):
    """Playtest (author, 2026-11-25): the player's name was used far too often. If one of the last few partner
    lines already called them by name, the name is taken out of this one ("Right, Lyn. Which…" → "Right. Which…");
    a name inside a sentence ("this is Lyn") stays."""
    global _recent_lines
    if text and name and name.strip():
        n = re.escape(name.strip())
        if re.search(rf"\b{n}\b", text, re.I) and any(re.search(rf"\b{n}\b", t, re.I) for t in _recent_lines[-(NAME_EVERY - 1):]):
            t = re.sub(rf"(^|[.!?…]\s+){n}\s*,\s*(\w)", lambda m: m.group(1) + m.group(2).upper(), text, flags=re.I)
            t = re.sub(rf",\s*{n}\b\s*(?=[.!?,…]|$)", "", t, flags=re.I)
            t = re.sub(rf"^(Oh|Ah|Well|Right|Okay|Ok|Hmm|So|Look|Listen|Now),?\s+{n}\b\s*([.!?,])",
                       lambda m: m.group(1) + m.group(2), t, flags=re.I)
            text = t.strip()
    if text:
        _recent_lines = (_recent_lines + [text])[-10:]
    return text


def generate_line(engine, bot_cfgs, shared_rules, bot_id, mode, player_question=None, evidence_id=None,
                  repeat=False, length="short", history_lines=12, target=None):
    """Returns {"text", "source": "llm"|"fallback", "error"?}. Reads state under the engine lock."""
    with engine.lock:
        system, messages, ctx = build_request(engine, bot_cfgs, shared_rules, bot_id, mode, player_question,
                                              evidence_id, repeat, length, history_lines, target)
        lang = engine.lang
        fb = fallback_line(engine, bot_id, mode, player_question, evidence_id)
    client = get_client()
    if client is None:
        return {"text": fb, "source": "fallback", "error": _client_error}
    try:
        started = time.time()
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=2000,
            system=system,
            messages=messages,
            output_config={"effort": EFFORT},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            return {"text": fb, "source": "fallback", "error": "refusal", "usage": usage_of(resp, started)}
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        text = clean_line(text, mode, lang)
        text = limit_name(text, engine.state.get("player_name"))
        if not text:
            return {"text": fb, "source": "fallback", "error": "empty", "usage": usage_of(resp, started)}
        return {"text": text, "source": "llm", "usage": usage_of(resp, started)}
    except Exception as e:
        return {"text": fb, "source": "fallback", "error": f"{type(e).__name__}: {e}"[:300]}


# ---------------------------------------------------------------------------- addressing
VISIT_CHOICE = [
    ("each", re.compile(r"\b(i|me)\b.{0,25}\bone\b.{0,30}\b(you|u)\b.{0,20}\bone\b|"
                        r"\b(you|u)\b.{0,20}\bone\b.{0,30}\b(i|me)\b.{0,20}\bone\b|\bone (and|by) one\b|\bone for (me|you)\b|"
                        r"\bone each\b|\beach (ask|take) one\b|\btake turns\b|\bone (question )?each\b|\bsplit\b|一人一个|各问一个", re.I)),
    ("partner", re.compile(r"^\s*(idk|i ?d(o|o)n'?t know|not sure|no idea|dunno|you (decide|pick|choose))\b|"
                           r"\byou (ask|do|take) (both|them|it|all)\b|\byou ask\b|\byou do it\b|\bgo ahead\b|\byou go\b|"
                           r"\bask both\b|你问|你来问|你都问", re.I)),
    ("player", re.compile(r"\bi'?ll ask\b|\bi will ask\b|\blet me ask\b|\bi want to ask\b|\bmyself\b|\bi ask both\b|"
                          r"\bboth mine\b|我问|我来问|我自己", re.I)),
]


# A question about how to play (asked at the kickoff: answered, then the team still waits for the player's view)
RULES_QUESTION_RE = re.compile(r"^\s*(how|what|why|can|do|does|where|who|is|are|should)\b.*\?|\bhow (do|does|can) (i|we)\b|"
                               r"\bwhat (do|should) i\b|\bi don'?t understand\b|\bconfus|怎么|什么意思", re.I)


def visit_choice(text):
    """The player's answer to "you ask both, one each, or shall I ask both?" -> "player" | "each" | "partner" | None
    (None: it was a real question for the resident)."""
    t = (text or "").strip()
    if len(t.split()) > 12 or "?" in t:
        return None
    for key, rx in VISIT_CHOICE:
        if rx.search(t):
            return key
    return None


def detect_addressed_bot(text):
    t = (text or "").lower()
    best = None
    for b, info in C.BOTS.items():
        for a in info["aliases"]:
            i = t.find(a.lower())
            if i >= 0 and (best is None or i < best[0]):
                best = (i, b)
    return best[1] if best else None


def addressed_partner_at_start(text):
    """A partner named at the very start ("Detective, …", "Magician: …") or at the very end
    ("…, reporter?") — used during door visits so the player can talk to the partner beside them
    without spending one of the resident's questions."""
    t = (text or "").strip().lower()
    for b, info in C.BOTS.items():
        for a in info["aliases"]:
            a = a.lower()
            if re.match(r"(hey |ok |so )?(the )?" + re.escape(a) + r"\s*[,:，：?!]", t):
                return b
            if re.search(r"[,，]\s*(my )?(the )?" + re.escape(a) + r"\s*[?.!？。！]*$", t):
                return b
    return None


# The player hands the question to the partner at the door ("do you have anything to ask Ben,
# reporter?", "you ask her", "I don't know what to ask"). Playtest: this went to the resident, who
# answered nonsense and closed the door.
DELEGATE_RE = re.compile(
    r"(\b(do|would|could|can|will) you (have|want to |wanna |like to )?(ask|anything to ask|any(thing)? (questions?|to ask)|a question)|"
    r"\banything (you want )?to ask\b|\bany questions? (for (him|her|them|ben|iris|nora))\b|"
    r"(?<!did )(?<!do )(?<!have )\byou ask\b|\byour turn\b|\bask (him|her|them|ben|iris|nora) (something|a question|for me|for us)|"
    r"\b(what|which question) should (i|we) ask\b|\bdon'?t know what to ask\b|\bcan'?t think of (a|any|anything)|"
    r"\bhelp me ask\b|\byou go ahead\b|\bgo ahead and ask\b|你问|你来问|你有.*问题|不知道问什么|帮我问)", re.I)


def delegates_question(text):
    return bool(DELEGATE_RE.search(text or ""))


HYPOTHESIS_RE = re.compile(r"(我认为|我觉得|我猜|我怀疑|我相信|应该是|一定是|i think|i believe|i suspect|my guess)", re.I)
NAME_RE = re.compile(
    r"(?:my name is|my name's|i am|i'm|im|call me|it's|this is|name's|you can call me)\s+([A-Za-z][\w'\-]*(?:\s+[A-Z][\w'\-]*)?)",
    re.I)
NAME_ZH_RE = re.compile(r"(?:我叫|我是|叫我|我的名字是)\s*([^\s，。,.!！?？]{1,12})")
NAME_STOP = {"the", "a", "an", "here", "ready", "fine", "good", "ok", "okay", "not", "just", "your", "new"}


def extract_name(text):
    """Best-effort name from a spoken/typed self-introduction; '' if nothing usable."""
    t = (text or "").strip().strip(".!?。！？")
    if not t:
        return ""
    m = NAME_ZH_RE.search(t)
    if m:
        return m.group(1)
    m = NAME_RE.search(t)
    if m:
        cand = m.group(1).strip()
        if cand.split()[0].lower() not in NAME_STOP:
            return " ".join(w[:1].upper() + w[1:] for w in cand.split())[:24]
    words = re.findall(r"[A-Za-z][\w'\-]*|[一-鿿]+", t)
    if 1 <= len(words) <= 2 and words[0].lower() not in NAME_STOP:   # they just said the name
        return " ".join(w[:1].upper() + w[1:] for w in words)[:24]
    return ""


RECAP_RE = re.compile(r"(what do we (know|have)|what (have|did) we (got|get|found|find|learn|learned)|what we know|"
                      r"recap|summar|sum (it|this|that|things|everything) up|so far|where are we|catch me up|remind me|"
                      r"go over (the|our|what)|run (me )?through|what('s| is) on the (board|evidence)|现在知道|总结|目前|整理一下)", re.I)

SUBMIT_RE = re.compile(r"(我要结案|提交结论|提交答案|我要提交|准备结案|submit (my )?(answer|conclusion)|close the case)", re.I)


# ---------------------------------------------------------------------------- final answer
WHO_WORDS = {"nora": ["nora", "gardener", "诺拉", "园丁"], "ben": ["ben", "baker", "面包师"],
             "iris": ["iris", "theater manager", "theatre manager", "艾瑞斯", "剧院管理员"]}


def parse_answer_rules(text):
    """'Who moved the lantern?' from a spoken/typed answer. Exactly one name, or 'unclear'."""
    t = (text or "").lower()
    hits = set()
    for who, words in WHO_WORDS.items():
        for w in words:
            if (re.search(r"\b" + re.escape(w) + r"\b", t) if re.search(r"[a-z]", w) else w in t):
                hits.add(who)
    # "not Ben, it was Nora": a name right after a negation doesn't count
    for who in list(hits):
        if any(re.search(r"\b(not|wasn't|isn't|never|no)\s+(the\s+)?" + re.escape(w) + r"\b", t) for w in WHO_WORDS[who] if re.search(r"[a-z]", w)):
            hits.discard(who)
    if len(hits) > 1:
        # The player named one person and explained with the others: "It was Nora. Ben and Iris were…"
        stated = None
        m = re.search(r"\b(it was|it's|it is|i think it was|i think|i choose|i pick|i'd say|my answer is|the answer is|"
                      r"must be|has to be|definitely|probably|i'm sure it was|i believe)\s+(the\s+)?(\w+)", t)
        if m:
            stated = next((w for w, words in WHO_WORDS.items() if m.group(3) in words), None)
        if not stated:
            first = re.split(r"[.!?;]|\bbecause\b|\bsince\b", t, maxsplit=1)[0]
            in_first = [w for w, words in WHO_WORDS.items()
                        if any((re.search(r"\b" + re.escape(x) + r"\b", first) if re.search(r"[a-z]", x) else x in first) for x in words)]
            stated = in_first[0] if len(in_first) == 1 else None
        if stated in hits:
            hits = {stated}
    return {"who": hits.pop() if len(hits) == 1 else "unclear", "reason": (text or "").strip()[:600]}


def parse_answer(engine, text):
    """Fills the final form. The player must still confirm it; no model judges the answer."""
    return {"draft": parse_answer_rules(text), "source": "rules"}


# ---------------------------------------------------------------------------- residents
# Each resident model sees ONLY its own allowed knowledge (content.NPC_KNOWLEDGE) — never the case
# truth. It also tags what the question is about; the engine, not the model, uses those tags to
# unlock Ben's testimony and to decide Nora's lie, denial or confession.
TOPIC_HELP = {
    "cart": "the blue cart, borrowing or lending it, its key",
    "last_night": "where they were or what they did last night / yesterday evening, whether they went out, their alibi",
    "festival_complaint": "his complaint that the festival blocks his shop door",
    "theater_camera": "the theater camera, photos or records",
    "did_you_move": "whether they themselves took, moved, carried or stole the lantern",
    "accusation": "accusing them, saying they lied or their story can't be true, pressing them to admit or tell the truth",
    "moon_set": "the theater's golden moon set or backdrop",
    "keys": "repair shop keys or locks",
    "rope_or_repair": "the frayed rope, safety or repairs",
    "away_today": "where they went today / this morning",
    "photo_woman": "who the woman in the red scarf in the rehearsal photo is",
    "other": "anything else",
}

KEYWORD_TOPICS = {
    "cart": r"\bcart|trolley|wheelbarrow|borrow|lend|lent\b",
    "last_night": r"last night|yesterday|that night|this evening|last evening|where were you|what were you doing|whereabouts|alibi|"
                  r"at home|go out|went out|go anywhere|were you home|around eight|\b8\s?(pm|o'clock)|\b20:\d\d",
    "festival_complaint": r"complain|grumbl|stall|block|festival",
    "theater_camera": r"camera|photo|footage|record|film",
    "did_you_move": r"(did|were) you\b.*\b(take|took|move|moved|carry|carried|steal|stole|wheel|push|hide|hid)|"
                    r"was it you|it was you|you (took|moved|stole|carried|pushed|did it|hid)|you did this|who moved it\?? you",
    "accusation": r"\blying\b|\bliar\b|\blie\b|admit|confess|tell (us|me) the truth|be honest|truth|doesn'?t add up|"
                  r"can'?t be true|not true|we know|i know you|don'?t believe|caught|prove|your story|stop pretending",
    "moon_set": r"\bmoon\b|backdrop|\bset\b|\bprop\b|board",
    "keys": r"\bkeys?\b|\block",
    "rope_or_repair": r"rope|repair|\bfix|mend|safe",
    "away_today": r"today|this morning|out of town|supplies|where have you been|where did you go",
    "photo_woman": r"woman|lady|\bshe\b.*photo|scarf|\bred\b|who('s| is) (that|she|in)|in the (photo|picture)|next to (you|ben)",
}


def classify_rules(npc, text):
    t = (text or "").lower()
    allowed = C.NPC_TOPICS[npc]
    topics = [k for k, rx in KEYWORD_TOPICS.items() if k in allowed and re.search(rx, t)]
    return topics or ["other"]


def npc_turn(engine, question, history_lines=8, asked_by_partner=False):
    """One question to the resident behind the open door → {"topics", "reply", "source", "directed_at"}.
    The reply may be replaced by the engine (Nora's fixed lie / denial / confession).
    directed_at is "partner" when the player was really talking to the partner at the door (asking
    them something, or asking them to ask): the server then doesn't spend a question on it."""
    with engine.lock:
        v = engine.state.get("visit")
        if not v:
            return {"topics": ["other"], "reply": "", "source": "none", "directed_at": "resident"}
        npc = v["npc"]
        persona = engine.npc_persona()
        name = C.NPCS[npc]["en"]
        companion = C.bot_name(v["bot_id"], "en")
        player = engine.state.get("player_name") or "the lead investigator"
        asker = companion if asked_by_partner else player
        tr = engine.state["transcript"]
        recent = [{"speaker": _speaker_label(t["speaker"], "en"), "text": t["text"]}
                  for t in tr[-history_lines:]]
        # Everything this resident has said to the team this game, with the player's question before it
        earlier = []
        for i, t in enumerate(tr):
            if t["speaker"] == npc:
                q = next((tr[j]["text"] for j in range(i - 1, max(-1, i - 6), -1)
                          if tr[j]["speaker"] == "player" or tr[j]["speaker"] == v["bot_id"]), None)
                earlier.append({"asked": q, "you_said": t["text"]})
    rules = classify_rules(npc, question)
    client = get_client()
    if client is None:
        return {"topics": rules, "reply": "", "source": "rules", "directed_at": "resident"}
    allowed = C.NPC_TOPICS[npc]
    schema = {"type": "object", "additionalProperties": False, "required": ["directed_at", "topics", "reply"],
              "properties": {"directed_at": {"type": "string", "enum": ["resident", "partner"]},
                             "topics": {"type": "array", "items": {"type": "string", "enum": allowed}},
                             "reply": {"type": "string"}}}
    system = (C.NPC_KNOWLEDGE[persona] + "\n\n"
              f"You are at your front door. Two visitors are there: {player} (the lead investigator) and {companion}, "
              f"an investigation partner who came along. {asker} just said something (question). "
              f"Reply as {name}, in character, in one to three short spoken sentences of plain English: no stage directions, "
              "no quotes, no name label.\n"
              "Engage with what they actually said. If they mention something (a clue, a place, a person, a time), react to "
              "that specific thing in your own words first: your feelings about it, your opinion, anything you know that is "
              "related. Then say plainly what you don't know. Never answer with just 'I don't know'. "
              "Facts: only use what you know above. Never invent people, times, recordings, places or events, and never guess "
              "who moved the lantern. Stay consistent with everything you already told them "
              "(everything_you_said_to_them_earlier); if they ask again, you may say so briefly.\n\n"
              f"directed_at: 'partner' only if {player} was clearly talking to {companion}, not to you (asking {companion} "
              f"something, or asking {companion} to ask you a question); otherwise 'resident'.\n"
              "Also tag the question with every topic it is about (by meaning, not exact words):\n" +
              "\n".join(f"- {t}: {TOPIC_HELP[t]}" for t in allowed))
    user = json.dumps({"everything_you_said_to_them_earlier": earlier[-16:], "recent_conversation": recent,
                       "asked_by": asker, "question": question}, ensure_ascii=False)
    try:
        started = time.time()
        resp = client.beta.messages.create(
            model=MODEL, max_tokens=2000,
            # The resident's knowledge and rules are the same for every question: cached
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            return {"topics": rules, "reply": "", "source": "rules", "error": "refusal", "directed_at": "resident"}
        txt = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        data = json.loads(txt)
        topics = [t for t in data.get("topics", []) if t in allowed] or ["other"]
        directed = "partner" if (data.get("directed_at") == "partner" and not asked_by_partner) else "resident"
        return {"topics": topics, "reply": clean_line(data.get("reply", ""), "npc", "en"), "source": "llm",
                "directed_at": directed, "usage": usage_of(resp, started)}
    except Exception as e:
        return {"topics": rules, "reply": "", "source": "rules", "error": f"{type(e).__name__}: {e}"[:300],
                "directed_at": "resident"}


# ---------------------------------------------------------------------------- the ending
POLICE_RE = re.compile(r"police|arrest|guilty|lock her up|hand her (over|in)|turn her in|don'?t believe|do not believe|"
                       r"not believe|she'?s lying|liar|警察|不相信|不信", re.I)
BELIEVE_RE = re.compile(r"\bbelieve\b|trust her|she'?s (telling the )?truth|let her go|innocent|forgive|相信|信她|无罪", re.I)


def parse_belief(text):
    """The player's answer to "do you believe Nora?": True (believe), False (police), None (unclear)."""
    if POLICE_RE.search(text or ""):
        return False
    if BELIEVE_RE.search(text or ""):
        return True
    return None
