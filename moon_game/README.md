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

## How the team moves (version 2.1, from 地图.png)

- The **Town Square** is the base: all four partners start there, and every place can be reached from it.
- **One partner at a time** goes out with the player: set them down at a place (uses one of 8 trips).
  While one is out, setting down another is refused ("only one partner goes with you at a time").
- At that place the partner reads the clue; at the Bakery / Theater / Garden they can also knock on the
  resident's door (free).
- Then set the partner back on the **Town Square** (free). That starts a **team huddle**: the returning
  partner recaps the trip, the other partners each give a different opinion and propose who goes next and
  where, and **the Detective sums up last** with one recommendation. The player decides.
- The other roads on the printed map are story geography only (the cart's route over the bridge).
- After the 8th trip the partner can still knock, then comes back; that last huddle leads to the final answer.
- **The player speaks in every huddle.** Part 1: the returning partner recaps, then the Detective asks the player
  what they think. The team waits ("Your turn" banner; trips are blocked) until the player says something or
  presses Skip. Part 2: the other partners react to the player's view and propose who goes next and where, and
  the Detective sums up. The kickoff huddle before the first trip works the same way.
- After reading a clue the partner gives one short thought and asks the player what they make of it (no
  "go here next" advice on the spot).
- At a resident's door: the resident greets, the partner replies, then the partner says (fixed line)
  "<player> has two quick questions for you, <resident>." — no narrator line.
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

## The case (content version 2.1 — replaces the Game Bible's case, 2026-11-10)

The case was reworked so no single clue or ordinary question gives the answer. Saves from older case
versions are discarded on load (the page says the case was updated); devices and NFC cards are kept.

**Places and clues (8 places)**

| Clue | Place | What it shows | What it can't show |
|---|---|---|---|
| E0 Frayed Rope | Town Square | the lantern was a safety risk | who moved it |
| E1 Missing Blue Cart | Bakery | first only the empty cart spot; asking Ben about the cart adds his account: someone borrowed it ~8pm, he never saw them | who borrowed it |
| E2 Tracks on the Bridge | Bridge | a cart carried something gold toward the warehouse | who pushed it |
| E3 Lantern in the Warehouse | Warehouse | where it is; laid on cloth, repair tools, lock not forced | who brought it |
| E4 Unsigned Note | Garden | "...rope isn't safe... take it down first..." — a motive direction | name, destination |
| E5 Theater Photo | Theater | time-stamped 20:20: Ben and Iris both at the theater, holding up its flat moon set | why 20:20 matters (needs E6) |
| E6 Bell Tower Log | Bell Tower | 20:20: someone wheeled the lantern over the bridge (the crossing time, not when it was taken down) | the pusher's face |
| E7 Crate at the Dock | Small Dock | red herring: an empty "THEATER PROPS" crate with old rope; after dark the boats stopped for the strong wind, no boat left, no sign of the lantern | anything about the lantern (Iris explains it: new backdrop cloth came by boat last week) |

**Times.** Public: E1 "around eight", E5 and E6 "20:20" (checked, same clock), and the map note "at least ten
minutes' walk from the Theater to the Bridge" (said in the intro, shown above the case file, in the partners'
public setting). No other clue has a clock time. Backstage timeline (reveal only, never given to partners):
19:50 Nora sees the frayed rope · 20:00 borrows the cart · 20:10 Ben goes to the theater · 20:15 Nora takes the
lantern down and leaves the square · 20:20 crosses the bridge while Ben and Iris are photographed at the theater ·
20:30 the lantern reaches the warehouse. Partners may only state times found in unlocked clues, residents' words
or the public setting. Trips are not converted into minutes.

**Key deduction:** E6 (lantern crossed the bridge at 20:20) + E5 (Ben and Iris at the theater at 20:20, at
least ten minutes' walk away) → of the three residents, only Nora is left. E0, E3, E4 explain why.

**Residents and doors** (knocking never uses a visit; a partner must stand at that place; two questions per
visit; a reader resting on the door card doesn't knock again):
- **Ben** (Bakery) — defensive. Knows he lent the cart to someone he never saw, then went to help Iris at the
  theater; the theater has a camera. Asking about the cart or last night unlocks E1's second stage.
- **Iris** (Theater) — blunt. The theater moon is a flat board; Ben helped her last night; the backstage camera
  may have photos; she and Nora both have warehouse keys (a key proves nothing by itself).
- **Nora** (Garden) — away (note on the door) until the team huddle after the 4th trip, where word comes that she is home.
  Her one fixed lie: "After eight last night I was at home the whole time." Asked if it was her: a fixed denial.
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
Nora's confession is not required.

**Kept from earlier playtests:** the player is asked their name; partners speak in story terms (no "scan the
card"); partners know every teammate's reachable places; lines are kept short.

## Who can change what

| File | Role | Changes game state? |
|---|---|---|
| `game/content.py` | Fixed case data: 8 places, 3 resident doors, square-based moves, clues E0–E7, resident knowledge and fixed lines, narrator lines, correct answer | read-only data |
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
| 3 | Bridge | 047AD710CE2A81 |
| 4 | Warehouse | 049C8914CE2A81 |
| 5 | Garden | 04CA133AD22A81 |
| 6 | Theater | 044E2959CE2A81 |
| 7 | Bell Tower | 96D67E8E |
| 8 | Small Dock (register it again: version 2.0 had dropped it) | C9A79829 |
| — | Ben's door (next to the Bakery) | 04213767D22A81 |
| — | Iris's door (next to the Theater) | 045AB532C92A81 |
| — | Nora's door (next to the Garden) | 04C2C774D52A81 |

Register the three door cards in the game page → Developer & setup → NFC cards → "Scan" next to each door.
Register sticker 8 as the Small Dock.

Routes the physical map must show: 1–2, 1–5, 1–6, 1–7, 2–3, 3–4, 3–7, 4–5.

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
