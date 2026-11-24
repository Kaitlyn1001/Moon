# The Caretaker (bot_4) — archived 2026-11-24

The author removed the fourth partner, the Caretaker (老看守), in content version 4.1 and may add him back later.
Everything needed to restore him is here:

- `04_Caretaker_System_Prompt.md` — his formal role prompt (a copy; the original also stays in `角色prompt/`).
- `caretaker_data.json` — his entries from `game/content.py` (`BOTS`, `VOICES` character sheet, `EMOTIONS`), voice
  gender and browser pitch, the ElevenLabs voice and settings the author chose in the Bot console, his line at
  Nora's door, which clues he used to answer, and the lines about him that were taken out of the other partners'
  character sheets and role prompts.

## To add him back
1. `game/content.py`: `BOT_IDS` + "bot_4"; put back `BOTS["bot_4"]`, `VOICES["bot_4"]`, `EMOTIONS["bot_4"]`,
   `VOICE_GENDER["bot_4"] = "male"`, `NPC_LINES["en"]["nora_away_bot_4"]`; restore the "With the Caretaker: …"
   sentences at the end of the other three `VOICES`; optionally his `RESPONDER_PREFERENCE` slots; bump `CONTENT_VERSION`.
2. `game/engine.py`: `DEFAULT_CONFIG["bindings"]["esp32-4"] = "bot_4"`; reveal reactions for a wrong answer
   `["bot_2", "bot_4"]` if wanted.
3. `data/game_config.json`: `"esp32-4": "bot_4"` under `bindings`.
4. `server.py`: `DEFAULT_VOICES["bot_4"] = "nPczCjzI2devNBz1zQrb"`; then in the Bot console set his voice again
   (the author's choice is in `caretaker_data.json`).
5. `web/bots.js`: `BOTS` + "bot_4" (and "esp32-4" in the known boards list); `web/common.js`: "bot_4" in the voice
   order list and `bot_4: 0.75` pitch.
6. `角色prompt/`: put the "对老看守：…" line back into 01–03 and the bot_4 line into 00.
7. Tests: add him back where `test_rules.py` expects three partners (`test_three_partners_no_caretaker`).
8. Wording: "three partners" → "four" in the opening, setup banner and new-game dialog.

The full code of version 3.0 (with him, before the two-partners rewrite) is in `../_backup_before_two_bots_2026-11-24/`.
