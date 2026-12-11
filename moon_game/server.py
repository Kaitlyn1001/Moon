#!/usr/bin/env python3
"""Who Stole the Moon? — local game server (Python standard library + anthropic + pyserial).

  python3 server.py            → http://localhost:8020   (game)   /bots  (bot debug page)

The rules engine (game/engine.py) is the only thing that changes game state. Bot models
(game/dialogue.py) only produce text. Hardware (game/hardware.py) and the simulator both
feed the same GameEngine.scan().
"""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.error
import uuid
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)


def load_env():
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip() and not os.environ.get(k.strip()):
                    os.environ[k.strip()] = v.strip()


load_env()

from game import content as C          # noqa: E402
from game import dialogue as D         # noqa: E402
from game.engine import GameEngine     # noqa: E402
from game.hardware import HardwareBridge, SHAKE_DEFAULTS   # noqa: E402

PORT = int(os.environ.get("PORT", "8020"))
HOST = os.environ.get("HOST", "127.0.0.1")
# Session recordings (MP3s sent by the game page) land here, on this computer, whichever device records
# (2026-12-06: one file per game, started and stopped with the game). Not in git.
REC_DIR = os.environ.get("REC_DIR") or os.path.join(os.path.dirname(ROOT), "recordings")
DATA = os.path.join(ROOT, "data")
WEB = os.path.join(ROOT, "web")
ELEVEN_MODEL = os.environ.get("ELEVEN_MODEL", "eleven_turbo_v2_5")
ARDUINO_CLI = os.environ.get("ARDUINO_CLI",
                             "/Applications/Arduino IDE.app/Contents/Resources/app/lib/backend/resources/arduino-cli")
FQBN = "esp32:esp32:adafruit_feather_esp32_v2:UploadSpeed=115200"

engine = GameEngine(DATA)

# ---------------------------------------------------------------------------- bot configuration
BOT_CONFIG_PATH = os.path.join(DATA, "bot_config.json")
DEFAULT_VOICES = {   # ElevenLabs premade voices; change them on the bot page
    "bot_1": "onwK4e9ZLuTAKqWW03F9",   # Daniel — calm
    "bot_2": "TgnhEILA8UwUqIMi20rp",   # the Reporter (author's pick, 2026-12-01)
    "bot_3": "UgBBYS2sOqTuMpoF3BR0",   # the Magician (author's pick, 2026-12-01)
    "narrator": "JBFqnCBsd6RMkjVDRZzb",  # George — host
    # Residents (ElevenLabs premade voices; change them in the Bot console)
    "ben": "TxGEqnHWrfWFTfGW5XK5",       # Josh — younger, defensive
    "iris": "XrExE9yKIg1WjnnlVkGX",      # Matilda — blunt
    "nora": "21m00Tcm4TlvDq8EnffT",      # Rachel — soft, nervous
}


# The five place lights on the npc-lights board (author, 2026-11-25): lit once that place has been searched
PLACE_LIGHT_ORDER = ["bakery", "bell_tower", "warehouse", "garden", "theater"]
PLACE_LED_PINS = [4, 5, 7, 8, 12, 13, 14, 15, 19, 20, 21, 22, 25, 26]     # the firmware's TEST_OK list
# Background sounds, one per place (2026-12-08, the author's recordings; files in web/sfx, see common.js AMB_FILE).
# The Bell Tower plays the garden loop with its own levels, plus "bell" (one ring every `every` seconds).
# river.mp3 played at the Bridge / Small Dock, which left the map in version 3.0.
# "music": the background music (web/music, common.js Music), one volume, the same while someone speaks (2026-12-12)
AMBIENT_TRACKS = ("square", "bakery", "bell_tower", "warehouse", "garden", "theater", "bell", "music")
BELL_EVERY = (30, 600, 60)     # seconds between rings: min, max, default


def default_bot_config():
    cfg = {"shared_rules": "", "conversation": {"followups": 1, "length": "short", "history": 12},
           "bots": {}, "narrator": {"voice": {"voice_id": DEFAULT_VOICES["narrator"], "stability": 0.6,
                                              "similarity_boost": 0.75, "style": 0.1, "speed": 1.0, "use_speaker_boost": True}}}
    cfg["npcs"] = {n: {"voice": {"voice_id": DEFAULT_VOICES[n], "stability": 0.45, "similarity_boost": 0.75,
                                 "style": 0.35, "speed": 1.0, "use_speaker_boost": True}} for n in C.NPC_IDS}
    # Background sounds (web/sfx/): 1.0 = the file as recorded, up to 3.0 (amplified); set in the Bot console
    cfg["ambience"] = {t: {"volume": 1.0, "under_speech": 0.4} for t in AMBIENT_TRACKS}
    cfg["ambience"]["bell"].update(under_speech=0.6, every=BELL_EVERY[2])
    cfg["ambience"]["music"] = {"volume": 0.5}
    # Shaking the partner who is speaking pauses the discussion (game/hardware.py ShakeDetector)
    cfg["shake"] = dict(SHAKE_DEFAULTS)
    # place -> GPIO on the npc-lights board; default = the author's wiring (LED 1-5, 2026-11-25)
    cfg["place_leds"] = dict(zip(PLACE_LIGHT_ORDER, [25, 4, 26, 22, 20]))
    for b in C.BOT_IDS:
        cfg["bots"][b] = {"prompt_text": None, "prompt_source": None, "muted": False, "pulse_ring": True,
                          "ring_color": C.BOTS[b]["color"],
                          "voice": {"voice_id": DEFAULT_VOICES[b], "stability": 0.5, "similarity_boost": 0.75,
                                    "style": 0.3, "speed": 1.0, "use_speaker_boost": True}}
    return cfg


def clean_voice_id(v):
    """Accepts a bare voice_id or any ElevenLabs link containing one; returns the id."""
    import re as _re
    v = str(v or "").strip()
    ids = _re.findall(r"[A-Za-z0-9]{20}", v)
    return ids[-1] if ids else v


def load_bot_config():
    cfg = default_bot_config()
    if os.path.exists(BOT_CONFIG_PATH):
        try:
            saved = json.load(open(BOT_CONFIG_PATH, encoding="utf-8"))
            cfg["shared_rules"] = saved.get("shared_rules", "")
            cfg["conversation"].update(saved.get("conversation", {}))
            cfg["narrator"]["voice"].update(saved.get("narrator", {}).get("voice", {}))
            for n in C.NPC_IDS:
                cfg["npcs"][n]["voice"].update(saved.get("npcs", {}).get(n, {}).get("voice", {}))
            saved_amb = dict(saved.get("ambience", {}))
            if "garden" in saved_amb and "bell_tower" not in saved_amb:
                saved_amb["bell_tower"] = dict(saved_amb["garden"])     # same sound: start from the garden's levels
            for t in AMBIENT_TRACKS:
                cfg["ambience"][t].update(saved_amb.get(t, {}))
            cfg["shake"].update({k: v for k, v in saved.get("shake", {}).items() if k in SHAKE_DEFAULTS})
            cfg["place_leds"].update({k: int(v) for k, v in saved.get("place_leds", {}).items() if k in PLACE_LIGHT_ORDER})
            for b in C.BOT_IDS:
                sb = saved.get("bots", {}).get(b, {})
                v = sb.pop("voice", {})
                cfg["bots"][b].update(sb)
                cfg["bots"][b]["voice"].update(v)
        except Exception:
            pass
    return cfg


bot_cfg = load_bot_config()
for _v in [bot_cfg["narrator"]["voice"]] + [bot_cfg["bots"][_b]["voice"] for _b in C.BOT_IDS]:
    _v["voice_id"] = clean_voice_id(_v["voice_id"])
cfg_lock = threading.Lock()


def save_bot_config():
    with cfg_lock:
        tmp = BOT_CONFIG_PATH + ".tmp"
        json.dump(bot_cfg, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, BOT_CONFIG_PATH)


