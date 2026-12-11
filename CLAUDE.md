# Who Stole the Moon? — handoff notes for Claude

Read this first. It records what was decided with the author in earlier sessions (built on a Mac,
Nov 9–15 2026) so work can continue on any machine.

## Working with the author
- **Talk to the author in Chinese** (all replies, recaps, questions, button labels).
- **Everything built is English**: game UI, narration, bot and resident dialogue, README, code comments.
- Never say "scan the card", "NFC", "tag" etc. to the player; use story wording ("set the partner down at…").
- The physical table is the map (see `地图.png`); the screen is a companion display, not a map.
- API keys live only in `moon_game/.env` (gitignored). Never commit, print, or put them in a zip or the page.
- After changes: run the tests, play a few turns with real Claude (see "Testing"), and rebuild the Windows zip
  if the author will run it on Windows.

## Folder
- `Who_Stole_the_Moon_Game_Bible_v1.md` — original bible (the case has since been replaced, see below).
- `角色prompt/` — the four partners' formal system prompts (Detective, Reporter, Magician, Caretaker).
- `地图.png` — the printed map. `Bot设置界面功能及设定.png` — the bot console design reference.
- `moon_game/` — the game. Its `README.md` documents rules, cards, hardware and the Windows package in detail.

## Architecture (moon_game/)
- `server.py` — stdlib ThreadingHTTPServer on port 8020; SSE events; Claude (anthropic SDK, model
  `claude-sonnet-5-5` since 2026-11-24, effort low, server-side fallback beta); ElevenLabs TTS/STT; serial bridge to the bots.
- `game/engine.py` — `GameEngine`, the **only** thing that changes game state. Every card read (real or
  simulated) goes through `scan()`: device → card → phase → de-dupe → busy → door knock / return / trip.
- `game/content.py` — all fixed case data (places, roads, clues E0/E1/E3–E6, residents' knowledge and fixed lines,
  narration, truth, timeline). Nothing here is AI-generated at runtime.
- `game/dialogue.py` — builds the partners' trusted context and per-mode instructions; resident turns
  (`npc_turn`, structured output: topics + reply); keyword fallbacks when no model is available.
- `game/hardware.py` — ESP32 serial bridge (115200; ID?/INFO?/NFC/RING/LEVEL), 1.5 s removal grace against
  flickering PN532 reads.
- `web/` — one page with two tabs (Game, Bot console). `common.js` Speech queue (one voice at a time) and
  Recorder; `game.js` game page; `bots.html/js` bot console.
