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
  `claude-opus-5-5`, effort low, server-side fallback beta); ElevenLabs TTS/STT; serial bridge to the bots.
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
- Clues: E0 Frayed Rope (square, known at start), E1 Missing Blue Cart (bakery; asking Ben adds his account,
  stage 2), E3 Lantern in the Warehouse, E4 Unsigned Note (garden), E5 Theater Photo (20:20, Ben + Iris at the
  theater), E6 Bell Tower Log (20:20 someone pushed the lantern over the bridge — crossing time, not take-down
  time; ends with "The bridge is not a place we can search; it is at least ten minutes' walk from the Theater.").
- Answer: **Nora**. Key deduction E5 + E6 + public map note "at least ten minutes' walk from the Theater to
  the Bridge" → only Nora is left. Choosing Ben or Iris loses.
- Residents: Ben (bakery), Iris (theater), Nora (garden). Two questions per visit. Nora is away until the
  huddle after the 4th trip. Her one fixed lie: home all evening. She confesses **only** when E5 and E6 are
  unlocked **and** the player challenges her (judged by meaning). The program, not the model, decides unlocks,
  the lie and the confession.
- Backstage timeline (reveal only, never given to partners): 19:50 rope seen · 20:00 cart borrowed · 20:10 Ben
  to the theater · 20:15 Nora takes the lantern down · 20:20 crosses the bridge / photo · 20:30 warehouse.
  Partners may only state times found in unlocked clues, residents' words or the public setting.

## How a game flows (decided with the author)
- Town Square is the base. **One partner at a time** goes out with the player (8 trips; returning and
  knocking are free). Other map roads are story geography only.
- At a place: the partner reads the clue, gives one short thought, then **asks the player what they think**
  (no "go here next" advice on the spot).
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
- Hold **Space** to talk (released = done), or click the mic. Not while typing in a text box.
- The page prepares up to 3 lines ahead (in order) and fetches each line's ElevenLabs voice as soon as its
  text arrives (`Speech.run`, `LOOKAHEAD`); Claude calls give up after 4 s to connect / 15 s to reply, one retry.
  Each call's latency is logged (`llm_usage.ms`). A 47 s stall on 2026-11-17 was the PC's network, not the game.
- **Nora's confession ends the game**: bring the partner back to the square → recap, reactions, the Detective
  closes the case → reveal (solved, `by_confession`). No "where next?".
- Big "N of 8 trips left" bar; with ≤3 trips left the Detective reminds the player.
- Sounds from the author in `web/sfx/`: knock (once) → door opening (once, only if the resident is home) →
  resident speaks. Background loops while the partner is out: garden at the Garden (the river loop went with the
  Bridge and Small Dock in 3.0; `game.js` `updateAmbience`). The author sets each loop's level and its level while someone speaks
  in Bot console → Background sounds (0–300%, Web Audio gain; saved in `bot_config.json` → `ambience`, pushed
  to the game page live). Don't hard-code these levels.
- Final answer: pick Nora / Ben / Iris (+ optional reason), read back, confirm, then reveal.

## Running
- Mac (author's): a LaunchAgent keeps http://localhost:8020 running; restart with `moon_game/start.sh`.
- Windows: double-click `moon_game/start_windows.bat` (needs Python 3; installs `anthropic` and `pyserial`).
  Put keys in `moon_game/.env` (copy `.env.example`) or enter them in Bot console → ⚙ API keys.
- Open http://localhost:8020 in Chrome. The 4-in-1 USB hub works on the Windows PC, not on the Mac.
- NFC card UIDs are registered in `moon_game/data/game_config.json` (committed); game saves and logs in
  `data/` are not committed.

## Testing
- `cd moon_game && python3 -m unittest discover -s tests` (79 tests: rules, new-map roads / retired cards / doors, acceptance tests A01–A11,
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
  `data/logs/<game>.jsonl` — check those after a real game. The author chose this over switching models;
  Sonnet 5.5 / Haiku 5.5 remain options only if the author asks.

## Open items
- Real-bot playtest on Windows of the latest flow (huddle with player turn, door invitation line).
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