def bot_config_view():
    out = json.loads(json.dumps(bot_cfg))
    for b in C.BOT_IDS:
        text, src, formal = D.resolve_prompt(b, bot_cfg["bots"][b])
        out["bots"][b]["prompt_label"] = src
        out["bots"][b]["prompt_formal"] = formal
        out["bots"][b]["prompt_preview"] = text[:400]
        out["bots"][b]["prompt_chars"] = len(text)
        out["bots"][b].pop("prompt_text", None)
        out["bots"][b]["meta"] = {k: C.BOTS[b][k] for k in ("zh", "en", "short_zh", "tendency_zh", "tendency_en")}
    out["default_shared_rules"] = D.DEFAULT_SHARED_RULES
    return out


# ---------------------------------------------------------------------------- server-sent events
subscribers = []
sub_lock = threading.Lock()
# The one game window allowed to play reports (all sound). "speaker": that window was set to play the sound for
# another device (the PC with the speaker while the iPad is played, 2026-12-09): it keeps the sound even when a newer
# window opens, as long as it says it's alive ("seen") every few seconds.
controller = {"id": None, "speaker": False, "seen": 0.0}
SPEAKER_STALE_S = 20


def speaker_alive():
    return bool(controller["speaker"] and controller["id"] and time.time() - controller["seen"] < SPEAKER_STALE_S)


def broadcast(event):
    data = json.dumps(event, ensure_ascii=False)
    with sub_lock:
        for q in list(subscribers):
            try:
                q.put_nowait(data)
            except queue.Full:
                pass


def hex_rgb(h):
    h = (h or "#ffffff").lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def device_for_bot(bot_id):
    for dev, b in engine.config["bindings"].items():
        if b == bot_id:
            return dev
    return None


speaking = {"bot": None, "npc": None}   # whose voice is playing on the game page (from /api/hw/speaking)
ring_dim_until = {}            # device -> time: its ring stays dimmed after a shake

# The three residents' lights: one Feather ESP32 V2 named "npc-lights" (firmware/npc_lights) with a plain LED per
# resident (Ben GPIO27 blue, Iris GPIO32 red, Nora GPIO33 yellow). While a resident speaks, the page sends the
# voice's loudness and their LED flickers with it; otherwise all three are off.
NPC_LIGHTS = "npc-lights"


# Gear menu → "All lights on" (author, 2026-12-09): every light on the table except the bots' rings (the five places
# and the three residents) stays fully on until it is turned off again; nothing in the game dims them meanwhile.
# Not saved: a restart of the server turns it off.
lights_all = {"on": False}


def npc_lights_off():
    bridge.send(NPC_LIGHTS, "NPC ALL 1" if lights_all["on"] else "NPC OFF")


def set_all_lights(on):
    lights_all["on"] = bool(on)
    update_place_lights(force=True)
    npc_lights_off()
    broadcast({"type": "lights_all", "on": lights_all["on"]})


_flash = {"until": 0.0}


def flash_place_lights(seconds=2.0):
    """The opening's first words: every place light on for two seconds, then back to what it was (author, 2026-12-09)."""
    _flash["until"] = time.time() + seconds
    bridge.send(NPC_LIGHTS, "PLACES " + "1" * len(PLACE_LIGHT_ORDER))
    threading.Timer(seconds + 0.05, lambda: update_place_lights(force=True)).start()


_places_sent = {"bits": None}


def send_place_pins():
    pins = ",".join(str(int(bot_cfg["place_leds"].get(loc, -1))) for loc in PLACE_LIGHT_ORDER)
    bridge.send(NPC_LIGHTS, f"PLACEPINS {pins}")
    _places_sent["bits"] = None                  # resend which are lit


def update_place_lights(force=False):
    """Light the place LEDs of the places searched so far (all off before a game)."""
    st = engine.state
    searched = {u.get("location") for u in st.get("unlocked", {}).values()} if st.get("phase") != "setup" else set()
    bits = "".join("1" if loc in searched else "0" for loc in PLACE_LIGHT_ORDER)
    if lights_all["on"] or time.time() < _flash["until"]:
        bits = "1" * len(PLACE_LIGHT_ORDER)
    if force or bits != _places_sent["bits"]:
        if bridge.send(NPC_LIGHTS, f"PLACES {bits}"):
            _places_sent["bits"] = bits


def npc_board_connected():
    npc_lights_off()                              # ends the power-up test loop
    send_place_pins()
    update_place_lights(force=True)


def npc_light_level(npc, level):
    if lights_all["on"]:
        return True                               # all lights on: the residents' lights stay fully lit
    return bridge.send(NPC_LIGHTS, f"NPCL {npc.upper()} {int(max(0, min(100, level)))}")


_recs = {}                 # recording id -> {"path", "bytes", "part", "gid", "t"}
_recs_lock = threading.Lock()
REC_EMPTY_BYTES = 4096     # smaller than this at Stop = nothing was recorded (an MP3 header or a few frames): deleted


def _rec_drop(rid):
    """Close an open recording and delete its file (another window covers it)."""
    r = _recs.pop(rid, None)
    if r:
        try:
            os.remove(r["path"])
        except OSError:
            pass
        engine._log("recording_dropped", file=os.path.basename(r["path"]), bytes=r["bytes"])


def rec_start(part, game_id=None, stamp=None):
    """A new MP3 in REC_DIR: moon-<date>_<time>[-<game>]-<part>.mp3 (part: mix = game sound + mic, game, mic).
    One microphone per game (2026-12-08: the iPad and the PC each made a file): while the window that plays the game
    records game sound + a mic ("mix"), no other window records a mic for that game; a "mic" recording only seconds
    old when a "mix" starts is dropped (both start together at Start)."""
    # 2026-12-09: the window that plays records two files at once, "game" and "voice" (the microphone all game),
    # with the same stamp so they pair up
    part = part if part in ("mix", "game", "mic", "voice") else "mix"
    gid = "".join(ch for ch in str(game_id or "") if ch.isalnum())[:10]
    with _recs_lock:
        if gid and part == "mic" and any(r["gid"] == gid and r["part"] == "mix" for r in _recs.values()):
            return {"ok": False, "error": "covered"}
        if gid and part == "mix":
            for rid in [k for k, r in _recs.items()
                        if r["gid"] == gid and r["part"] == "mic" and time.time() - r["t"] < 30]:
                _rec_drop(rid)
    os.makedirs(REC_DIR, exist_ok=True)
    stamp = stamp if stamp and re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", str(stamp)) else time.strftime("%Y-%m-%d_%H-%M-%S")
    base = f"moon-{stamp}" + (f"-{gid}" if gid else "") + f"-{part}"
    name, k = base + ".mp3", 2
    while os.path.exists(os.path.join(REC_DIR, name)):
        name, k = f"{base}-{k}.mp3", k + 1
    path = os.path.join(REC_DIR, name)
    open(path, "wb").close()
    rid = uuid.uuid4().hex[:12]
    with _recs_lock:
        _recs[rid] = {"path": path, "bytes": 0, "part": part, "gid": gid, "t": time.time()}
    engine._log("recording_start", file=name, part=part)
    return {"ok": True, "id": rid, "name": name, "folder": REC_DIR}


def rec_append(rid, data):
    with _recs_lock:
        r = _recs.get(rid)
        if not r:
            return {"ok": False, "error": "no_recording"}
        with open(r["path"], "ab") as f:
            f.write(data)
        r["bytes"] += len(data)
        return {"ok": True, "bytes": r["bytes"]}