- Hardware: 4 ESP32 bots, each LSM9DS1 IMU, 24-LED NeoPixel ring, PN532 NFC reader. Firmware in `firmware/`.
- 5th board `npc-lights` (2026-11-24, `firmware/npc_lights/`): 3 plain LEDs, Ben GPIO27 blue, Iris GPIO32 red,
  Nora GPIO33 yellow; flicker with the resident's voice (page `_ringLevel` → `/api/hw/level` → `NPCL <WHO> <0-100>`),
  off when they stop. Its old firmware called itself `esp32-2` (clashed with the Reporter) — never reuse esp32-N.
  arduino-cli + ESP32 core 4.0.0 are installed on the Windows PC in `%LOCALAPPDATA%\WhoStoleTheMoon\` (github.com DNS
  is flaky there; retry installs). Compile from an ASCII-only copy of the sketch.

## The case (content version 3.0 — New map.pdf, 2026-11-18)
- 6 places + 3 resident doors = 9 cards. Map (`New map.pdf`; the PDF's "Ball tower" = Bell Tower): Square in the
  middle, Bakery top left, Bell Tower top right, Warehouse right, Garden bottom right, Theater bottom left. Roads
  (`content.MAP_EDGES`, two-way, nothing else): Square–Bakery/Bell Tower/Warehouse/Garden/Theater, Bakery–Bell Tower,
  Bell Tower–Warehouse, Warehouse–Garden, Garden–Theater. Legal moves = a road AND out from / back to the square
  (`content.ADJACENCY`); place-to-place roads are on the map but not used as direct moves (kept the decided flow).
- The Bridge and the Small Dock were removed as places (with E2 and E7). Their old card UIDs live under
  `retired_cards` in `data/game_config.json` and only say "isn't a place we can search" (no trip, no clue).
  The bridge stays in the story (E6). Clue IDs were NOT renumbered; the screen shows titles only.
- The Town Square has 4 standing spots, each its own card registered as "square" (`content.MULTI_CARD`). Any
  bot on any spot; a bot already at the square stepping onto another square card → silent `square_spot`.
- **Timeline of content 4.2 (author, 2026-11-24; replaces the older times):** 20:00 Nora sees the frayed rope ·
  20:10 the cart is borrowed (Ben: "around ten past eight", then he goes to the theater) · 20:20 Nora takes the lantern
  down; the theater rehearsal starts · 20:30 people in the square find it gone (E0); the Bell Tower log sees the
  cart cross the bridge (E6) · 20:40 the rehearsal ends and the camera photographs Ben and a woman in a red scarf
  (E5); a neighbour sees a light in the repair shop (E3) · 20:50 nothing · 21:00 someone calls the team · next
  morning the team starts (too dark to search at night). The "ten minutes from the Theater to the bridge" note is gone.
- Clues: E0 Frayed Rope (square, known at start; found gone at 20:30), E1 Missing Blue Cart (bakery; asking Ben adds
  his account, stage 2), E3 Lantern in the Repair Shop (opened with a key; light on at 20:40), E4 Unsigned Note
  (garden), E5 Rehearsal Photo (**two stages**: at the theater only "Ben and a woman in a red scarf, face unseen" +
  "Rehearsal 20:20 to 20:40, nobody left"; asking Ben or Iris about the woman / the photo, or Iris about last night,
  → `engine._maybe_identify_photo` → stage 2 "…next to Iris", narrator `e5_unlocked`), E6 Bell Tower Log (20:30).
- Answer: **Nora**. Key deduction: E5 (identified) covers 20:20-20:40 for Ben and Iris + E6 (crossing at 20:30) →
  neither pushed the cart; E3 (key, light at 20:40; only Iris and Nora have keys) → not Iris. Choosing Ben or Iris loses.
- Residents: Ben (bakery), Iris (theater), Nora (garden). Two questions per visit. Nora is away until the
  huddle after the 4th trip. Her one fixed lie: home all evening. She confesses **only** when E5 is identified (stage 2) and E6 is
  unlocked **and** the player challenges her (judged by meaning). The program, not the model, decides unlocks,
  the lie and the confession.
- Backstage-only parts of the timeline (reveal only, never given to partners): 20:00 rope seen, 20:20 Nora takes the
  lantern down, who pushed the cart and lit the repair shop.
  Partners may only state times found in unlocked clues, residents' words or the public setting.

## How a game flows (decided with the author; version 4.0, 2026-11-24)
- Town Square is the base. **No trip budget.** Up to **two partners out at once**; they **walk on along the roads**
  without returning. The player is with one at a time (`state.active`, `engine.away_bot()`); **pat** the other one
  (accelerometer `hardware.TapDetector`, confirmed only if the bot is still on its card 0.8 s later) or press "Go back
  to them" on screen → `engine.focus` → its `resume` line. Moving the non-active partner → `pat_first`.
- **Tired** after a random 2–3 stops (`TIRED_STEPS`; tests use `FixedLegs`): says so, rests in place (can't walk on,
  can return to the square), suggests the next step; rested when the player comes back to it or at the square.
- **Phone calls**: new clue while the other partner is out → ring (`web/sfx/phone_ring.wav`, generated stand-in; the
  author will supply a real one — then drop `Speech.SFX_FILE.phone_ring`) + `call_share` / `call_reply`, which settle
  whom the player goes with next. "Call the Reporter" → `engine.phone_call` (`call_open`). A call doesn't switch focus.
- Nora home after 3 places searched; 4th place → `time_warning`; 5th → `time_up`; when all are back at the square after
  that → final discussion (no more moves). Submit any time. The bridge is drawn on the map (Square–Warehouse road), no card.
- Huddle when a partner returns: only partners at the square take part; leader = Detective if there, else another.
- At a place: the partner reads the clue, gives one short thought, then **asks the player what they think**.
  Order after that: Nora's return news → time warning / time up → tired → phone call → (first two moves) roads on.
- At a door: knock sound → resident greets first → partner replies → partner says (fixed line)
  "<player> has two quick questions for you, <resident>."
- Back at the square, a two-part **huddle** (lengthened 2026-11-16): part 1 — the returning partner recaps
  (incl. what a resident said), another partner questions them, they answer, the Detective asks the player;
  the team **waits for the player** (Your-turn banner, Skip button); part 2 — one partner reacts and proposes,
  a second **pushes back on them by name** (light friction allowed), the first answers, a third voice takes a
  side when there is one (kickoff, or the Detective returned), the **Detective sums up last** naming the
  disagreement, with one recommendation. Speakers rotate per trip (`engine._huddle_cast`). The Detective's
  summary is saved under that trip's clue in the case file.
- Partners get the **whole game's dialogue**, all resident statements, huddle notes and player hunches, so
  nothing is forgotten. "What do we know right now?" (recap, sum up…) → one organised recap.
- A question outside a huddle: one partner answers, one other adds a one-line `chime` (no repeating).
- While a trip is out, **only the partner who is out talks** (even if the player names another partner).
- At a door, "you ask her" / "do you have anything to ask Ben, reporter?" / "I don't know what to ask" →
  the partner asks one question itself (counts as one of the two). Claude also tags `directed_at`.
- Personalities: the role prompt in `角色prompt/` comes first in every request, then `content.VOICES`, an English
  character sheet drawn from that prompt (voice, method, blind spot, how they treat each partner), and
  `content.STYLE_RULES` (pet phrases only now and then; never restate a clue such as the frayed rope as a
  reminder). 2026-11-17: catchphrases in every line ("Two things.", "Hmph.") had made all four sound alike.
- Emotions (author's brief 2026-11-18): each role prompt has a 情绪与口语表达 section (interjections, excited /
  unimpressed / angry registers); the same in English in `content.EMOTIONS`. Not in every line; 1–3 sentences;
  emotion only through spoken words — `dialogue.clean_line` strips [..], (..), *..* stage directions because
  `eleven_turbo_v2_5` would read them aloud.
- **Shake to interrupt**: shaking the partner who is talking (gyro back-and-forth, `hardware.ShakeDetector`,
  from the IMU lines the boards already send; no firmware change) → its voice stops, nothing queued plays,
  lines prepared ahead are taken back out of the record (`engine.drop_unspoken`), its ring dims 1.5 s, the
  page shows "Discussion paused" (mic not opened). "Continue discussion" lets the partners who hadn't spoken
  carry on with fresh lines; a question or the next trip just starts a new response. Shaking a silent bot does
  nothing. Thresholds in Bot console → Shake to interrupt (saved in `bot_config.json` → `shake`), with live
  per-bot motion bars for calibration. Developer panel → Shake simulates it; the Stop & pause button does
  the same. Simulated tests pass; NOT yet tested on the real bots (they were unplugged), and esp32-4
  (Caretaker) has no working IMU, so it can't be shaken until that sensor is fixed.
- After Nora's "gone out of town" note the partner says a fixed line in their own voice: back to the square.
- **Talk by tapping the big microphone** (2026-12-08, the game is now played only on the iPad; hold Space was removed):
  a round button (`.micBig`, `#btnRec`) right of Send; a tap listens until the player stops talking (or a second
  tap), press-and-hold = release ends it. `mic_on.wav` / `mic_off.wav` (`web/sfx/`, generated stand-ins; the author
  may replace them) play when listening starts / ends (`Speech.blip`, from `Recorder.onState`); the first 0.3 s of
  listening don't count as speech (the start sound). Typing stays as a backup. The `client_key` log is gone.
- The page prepares up to 3 lines ahead (in order) and fetches each line's ElevenLabs voice as soon as its
  text arrives (`Speech.run`, `LOOKAHEAD`); Claude calls give up after 4 s to connect / 15 s to reply, one retry.
  Each call's latency is logged (`llm_usage.ms`). A 47 s stall on 2026-11-17 was the PC's network, not the game.
- **Nora's confession ends the game**: bring the partner back to the square → recap, reactions, the leader
  closes the case → reveal (solved, `by_confession`). No "where next?".
- Big "N of 5 places searched" bar with who the player is with, who else is out (resting?).
- Sounds from the author in `web/sfx/`: knock (once) → door opening (once, only if the resident is home) →
  resident speaks. Background loops while the partner is out: garden at the Garden (the river loop went with the
  Bridge and Small Dock in 3.0; `game.js` `updateAmbience`). The author sets each loop's level and its level while someone speaks
  in Bot console → Background sounds (0–300%, Web Audio gain; saved in `bot_config.json` → `ambience`, pushed
  to the game page live). Don't hard-code these levels.
- Final answer: pick Nora / Ben / Iris (+ optional reason), read back, confirm, then reveal.

## Playtest changes (2026-11-24, second round — author's 11 points)
- **Huddles are short and the player speaks twice**: (return) the returner says the one key thing + the leader asks
  the player → *wait* → two partners each propose a different plan (the second pushes back lightly) + the leader asks
  which → *wait* → the leader confirms in a sentence ("<partner> goes with you to <place>"). ≤6 partner lines.
