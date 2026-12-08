# Who Stole the Moon? — v1 (functional build)

A standalone project; Voicers and MossBells are untouched. Case, places, clues and rules come from
`../Who_Stole_the_Moon_Game_Bible_v1.md`; the four partners' formal prompts are read from `../角色prompt/`.
Everything the player sees and hears is in English.

The physical table is the map. The computer screen is a companion display: who is speaking, where each
partner stands and can go next, the case file, and the player's controls.

## Run

The server starts by itself whenever you log in to this Mac and restarts if it crashes
(`~/Library/LaunchAgents/com.moongame.server.plist`; log in `~/Library/Logs/moongame-server.log`).
After changing the code, restart it with:

```bash
~/Desktop/Moon/moon_game/start.sh
```

Turn the auto-start off / on:

```bash
launchctl bootout gui/$(id -u)/com.moongame.server
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.moongame.server.plist
```

- Game: http://localhost:8020
- Bot console (four partners): http://localhost:8020/bots
- Use Chrome (voice input relies on Chrome's Web Speech).
- Needs python3 with `anthropic` and `pyserial` (already installed on this Mac for Voicers).

### Keys (optional)
Copy `.env.example` to `.env` and fill in `ANTHROPIC_API_KEY` / `ELEVENLABS_API_KEY`, or enter them in the bot
console under ⚙ API keys (written only to the local `.env`).
- Without an Anthropic key, partners speak short neutral template lines (tagged “template”); all rules still apply.
- Without an ElevenLabs key, the browser's own voices are used.

## How the team moves (version 4.0, 2026-11-24)

- The **Town Square** is the base: all four partners start there. There is **no trip budget** any more.
- **Up to two partners investigate at once** (`content.MAX_OUT`). A third set down is refused ("... already out
  investigating; that's as many as can go at once").
- A partner out **walks on along the roads** from place to place (no coming back in between). Moves follow the
  printed roads only (`content.ADJACENCY` = the roads); a move with no road is refused with the places it can reach.
- **The player is with one partner at a time** (the *active* partner; only it talks, the others are elsewhere).
  Setting a partner down at a place makes it the active one. To go back to the other partner out, **pat it gently on
  the head** (accelerometer, `hardware.TapDetector`, Bot console → Pat to switch), or press "Go back to them" on its
  card on screen. Moving the other partner without patting it first is refused ("give them a gentle pat first").
  Patting a partner at the square, or the active one, does nothing. On a pat it greets the player ("You're back!")
  and picks up from what happened meanwhile (mode `resume`).
- **Tiredness:** each partner tires after a random 2 or 3 stops out (`content.TIRED_STEPS`). It says so, rests where
  it stands (it can't walk on, but can be brought back to the square) and talks over the next step: go back to the
  other partner, or send someone from the square. When the player comes back to it (pat / screen) it is rested.
  Back at the square it is rested too.
- **Phone calls:** when a partner finds a new clue while the other partner is out, it phones them (ring
  `web/sfx/phone_ring.wav`, a generated stand-in until the author supplies a recording) — call_share, then the other
  answers and they settle which of them the player goes with next. The player can also say "call the Reporter"
  (`dialogue.detect_call`); a call never switches the player over by itself.
- At a place the partner reads the clue; at the Bakery / Theater / Garden they can also knock on the resident's door
  (the knocking partner must be standing there; knocking is not a move).
- Setting a partner back on the **Town Square** starts a **team huddle** with the partners at the square (a partner
  still out takes no part; if the Detective is out, another partner sums up).
- **Nora** comes home when 3 places have been searched (`content.NORA_RETURNS_AFTER_CLUES`; the news comes in that
  move's report). **Time pressure:** at the 4th place searched the partner says the festival starts soon; at the 5th
  (all searched) it says there's no time left — back to the square to decide. Once everyone is back at the square
  after that, the final discussion starts and nobody goes out again. The player can submit an answer at any time.
- **Map (New map.pdf, 2026-11-18):** six places: Town Square in the middle, Bakery top left, Bell Tower top right,
  Repair Shop right, Garden bottom right, Theater bottom left. Two-way roads: Square-Bakery, Square-Bell Tower,
  Square-Repair Shop, Square-Garden, Square-Theater, Bakery-Bell Tower, Bell Tower-Repair Shop, Repair Shop-Garden,
  Garden-Theater (nothing else; `content.MAP_EDGES`). The road Square-Repair Shop crosses the bridge (story only).
- Ben's, Iris's and Nora's houses hang off the Bakery, Theater and Garden. They are not places to move to: the partner
  must already stand at that place, and knocking never uses a trip.
- **The Bridge and the Small Dock are no longer places** (version 3.0). Their old cards (UIDs kept under
  `retired_cards` in `data/game_config.json`) only say "The Bridge isn't a place we can search on this map. No trip
  was used." The bridge is still in the story: the Bell Tower log sees the cart cross it.
- **The player speaks in every huddle.** Part 1: the returning partner recaps the trip (including what a resident
  said), another partner questions them about it, they answer, then the Detective asks the player what they
  think. The team waits ("Your turn" banner; trips are blocked) until the player says something or presses Skip.
  Part 2 is a real exchange: one partner reacts to the player and proposes a trip, a second partner pushes back
  on them by name (a little friction is allowed), the first answers, a third voice takes a side when there is
  one, and the Detective sums up last, naming who disagreed about what. Speakers rotate each trip. The kickoff
  huddle before the first trip works the same way.
- The opening explains moving, two partners, pats, phones and tiredness; the first two moves end with one line
  naming the roads on from there (and the door, if a resident lives there).
- After reading a clue the partner gives one short thought and asks the player what they make of it (no
  "go here next" advice on the spot).
- A question the player asks outside a huddle: one partner answers; another adds a one-line aside (`chime`).
  While a partner is out on a trip, only that partner answers — the others are at the square and can't hear.
- At a resident's door: the resident greets, the partner replies, then the partner says (fixed line)
  "<player> has two quick questions for you, <resident>." — no narrator line. If the player hands the question
  over ("you ask her", "do you have anything to ask Ben, reporter?", "I don't know what to ask"), the partner
  asks one question themself and the resident answers it (it counts as one of the two). Residents answer what
  was actually asked: they react to a clue the player mentions before saying what they don't know.
- **Sounds** (`web/sfx/`, supplied by the author): knocking on a door plays `knock.mp3` once; only when the
  resident is home `door_open.mp3` follows, and the resident speaks after it. While the partner is out at the
  Garden, `garden.mp3` loops (`river.mp3` was for the Bridge and the Small Dock, which left the map). Background sounds fade out when the
  partner comes back and stop while the player is recording. Their levels, normal and while someone speaks,
  are set in **Bot console → Background sounds** (0–300%, with Listen buttons) and apply to the game at once.
- **Nora's confession ends the game.** After she confesses, the narrator asks the player to bring the partner back
  to the square; there the partner tells the team, two partners react, the Detective closes the case, and the
  reveal plays (solved). Nobody asks "where next?".
- **Personalities.** Besides the formal prompts in `角色prompt/`, `content.VOICES` gives each partner a speaking
  style (Detective dry and precise, Reporter quick and nosy, Magician theatrical, Caretaker gruff and practical)
  and rivalries (Reporter ↔ Caretaker, Magician ↔ Detective) that drive the huddle arguments.
- **Rings.** While a partner speaks its ring follows the loudness of its voice (auto-gain, so quiet voices also
  swing from dark to bright). If ElevenLabs can't be reached the browser stand-in voice still makes the ring
  flicker, and it uses a voice of the same gender (`content.VOICE_GENDER`). ElevenLabs requests are retried.
- **Resident lights.** A fifth board, a Feather ESP32 V2 named `npc-lights` (`firmware/npc_lights/`), drives one
  plain LED per resident (470 Ω each to GND): **Ben GPIO27 blue, Iris GPIO32 red, Nora GPIO33 yellow**. While a
  resident speaks, the page sends their voice loudness and their LED flickers with it (PWM, `NPCL BEN 70`); it goes
  off when they finish or are cut off. Power-up runs a test loop (Ben, Iris, Nora 2 s each, all 3 s, off 2 s) until
  the server connects and turns it off. Bot console → Resident voices → Listen also flickers the light. On-screen
  resident colours match the LEDs. Upload: arduino-cli (on the Windows PC in `%LOCALAPPDATA%\WhoStoleTheMoon\arduino-cli`,
  ESP32 core 4.0.0), board `esp32:esp32:adafruit_feather_esp32_v2`; copy the sketch to an ASCII-only path first.
- **Shake to interrupt**: gently shake the partner who is talking and the discussion pauses: their voice stops,
  nobody else jumps in, the ring dims briefly and the screen says "Discussion paused". Ask something, press
  "Continue discussion", or set a partner down somewhere to go on. Clues, positions and trips never change, and
  cards always work. Calibrate in Bot console → Shake to interrupt (live motion bars per bot). The screen's
  Stop & pause button does the same.
- **Tap the microphone to talk** (the big round button right of Send): listening ends by itself when you stop
  talking, or at a second tap; a short sound marks the start and the end. (Hold Space was removed: the game is played on an iPad.)
- **Voice input runs on this computer.** Run `python setup_voice.py` once per computer: it installs `vosk`
  and downloads its small English model (~40 MB) into `models/` (not in git). The page then records plain WAV
  (with a live mic-level meter) and the server turns it into text offline in about a second. Without it the
  page falls back to the browser's online recognition (unreliable in China) and then ElevenLabs (needs the
  key's "Speech to Text" permission). On Windows, Vosk can't open a path with Chinese characters, so the
  server keeps a copy of the model in `%LOCALAPPDATA%\WhoStoleTheMoon\`.
- While an answer is being prepared the page shows "<who> is thinking…" (after 8 s: "taking a while… slow
  connection?"); a second question is held back, and a failed request is reported. Claude calls give up after
  ~20 s and fall back to fixed lines, so the game never sits silent.
- **Whole-game memory.** Every line said aloud is kept for the whole game (up to 3000 lines) and every partner
  gets all of it, plus all resident statements, the huddle summaries and the player's stated hunches, so nobody
  forgets a clue or what was said. Residents also get everything they said to the team earlier and stay consistent.
- **"What do we know right now?"** (also "recap", "sum it up", "catch me up", "so far"…) gets one organised answer
  — clues by place, testimony, the biggest open question, trips left — from the Detective, or from the partner
  named / out on a trip.
- The Detective's summary of each huddle is saved and shown in the case file under the clue from that trip
  (the kickoff summary sits under E0). A large "trips left" counter sits under the stage, with who is out right
  now; with 3 or fewer trips left the Detective also reminds the player in the huddle.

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
- The name question also says how to talk all game: tap the microphone, or type on the screen.
- The bar above the chat starts with what to do right now (`game.js` `currentStep`): Listening / Team talk / Your move /
  At the door / Time's up / Decide.
- "I ask one and you ask one" is "one each" (`dialogue.VISIT_CHOICE`; it was read as "you ask both").
- Text and voice start together: `Speech.run` waits (up to `VOICE_WAIT_MS` = 8 s) for the line's voice before showing
  it; a `LINE_GAP_MS` = 0.6 s pause between lines.
- Back at the square another partner first reacts to the news (`huddle_react`), then the leader asks the player; after
  waking the square, the first partner reacts to what the player told them before the plans.
- A playtest ran an old server (started before the fourth-round changes): restart `start_windows.bat` after updates.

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
- Voice input on the iPad needs https (Safari blocks the mic on plain http): not done yet, typing works.
- **iPad audio**: voices and sound effects now play as Web Audio buffers (`Speech._decode` / `_playBuffer`, sfx via
  `_sfxBuffer`), not new `<audio>` elements. iOS refused or interrupted those without a tap, and the line was then taken
  as finished ("fast-forward"); one media element could also pause another. Pause suspends the audio engine
  (`_ctxPaused`); any tap / click / key wakes it (`wakeAudio`, plus a silent sound on the first tap). The `<audio>`
  path stays as a fallback. Background loops are still `<audio>` elements.

## Recordings saved by the game server (2026-12-06; replaces the file picker)
- Recordings go to `Moon/recordings/` on the game computer (`server.REC_DIR`, env `REC_DIR` overrides; gitignored),
  sent by the page in ~1.5 s pieces (`/api/rec/start`, `/api/rec/chunk?id=`, `/api/rec/stop`), so a closed page
  keeps what was recorded. Names: `moon-<date>_<time>-<game id>-<part>.mp3`.
- **Automatic** (Record window: "Record automatically", on by default, per device): starts when a game starts (phase
  leaves setup, or the page opens mid-game) and stops when it ends (`ended`) or restarts (`SessionRec.onState`, called
  from `render`). Manual Start / Stop still there.
- What each window records: the window that plays the game → game sound + its microphone (`-mix`) or game sound only
  (`-game`, e.g. the iPad: Safari allows no mic on http); any other open window → its microphone only (`-mic`, e.g.
  the PC with the DJI receiver while the iPad plays). Same game → same date/time/game id prefix, to line up in editing.
- With no microphone ever chosen on a device, the DJI receiver ("Wireless Mic Rx" on Windows) is used when plugged in.

## The case (content version 3.0 — New map.pdf, 2026-11-18; the case itself dates from 2026-11-10)

The case was reworked so no single clue or ordinary question gives the answer. Saves from older case
versions are discarded on load (the page says the case was updated); devices and NFC cards are kept.

**Places and clues (6 places).** Clue IDs are kept from version 2 so the resident and confession rules stay the
same; E2 (Tracks on the Bridge) and E7 (Crate at the Dock) were removed with their places. The screen shows clue
titles only, not IDs.

| Clue | Place | What it shows | What it can't show |
|---|---|---|---|
| E0 Frayed Rope | Town Square | found gone at 20:30 last night; the lantern was a safety risk | who moved it |
| E1 Missing Blue Cart | Bakery | first only the empty cart spot; asking Ben about the cart adds his account: someone borrowed it ~8pm, he never saw them | who borrowed it |
| E3 Lantern in the Repair Shop | Repair Shop | where it is; laid on cloth, repair tools, lock not forced | who brought it |
| E4 Unsigned Note | Garden | "...rope isn't safe... take it down first..." — a motive direction | name, destination |
| E5 Rehearsal Photo | Theater | photo at 20:40, end of a rehearsal 20:20-20:40 nobody left: Ben and a woman in a red scarf; asking Ben or Iris: it's Iris (stage 2) | who pushed the cart (needs E6) |
| E6 Bell Tower Log | Bell Tower | 20:20: someone wheeled the lantern over the bridge (the crossing time, not when it was taken down); notes the bridge is not a search spot and is at least ten minutes' walk from the Theater | the pusher's face |

**Times.** Public: E1 "around eight", E5 and E6 "20:20" (checked, same clock), and the map note "at least ten
minutes' walk from the Theater to the Bridge" (said in the intro, shown above the case file, in the partners'
public setting). No other clue has a clock time. Backstage timeline (reveal only, never given to partners):
19:50 Nora sees the frayed rope · 20:00 borrows the cart · 20:10 Ben goes to the theater · 20:15 Nora takes the
lantern down and leaves the square · 20:20 crosses the bridge while Ben and Iris are photographed at the theater ·
20:30 the lantern reaches the repair shop. Partners may only state times found in unlocked clues, residents' words
or the public setting. Trips are not converted into minutes.

**Key deduction (content 4.2):** E6 (the cart crossed the bridge at 20:30) + E5 (Ben and Iris on stage 20:20-20:40)
→ neither pushed it; E3 (repair shop opened with a key, light at 20:40; only Iris and Nora have keys) → not Iris.
Of the three residents only Nora is left. E0, E3, E4 explain why. See CLAUDE.md for the full timeline.

**Residents and doors** (knocking never uses a visit; a partner must stand at that place; two questions per
visit; a reader resting on the door card doesn't knock again):
- **Ben** (Bakery) — defensive. Knows he lent the cart to someone he never saw, then went to help Iris at the
  theater; the theater has a camera. Asking about the cart or last night unlocks E1's second stage.
- **Iris** (Theater) — blunt. The theater moon is a flat board; Ben helped her last night; the backstage camera
  may have photos; she and Nora both have repair shop keys (a key proves nothing by itself).
- **Nora** (Garden) — away (note on the door) until the team huddle after the 4th trip, where word comes that she is home.
  Her one fixed lie: "After eight last night I was at home the whole time." Pressed without the evidence, she answers
  in her own nervous words, and the program makes sure "home all evening" is in it and that she never admits anything.
  **She confesses only when the program sees E5 and E6 unlocked AND the player challenges her** (her
  whereabouts, whether she moved it, or an accusation — judged by meaning, not keywords). Pressing her
  without that evidence never changes anything; after two tries the partner at the door says what's missing.
  Once she confesses she never takes it back (until a new game).

Each resident's model only sees that resident's own allowed knowledge (`NPC_KNOWLEDGE` in
`game/content.py`), never the case truth. The model also tags what each question is about; the engine — not
the model — uses those tags to unlock Ben's account and to choose Nora's lie, denial or confession.

**Final question:** "Who moved the moon lantern?" — Nora / Ben / Iris, plus an optional "Which clue made
you choose this person?" that is recorded but never scored. The choice is read back and must be confirmed.
Nora wins; Ben or Iris loses. Either way the reveal shows the full timeline and how E5 and E6 check each other.
Nora's confession is not required; if she confesses, the case closes as solved when the partner gets back to the square.

**Kept from earlier playtests:** the player is asked their name; partners speak in story terms (no "scan the
card"); partners know every teammate's reachable places; lines are kept short.

## Who can change what

| File | Role | Changes game state? |
|---|---|---|
| `game/content.py` | Fixed case data: 6 places, 3 resident doors, map roads, square-based moves, clues E0, E1, E3–E6, resident knowledge and fixed lines, narrator lines, correct answer | read-only data |
| `game/engine.py` | **Game master**: phase, positions, moves left, clue unlocks, confirmations, verdict, save file | **the only place** |
| `game/dialogue.py` | Builds each partner's context (public setting + unlocked clues only) and returns a line | read-only |
| `game/hardware.py` | Serial bridge for four ESP32 bots (Voicers firmware protocol) | only passes card reads to `engine.scan()` |
| `server.py` | HTTP API, ElevenLabs proxy, firmware flashing | — |
| `web/` | Game screen (`index.html`, `game.js`) and bot console (`bots.html`, `bots.js`) | — |
| `firmware/moon_bot/` | Firmware (Voicers firmware, extended to esp32-1…4) | — |

- Simulated and real NFC scans both go through the same `engine.scan(device_id, uid)`.
- The case truth only enters a partner's context after the player has confirmed their answer.
- A new clue is read aloud **word for word** by the partner who found it; the model only adds one line of
  interpretation, then another partner responds — so no key fact can be dropped.
- The verdict comes from the program, not from a model: the player picks a person, it is read back, and
  only a confirmed choice is revealed.
- Saved data: `data/game_state.json` (current game), `data/game_config.json` (device bindings, NFC cards),
  `data/bot_config.json` (voices, colours, imported prompts), `data/logs/<game_id>.jsonl` (session log).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Cards on the table

| Sticker | Card | Card UID |
|---|---|---|
| 1 | Town Square (start; the four bots park here) | 0463964CC42A81 |
| 2 | Bakery | 04B91578CD2A81 |
| 3 | (Bridge — removed in 3.0, card retired) | 047AD710CE2A81 |
| 4 | Repair Shop | 049C8914CE2A81 |
| 5 | Garden | 04CA133AD22A81 |
| 6 | Theater | 044E2959CE2A81 |
| 7 | Bell Tower | 96D67E8E |
| 8 | (Small Dock — removed in 3.0, card retired) | C9A79829 |
| — | Ben's door (next to the Bakery) | 04213767D22A81 |
| — | Iris's door (next to the Theater) | 045AB532C92A81 |
| — | Nora's door (next to the Garden) | 04C2C774D52A81 |

Register the three door cards in the game page → Developer & setup → NFC cards → "Scan" next to each door.
The Town Square has **four standing spots**, each with its own card registered as Town Square (Developer & setup →
NFC cards → Town Square → "Scan another", up to 4; ✕ forgets one). Any partner may stand on any spot, in any order;
moving between square spots does nothing, and coming back from a trip onto any square spot is a normal return.
So the table has 12 cards: four square spots, five places and three doors.

Roads the physical map shows (New map.pdf): 1–2, 1–7, 1–4, 1–5, 1–6, 2–7, 7–4, 4–5, 5–6.

## Running on another computer (Windows)

Use this when the bots are plugged into another computer (e.g. the Windows PC where the 4-in-1 USB cable works).
The bots must be plugged into the computer that runs the game; a browser on another computer cannot reach USB.

1. On this Mac, build the package: it is `../WhoStoleTheMoon_windows.zip` (no API keys, no saved game; it does
   include the bot bindings, the 10 registered cards, voice settings and the four role prompts).
2. On the other computer, install Python 3.11 from python.org and tick **"Add python.exe to PATH"**.
3. Unzip, open the `WhoStoleTheMoon` folder and double-click **`start_windows.bat`**. It installs the two
   packages it needs (`anthropic`, `pyserial`) and opens http://localhost:8020 in the browser. Use Chrome.
4. In the game → **Bot console** → **⚙ API keys**, paste the Anthropic and ElevenLabs keys (stored only on that computer).
5. Close anything else that uses the bots' USB ports first (MossBells, Arduino IDE serial monitor).

## Hardware notes from bring-up

- The boards run the **MossBells firmware** (same serial protocol, names `esp32-1`…`esp32-4` plus a role).
  No re-flashing is needed; the game reads the first word of `ID:esp32-1 ROLE:keeper`.
- **Stop MossBells before playing.** Its server (`local-server.js`, port 3000) keeps restarting its
  `serial-bridge.py`, which grabs every bot's USB port, so this game can't connect.
- The GenesysLogic USB-C hub/adapter only shows its USB 3 side on this Mac, so the bots (USB 2) behind it
  are invisible. Plug the bots straight into the Mac, or use a different (ideally powered) USB hub.

## Connecting the hardware

1. Plug the Feathers into the Mac with **data** cables (not through a hub that only shows its USB 3 side).
   The server looks for `/dev/cu.usbserial-*` every 2 s and asks each board its name.
2. Names must be `esp32-1` … `esp32-4`. The two Voicers boards should already be esp32-1 / esp32-2; flash the
   other two from the bot console (“Flash firmware”, numbers 3 and 4), one board plugged in at a time.
3. Check each partner's “Device” in the bot console (esp32-N → bot_N).
4. Game screen → Developer & setup → NFC location cards: press “Scan” for a place, then put its card on any reader.
5. Play the seven-move route from Bible §6 (acceptance test 21).