def rec_stop(rid):
    with _recs_lock:
        r = _recs.pop(rid, None)
    if not r:
        return {"ok": False, "error": "no_recording"}
    name = os.path.basename(r["path"])
    if r["bytes"] < REC_EMPTY_BYTES:
        try:
            os.remove(r["path"])
        except OSError:
            pass
        engine._log("recording_empty", file=name, bytes=r["bytes"])
        return {"ok": True, "empty": True, "name": name, "bytes": r["bytes"], "folder": REC_DIR}
    engine._log("recording_stop", file=name, bytes=r["bytes"])
    return {"ok": True, "name": name, "bytes": r["bytes"], "folder": REC_DIR}


def npc_light_fade(npc, start, end, seconds=0.6):
    """Fade a resident's light (or ALL) from one level to another."""
    n = max(1, int(seconds / 0.05))
    for i in range(1, n + 1):
        if not npc_light_level(npc, start + (end - start) * i / n):
            return
        time.sleep(0.05)


def npc_light_pulse(npc):
    """The resident's light fades in and out once (~1.6 s), as the opening names them (author, 2026-12-01)."""
    steps = [i * 100 // 12 for i in range(13)] + [100] * 6 + [100 - i * 100 // 14 for i in range(1, 15)]
    for lvl in steps:
        if not npc_light_level(npc, lvl):
            return
        time.sleep(0.05)
    npc_light_level(npc, 0)


def ring_idle_all():
    """Rings are dark unless a partner is talking or was just shaken (author, 2026-11-24)."""
    for b in C.BOT_IDS:
        dev = device_for_bot(b)
        if dev and time.time() >= ring_dim_until.get(dev, 0):
            bridge.ring(dev, "OFF")


def on_engine_event(ev):
    broadcast(ev)
    if ev.get("type") == "state":
        update_place_lights()


engine.listeners.append(on_engine_event)


def on_hw_event(ev):
    broadcast(ev)
    if ev.get("event") == "connected":
        if ev.get("device_id") == NPC_LIGHTS:
            threading.Timer(0.5, npc_board_connected).start()     # test loop off, place pins, place lights
        else:
            threading.Timer(1.5, ring_idle_all).start()
    if ev.get("event") == "shake":
        handle_shake(engine.config["bindings"].get(ev.get("device_id")), "hardware")


SHAKE_FLASH_S = 1.2


def flash_rings(bots):
    """A shake that counted: those partners' rings spin once in their colour, then go dark again."""
    for b in bots:
        dev = device_for_bot(b)
        if dev:
            c = hex_rgb(bot_cfg["bots"][b]["ring_color"])
            ring_dim_until[dev] = time.time() + SHAKE_FLASH_S
            bridge.ring(dev, "SOLID", c)
            bridge.send(dev, f"RING SPIN {c[0]} {c[1]} {c[2]} 255 210 80")
    threading.Timer(SHAKE_FLASH_S + 0.05, ring_idle_all).start()


def handle_shake(bot_id, source):
    """Shaking wakes a partner (author, 2026-11-24; it no longer interrupts). A partner out investigating: the
    player goes back to it (engine.focus). A partner at the square: everyone at the square wakes up and asks the
    player what happened (engine.wake_square). Shaking the partner the player is already with does nothing."""
    if not bot_id:
        return {"ok": False, "status": "unknown_bot"}
    if engine.state["bots"][bot_id]["location"] == C.HUB:
        r = engine.wake_square(bot_id, source)
        woke = engine.at_square() if r.get("ok") else []
    else:
        r = engine.focus(bot_id, source)
        woke = [bot_id] if r.get("ok") else []
    engine._log("shake", bot=bot_id, source=source, status=r.get("status"))
    broadcast({"type": "shake", "bot_id": bot_id, "acted": bool(woke), "status": r.get("status")})
    if woke:
        flash_rings(woke)
    return r


bridge = HardwareBridge(engine, on_hw_event, shake_params=lambda: bot_cfg["shake"])

# ---------------------------------------------------------------------------- TTS
# Offline speech recognition (Vosk) — the page's built-in recognition (Chrome/Edge online services) and
# ElevenLabs (key without Speech-to-Text) both failed on the Windows PC. Set up with `python setup_voice.py`.
VOSK_DIR = os.path.join(ROOT, "models", "vosk-model-small-en-us-0.15")
_vosk = {"model": None, "error": None}
_vosk_lock = threading.Lock()


def stt_local_available():
    if not os.path.isdir(VOSK_DIR):
        return False
    try:
        import vosk  # noqa: F401
        return True
    except Exception:
        return False


def _vosk_model_path():
    """Vosk can't open a folder whose path has non-ASCII characters on Windows ("Failed to create a
    model"; the game lives under D:\\文档sims\\...). Then a one-time copy in an ASCII-only folder is used."""
    if VOSK_DIR.isascii():
        return VOSK_DIR
    import shutil
    import tempfile
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("PUBLIC"), tempfile.gettempdir()):
        if base and base.isascii():
            alt = os.path.join(base, "WhoStoleTheMoon", os.path.basename(VOSK_DIR))
            if not os.path.isdir(alt):
                shutil.copytree(VOSK_DIR, alt)
            return alt
    return VOSK_DIR


def stt_local(wav):
    """16-bit mono WAV → text with Vosk, on this computer. Returns (text, None) or (None, reason)."""
    import io
    import wave
    try:
        import vosk
        with _vosk_lock:
            if _vosk["model"] is None:
                vosk.SetLogLevel(-1)
                _vosk["model"] = vosk.Model(_vosk_model_path())
        wf = wave.open(io.BytesIO(wav))
        rec = vosk.KaldiRecognizer(_vosk["model"], wf.getframerate())
        parts = []
        while True:
            data = wf.readframes(4000)
            if not data:
                break
            if rec.AcceptWaveform(data):
                parts.append(json.loads(rec.Result()).get("text", ""))
        parts.append(json.loads(rec.FinalResult()).get("text", ""))
        return " ".join(p for p in parts if p).strip(), None
    except Exception as e:
        return None, f"local speech recognition failed: {e}"


def stt(audio, content_type):
    """Recorded speech → text: on this computer (Vosk) when set up, else ElevenLabs Scribe.
    Returns (text, None) or (None, reason)."""
    if "wav" in content_type and stt_local_available():
        text, err = stt_local(audio)
        if text is not None:
            return text, None
        engine._log("stt_error", error=err)
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        return None, "no_key"
    if len(audio) < 1000:
        return None, "too_short"
    import uuid as _uuid
    ext = "mp4" if "mp4" in content_type else "ogg" if "ogg" in content_type else "wav" if "wav" in content_type else "webm"
    bnd = _uuid.uuid4().hex
    body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"model_id\"\r\n\r\nscribe_v1\r\n"
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"language_code\"\r\n\r\neng\r\n"
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"tag_audio_events\"\r\n\r\nfalse\r\n"
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"speech.{ext}\"\r\n"
            f"Content-Type: {content_type.split(';')[0]}\r\n\r\n").encode() + audio + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request("https://api.elevenlabs.io/v1/speech-to-text", data=body, method="POST",
                                 headers={"xi-api-key": key, "Content-Type": f"multipart/form-data; boundary={bnd}"})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return (json.loads(r.read()).get("text") or "").strip(), None
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        return None, ("missing_permission" if "speech_to_text" in detail else f"HTTP {e.code}: {detail}")
    except Exception as e:
        return None, str(e)