- **After a clue the partner's question to the player is the last line** (no road reminder after it). If the partner
  is tired or the festival warning comes, the clue thought is brief (`discovery_brief`) and that last line asks.
  When the player says what to do next ("let's knock on Ben's door"), the partner just agrees in one sentence.
- **Moving is "we"**: "Let's knock…", "We can walk on to…" — never "set me down" (`content.STYLE_RULES`).
- **At a door** the partner asks the player: "you ask both, one each, or shall I ask both?" (voice: `dialogue.visit_choice`,
  or the three buttons on the door banner). One each = the player first, then the partner asks on its own
  (`/api/visit/partner_ask`, triggered by the page). Asking straight away counts as "I'll ask both".
- **Door close sound** after the visit (`web/sfx/door_close.wav`, a generated stand-in until the author's file arrives;
  then drop `Speech.SFX_FILE.door_close`).
- **Rings are dark** except while that partner speaks or right after it was shaken (no idle breathing, no spin on
  arrival, no red flash on a refused move).
- **The Bell Tower log no longer mentions the Theater** (it leaked the Theater clue); "ten minutes from the Theater to
  the bridge" is only in the public map note.
- **Nora's return is not announced**; partners only know what they saw at her door.
- **Shake = wake** (replaces shake-to-interrupt and the pat): shake the partner out that you're not with → go back to it;
  shake any partner at the square → everyone there wakes up, one asks where the others are and what was found
  (`engine.wake_square`, `square_greet`), the player tells them, then the short huddle. Shaken rings flash.
  The screen's Stop & pause button still pauses a discussion.
- **No phone calls** (neither automatic nor "call X"): the player passes news on in person.
- **Only one game server can run** (Windows let two bind port 8020: the first held the bots' USB ports, the page
  talked to the second, cards did nothing). A second start now says the game is already running and exits.

## Three partners (2026-11-24, content 4.1)
- The Caretaker (bot_4, esp32-4) was **removed** at the author's request: Detective, Reporter, Magician only. Removed from
  `content.BOTS/VOICES/EMOTIONS`, the bindings, the Bot console and the other partners' role prompts (their "对老看守"
  lines). `角色prompt/04_Caretaker_System_Prompt.md` is kept on disk but no longer loaded. An esp32-4 board would now
  read as an unknown partner. Saves from 4.0 are discarded on load (content 4.1).
  **Archive to add him back:** `Moon/archive_caretaker/` (role prompt, character sheet, emotions, voice settings, every removed line, and step-by-step restore notes).
- With three partners a huddle often has only one other partner at the square: the returner (or the leader) then
  makes the second proposal; after Nora's confession one partner reacts.

## Claude's new-player playtest fixes (2026-11-24, third round — approved by the author)
- **Partners only know what they saw, heard or were told.** `state.knows[bot]` (clue ids) grows when a partner finds
  a clue, when the player mentions one to the partners listening (`content.CLUE_MENTIONS`, checked in
  `engine.add_line` for player lines), and when partners meet at the square (`engine.pool_knowledge` on return and
  at the finale). Each transcript line records who could hear it (`heard`: the partner with the player, or everyone
  at the square); `dialogue.build_context` gives a partner only its known clues and the lines it heard. Nora's
  confession is known only by those who heard it or were told (`nora.confession_known_by`). After the reveal,
  everyone knows everything.
- **Partners never solve it for the player** (`content.STYLE_RULES`): no "only Nora is left"; they point at what to
  compare and agree once the player says it.
- **Nora confesses only when confronted**: E5 + E6 found AND (an accusation, or last-night / did-you-move with evidence
  named — `content.EVIDENCE_PRESS_RE` on the question). A plain "where were you?" gets her story plus the partner's
  hint `press_hint_both`.
- **Time by walks, not places** (`TIME_WARNING_MOVES = 6`, `TIME_UP_MOVES = 9`, no counter on screen). After time is up
  nobody walks to a place (doors and returning still work); the time-up line says to do one last thing here (a door).
- **Rules explained when needed**: the opening explains only moving; `tip_two_out` the first time two partners are out,
  `tip_tired` / `tip_tired_two` the first time a partner tires (what to do; with two out: shake the other one).
- The three role prompts' shared rules were out of date (four partners, 8 moves, shared evidence, team radio) — fixed.
- Shorter door greeting; the partner's second question must differ from the first; "idk" at the door choice = the
  partner asks both; narrator no longer re-asks "who goes first" after the kickoff decision.

## Game page look (author's design, 2026-11-23)
- Mock-ups: `Moon界面设计/` (jpg); original pictures: `Moon背景图片/` (png, not in git). The page uses JPEG copies in
  `moon_game/web/img/` (square_day, square_night, bakery, bell_tower, warehouse, garden, theater, house_ben/iris/nora).
- `web/game.css` (game page only; the Bot console keeps `style.css`, with only the top bar recoloured). Full-screen
  picture (`game.js` `sceneFor`): opening / reveal = night square with the lantern; a resident's house while their door
  is open; otherwise the place of the partner the player is with; the square in daylight.
- Opening (setup / introduction) = big subtitles over the night square (`body.cinema`). Then: taupe top bar with the
  yellow moon, "Places searched" pips, gear menu (Pause, Restart, Stop talking, Replay clue, Developer & setup);
  the conversation as chat bubbles on a light veil over the lower part with the banners above the cream input pill
  and Send; the case file (and partners) in a drawer opened by the tab on the right edge.

## Author's playtest points (2026-11-24, fourth round)
- Two Town Square spot cards were never registered (043CF86FD12A81, 04EFD67CD42A81): bots set back on them got
  "I don't recognise that spot". Now registered as square (3 square cards; a 4th can be added in Developer & setup).
- Kickoff: after the rules the narrator says "If anything is unclear, just ask us"; the Detective's fixed
  `kickoff_ask` invites questions or a first idea and says "no idea" is fine. A rules question at the kickoff is
  answered (`dialogue.RULES_QUESTION_RE`) and the team keeps waiting; "idk" (`content.NO_IDEA_RE`, no place named)
  skips the debate: the Detective proposes a start (`kickoff_start`).
- Plans in huddles must be plain ("Let's go to <place> because <simple reason>", no metaphors); the Magician says
  his point plainly after any stage metaphor.
- Setting a partner down (or shaking one out there) during a team talk ends the talk: no more repeated
  "The team wants to hear what you think".
- Every team talk ends with the narrator: "Tell us where you'd like to go first, then set one of us down there."
  The "Five places lie around the square..." line moved into the rules at the start.

