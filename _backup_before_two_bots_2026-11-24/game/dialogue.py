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

MODEL = os.environ.get("MOON_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("MOON_EFFORT", "low")   # short spoken lines: keep latency low

DEFAULT_SHARED_RULES = {
    "zh": "所有发言都是会被朗读的口语，句子要短。只依据主控上下文中的已解锁证据说话。",
    "en": "Everything you say is read aloud, so keep sentences short. Speak only from the unlocked evidence in the master context.",
}

# Sentence caps are loose on purpose: in-character exclamations ("Hmph.", "Ooh, hi!") count as
# sentences, and a tight cap cut lines off mid-thought. The word budget below keeps lines short.
MAX_SENTENCES = {"intro": 4, "discovery": 4, "response": 3, "answer": 4, "final_discussion": 4, "reveal_reaction": 2,
                 "recap": 9, "huddle_ask": 3, "visit_greet": 5, "visit_aside": 3, "visit_close": 3, "visit_partner_ask": 3,
                 "chime": 3, "huddle_recap": 4, "huddle_probe": 3, "huddle_probe_reply": 4, "huddle_opinion": 5,
                 "huddle_challenge": 5, "huddle_rebut": 3, "huddle_third": 4, "huddle_summary": 6,
                 "confession_recap": 4, "confession_reaction": 3, "case_closed": 5, "npc": 4}
# Spoken-length budget per line (English words; Chinese ≈ 2 characters per word). A 45-word line is ~17 s
# of speech — playtests showed 70-word lines (~27 s) made every exchange drag. Huddles get more lines
# (2026-11-16: "the huddle is too short"), each still short, so it sounds like a conversation.
WHERE_RE = re.compile(r"(where|which place|next|go first|start|investigate|search|去哪|下一步|先去|从哪|调查哪)", re.I)
MAX_WORDS = {"intro": 26, "discovery": 45, "response": 35, "answer": 50, "final_discussion": 55, "reveal_reaction": 25,
             "recap": 120, "huddle_ask": 30, "visit_greet": 42, "visit_aside": 22, "visit_close": 30, "visit_partner_ask": 30,
             "chime": 18, "huddle_recap": 45, "huddle_probe": 24, "huddle_probe_reply": 35, "huddle_opinion": 48,
             "huddle_challenge": 45, "huddle_rebut": 28, "huddle_third": 35, "huddle_summary": 70,
             "confession_recap": 40, "confession_reaction": 22, "case_closed": 55, "npc": 55}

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
    for eid in C.EVIDENCE_IDS:
        if eid in st["unlocked"]:
            u = st["unlocked"][eid]
            e = C.evidence_public(eid, lang, u.get("stage", 1))
            e["found_by"] = u["bot"] or "start"
            unlocked.append(e)
    # What the team knows about the residents right now (never the truth)
    visit = st.get("visit")
    if st["nora"].get("confessed"):
        nora_status = ("Nora has ADMITTED to the team that she moved the lantern (her own words are in "
                       "resident_statements). Treat the confession as said; never claim she hasn't confessed.")
    elif engine.nora_home():
        nora_status = "Nora is home now and can be visited at her door by the Garden."
    elif st["nora"].get("note_seen"):
        nora_status = "Nora is away: a note on her door says she went out of town this morning for supplies."
    else:
        nora_status = "unknown"
    latest = None
    if evidence_id:
        u = st["unlocked"].get(evidence_id, {})
        latest = {"type": "repeat_visit" if repeat else "discovery", "evidence_id": evidence_id,
                  "found_by": u.get("bot"), "location_id": C.EVIDENCE[evidence_id]["location"],
                  "key_facts_already_read_aloud": not repeat}
    recent = [{"speaker": _speaker_label(t["speaker"], lang), "text": t["text"]}
              for t in st["transcript"][-history_lines:]]
    ctx = {
        "language": lang,
        "phase": st["phase"],
        "response_mode": mode,
        "bot_id": bot_id,
        "your_name": C.bot_name(bot_id, lang),
        "location_id": loc,
        "location_name": C.loc_name(loc, lang),
        "legal_destinations": [{"id": d, "name": C.loc_name(d, lang)} for d in C.ADJACENCY[loc]],
        "moves_remaining": st["moves_remaining"],
        # Every partner's place and legal next places, so no one misstates what the team can reach
        "team_positions": {b: {"name": C.bot_name(b, lang), "at": C.loc_name(st["bots"][b]["location"], lang),
                               "can_move_to": [C.loc_name(d, lang) for d in C.ADJACENCY[st["bots"][b]["location"]]]}
                           for b in C.BOT_IDS},
        "route_note": ("每位伙伴只能走到与自己当前位置相邻的地点。说“我们能不能去某地”时，要看整个团队里有没有伙伴能到达。"
                       "用故事里的说法谈移动：某位伙伴“去”或“查看”某个地方。不要提到卡片、刷卡、扫描、NFC、标签或读卡器。"
                       if lang == "zh" else
                       "The team moves from the Town Square: a partner at the square can go to any place; a partner who is "
                       "out must come back to the square before anyone goes out again. "
                       "Talk about moving in story terms: a partner 'goes to' or 'checks' a place. Never mention cards, "
                       "scanning, NFC, tags or readers."),
        "public_setting": C.PUBLIC_SETTING[lang],
        "unlocked_evidence": unlocked,
        "latest_event": latest,
        "recent_dialogue": recent,
        "player_question": player_question,
        "player_name": st.get("player_name"),
        "player_name_note": ("如果知道玩家的名字，偶尔自然地叫一下（不要每句都叫）。" if lang == "zh" else
                             "If you know the player's name, use it naturally now and then, not in every line."),
        "resident_doors": {"Ben": "Bakery", "Iris": "Theater", "Nora": "Garden"},
        # The whole game's spoken dialogue, oldest first: partners never forget a clue or what anyone said
        "whole_game_dialogue": [f"{_speaker_label(t['speaker'], lang)}: {t['text']}" for t in st["transcript"]],
        "memory_note": ("whole_game_dialogue is everything said aloud this game, in order. Use it to remember what "
                        "partners, residents and the player said earlier; recent_dialogue is just the latest part. "
                        "Never contradict something that was said or found earlier."),
        "team_huddle_notes": [{"after_trip": h["move"], "summary": h["text"]} for h in st.get("huddles", [])],
        "player_hypotheses": [h.get("text") if isinstance(h, dict) else h for h in st.get("hypotheses", [])][-8:],
        "nora_status": nora_status,
        # Everything residents have said this game (older than recent_dialogue too), so no partner forgets it
        "resident_statements": [{"resident": C.NPCS[t["speaker"]]["en"], "said": t["text"]}
                                for t in st["transcript"] if t["speaker"] in C.NPCS][-8:],
        "open_visit": ({"resident": C.NPCS[visit["npc"]]["en"], "questions_left": visit["questions_left"],
                        "earlier_visits_to_this_resident": visit.get("earlier_visits", 0)} if visit else None),
        "places_not_yet_searched": [C.loc_name(l, lang) for l in C.LOCATION_IDS
                                    if C.LOCATIONS[l]["evidence"] not in st["unlocked"]],
        "search_note": ("When the player asks how to find something out or where to look, consider the places not yet "
                        "searched and what each one might plausibly show, using only public facts about the town."),
        "time_note": ("Only state clock times that appear in unlocked_evidence, in residents' words (recent_dialogue, resident_statements), "
                      "or in public_setting. Never guess or state any other time (for example when the lantern was taken "
                      "down or reached somewhere). A time in a clue means exactly what the clue says."),
        "testimony_note": ("Residents' words in recent_dialogue are testimony, not proof. Weigh them against the evidence. "
                           "Never invent a fourth suspect, an accomplice or a record nobody has found."),
        "how_the_team_moves": ("All four partners wait at the Town Square. One partner at a time goes out with the player "
                               "to one place (any place can be reached from the square), then comes back to the square for a "
                               "team huddle. Each trip out uses one of the team's trips; coming back and knocking on "
                               "doors are free. Residents' doors: Ben at the Bakery, Iris at the Theater, Nora at the Garden."),
        "last_trip": _trip_summary(engine),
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


def _trip_summary(engine):
    t = engine.state.get("trip")
    if not t:
        return None
    lang = engine.lang
    e = C.evidence_public(t["evidence"], lang, engine.state["unlocked"].get(t["evidence"], {}).get("stage", 1))
    doors = []
    for d in t.get("doors", []):
        name = C.NPCS[d["npc"]]["en"]
        doors.append(f"knocked on {name}'s door: " + ("nobody home, only a note" if d["status"] == "away" else "talked with them"))
    return {"partner": C.bot_name(t["bot"], lang), "place": C.loc_name(t["location"], lang),
            "clue": e["title"], "new_clue": bool(t.get("new_evidence")), "doors": doors,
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
        "discovery": "You just completed a legal investigation here and have already read the full clue aloud. Add one short careful sentence of interpretation (do not repeat the clue), then ask the player, by name if you know it, what they make of this clue. Suggest no next step at all: no door to knock on, no question to ask anyone, no place to go, no plan (the next step is said right after you).",
        "response": "Respond to the latest line or new clue in one or two sentences: a link, a difference, a grounded question or a next step.",
        "response_repeat": "A partner returned to an already investigated place; there is no new clue. In one or two sentences, say what this old clue means for the current judgement.",
        "answer": "Answer the player's question.",
        "final_discussion": "Investigation moves are over or the player is preparing a conclusion. Help them organise who, where and why, separating supported parts from unknowns. Do not push for more moves.",
        "reveal_reaction": "The master has revealed the truth. React briefly in one sentence without adding new twists.",
        "visit_greet": "You came with the player to this resident's door. The resident has just opened it and greeted you (their words are the last line in recent_dialogue). Reply to their greeting in two or three short sentences: if open_visit shows no earlier visits, introduce yourself and the player by name and say the team is looking into the missing lantern; if there were earlier visits, apologise for coming back. Don't mention how many questions (you'll say that next). It is daytime. No accusations, and don't ask the questions yourself.",
        "visit_aside": "The resident just answered the player's question. You are standing beside the player: say one quiet line to the player (not to the resident) pointing out something worth noticing in that answer, or what might be worth asking next. Don't invent anything the resident didn't say.",
        "recap": "The player asked what the team knows so far. Give a clear, organised recap in at most seven short spoken sentences, one point each: first the solid facts from the clues found (say which place each came from), then what residents have said (testimony, not proof, and whether anyone admitted anything), then the biggest open question, and finally how many trips are left. Use unlocked_evidence, resident_statements, team_huddle_notes and whole_game_dialogue; include nothing that hasn't been found or said. Don't name the culprit unless a resident has admitted it.",
        "huddle_ask": "The team has gathered at the Town Square and has just talked over the trip (recent_dialogue). Turn to the player and ask them, by name if you know it, in one or two short sentences, what they make of it now. You may name the one question the team is stuck on (from the exchange just before), but give no view or suggestion of your own: this is the player's turn to talk. If moves_remaining is 0, ask who they think moved the lantern.",
        "huddle_recap": "You just came back to the Town Square with the player from the trip in last_trip, and the team is gathering. Tell the others what happened, like someone back from an outing: the key thing you found, and, if you knocked on a door, what the resident said and how they came across (nervous, blunt, defensive). Two or three short sentences, in your own voice. Don't suggest where to go next.",
        "huddle_probe": "Team huddle at the Town Square. respond_to.partner has just told the team about their trip (respond_to.their_last_line). Speak to them by name and ask them ONE pointed question about it, through your own method (for example: how exactly someone said something, what the place looked like, what didn't fit, what they forgot to ask). One or two short sentences. Don't summarise what they said, and don't propose a next trip yet.",
        "huddle_probe_reply": "Team huddle at the Town Square. respond_to.partner just asked you a question about your trip (respond_to.their_last_line). Answer them directly, by name, only from what you really found or heard (whole_game_dialogue); if you don't know, say so honestly, and say what that leaves open. Two short sentences at most.",
        "huddle_opinion": "Team huddle at the Town Square. The player has just shared their view (player_question) or chose not to. Speak first: if they gave a view, react to it (agree or push back, with a clue). Then YOUR read of the evidence, through your own method. End by inviting the player to go with you to a place (not yet searched, or a door worth knocking on), as a friendly invitation: 'Let's go to the <place> together and look into it, because <reason>.' (in your own words; never 'I'd send myself' or 'send me'). Three short sentences at most. If moves_remaining is 0, skip the proposal and say who you'd name and why.",
        "huddle_challenge": "Team huddle at the Town Square. respond_to.partner just gave their view and proposal (respond_to.their_last_line). Speak straight to them, by name, and disagree with at least one specific point: their reading of a clue, their trust in someone's word, or their proposed trip. Be lively; a little friction is good, shown the way YOUR character would show it (the Detective cool and exact, the Reporter heated, the Magician teasing, the Caretaker blunt), but stay friendly and fair, and argue from clues or testimony, never invent anything. Then invite the player to go with you somewhere else instead (or to the same place for a clearly different reason): 'Let's go to the <place> together instead…' in your own words, never 'I'd send myself' or 'send me'. Do NOT repeat anything already said in recent_dialogue. Three short sentences at most. If moves_remaining is 0, argue about who did it instead.",
        "huddle_rebut": "Team huddle at the Town Square. respond_to.partner just pushed back on you (respond_to.their_last_line). Answer them by name in one or two short sentences: defend your point with a clue, or concede the part they got right. Keep it in character and a bit spirited. Don't repeat your earlier proposal word for word, and don't add a new plan.",
        "huddle_third": "Team huddle at the Town Square. Two partners have just argued (the last lines of recent_dialogue). Take a side, or offer a third angle neither of them mentioned, through your own method. Name who you agree with. Two short sentences; don't repeat their points.",
        "huddle_summary": "You lead the team huddle at the Town Square and speak last. Up to four short sentences. Sum up the exchange: name who disagreed with whom and about what (for example 'The Reporter wants to press Nora; the Caretaker wants the tracks first'), and weigh it against the player's view (player_question, if any). Say what the team knows for sure versus what is still a guess. Final sentence, always: one clear recommendation, 'My suggestion: <partner> goes with you to <place>', with the reason in a few words. If moves_remaining is 3 or fewer, also say how many trips are left. Then the player decides. If moves_remaining is 0, there are no trips left: instead say it's time to decide who moved the lantern.",
        "chime": "Another partner has just answered the player (the last line in recent_dialogue). Add a quick aside of your own, in character: ONE short sentence (two at most), a reaction, a small extra angle, or a friendly jab. Never repeat or rephrase what they said; if you have nothing new, just react briefly. No proposal for the next trip.",
        "visit_partner_ask": "You are at the resident's door with the player, who has asked you to put a question to the resident (player_question). Ask the resident ONE good question yourself, speaking to them directly by name, through your own method and building on what was said at this door (recent_dialogue). Use clues the team has really found if useful. One or two short sentences ending in the question. Don't repeat a question already asked here.",
        "visit_close": "The resident has just closed the door. Say one or two short sentences to the player about what you made of the conversation at the door, in your own voice. Don't invent anything the resident didn't say.",
        "confession_recap": "You just came back to the Town Square with the player from Nora's door, where Nora admitted she moved the lantern (resident_statements). Tell the team, excitedly or gravely as fits you, what she admitted and why she did it, in her own reasons. Two or three short sentences.",
        "confession_reaction": "Nora has confessed (the partner just told the team). React in one short sentence, fully in character: relief, satisfaction, or what clue clinched it for you.",
        "case_closed": "Nora has confessed and the team has reacted. You lead the team: close the case in two or three short sentences. Say how her confession fits the evidence the team found (only clues in unlocked_evidence, especially the 20:20 photo and the bell tower log if found), thank the player by name, and declare the case solved. Don't ask where to go next.",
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
        instr += (" You are out at this place with the player; the other partners are back at the Town Square and "
                  "can't hear you. If the player spoke to one of them, say you'll put it to them back at the square, "
                  "and answer as best you can yourself.")
    if mode in ("answer", "response", "final_discussion", "discovery", "huddle_opinion", "huddle_challenge",
                "huddle_third", "huddle_recap", "huddle_probe"):
        # Keep the four partners distinct: each speaks through its own investigation method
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


KEEP_SENTENCE = {"huddle_summary": r"suggest", "visit_partner_ask": r"\?", "huddle_probe": r"\?",
                 "huddle_ask": r"\?", "discovery": r"\?", "huddle_opinion": r"together|let'?s go",
                 "huddle_challenge": r"together|let'?s go"}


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
        "intro": f"I'm {b['en']} — the partner who {b['tendency_en']}.",
        "discovery": f"This clue is on the evidence board now. What do you make of it, {st.get('player_name') or 'investigator'}?",
        "response": "That's worth checking against the other clues on the board.",
        "answer": f"Our clues so far: {', '.join(titles)}. From where I am, I can go to {', '.join(dests)}.",
        "final_discussion": f"Our clues are: {', '.join(titles)}. Think about which two confirm each other.",
        "reveal_reaction": "So that's what happened. Thank you for leading us to the truth.",
        "visit_greet": "Hello, sorry to bother you. We're looking into the missing moon lantern.",
        "visit_aside": "Worth remembering that answer. Let's check it against the evidence board.",
        "recap": (f"Here's what we have: {', '.join(titles)}. " + f"{st['moves_remaining']} trips left."),
        "huddle_ask": f"{st.get('player_name') or 'Investigator'}, what do you make of it so far?",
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


# Opus 5.5 list prices per million tokens: input, cache read, 5-min cache write, 1-h cache write, output
PRICE = {"in": 4.0, "cache_read": 0.20, "write_5m": 5.0, "write_1h": 8.0, "out": 20.0}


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
        if not text:
            return {"text": fb, "source": "fallback", "error": "empty", "usage": usage_of(resp, started)}
        return {"text": text, "source": "llm", "usage": usage_of(resp, started)}
    except Exception as e:
        return {"text": fb, "source": "fallback", "error": f"{type(e).__name__}: {e}"[:300]}


# ---------------------------------------------------------------------------- addressing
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
    "keys": "warehouse keys or locks",
    "rope_or_repair": "the frayed rope, safety or repairs",
    "away_today": "where they went today / this morning",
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