def tts(speaker, text):
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        return None, "No ElevenLabs API key is set, so the browser's own voice is used instead. Add the key under ⚙ API keys."
    if speaker == "narrator":
        v = bot_cfg["narrator"]["voice"]
    elif speaker in C.NPCS:
        v = bot_cfg["npcs"][speaker]["voice"]
    else:
        v = bot_cfg["bots"][speaker]["voice"]
    body = {"text": text, "model_id": ELEVEN_MODEL,
            "voice_settings": {"stability": v["stability"], "similarity_boost": v["similarity_boost"],
                               "style": v["style"], "use_speaker_boost": v["use_speaker_boost"], "speed": v["speed"]}}
    if engine.lang == "zh" and "v2_5" in ELEVEN_MODEL:
        body["language_code"] = "zh"
    err = None
    # A dropped connection is retried: falling back to a browser voice gives the speaker the wrong
    # voice (Windows playtest: the Detective spoke in a woman's voice).
    for attempt in range(3):
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{v['voice_id']}?output_format=mp3_44100_128",
            data=json.dumps(body).encode(), method="POST",
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read(), None
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            err = f"ElevenLabs refused voice {v['voice_id']} (HTTP {e.code}): {detail}"
            if e.code < 500 and e.code != 429:
                break
        except Exception as e:
            err = str(e)
        time.sleep(0.6 * (attempt + 1))
    engine._log("tts_error", speaker=speaker, error=(err or "")[:200])
    return None, err


# ---------------------------------------------------------------------------- firmware flashing
flash_status = {"running": False, "log": "", "ok": None}


def flash_board(port, board_num):
    flash_status.update(running=True, log="", ok=None)
    bridge.pause_for_flash(True)
    try:
        sketch = os.path.join(ROOT, "firmware", "moon_bot")
        build = os.path.join(ROOT, "build", f"esp32-{board_num}")
        cmd = [ARDUINO_CLI, "compile", "--upload", "-p", port, "--fqbn", FQBN, "--build-path", build,
               "--build-property", f"compiler.cpp.extra_flags=-DBOARD_NUM={board_num} -DPIXEL_COUNT=24", sketch]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        flash_status["log"] = (p.stdout + p.stderr)[-4000:]
        flash_status["ok"] = p.returncode == 0
    except Exception as e:
        flash_status["log"] = str(e)
        flash_status["ok"] = False
    finally:
        bridge.pause_for_flash(False)
        flash_status["running"] = False


# ---------------------------------------------------------------------------- scripts & lines
def conv():
    return bot_cfg["conversation"]


def log_usage(who, mode, res):
    """Tokens and approximate cost of one Claude call → the session log (data/logs/<game>.jsonl)."""
    if res.get("usage"):
        engine._log("llm_usage", who=who, mode=mode, **res["usage"])


def ask_at_door(text):
    """The player speaks while a resident's door is open. Questions go to the resident (two per
    visit); talking to the partner beside them, or asking that partner to ask, uses none."""
    e = engine
    partner = e.state["visit"]["bot_id"]
    if not e.state["visit"].get("choice"):
        # The partner just asked: both yourself, one each, or shall I ask both?
        choice = D.visit_choice(text)
        if choice:
            e.add_line("player", text, kind="player")
            return e.set_visit_choice(choice)
        if not e.state["visit"].get("knocked", True):
            # Not knocked yet and that wasn't an answer: the partner asks once more (then the player asks both)
            e.add_line("player", text, kind="player")
            return e.door_not_a_choice()
    if D.delegates_question(text):
        return partner_asks(text)
    named = D.addressed_partner_at_start(text)
    if named:
        return make_ask_script(text, named)
    e.add_line("player", text, kind="player")
    turn = D.npc_turn(e, text)
    if turn.get("error"):
        e._log("llm_error", npc=e.state["visit"]["npc"], error=turn["error"])
    log_usage(e.state["visit"]["npc"], "npc", turn)
    if turn.get("directed_at") == "partner":
        # Claude judged it was meant for the partner, not the resident
        if "ask" in text.lower() or "问" in text:
            return partner_asks(text, recorded=True)
        return make_ask_script(text, partner, record=False)
    return e.npc_answer(turn["topics"], turn["reply"], question=text)


def partner_asks(text, recorded=False):
    """The player asked the partner at the door to put a question to the resident: the partner asks
    one (Claude), the resident answers it. It counts as one of the visit's questions."""
    e = engine
    v = e.state["visit"]
    if not recorded:
        e.add_line("player", text, kind="player")
    q = D.generate_line(e, bot_cfg["bots"], bot_cfg.get("shared_rules"), v["bot_id"], "visit_partner_ask",
                        player_question=text)
    if q.get("error"):
        e._log("llm_error", bot=v["bot_id"], error=q["error"])
    log_usage(v["bot_id"], "visit_partner_ask", q)
    turn = D.npc_turn(e, q["text"], asked_by_partner=True)
    if turn.get("error"):
        e._log("llm_error", npc=v["npc"], error=turn["error"])
    log_usage(v["npc"], "npc", turn)
    return e.npc_answer(turn["topics"], turn["reply"], partner_question=q["text"], question=q["text"])


def make_ask_script(text, bot_id=None, record=True):
    st = engine.state
    phase = st["phase"]
    lang = engine.lang
    engine.interrupt()
    if record:
        engine.add_line("player", text, kind="player")
    if D.HYPOTHESIS_RE.search(text):
        engine.record_hypothesis(text)
    if D.SUBMIT_RE.search(text):
        return {"suggest_submit": True}
    if phase in ("reveal", "ended"):
        msg = "这一局已经揭晓。可以查看结果，或重新开始一局。" if lang == "zh" else "This game has been revealed. Review the result or start a new game."
        return {"script": {"id": engine.new_script(), "purpose": "ask",
                           "items": [{"speaker": "narrator", "kind": "fixed", "text": msg}]}}
    away = engine.away_bot()
    # On a trip, only the partner out with the player talks: the others are elsewhere and
    # can't hear (playtest: the Detective answered from the square while the Reporter was out).
    # At the square, only the partners standing there can answer: one out at a place (e.g. resting at the Garden)
    # can't hear, even when the player names it ("the Detective is resting at the Garden" made the Detective
    # answer from the Garden, 2026-12-08)
    here = [b for b in C.BOT_IDS if st["bots"].get(b, {}).get("location") == "square"] or list(C.BOT_IDS)
    if away:
        leader = away
    else:
        named = D.detect_addressed_bot(text)
        leader = next((b for b in (named, bot_id if bot_id in C.BOTS else None, st["selected_bot_id"]) if b in here),
                      C.DISCUSSION_LEADER if C.DISCUSSION_LEADER in here else here[0])
    mode = "final_discussion" if phase in ("final_discussion", "answer_confirmation") else "answer"
    decided = (mode == "answer" and "?" not in text and re.search(C.DECISION_RE, text, re.I)
               and not st.get("visit") and not st.get("huddle_wait"))
    if decided:
        mode = "ack"                  # "let's go to the Garden" -> "Okay, let's go!" and nothing more
    recap = bool(D.RECAP_RE.search(text))
    if recap:
        # "What do we know right now?" — one partner gives the whole organised picture
        mode = "recap"
        if not (D.detect_addressed_bot(text) or bot_id in C.BOTS or away) and C.DISCUSSION_LEADER in here:
            leader = C.DISCUSSION_LEADER
    items = [{"speaker": leader, "kind": "llm", "mode": mode, "player_question": text}]
    # One partner answers properly; the others only add a quick aside (playtest: everyone answered in full).
    # Only partners at the square with the player chime in.
    n = 0 if (away or recap or decided) else int(conv().get("followups", 0))
    others = [b for b in C.BOT_IDS if b != leader and b in here and not bot_cfg["bots"][b].get("muted")]
    start = len(st["transcript"]) % max(1, len(others))
    for i in range(min(n, len(others))):
        items.append({"speaker": others[(start + i) % len(others)], "kind": "llm", "mode": "chime"})
    items = [it for it in items if not bot_cfg["bots"].get(it["speaker"], {}).get("muted")] or items[:1]
    return {"script": {"id": engine.new_script(), "purpose": "ask", "items": items, "leader": leader}}