## Author's playtest points (2026-11-24, fifth round)
- The name question also says how to talk all game: type on the screen, or hold the Space bar.
- The bar above the chat starts with what to do right now (`game.js` `currentStep`): Listening / Team talk / Your move /
  At the door / Time's up / Decide.
- "I ask one and you ask one" is "one each" (`dialogue.VISIT_CHOICE`; it was read as "you ask both").
- Text and voice start together: `Speech.run` waits (up to `VOICE_WAIT_MS` = 8 s) for the line's voice before showing
  it; a `LINE_GAP_MS` = 0.6 s pause between lines.
- Back at the square another partner first reacts to the news (`huddle_react`), then the leader asks the player; after
  waking the square, the first partner reacts to what the player told them before the plans.
- A playtest ran an old server (started before the fourth-round changes): restart `start_windows.bat` after updates.

## Author's changes (2026-11-24, sixth round)
- **Warehouse → Repair Shop** everywhere players see or hear it (names, clue E3 "The Lantern in the Repair Shop",
  residents' "repair shop key", map note, reveal; Chinese 修理铺). The internal id stays `warehouse` (cards,
  `web/img/warehouse.jpg`, map edges, saves); a player saying "warehouse" still counts as mentioning E3.
- **Opening placement practice**: background → name question → the partners introduce themselves (after the name now)
  → the Detective (fixed `practice_ask`): "OK, <name>. Before we start investigating, let's try it once: pick me up
  and set me down at the Theater." → the Detective set down at the Theater (`content.PRACTICE_PLACE`; no clue, no walk
  counted, `engine._practice_scan`) → `practice_done` "Yes, just like that! ... Now take me back to the Town Square."
  → back on the square → `practice_back` + the rest of the opening (`engine._intro_rest_items`) → kickoff as before.
  Wrong partner / wrong place → the Detective says what to do. `state.practice` = "to_place" / "back" / None; the
  page shows a practice banner with "Skip practice" (`/api/game/practice_skip`) and the Theater picture while he
  stands there. `finish_introduction` waits until the practice is done or skipped.

## The ending (author, 2026-11-24; replaces the door confession and the one-step answer)
- **One early accusation** while clues are still missing (`engine.accuse_mode()` = "early"; the page's button says
  "Accuse (one chance)"). Ben or Iris → that resident is offended (`state.accuse.offended`): at their door they shut it
  without a word (`offended_door`); the game goes on. Nora → the reason must hold (`engine.reason_holds`: the rehearsal
  photo with the woman identified + the bell tower log, or the keys + the light in the repair shop, all found); if it
  does → Nora explains; if not → she denies and the chance is used up (`accuse_mode` "none").
- **All clues found** (`engine.all_clues_found`: the five places, the photo's woman identified, and Ben's account unless
  Ben is offended): the partner says `all_found`; at the next square talk there are no "where next" plans — the leader
  sums up (`final_sum_up`) and urges the final accusation (`final_urge`, `accuse.final_ready`). Time running out also
  opens the final accusation.
- **Final accusation**: Ben or Iris → that resident calls the player a fool (`fool_ben` / `fool_iris`), case failed,
  reveal shown. Nora (no reason needed) → `_nora_explains` (phase `nora_decision`): she only wanted to repair it → the
  player chooses on the decision screen or says it (`dialogue.parse_belief`): believe → solved (`result_believe`);
  hand her to the police → failed (`result_police`), reveal shows why it was a repair.
- **Nora never confesses at her door** any more; she keeps her lie, and the partner's hint says to accuse properly.
  The old confession / finale code is still there but no longer reached.

