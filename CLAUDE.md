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
- `game/content.py` — all fixed case data (places, clues E0–E7, residents' knowledge and fixed lines,
  narration, truth, timeline). Nothing here is AI-generated at runtime.
- `game/dialogue.py` — builds the partners' trusted context and per-mode instructions; resident turns
  (`npc_turn`, structured output: topics + reply); keyword fallbacks when no model is available.
- `game/hardware.py` — ESP32 serial bridge (115200; ID?/INFO?/NFC/RING/LEVEL), 1.5 s removal grace against
  flickering PN532 reads.
- `web/` — one page with two tabs (Game, Bot console). `common.js` Speech queue (one voice at a time) and
  Recorder; `game.js` game page; `bots.html/js` bot console.
- Hardware: 4 ESP32 bots, each LSM9DS1 IMU, 24-LED NeoPixel ring, PN532 NFC reader. Firmware in `firmware/`.

## The case (content version 2.1)
- 8 places + 3 resident doors. Clues: E0 Frayed Rope (square, known at start), E1 Missing Blue Cart (bakery;
  asking Ben adds his account, stage 2), E2 Tracks on the Bridge, E3 Lantern in the Warehouse, E4 Unsigned
  Note (garden), E5 Theater Photo (20:20, Ben + Iris at the theater), E6 Bell Tower Log (20:20 someone
  pushed the lantern over the bridge — crossing time, not take-down time), E7 Crate at the Dock (red herring:
  theater props crate; boats stopped in the wind, no boat left, no sign of the lantern).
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
- Back at the square, a two-part **huddle**: the returning partner recaps; the Detective asks the player;
  the team **waits for the player** (Your-turn banner, Skip button); then the other partners react to the
  player's view and propose who goes next and where; the **Detective sums up last** with one recommendation.
  The Detective's summary is saved and shown under that trip's clue in the case file. Kickoff before the
  first trip works the same way.
- Partners get the **whole game's dialogue**, all resident statements, huddle notes and player hunches, so
  nothing is forgotten. "What do we know right now?" (recap, sum up…) → one organised recap.
- While a trip is out, questions go to the partner who is out; partners at the square don't chime in.
- Big "N of 8 trips left" bar; with ≤3 trips left the Detective reminds the player. After Nora confesses the
  narrator says once that the player can submit any time.
- Final answer: pick Nora / Ben / Iris (+ optional reason), read back, confirm, then reveal.

## Running
- Mac (author's): a LaunchAgent keeps http://localhost:8020 running; restart with `moon_game/start.sh`.
- Windows: double-click `moon_game/start_windows.bat` (needs Python 3; installs `anthropic` and `pyserial`).
  Put keys in `moon_game/.env` (copy `.env.example`) or enter them in Bot console → ⚙ API keys.
- Open http://localhost:8020 in Chrome. The 4-in-1 USB hub works on the Windows PC, not on the Mac.
- NFC card UIDs are registered in `moon_game/data/game_config.json` (committed); game saves and logs in
  `data/` are not committed.

## Testing
- `cd moon_game && python3 -m unittest discover -s tests` (59 tests: rules, acceptance tests A01–A11,
  flicker, serial bridge).
- Live check without hardware: POST `/api/sim/scan {"bot_id": "bot_2", "location": "theater"}`, play each
  script item through `/api/line`, then `/api/report_done {"move": n}`; `/api/ask`, `/api/huddle/skip`.
  The Developer panel on the game page has the same simulator.

## Syncing between the Mac and Windows (GitHub)
- The whole `Moon` folder is a git repo pushed to a **private** GitHub repo. Before working: `git pull`.
  After a piece of work: commit and `git push`, so the other computer can pull it.
- Not in git (each computer keeps its own): `moon_game/.env` (API keys), game saves and logs in
  `moon_game/data/`, the Windows zip. On a new computer, copy `.env.example` to `.env` and fill in the keys.
- `moon_game/data/game_config.json` (card UIDs, bot bindings) IS shared; if the two computers register cards
  differently, commit only the one you want.

## Windows package
`WhoStoleTheMoon_windows.zip` (not committed) = server.py, start_windows.bat, requirements, README, .env.example,
firmware, data/game_config.json + bot_config.json, web/, game/, tests/, 角色prompt/. Never include `.env`.

## Open items
- Real-bot playtest on Windows of the latest flow (huddle with player turn, door invitation line).
- A question to Iris once hung on Windows (Mac answered in 5–8 s). Now: "thinking…" indicator, 20 s Claude
  timeout with fallback lines, error toast. If it recurs, read the newest `moon_game/data/logs/*.jsonl` for
  `llm_error`.
- ElevenLabs key lacks Speech-to-Text permission (voice input uses Chrome's speech recognition instead).
- The opening is ~3 minutes of speech before the first move; shorten if playtesters find it long.