def produce_line(script_id, item):
    speaker = item.get("speaker")
    idx = item.get("_i")                      # the line's place in its script (the page sends it)
    if item.get("kind") == "fixed":
        text = D.spoken_times(item.get("text", ""))     # "20:30" is said "half past eight" (2026-12-09)
        recorded = engine.add_line(speaker, text, script_id=script_id, idx=idx)
        return {"text": text, "source": "fixed", "recorded": recorded}
    if speaker not in C.BOTS:
        return {"error": "bad speaker"}
    mode = item.get("mode") or "answer"
    if mode not in D.MAX_SENTENCES:
        mode = "answer"
    with engine.lock:
        if script_id != engine.state["current_script_id"]:
            return {"cancelled": True}
    res = D.generate_line(engine, bot_cfg["bots"], bot_cfg.get("shared_rules"), speaker, mode,
                          player_question=item.get("player_question"), evidence_id=item.get("evidence_id"),
                          repeat=bool(item.get("repeat")), length=conv().get("length", "short"),
                          history_lines=int(conv().get("history", 12)), target=item.get("target"))
    res["text"] = D.spoken_times(res.get("text") or "")
    recorded = engine.add_line(speaker, res["text"], script_id=script_id, idx=idx)
    if not recorded:
        return {"cancelled": True}
    if mode == "huddle_summary" and res.get("text"):
        engine.record_huddle(item.get("huddle"), res["text"], script_id=script_id)
    if res.get("error"):
        engine._log("llm_error", bot=speaker, error=res["error"])
    log_usage(speaker, mode, res)
    return {**res, "recorded": True}