## Author's playtest points (2026-11-25, seventh round)
- Opening: the first narrator line is at night; the second ("It was too dark to search, so we've come to investigate
  this morning…", item `scene: "square_day"`) turns the picture to the morning square (`Speech.onItem`). The placement
  practice no longer shows the Theater picture.
- The five places are named one by one with a 1 s pause (`places_intro`, items with `gap_ms`).
- **Pause is a real pause**: the voice stops mid-line (`Speech.pause/resume`, the script waits), typing and the mic
  are blocked, a card set down only shows a toast; Resume (gear menu or the button on the Paused banner) carries on.
  A playtest had pressed Pause by accident and the practice then said "The game is paused…".
- After the leader decides who goes where, the narrator says "When you're ready, set that partner down there. Or tell
  us if you'd rather go somewhere else." (`next_step`).
- **News at the square gets a reaction and ONE follow-up question** (`huddle_followup`), and the team waits for the
  answer before anyone proposes a plan. At "which plan?", a reply that isn't a choice (`engine._is_choice`) gets a
  reaction and the question again instead of being taken as a choice.
- Shaking a partner out there: it asks where the player went and what they found (`resume`), no next step yet.
- A clear decision from the player ("ok", "let's go to…", `content.DECISION_RE`) gets one short line (`ack`), no chime.
- **A mention is not a clue**: when the player only mentions a clue, the listeners learn that something was found
  there (`state.heard_of`, `clues_only_mentioned_by_the_player`), not its text; they ask for details. Partners must
  believe what the player reports (`STYLE_RULES`).
- When Claude can't be reached the "answer" fallback says "Sorry, I lost my train of thought… say that again?"
  instead of listing the clues (it looked like ignoring the player).
- Ben's "on stage from twenty past eight to twenty to nine" matches the 4.2 timeline (rehearsal 20:20-20:40).

## Author's playtest points (2026-11-25, eighth round)
- **The player says where to go → that's the plan** (`engine.continue_huddle` `goes`, mode `huddle_go`): a place named
  with a go-word ("let's go to the bakery", "the Magician and I go to the Bell Tower"; not a question ending in "?")
  ends the talk with one short agreeing line; no debate, no "which plan?", no second check. Plans in `huddle_opinion` /
  `huddle_challenge` must stay consistent with what that partner said in earlier talks.
- **The player's name is used rarely**: instructions say at most once in four or five lines, and `dialogue.limit_name`
  takes the name out of a line ("Right, Lyn. Which…" → "Right. Which…") if one of the last four partner lines used it.
- **At every accusation a partner stands by the player** (`engine._support_item`, mode `accuse_support`: the partner
  with the player, else the leader) before the result (early wrong / weak / right, final wrong, Nora).
- **At the deadline nobody asks questions**: back at the square once time is up or every clue is found, the returner
  recaps, the leader sums up, then `time_final` / `final_urge` (both statements now); no waiting for the player.
- **Passing through a searched place** (e.g. the Garden on the way to Nora's door): the partner says one short line
  (`content.PASSING_LINE`, "Let's keep going") instead of the narrator's "already searched" recap, and the next card
  (the door) is not blocked as busy.
- **Evidence ~70–80 % is enough** (`engine.reason_holds`): the reason names, in any words, at least two of the three
  deciding clues the team has found — the rehearsal photo (Ben and Iris on stage), the bell tower log (20:30 crossing),
  the light in the repair shop (keys, 20:40). Used for the early accusation and **at Nora's door**: putting that
  evidence to her (a challenge or accusation) makes her explain → the believe / police decision (it uses the one
  early accusation).

## Place lights in the opening (2026-12-01)
- Each place's LED stays lit once that place is searched (`server.update_place_lights`).
- In the opening, as the narrator names each place, its LED fades in and out once (~1.6 s): item `place_light`
  → page `Speech.onShow` → `/api/hw/place_pulse` → firmware `PLACEPULSE <0-4>` (place LEDs now always PWM).

- **Opening flash** (2026-12-09): as the first line ("Welcome to the Moon Festival…") starts, all five place lights
  come on for 2 s (item `places_flash` → `/api/hw/places_flash` → `PLACES 11111`, then back to the searched ones).
- **Gear menu → All lights on / off** (2026-12-09): every light except the bots' rings (five places + three residents)
  stays fully on (`server.lights_all`, `/api/hw/all_lights`; `update_place_lights` sends all 1s, resident flicker and
  fades are ignored, `npc_lights_off` sends `NPC ALL 1`). Not saved: a server restart turns it off.

## Session recording (2026-12-01)
- Gear menu → **Record audio…** (`web/session_recorder.js`): the game's sound + a microphone (the DJI Mic 3 receiver is
  picked automatically when its name contains "DJI") mixed into one MP3, written straight into a file the player picks
  (Chrome / Edge `showSaveFilePicker`; other browsers download it at Stop). Start / Stop button, a red REC badge with
  the time in the top bar, live level meters, a level slider for each source (recording only, saved per browser).
- Every game sound now goes through one node, `Speech.audioOut()` / `Speech.out` (voices, sound effects, background
  loops); the recorder taps it. Not captured: the browser's stand-in voice (only when ElevenLabs is unreachable).
- MP3 encoding (192 kbps stereo, the audio context's rate) runs in `web/mp3_worker.js` with lamejs 1.2.1 (LGPL),
  vendored in `web/vendor/lame.min.js`. The mic is opened raw (no echo cancelling / noise suppression / auto gain)
  and never sent to the speakers. Each new recording asks for a new file (never overwrites the last one).

## Clue pictures and the case-file board (author's design, 2026-12-01)
- Designs: `线索/` (the pictures), `线索出现时/` (a clue shown big when found), `线索时间线页面/` (the board). Page copies
  in `moon_game/web/clues/`: rope.png, note.png (cut-outs), cart_borrowed.jpg, lantern.jpg, shop_light.jpg, bridge.jpg,
  photo.svg. The author's photo said "8:20 PM, 20 minutes before rehearsal", which breaks the alibi; photo.svg is the
  author's cut-out with that line covered in the paper's colour and rewritten "Photo taken at 8:40 PM, at the end of
  rehearsal (8:20 to 8:40)" (made by a script; if the author redraws the photo, replace photo.svg).
- `content.CLUE_CARDS`: seven cards from six clues — the repair shop clue is two cards, `E3` (the lantern) and `E3L`
  (the light at 20:40, split at " A neighbour"). The bakery picture shows Ben's account, so it appears only at E1
  stage 2 (`img_stage`). `public_state.cards` lists the found cards in found order.
- Found: script items carry `show_cards` (the clue read at a place, E0 in the opening, Ben's account) → the page shows
  the picture(s) big in the middle (`showClues`); it stays until the player clicks (next picture / close), presses
  Escape or starts talking.
- The case file (right-edge tab) is now a board: an 8:00–9:00 timeline (10-minute marks) and the cards in a tray;
  drag a card onto the timeline (snaps to the nearest mark, several on one mark stack) or back into the tray; click a
  card to see it big with its full text and the team's notes. Placements are saved in `state.timeline`
  (`/api/timeline/place`) and never checked — a thinking aid only. Partners and the map note are under "Your
  partners · the map" at the bottom of the board.

## Author's playtest points (2026-12-02)
- After waking the square, the reaction to what the player said and the first plan come from **different** partners
  (`continue_huddle` wake branch: the second partner reacts, the first proposes; one partner said both before).
- **Case-file tip**: the first time a partner finds a clue at a place, right after reading it, that partner says one
  line in its own voice (`content.BOARD_TIP`, item `open_board`): everything goes in the case file on the right; drag
  clues onto the timeline or click one to read it again. The board opens while it speaks, closes when the next line
  starts (the tab glows), and stays open if the player has started using it. Once per game (`notices.board_tip`).
  Not in the opening: the board is hidden during the full-screen subtitles.

## Author's points (2026-12-02, second batch)
- **Residents' lights in the opening**: as the narrator names Nora, Ben and Iris, each one's light fades in and stays on
  (item `npc_light` → `/api/hw/npc_glow` on); after Iris the three fade out together (item `npc_lights_off` on the next
  line → `npc_glow` all off). Server-side fades (`server.npc_light_fade`, `NPCL`), no new firmware.
- **Who asks, before knocking**: setting a partner on a door now only walks to it (`door_walk`) and the partner asks
  "Wait, before we knock: who asks <npc>? You ask both, one each, or shall I ask both?" (`door_ask`, status
  `door_ask`, `visit.knocked = False`). The answer (voice / typing via `dialogue.visit_choice`, or the three buttons)
  → `set_visit_choice` → the partner's word ("One each, got it. You go first. I'll knock.", `door_choice_*`) and then
  the knock (`engine._knock_items`: knock, door, greeting, partner's greeting, "<name> has / We have two quick
  questions"). Something that isn't an answer → asked once more (`door_ask_again`); the second time it counts as
  "I'll ask both". Walking away before knocking → no door sound (`door_leave_unknocked`). Nora away / an offended
  resident are found out at the knock, as before.

## Playing on an iPad (2026-12-06)
- `HOST=0.0.0.0` in `moon_game/.env` lets another device on the same network open the game; the start window prints
  the address (`http://<PC's Wi-Fi IP>:8020`). The PC keeps the bots; the iPad is screen + speaker (it claims the audio
  as the latest window). Windows firewall must allow Python on public networks (the school Wi-Fi is "Public").
- **https for the iPad (2026-12-08)**: with HOST=0.0.0.0 the server also serves the game on **https://<PC's IP>:8443**
  (`HTTPS_PORT`; `server.start_https`, `GameHTTPSServer`: TLS handshake in each request's thread). Safari allows the
  microphone only there (voice input via `/api/stt`, the recorder's mic). Certificates by `moon_game/https_cert.py`,
  pure Python (no openssl / `cryptography` on the PC): a private CA made once (`data/https/moon-ca.*`, gitignored; its
  key must never leave the PC) and a server certificate for the PC's current addresses, remade when they change (school
  Wi-Fi), ≤397 days, serverAuth EKU, IP SANs (iOS rules). Each iPad trusts the CA once: `http://<IP>:8020/ipad` lists
  the steps (`/ca.cer` → install the profile → Settings → General → About → Certificate Trust Settings → on).
  On plain http the mic button says where to go (`Recorder._startServer`, `isSecureContext`). Verified with OpenSSL
  (chain + IP) and the page / API / SSE over https on the test copy; not yet on the real iPad.
- **Voice input on the iPad (2026-12-08)**: a playtest got stuck at the name: the mic button was tap-on / tap-off,
  so after saying the name it kept listening, and `Speech.say` skipped every line while `Recorder.active` (lines
  "slid past", no voice, no ring light). Now: the mic buttons (`game.js` `micButton`: the pill's, a new 🎙 in the
  name banner, the answer form's) start listening on a tap, which ends by itself ~1.5 s after the player stops
  speaking (`Recorder.start(lang, {autoStop})`: louder than the room noise, capped at 0.05 rms; 8 s with no speech;
  30 s max) or at a second tap; press-and-hold = release ends it. Space keeps hold-to-talk. A line that comes while
  listening **waits** instead of being skipped. Typing (name or question) cancels listening (`Recorder.cancel`).
  The voice input uses the game's own audio engine (`Speech.ctx`): a new AudioContext made after the tap's
  `await` stayed suspended on the iPad, so nothing was heard. `stt_request` is logged per voice request.
  Space on the iPad's keyboard never worked; Space was then removed altogether (see "Talk by tapping the big
  microphone"). `/api/client_log` (small page diagnostics into the game log) is still there, unused.
- **iPad voice input stalled (2026-12-12)**: every iPad request was 2774 bytes (0.09 s, one 4096-sample block) →
  "I heard you, but couldn't make out any words": the audio engine stopped after the first block (likely the switch
  to "play and record"). `Recorder._startServer` now resumes the engine during the tap, waits up to 0.8 s for it,
  records a **MediaRecorder** copy of the same mic in parallel (used when the engine got < 60% of the time, decoded
  with an OfflineAudioContext), has a watchdog that still stops listening if the engine stalls, and logs each request
  as `client_voice` (secs, engine_s, blocks, ctx, used engine/backup, peak). Not yet tested on the real iPad.
  `/mictest` (http or https) shows each microphone's live level, raw and with voice processing.
- **A speaker connected to the iPad (2026-12-09)**: after the mic is used Safari stays in "play and record" and plays
  through the iPad's own speaker. `common.js` `AudioRoute` sets `navigator.audioSession.type` to "playback" (page load,
  after the mic closes, after the Record window lists mics) and "play-and-record" only while listening (Safari 16.4+;
  no-op elsewhere). Not yet tested on the real iPad.
- **Who answers at the square (2026-12-08)**: `server.make_ask_script` picks the answering partner and the chimes only
  from partners standing at the square when the player is there (`here`); naming one who is out ("the Detective is
  resting at the Garden") no longer makes it answer from there. With a partner out with the player, only it answers.
- **iPad audio**: voices and sound effects now play as Web Audio buffers (`Speech._decode` / `_playBuffer`, sfx via
  `_sfxBuffer`), not new `<audio>` elements. iOS refused or interrupted those without a tap, and the line was then taken
  as finished ("fast-forward"); one media element could also pause another. Pause suspends the audio engine
  (`_ctxPaused`); any tap / click / key wakes it (`wakeAudio`, plus a silent sound on the first tap). The `<audio>`
  path stays as a fallback. Background loops are still `<audio>` elements.

## Sound on the PC, game on the iPad (speaker mode, 2026-12-09)
- The speaker connects only to the Windows PC. Gear menu → **Play the sound on this computer** on the PC's game page
  (remembered in that browser, `localStorage moon.speakerWindow`) makes it the **speaker window**: it keeps the sound
  even when the iPad opens later (`/api/claim` with `speaker`; it says it's alive every 5 s, `/api/remote/alive`,
  stale after 20 s). The iPad becomes the **remote**: full screen and input, no sound, no "display only" banner.
- Remote → speaker: everything the iPad would play (`playScript`, `playMove`, `finishIntro`, `playReveal`, `narrate`,
  read-backs, cancel, pause / continue discussion, the player's line, listening on / off) goes through
  `toSpeaker` → `/api/remote/play` → SSE `remote_play` → `onRemotePlay`. Speaker → remote: each line, picture
  (`show_cards` / `open_board`), scene, who is speaking and whether a script runs (`showRemote` → `/api/remote/show`
  → `remote_show`), so the iPad's subtitles, bubbles, banners and clue pictures follow.
- While the player talks on the iPad the PC: plays mic_on / mic_off, holds the next line (`Recorder.remoteListening`),
  mutes the background, and `SessionRec.talk("open")` records the PC's microphone (the DJI receiver goes in the PC):
  one `-mix` file on the PC. Recording follows the role (`SessionRec.onRole`).
- Pause from either window pauses the voice on the PC (render syncs `Speech.pause/resume` to `S.paused`).
- If the speaker window is gone (closed, asleep), the iPad's next request finds no speaker and takes the sound back.
  "Stop playing the sound here" releases it. Tested with two tabs on the 8021 copy; not yet with the real iPad + PC.

## Recordings saved by the game server (2026-12-06; replaces the file picker)
- **Two files per game (author, 2026-12-09; replaces "one -mix file" and "mic only while talking" below):** the window
  that plays the game writes `moon-<stamp>-<game>-game.mp3` (the game sound, `Speech.out`) and `…-voice.mp3` (the
  microphone chosen in the Record window, DJI auto-picked, open the **whole game**). One ScriptProcessor tap with 4
  inputs (game on ch 0-1, mic on 2-3, `RecTrack` per file) → same frames → same length, line up exactly in an editor;
  Pause leaves the same stretch out of both. The page sends the same `stamp` to `/api/rec/start` for both.
  "Don't record my voice" / no mic → only the -game file. `SessionRec.talk` is now a no-op. In speaker mode the PC
  records both (DJI receiver in the PC).
- **What is recorded (author, 2026-12-08; replaces the "what each window records" and DJI-default lines below):**
  one file per game (`-mix`), made only by the window that plays the game: the game sound taken inside the page
  (`Speech.out`) + the player's voice **only while they talk** (Space / mic button). The voice input's own mic stream
  is handed to `SessionRec.talk(stream)` (`Recorder._startServer`; the browser recognition engine shares no stream, so
  `talk("open")` opens the mic itself) and `talk(null)` when they stop. The DJI mic had been open all game and
  recorded the speakers. The mic chosen in the Record window (DJI auto-picked, else the default; "Don't record my
  voice" = `-game`) is also the voice input's mic (`SessionRec.voiceMicId`). Other windows record nothing.
- Recordings go to `Moon/recordings/` on the game computer (`server.REC_DIR`, env `REC_DIR` overrides; gitignored),
  sent by the page in ~1.5 s pieces (`/api/rec/start`, `/api/rec/chunk?id=`, `/api/rec/stop`), so a closed page
  keeps what was recorded. Names: `moon-<date>_<time>-<game id>-<part>.mp3`.
- **Automatic** (Record window: "Record automatically", on by default, per device): starts when a game starts (phase
  leaves setup, or the page opens mid-game) and stops when it ends (`ended`) or restarts (`SessionRec.onState`, called
  from `render`). Manual Start / Stop still there.
- What each window records: the window that plays the game → game sound + its microphone (`-mix`) or game sound only
  (`-game`, e.g. the iPad: Safari allows no mic on http); any other open window → its microphone only (`-mic`, e.g.
  the PC with the DJI receiver while the iPad plays). Same game → same date/time/game id prefix, to line up in editing.
- With no microphone ever chosen on a device, the DJI receiver ("Wireless Mic Rx" on Windows) is used when plugged in;
  without it, **no microphone** (2026-12-08: on the iPad's https page the built-in mic had stayed open all game). The
  device's own mic is recorded only if picked in the Record window. Outside recording, the mic is open only while
  the player talks (mic button / Space). `SessionRec.start` can't run twice at once (`_starting`).
- On the iPad the DJI receiver may not be named "DJI…": then nothing is recorded from it until it is chosen once in the
  Record window (remembered per device). The auto-start toast says what is recorded ("game sound only, no microphone"
  with how to add one); changing the microphone while recording closes that file and starts a new one at once.
- **No extra files** (2026-12-08; a game had left 3: an empty leftover + a -mix and a -mic): `rec_stop` deletes a file
  under 4 KB (nothing recorded); one microphone per game (`rec_start`: a "mic" is refused while that game's "mix" runs,
  a "mic" under 30 s old is dropped when a "mix" starts; the page then stops quietly, `onDropped`); a window still
  recording an older game id closes it and starts the new game's file. **One file per game** = the game sound and the
  DJI mic on the same device (DJI receiver in the iPad when the iPad plays); iPad playing + DJI on the PC = -game + -mic.
- **The game's Pause pauses the recording** (2026-12-08; `SessionRec.setPaused`, from `onState` on `S.paused`, in every
  window): nothing is written while paused, Resume carries on in the same file; the badge shows "PAUSED" in grey and
  the time leaves out the paused part.
- iPad + DJI mic: the receiver goes in the PC; open the PC's game page first, the iPad last (the latest window plays).

## Background sounds for every place (author's recordings, 2026-12-08)
- Files in `web/sfx/` (the author had put them in `.git/`; moved and renamed): town_square, bakery, theater,
  repair_shop (the Warehouse id), garden (also the Bell Tower's loop), bell (24 s ring), door_close.mp3 (replaces the
  generated .wav). `common.js` `AMB_FILE` maps a sound name to its file.
- **Where**: the place of the partner the player is with (`state.active`); the Town Square when that partner is there
  or nobody is out; at a resident's house (while the visit is on and their picture shows) **no background sound**
  (author, 2026-12-08; it fades out, and the place's sound comes back when the visit ends). From the end of the opening
  (investigation) to the decision; none in the opening or the reveal. Changing place cross-fades (`game.js`
  `ambiencePlace` / `updateAmbience`). Supersedes "loops only while a partner is out" above.
- **Bell Tower**: garden loop with its own levels + the bell, first ring ~4 s after arriving, then every `every` s
  (30–600, default 60; `bellTick`), not while paused; leaving fades a ring out.
- **Bot console → Background sounds**: a card per sound (`bots.js` `AMB_CARDS`): Volume, While someone speaks, Listen;
  the bell card also "Rings every" and "Ring once". Saved in `bot_config.json` → `ambience` (`server.AMBIENT_TRACKS`,
  `BELL_EVERY`); the Bell Tower starts from the Garden's saved levels.
- **Played as Web Audio buffers** (2026-12-08; `common.js` `loopSound` / `_ambBuffer`): on the iPad the `<audio>` element
  route ignored the gain (5% sounded as loud as 100%). Each file is decoded once at 22.05 kHz mono, cut to its first
  3 min (`AMB_MAX_S`) with a 2 s cross-faded loop seam, cached per page. **`AMB_MASTER` = 0.5**: every background level
  is half of what its slider says (author: lower overall). Measured: town_square at 100% ≈ -38 dB RMS, at 5% ≈ -61 dB.
- **Pause** fades the loop and the bell out and pauses them (the bell's wait stops too); Resume plays on.
  A Bot console "▶ Listen" preview stops when the page is hidden or the Game tab is shown (`game.js` `showTab` →
  the frame's `stopAmbPreview`): the console is an iframe that stays loaded, and a forgotten preview had played on
  through Pause and Restart (2026-12-08).

## Background music (author, 2026-12-12)
- Six songs in `web/music/` (the author's files, renamed in play order): 1_background_piano (背景钢琴音), 2_among_peaks_and_breath,
  3_coins_in_the_fountain, 4_detective_documentary, 5_dreamers, 6_piano_arpeggios → round again. `common.js` `Music`
  (`MUSIC_FILES`), started / stopped by `game.js` `updateMusic` in the window that plays the sound: from the opening
  (phase introduction) to the end of the reveal; Restart / game end fade it out; Pause stops it with the audio engine.
  **One level, not lowered while someone speaks** (author's choice). Bot console → Background sounds → **Music** card
  (Volume + Listen; `bot_config.json` → `ambience.music.volume`, default 50%, × `AMB_MASTER`). Through `Speech.out`, so
  it is in the recording's -game file. Per-song loudness correction `MUSIC_GAIN_DB` = [0, +14, -4, -6, -2, -0.5] dB brings
  all to ~-19 dB (song 2 was -36 dB; +14 is its clipping limit, it stays ~-22 dB). Decoded at 44.1 kHz stereo (author asked for full quality), one song + the
  next in memory (~60 MB each).

## Speech review (Claude's full playthrough, approved by the author 2026-12-09)
- **Clues have a spoken version**: `say_en` / `say2_en` in `content.EVIDENCE` (everyday words, "half past eight",
  no "the clock has been checked and is accurate" report style). `evidence_public` returns `text` (the clue card,
  unchanged) and `say`; the finder reads `say`, the opening's E0 and Replay use it, and the partners' context gets it
  (so they stop saying "the checked clocks").
- **Spoken times everywhere**: `dialogue.spoken_times` turns "20:30" / "8:40 PM" / "20:20–20:40" into "half past eight",
  "twenty to nine", "twenty past eight to twenty to nine" for every line the server hands out (`produce_line`).
- **Ben's account must be heard**: if his answer unlocks the cart account (E1 stage 2) without mentioning the cart,
  `ben_cart_too` is added to it (a partner had quoted "you said the key went out…" that Ben never said).
- **The last clue wins over "tired" / the time warning**: no "I'll rest here, wake the others" + tip before
  "that's every clue, let's head back" (`engine` `finishing`).
- Rewritten: opening (festival said once), `practice_done`, `e0_intro`, `e1_unlocked` / `e5_unlocked` (no brackets,
  which were read aloud), `arrive_new` ("You and the Detective reach the Bakery."), `press_hint_both`, the reveal
  reasoning; natural fallback intros (Claude unreachable read out the character sheet).
- `STYLE_RULES`: talk like a person, spoken times, agree first when the player is right (no "Careful…").
  `huddle_ask` must not sound like a test; `huddle_choose` must name both places; `visit_aside` / `visit_close` don't
  make plain answers sound shady or repeat a point.

## Developer cheat (author, 2026-12-12)
- Gear menu → **Cheat: all clues → accuse** (only after the opening, disabled during it): `engine.cheat_all_clues`
  (`/api/game/cheat_all`) unlocks every place's clue, Ben's account and the photo's woman (Ben's stays out if he is
  offended), Nora home, all partners back at the square, then the usual all-clues square talk: narrator `cheat_all`,
  the leader's `final_sum_up`, `final_urge` → "Final accusation". The page tells the player to put all three partners
  back on the Town Square. Tests: `CheatTest`.

## Running
- Mac (author's): a LaunchAgent keeps http://localhost:8020 running; restart with `moon_game/start.sh`.
- Windows: double-click `moon_game/start_windows.bat` (needs Python 3; installs `anthropic` and `pyserial`).
  Put keys in `moon_game/.env` (copy `.env.example`) or enter them in Bot console → ⚙ API keys.
- Open http://localhost:8020 in Chrome. The 4-in-1 USB hub works on the Windows PC, not on the Mac.
- NFC card UIDs are registered in `moon_game/data/game_config.json` (committed); game saves and logs in
  `data/` are not committed.

## Testing
- `cd moon_game && python3 -m unittest discover -s tests` (109 tests: rules, roads / two out / pats / tiredness / calls / time pressure, retired cards / doors, acceptance tests A01–A11,
  flicker, serial bridge; the 2 serial/flicker tests need a Unix pty and are skipped on Windows).
- On Windows, scripts should call `http://127.0.0.1:8020` (Python's `localhost` tries IPv6 first: ~2 s per request).
- Never test in a browser on the author's live server while they might be playing: opening the game page takes
  over audio control from their window. Run a throwaway copy on another port with its own `data/` and the serial
  bridge disabled (`game.hardware.serial = None` before importing `server`, `PORT=8021`).
- Live check without hardware: POST `/api/sim/scan {"bot_id": "bot_2", "location": "theater"}`, play each
  script item through `/api/line`, then `/api/report_done {"move": n}`; `/api/ask`, `/api/huddle/skip`.
  The Developer panel on the game page has the same simulator.

## Syncing between the Mac and Windows (GitHub)
- The whole `Moon` folder is a git repo pushed to a **private** GitHub repo. Before working: `git pull`.
  After a piece of work: commit and `git push`, so the other computer can pull it.
- Not in git (each computer keeps its own): `moon_game/.env` (API keys), game saves and logs in
  `moon_game/data/`, the Windows zip, the offline speech model in `moon_game/models/` (`python setup_voice.py`). On a new computer, copy `.env.example` to `.env` and fill in the keys.
- `moon_game/data/game_config.json` (card UIDs, bot bindings) IS shared; if the two computers register cards
  differently, commit only the one you want.

## Windows package
`WhoStoleTheMoon_windows.zip` (not committed) = server.py, start_windows.bat, requirements, README, .env.example,
firmware, data/game_config.json + bot_config.json, web/, game/, tests/, 角色prompt/. Never include `.env`.

## API cost (2026-11-16)
- A full game is ~100 Claude calls. Before caching was laid out properly it cost ~$3–4 per game on Opus 5.5
  (the author's $5 credit ran out in one afternoon of testing). `dialogue.build_request` now puts the stable
  parts first (rules → role prompt → dialogue in 10-line chunks, 1 h cache) and only ~1.8k tokens per line are
  uncached; estimate ~$1.5–2 per game. Every call's tokens and cost are logged as `llm_usage` in
  `data/logs/<game>.jsonl` — check those after a real game.
- **2026-11-24: switched to Sonnet 5.5** (`dialogue.MODEL`; the author found Opus too expensive): $2 / $10 per MTok,
  half of Opus 5.5, so roughly $0.5–1 per game. `dialogue.PRICES` holds the prices per model so the `llm_usage` cost
  matches the model in use; `MOON_MODEL` in `.env` overrides the model (e.g. `claude-opus-5-5` to go back).
  Haiku 5.5 ($0.10 / $0.50) was offered (all, or only the short lines) but not chosen; not tested for quality.

## Open items
- Real-bot playtest on Windows of the 4.0 flow; **calibrate Pat to switch** on the real bots (IMU lines come ~10 a
  second, so a very short pat may be missed — if so, the firmware would need its own tap detection).
- Backup of the 3.0 code before the 4.0 rewrite: `Moon/_backup_before_two_bots_2026-11-24/` (git isn't installed).
- A question to Iris once hung on Windows (Mac answered in 5–8 s). Now: "thinking…" indicator, 20 s Claude
  timeout with fallback lines, error toast. If it recurs, read the newest `moon_game/data/logs/*.jsonl` for
  `llm_error`.
- Voice input: the browser's online recognition (Edge is the default browser on the Windows PC) returned nothing,
  and the ElevenLabs key has no Speech-to-Text permission. Fixed with offline Vosk (`setup_voice.py`, run once per
  computer; model in `moon_game/models/`, not in git). The small model sometimes mishears names ("Ben" → "then");
  the larger `vosk-model-en-us-0.22-lgraph` (~128 MB) is the next step if that matters.
- Windows PC: `git` is not installed (sync needs Git for Windows or GitHub Desktop). esp32-4's IMU is not detected
  (the game doesn't use the IMU). All four boards accept RING TALK / LEVEL.
- The opening is ~3 minutes of speech before the first move; shorten if playtesters find it long.