# ---------------------------------------------------------------------------- HTTP
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".mp3": "audio/mpeg",
                ".wav": "audio/wav", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    # ---- GET
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path in ("/bots", "/bots.html"):
            return self._static("bots.html")
        if path in ("/ca", "/ca.cer"):
            # The game's own certificate authority, for the iPad to install and trust once (https → microphone)
            import https_cert
            self.send_response(200)
            body = https_cert.ca_der()
            self.send_header("Content-Type", "application/x-x509-ca-cert")
            self.send_header("Content-Disposition", 'attachment; filename="WhoStoleTheMoon-CA.cer"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/mictest", "/mictest.html"):
            # Microphone test (2026-12-12): each microphone's live level, opened raw and with voice processing
            return self._static("mictest.html")
        if path == "/ipad":
            return self._send(200, ipad_page(), "text/html; charset=utf-8")
        if path.startswith("/web/"):
            return self._static(path[5:])
        if path == "/api/state":
            return self._send(200, engine.public_state())
        if path == "/api/events":
            return self._sse()
        if path == "/api/content":
            lang = engine.lang
            return self._send(200, {
                "locations": {k: {"name": v[lang], "zh": v["zh"], "en": v["en"], "pos": C.MAP_POS[k]} for k, v in C.LOCATIONS.items()},
                "edges": C.MAP_EDGES, "bots": {b: {"name": C.bot_name(b, lang), "zh": C.BOTS[b]["zh"], "en": C.BOTS[b]["en"],
                                               "color": bot_cfg["bots"][b]["ring_color"],
                                               "role": C.BOTS[b]["tendency_en" if lang == "en" else "tendency_zh"]} for b in C.BOT_IDS},
                "evidence_places": {e: C.EVIDENCE[e]["location"] for e in C.EVIDENCE_IDS},
                "who": {k: v[0 if lang == "zh" else 1] for k, v in C.WHO_OPTIONS.items()},
                "npcs": {n: {"name": C.NPCS[n]["en"], "role": C.NPCS[n]["role_en"], "color": C.NPCS[n]["color"],
                             "location": C.NPCS[n]["location"], "door": C.NPCS[n]["door"]} for n in C.NPC_IDS},
                "doors": {d: C.loc_name(d, "en") for d in C.DOORS},
                "voice_gender": C.VOICE_GENDER,
                "evidence_ids": C.EVIDENCE_IDS, "card_ids": C.CARD_IDS_ALL, "timeline_slots": C.TIMELINE_SLOTS, "places_total": len(C.LOCATION_IDS) - 1, "max_out": C.MAX_OUT,"multi_card": C.MULTI_CARD,
                "content_version": C.CONTENT_VERSION})
        if path == "/api/settings":
            return self._send(200, self._settings())
        if path == "/api/botconfig":
            return self._send(200, bot_config_view())
        if path == "/api/hw/status":
            return self._send(200, {"available": bridge.available, "boards": bridge.status(),
                                    "bindings": engine.config["bindings"], "flash": flash_status,
                                    "lights_all": lights_all["on"]})
        if path == "/api/log":
            return self._send(200, {"events": engine.state["events"][-120:]})
        return self._send(404, {"error": "not found"})

    def _static(self, name):
        p = os.path.normpath(os.path.join(WEB, name))
        if not p.startswith(WEB) or not os.path.isfile(p):
            return self._send(404, {"error": "not found"})
        ext = os.path.splitext(p)[1]
        self._send(200, open(p, "rb").read(), STATIC_TYPES.get(ext, "application/octet-stream"))

    def _settings(self):
        return {"bindings": engine.config["bindings"], "nfc_registry": engine.config["nfc_registry"],
                "register_target": engine.register_target,
                "keys": {"anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
                         "elevenlabs": bool(os.environ.get("ELEVENLABS_API_KEY"))},
                "model": D.MODEL, "effort": D.EFFORT, "eleven_model": ELEVEN_MODEL,
                "stt_local": stt_local_available(),
                "hardware_available": bridge.available}

    def _sse(self):
        q = queue.Queue(maxsize=200)
        with sub_lock:
            subscribers.append(q)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(b": hi\n\n")
            self.wfile.flush()
            while True:
                try:
                    data = q.get(timeout=15)
                    self.wfile.write(f"data: {data}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except Exception:
            pass
        finally:
            with sub_lock:
                if q in subscribers:
                    subscribers.remove(q)

    # ---- POST
    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/rec/chunk":
            # Raw MP3 bytes for an open recording, appended in order (the page sends them every ~1.5 s)
            from urllib.parse import parse_qs
            rid = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
            n = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(n) if n else b""
            return self._send(200, rec_append(rid, data))
        if path == "/api/stt":
            # Raw recorded audio from the page (any browser) → ElevenLabs speech-to-text
            n = int(self.headers.get("Content-Length") or 0)
            audio = self.rfile.read(n) if n else b""
            text, err = stt(audio, self.headers.get("Content-Type") or "audio/webm")
            # One line per voice request, to see where voice input stops (2026-12-08: the iPad "didn't react")
            engine._log("stt_request", bytes=len(audio), words=len((text or "").split()), error=err,
                        client=self.client_address[0])
            return self._send(200 if text is not None else 503, {"text": text} if text is not None else {"error": err})
        b = self._json()
        try:
            r = self._route(path, b)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._send(500, {"error": str(e)})
        if isinstance(r, tuple):
            return self._send(*r)
        if r is None:
            return self._send(404, {"error": "unknown endpoint"})
        return self._send(200, r)

    def _route(self, path, b):
        e = engine
        # --- game flow
        if path == "/api/game/new":
            r = e.new_game(b.get("lang"))
            ring_idle_all()
            npc_lights_off()
            return r
        if path == "/api/game/start":
            return e.start_introduction()
        if path == "/api/game/cheat_all":
            # Developer cheat (gear menu): every clue found, all partners at the square, the final accusation next
            return e.cheat_all_clues()
        if path == "/api/game/practice_skip":
            return e.skip_practice()
        if path == "/api/game/intro_done":
            return e.finish_introduction()
        if path == "/api/game/restored_ok":
            return e.confirm_restored()
        if path == "/api/game/pause":
            return e.set_paused(b.get("paused", True))
        if path == "/api/game/language":
            return e.set_language(b.get("lang"))
        if path == "/api/select":
            return e.select_bot(b.get("bot_id"))
        # --- scans (simulator → same engine.scan as hardware)
        if path == "/api/sim/scan":
            bot = b.get("bot_id")
            dev = b.get("device_id") or f"sim:{bot}"
            uid = b.get("uid") or ("SIM:" + (b.get("location") or "").upper())
            r = e.scan(dev, uid, "simulator")
            if not b.get("hold"):
                e.tag_removed(dev)
            return r
        if path == "/api/focus":
            # "Go back to them" on screen — the same as shaking that partner on the table. The script reaches the
            # game window as a "focus" event (played there, not from this reply).
            bid = b.get("bot_id") if b.get("bot_id") in C.BOTS else None
            r = handle_shake(bid, "screen") if bid else {"ok": False}
            return {k: v for k, v in r.items() if k != "script"}
        if path == "/api/sim/shake":
            # Developer panel: the same as shaking that bot on the table (the reply keeps the script for test
            # scripts; the page plays the "focus" event instead)
            return handle_shake(b.get("bot_id") if b.get("bot_id") in C.BOTS else None, "simulator")
        if path == "/api/discussion/pause":
            # The page paused at line `from` of a script: lines prepared ahead but never played are dropped
            e.interrupt()
            return e.drop_unspoken(b.get("script_id"), int(b.get("from") or 0))
        if path == "/api/discussion/continue":
            # "Continue discussion" after a pause: the partners who hadn't spoken yet in the interrupted
            # script carry on, with lines generated afresh (the interrupted line is never replayed)
            items = []
            for it in (b.get("items") or [])[:20]:
                sp, kind = it.get("speaker"), it.get("kind")
                if kind == "sfx" or (sp != "narrator" and sp not in C.BOTS and sp not in C.NPCS):
                    continue
                if kind == "llm" and (sp not in C.BOTS or it.get("mode") not in D.MAX_SENTENCES):
                    continue
                if kind not in ("llm", "fixed"):
                    continue
                items.append({k: it[k] for k in ("speaker", "kind", "mode", "text", "player_question", "target",
                                                   "evidence_id", "huddle") if k in it})
            if not items:
                return {"ok": False, "error": "nothing_left"}
            engine._log("discussion_continued", items=len(items))
            return {"ok": True, "script": {"id": engine.new_script(), "purpose": b.get("purpose") or "ask",
                                           "move": b.get("move"), "items": items}}
        if path == "/api/sim/lift":
            return e.tag_removed(b.get("device_id") or f"sim:{b.get('bot_id')}")
        if path == "/api/sim/simultaneous":
            res = []
            barrier = threading.Barrier(2)

            def go(x):
                barrier.wait()
                dev = f"sim:{x['bot_id']}"
                res.append(e.scan(dev, "SIM:" + x["location"].upper(), "simulator"))
                e.tag_removed(dev)
            ts = [threading.Thread(target=go, args=(x,)) for x in (b["a"], b["b"])]
            [t.start() for t in ts]
            [t.join() for t in ts]
            return {"results": res}
        if path == "/api/confirm":
            return e.confirm_repeat(b.get("pending_id"), bool(b.get("accept")))
        if path == "/api/claim":
            # The window that plays audio and reports "done". Only one at a time: the latest to claim.
            cid = b.get("client_id")
            if b.get("release"):
                # "Stop playing the sound here": nobody plays until another window claims (the others do at once)
                if controller["id"] == cid:
                    controller.update(id=None, speaker=False)
            elif b.get("speaker"):
                controller.update(id=cid, speaker=True, seen=time.time())
            elif speaker_alive() and controller["id"] != cid and not b.get("force"):
                # The computer with the speaker keeps the sound; this window (the iPad) becomes the remote
                return {"ok": True, "controller": controller["id"], "speaker": True}
            else:
                controller.update(id=cid, speaker=False)
            broadcast({"type": "controller", "id": controller["id"], "speaker": controller["speaker"]})
            return {"ok": True, "controller": controller["id"], "speaker": controller["speaker"]}
        if path == "/api/remote/alive":
            if controller["id"] and controller["id"] == b.get("client_id"):
                controller["seen"] = time.time()
                return {"ok": True}
            return {"ok": False}
        if path == "/api/remote/play":
            # The iPad asks the speaker window to play something (a script, a line, stop talking…)
            if not speaker_alive():
                return {"ok": False, "no_speaker": True}
            broadcast({"type": "remote_play", "kind": str(b.get("kind") or ""), "data": b.get("data")})
            return {"ok": True}
        if path == "/api/remote/show":
            # The speaker window tells the iPad what it is showing / playing (lines, pictures, who is talking)
            broadcast({"type": "remote_show", "kind": str(b.get("kind") or ""), "data": b.get("data")})
            return {"ok": True}
        if path == "/api/report_done":
            if controller["id"] and b.get("client_id") != controller["id"]:
                return {"ok": False, "ignored": "not the game window", "narration": []}
            return e.report_done(int(b.get("move") or 0))
        if path == "/api/interrupt":
            return e.interrupt()
        if path == "/api/client_log":
            # Small diagnostics from a game page (e.g. which Space key events an iPad keyboard sends).
            ev = str(b.get("event") or "")[:40]
            info = {k: (str(v)[:80] if not isinstance(v, (int, float, bool)) else v)
                    for k, v in list((b.get("info") or {}).items())[:12] if k not in ("t", "kind", "client")}
            e._log("client_" + ev, client=self.client_address[0], **info)
            return {"ok": True}
        if path == "/api/replay":
            r = e.replay_info(b.get("bot_id"))
            if not r["ok"]:
                return r
            ev = r["evidence"]
            sid = e.new_script()
            return {"ok": True, "script": {"id": sid, "purpose": "replay", "items": [
                {"speaker": "narrator", "kind": "fixed", "text": f"{ev['location_name']}: {ev['title']}"},
                {"speaker": r["bot_id"], "kind": "fixed", "text": ev["say"]}]}}
        # --- dialogue
        if path == "/api/ask":
            text = (b.get("text") or "").strip()
            if not text:
                return 400, {"error": "empty"}
            if e.state.get("phase") == "nora_decision":
                e.add_line("player", text, kind="player")
                choice = D.parse_belief(text)
                if choice is None:
                    return {"ok": True, "script": {"id": e.new_script(), "purpose": "ask", "items": [
                        {"speaker": "narrator", "kind": "fixed", "text": C.NARRATION["en"]["decide_again"]}]}}
                out = e.decide(choice)
                return {**out, "purpose_reveal": True}
            if e.state.get("visit"):
                return ask_at_door(text)
            hw = e.state.get("huddle_wait") or {}
            if hw.get("kickoff") and hw.get("stage", 1) == 1 and D.RULES_QUESTION_RE.search(text):
                # "How do I move?" before the first trip: the Detective explains, the team keeps waiting
                return make_ask_script(text, C.DISCUSSION_LEADER)
            if (e.state.get("huddle_wait") and e.state["phase"] == "investigation" and not D.SUBMIT_RE.search(text)
                    and not D.RECAP_RE.search(text)):
                # The team asked the player what they think: their answer goes into the huddle
                e.add_line("player", text, kind="player")
                if D.HYPOTHESIS_RE.search(text):
                    e.record_hypothesis(text)
                return e.continue_huddle(text)
            if e.state.get("awaiting_name"):
                # The player is answering "what should the team call you?"
                e.add_line("player", text, kind="player")
                return e.set_player_name(D.extract_name(text))
            return make_ask_script(text, b.get("bot_id"))
        if path == "/api/huddle/skip":
            return e.continue_huddle(None)
        if path == "/api/visit/choice":
            return e.set_visit_choice(b.get("choice"))
        if path == "/api/visit/partner_ask":
            # The partner's turn at the door (the player chose "one each" or "you ask both")
            if not e.state.get("visit") or not e.state["visit"].get("knocked", True):
                return {"ok": False}
            return partner_asks("", recorded=True)
        if path == "/api/visit/leave":
            return e.leave_visit()
        if path == "/api/game/name":
            # Typed into the name box, or "Skip" (empty name)
            return e.set_player_name((b.get("name") or "").strip())
        if path == "/api/line":
            return produce_line(b.get("script_id"), b.get("item") or {})
        if path == "/api/tts":
            speaker = b.get("speaker")
            if speaker != "narrator" and speaker not in C.BOTS and speaker not in C.NPCS:
                return 400, {"error": "bad speaker"}
            audio, err = tts(speaker, b.get("text", "")[:1200])
            if audio is None:
                return 503, {"error": err}
            return 200, audio, "audio/mpeg"
        # --- final answer
        if path == "/api/answer/open":
            return e.open_answer()
        if path == "/api/answer/cancel":
            return e.cancel_answer()
        if path == "/api/answer/parse":
            text = (b.get("text") or "").strip()
            e.add_line("player", text, kind="player")
            r = D.parse_answer(e, text)
            d = r["draft"]
            unclear = ["who"] if d.get("who") not in C.WHO_OPTIONS else []
            msg = e.N("need_clarify") if unclear else e.readback(d)
            e.add_line("narrator", msg)
            return {"ok": True, "draft": d, "unclear": unclear, "message": msg, "source": r["source"]}
        if path == "/api/answer/readback":
            clean, errors = e.validate_answer(b.get("answer") or {})
            return {"ok": not errors, "fields": errors, "message": e.readback(clean)}
        if path == "/api/answer/submit":
            return e.submit_answer(b.get("answer") or {}, bool(b.get("confirmed")))
        if path == "/api/timeline/place":
            return e.place_card(b.get("card"), b.get("slot"))
        if path == "/api/answer/decide":
            return e.decide(bool(b.get("believe")))
        if path == "/api/reveal_done":
            return e.finish_reveal()
        # --- settings
        if path == "/api/settings/binding":
            return e.set_binding(b.get("device_id"), b.get("bot_id"))
        if path == "/api/settings/register":
            return e.start_registration(b.get("location"))
        if path == "/api/settings/register_uid":
            return e.register_uid(b.get("uid", ""), b.get("location"))
        if path == "/api/settings/unregister":
            return e.clear_registration(b.get("location"), b.get("uid"))
        if path == "/api/settings/keys":
            return self._save_keys(b)
        # --- bot config
        if path == "/api/botconfig":
            with cfg_lock:
                if "shared_rules" in b:
                    bot_cfg["shared_rules"] = str(b["shared_rules"])[:8000]
                if "conversation" in b:
                    bot_cfg["conversation"].update({k: v for k, v in b["conversation"].items() if k in ("followups", "length", "history")})
                for n, nv in (b.get("npc_voices") or {}).items():
                    if n in C.NPCS:
                        nv = dict(nv)
                        if "voice_id" in nv:
                            nv["voice_id"] = clean_voice_id(nv["voice_id"])
                        bot_cfg["npcs"][n]["voice"].update(nv)
                limits = {"gyro": (30.0, 800.0), "reversals": (1, 6), "window": (0.3, 4.0), "cooldown": (0.0, 10.0)}
                for k, v in (b.get("shake") or {}).items():
                    if k == "enabled":
                        bot_cfg["shake"]["enabled"] = bool(v)
                    elif k in limits:
                        lo, hi = limits[k]
                        bot_cfg["shake"][k] = round(max(lo, min(hi, float(v))), 2)
                for loc, pin in (b.get("place_leds") or {}).items():
                    if loc in PLACE_LIGHT_ORDER:
                        pin = int(pin)
                        bot_cfg["place_leds"][loc] = pin if pin in PLACE_LED_PINS else -1
                for t, patch in (b.get("ambience") or {}).items():
                    if t in AMBIENT_TRACKS:
                        for k in ("volume", "under_speech"):
                            if k in patch:
                                bot_cfg["ambience"][t][k] = round(max(0.0, min(3.0, float(patch[k]))), 2)
                        if t == "bell" and "every" in patch:
                            bot_cfg["ambience"]["bell"]["every"] = int(max(BELL_EVERY[0], min(BELL_EVERY[1], float(patch["every"]))))
                if "narrator_voice" in b:
                    nv = dict(b["narrator_voice"])
                    if "voice_id" in nv:
                        nv["voice_id"] = clean_voice_id(nv["voice_id"])
                    bot_cfg["narrator"]["voice"].update(nv)
                for bid, patch in (b.get("bots") or {}).items():
                    if bid in C.BOTS:
                        v = patch.pop("voice", None)
                        for k in ("muted", "pulse_ring", "ring_color"):
                            if k in patch:
                                bot_cfg["bots"][bid][k] = patch[k]
                        if v:
                            if "voice_id" in v:
                                v["voice_id"] = clean_voice_id(v["voice_id"])
                            bot_cfg["bots"][bid]["voice"].update(v)
            save_bot_config()
            ring_idle_all()
            if "ambience" in b:
                broadcast({"type": "ambience", "ambience": bot_cfg["ambience"]})   # the game page applies it at once
            if "place_leds" in b:
                send_place_pins()
                update_place_lights(force=True)
            return bot_config_view()
        if path == "/api/botconfig/prompt":
            bid = b.get("bot_id")
            if bid not in C.BOTS:
                return 400, {"error": "bad bot"}
            if b.get("reset"):
                bot_cfg["bots"][bid]["prompt_text"] = None
                bot_cfg["bots"][bid]["prompt_source"] = None
            else:
                text = (b.get("text") or "").strip()
                if not text:
                    return 400, {"error": "empty prompt"}
                bot_cfg["bots"][bid]["prompt_text"] = text[:60000]
                bot_cfg["bots"][bid]["prompt_source"] = (b.get("source") or "pasted")[:120]
            save_bot_config()
            return bot_config_view()
        if path == "/api/bot/test_line":
            # Debug page: one line from this bot about the current game, not recorded as game dialogue
            bid = b.get("bot_id")
            if bid not in C.BOTS:
                return 400, {"error": "bad bot"}
            return D.generate_line(e, bot_cfg["bots"], bot_cfg.get("shared_rules"), bid, b.get("mode") or "answer",
                                   player_question=b.get("text") or None, length=conv().get("length", "short"))
        # --- hardware
        if path == "/api/hw/led":
            return {"ok": bridge.send(b.get("device_id"), "LED ON" if b.get("on") else "LED OFF")}
        if path == "/api/hw/ring":
            dev = b.get("device_id")
            mode = (b.get("mode") or "SOLID").upper()
            ok = bridge.ring(dev, mode, hex_rgb(b.get("color")))
            if b.get("restore_after"):
                threading.Timer(float(b["restore_after"]), ring_idle_all).start()
            return {"ok": ok}
        if path == "/api/hw/speaking":
            bid = b.get("bot_id")
            speaking["bot"] = bid if bid in C.BOTS else None
            if speaking["npc"] and speaking["npc"] != bid:
                npc_lights_off()                  # a resident stopped talking (finished, cancelled or paused)
            speaking["npc"] = bid if bid in C.NPCS else None
            if bid in C.BOTS:
                dev = device_for_bot(bid)
                if dev and bot_cfg["bots"][bid].get("pulse_ring", True):
                    bridge.ring(dev, "TALK", hex_rgb(bot_cfg["bots"][bid]["ring_color"]))
            else:
                ring_idle_all()
            return {"ok": True}
        if path == "/api/hw/level":
            if b.get("bot_id") in C.NPCS:
                return {"ok": npc_light_level(b["bot_id"], b.get("level", 0))}
            dev = device_for_bot(b.get("bot_id"))
            return {"ok": bool(dev) and bridge.level(dev, b.get("level", 0))}
        if path == "/api/rec/start":
            return rec_start(b.get("part"), b.get("game_id"), b.get("stamp"))
        if path == "/api/rec/stop":
            return rec_stop(b.get("id"))
        if path == "/api/rec/info":
            return {"ok": True, "folder": REC_DIR}
        if path == "/api/hw/npc_glow":
            # The opening: a resident's light fades in and stays on as they are named; "all" off fades all three out
            who = b.get("npc")
            if who != "all" and who not in C.NPCS:
                return {"ok": False, "error": "unknown_npc"}
            on = bool(b.get("on"))
            threading.Thread(target=npc_light_fade, args=(who, 0 if on else 100, 100 if on else 0), daemon=True).start()
            return {"ok": True}
        if path == "/api/hw/npc_pulse":
            if b.get("npc") not in C.NPCS:
                return {"ok": False, "error": "unknown_npc"}
            threading.Thread(target=npc_light_pulse, args=(b["npc"],), daemon=True).start()
            return {"ok": True}
        if path == "/api/hw/all_lights":
            set_all_lights(b.get("on"))
            return {"ok": True, "on": lights_all["on"]}
        if path == "/api/hw/places_flash":
            flash_place_lights(2.0)
            return {"ok": True}
        if path == "/api/hw/place_pulse":
            loc = b.get("location")
            if loc not in PLACE_LIGHT_ORDER:
                return {"ok": False, "error": "unknown_place"}
            return {"ok": bridge.send(NPC_LIGHTS, f"PLACEPULSE {PLACE_LIGHT_ORDER.index(loc)}")}
        if path == "/api/hw/raw":
            return {"ok": bridge.send(b.get("device_id"), str(b.get("line", ""))[:60])}
        if path == "/api/hw/flash":
            if flash_status["running"]:
                return 409, {"error": "already flashing"}
            port, num = b.get("port"), int(b.get("board_num") or 0)
            if not port or num not in (1, 2, 3, 4):
                return 400, {"error": "port and board_num 1-4 required"}
            threading.Thread(target=flash_board, args=(port, num), daemon=True).start()
            return {"ok": True}
        if path == "/api/hw/calibrate":
            dev = b.get("device_id")
            board = bridge.board_for(dev)
            if not board or not board.imu:
                return 400, {"error": "no IMU data"}
            samples = []
            for _ in range(10):
                if board.imu:
                    samples.append(board.imu[:3])
                time.sleep(0.1)
            avg = [sum(s[i] for s in samples) / len(samples) for i in range(3)]
            cal = engine.config.setdefault("imu_calibration", {})
            cal[dev] = avg
            engine.save_config()
            return {"ok": True, "offset": avg}
        return None

    def _save_keys(self, b):
        path = os.path.join(ROOT, ".env")
        lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
        vals = {}
        for k, field in (("ANTHROPIC_API_KEY", "anthropic"), ("ELEVENLABS_API_KEY", "elevenlabs")):
            v = (b.get(field) or "").strip()
            if v:
                vals[k] = v
                os.environ[k] = v
        out = [l for l in lines if l.split("=", 1)[0] not in vals]
        out += [f"{k}={v}" for k, v in vals.items()]
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        os.chmod(path, 0o600)
        D.reset_client()
        return {"ok": True, "keys": self._settings()["keys"]}


class GameHTTPServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR lets a SECOND server bind the same port silently (2026-11-24: two game windows ran
    # at once; the first held the bots' USB ports, the page talked to the second, and setting a bot on a card did
    # nothing). Without it a second start fails at once, before it touches the bots.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


class GameHTTPSServer(GameHTTPServer):
    """The same game over https (for the iPad: Safari allows the microphone only on https pages)."""
    ssl_ctx = None

    def get_request(self):
        sock, addr = self.socket.accept()
        # The TLS handshake happens in the request's own thread (finish_request), so a slow device never blocks
        return self.ssl_ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

    def finish_request(self, request, client_address):
        try:
            request.settimeout(15)
            request.do_handshake()
            request.settimeout(None)
        except (OSError, ValueError):
            return                      # e.g. the iPad doesn't trust the certificate yet: it shows its own warning
        super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (OSError, ValueError)):
            super().handle_error(request, client_address)


HTTPS_PORT = int(os.environ.get("HTTPS_PORT", "8443"))
_https_ok = False


def start_https():
    """https on HTTPS_PORT next to http (only when other devices may connect: HOST=0.0.0.0)."""
    global _https_ok
    try:
        import https_cert
        ctx, _ips = https_cert.server_context()
        srv = GameHTTPSServer((HOST, HTTPS_PORT), Handler)
        srv.ssl_ctx = ctx
    except Exception as e:      # never stop the game for this
        print(f"  (https for the iPad is off: {e})")
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _https_ok = True
    return srv


def ipad_page():
    import https_cert
    ip = https_cert.main_ip()
    url = f"https://{ip}:{HTTPS_PORT}"
    ok = "" if _https_ok else "<p class='bad'>https is not running on the game computer (see its start window).</p>"
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Play on the iPad</title><style>
body{{font:18px/1.5 -apple-system,system-ui,sans-serif;max-width:640px;margin:24px auto;padding:0 18px;color:#3a2f2d;background:#f6efe6}}
h1{{font-size:26px}} li{{margin:10px 0}} a.btn{{display:inline-block;background:#6b4f9e;color:#fff;padding:12px 18px;border-radius:12px;
text-decoration:none;font-weight:700;margin:6px 0}} code{{background:#fff;padding:2px 6px;border-radius:6px}} .bad{{color:#b3261e;font-weight:700}}
.small{{font-size:15px;color:#6a5d5a}}</style></head><body>
<h1>Who Stole the Moon? on the iPad</h1>{ok}
<p>The microphone works only on the secure (https) address. The iPad must trust the game's certificate once:</p>
<ol>
<li><a class="btn" href="/ca.cer">1. Download the game certificate</a><br>
<span class="small">Tap <b>Allow</b>, then <b>Close</b>.</span></li>
<li>Open <b>Settings</b> → <b>Profile Downloaded</b> (at the top) → <b>Install</b> → enter the iPad passcode → <b>Install</b> → <b>Done</b>.</li>
<li>Open <b>Settings → General → About → Certificate Trust Settings</b> and turn on
<b>{https_cert.CA_NAME}</b> → <b>Continue</b>.</li>
<li><a class="btn" href="{url}">4. Open the game (secure)</a><br><span class="small">{url} — add it to the Home Screen or bookmark it.
When the game asks for the microphone, tap <b>Allow</b>.</span></li>
</ol>
<p class="small">Steps 1–3 are needed only once per iPad. If the school Wi-Fi gives the computer a new address, the start window
shows the new one; the iPad keeps trusting the game.</p>
</body></html>"""


def main():
    try:   # Windows consoles may not be UTF-8; never crash on a printed symbol
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        srv = GameHTTPServer((HOST, PORT), Handler)       # the web port first: only one game may run
    except OSError:
        print(f"\nThe game is already running (port {PORT} is in use). Close the other game window first,\n"
              f"or just open http://localhost:{PORT} in Chrome.\n")
        sys.exit(1)
    bridge.start()
    print(f"Who Stole the Moon? → http://localhost:{PORT}   bot debug page → http://localhost:{PORT}/bots")
    if HOST == "0.0.0.0":
        # HOST=0.0.0.0 in .env: another device on the same network (an iPad) can open the game too
        import https_cert
        ip = https_cert.main_ip()
        if start_https():
            print(f"  On the iPad (same Wi-Fi), play at: https://{ip}:{HTTPS_PORT}   (microphone works there)")
            print(f"  First time on an iPad: open http://{ip}:{PORT}/ipad and follow the 4 steps")
        else:
            print(f"  On an iPad on the same Wi-Fi, open: http://{ip}:{PORT}")
    print(f"  model={D.MODEL}  claude={'on' if os.environ.get('ANTHROPIC_API_KEY') else 'OFF (template lines)'}"
          f"  elevenlabs={'on' if os.environ.get('ELEVENLABS_API_KEY') else 'OFF (browser voices)'}"
          f"  serial={'on' if bridge.available else 'pyserial missing'}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
