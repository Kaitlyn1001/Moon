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
import subprocess
import sys
import threading
import time
import urllib.error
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
from game.hardware import HardwareBridge   # noqa: E402

PORT = int(os.environ.get("PORT", "8020"))
HOST = os.environ.get("HOST", "127.0.0.1")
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
    "bot_2": "XB0fDUnXU5powFXDhCwa",   # Charlotte — lively
    "bot_3": "N2lVS1w4EtoT3dr4eOWO",   # Callum — theatrical
    "bot_4": "nPczCjzI2devNBz1zQrb",   # Brian — deep, older
    "narrator": "JBFqnCBsd6RMkjVDRZzb",  # George — host
    # Residents (ElevenLabs premade voices; change them in the Bot console)
    "ben": "TxGEqnHWrfWFTfGW5XK5",       # Josh — younger, defensive
    "iris": "XrExE9yKIg1WjnnlVkGX",      # Matilda — blunt
    "nora": "21m00Tcm4TlvDq8EnffT",      # Rachel — soft, nervous
}


def default_bot_config():
    cfg = {"shared_rules": "", "conversation": {"followups": 1, "length": "short", "history": 12},
           "bots": {}, "narrator": {"voice": {"voice_id": DEFAULT_VOICES["narrator"], "stability": 0.6,
                                              "similarity_boost": 0.75, "style": 0.1, "speed": 1.0, "use_speaker_boost": True}}}
    cfg["npcs"] = {n: {"voice": {"voice_id": DEFAULT_VOICES[n], "stability": 0.45, "similarity_boost": 0.75,
                                 "style": 0.35, "speed": 1.0, "use_speaker_boost": True}} for n in C.NPC_IDS}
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
controller = {"id": None}   # client id of the one game window allowed to play reports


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


def ring_idle_all():
    for b in C.BOT_IDS:
        dev = device_for_bot(b)
        if dev:
            if bot_cfg["bots"][b].get("pulse_ring", True):
                bridge.ring(dev, "BREATHE", tuple(int(x * 0.5) for x in hex_rgb(bot_cfg["bots"][b]["ring_color"])))
            else:
                bridge.ring(dev, "OFF")


def on_engine_event(ev):
    broadcast(ev)
    if ev.get("type") == "scan_result" and ev.get("bot_id"):
        dev = device_for_bot(ev["bot_id"])
        if not dev:
            return
        st = ev.get("status")
        color = hex_rgb(bot_cfg["bots"][ev["bot_id"]]["ring_color"])
        if st == "moved":
            bridge.send(dev, f"RING SPIN {color[0]} {color[1]} {color[2]} 255 210 80")
        elif st not in ("duplicate", "already_here", "needs_confirm"):
            bridge.ring(dev, "SOLID", (200, 0, 0))
            threading.Timer(1.2, ring_idle_all).start()


engine.listeners.append(on_engine_event)


def on_hw_event(ev):
    broadcast(ev)
    if ev.get("event") == "connected":
        threading.Timer(1.5, ring_idle_all).start()


bridge = HardwareBridge(engine, on_hw_event)

# ---------------------------------------------------------------------------- TTS
def stt(audio, content_type):
    """Recorded speech → text with ElevenLabs Scribe. Returns (text, None) or (None, reason)."""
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
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{v['voice_id']}?output_format=mp3_44100_128",
        data=json.dumps(body).encode(), method="POST",
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read(), None
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        return None, f"ElevenLabs refused voice {v['voice_id']} (HTTP {e.code}): {detail}"
    except Exception as e:
        return None, str(e)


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


def make_ask_script(text, bot_id=None):
    st = engine.state
    phase = st["phase"]
    lang = engine.lang
    engine.interrupt()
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
    # On a trip, the partner out with the player answers (unless the player names someone else);
    # the partners back at the square don't chime in from afar.
    leader = D.detect_addressed_bot(text) or (bot_id if bot_id in C.BOTS else None) or away or st["selected_bot_id"]
    mode = "final_discussion" if phase in ("final_discussion", "answer_confirmation") else "answer"
    recap = bool(D.RECAP_RE.search(text))
    if recap:
        # "What do we know right now?" — one partner gives the whole organised picture
        mode = "recap"
        if not (D.detect_addressed_bot(text) or bot_id in C.BOTS or away):
            leader = C.DISCUSSION_LEADER
    items = [{"speaker": leader, "kind": "llm", "mode": mode, "player_question": text}]
    n = 0 if (away or recap) else int(conv().get("followups", 0))
    others = [b for b in C.BOT_IDS if b != leader and not bot_cfg["bots"][b].get("muted")]
    start = len(st["transcript"]) % max(1, len(others))
    for i in range(min(n, len(others))):
        items.append({"speaker": others[(start + i) % len(others)], "kind": "llm", "mode": "response"})
    items = [it for it in items if not bot_cfg["bots"].get(it["speaker"], {}).get("muted")] or items[:1]
    return {"script": {"id": engine.new_script(), "purpose": "ask", "items": items, "leader": leader}}


def produce_line(script_id, item):
    speaker = item.get("speaker")
    if item.get("kind") == "fixed":
        text = item.get("text", "")
        recorded = engine.add_line(speaker, text, script_id=script_id)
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
                          history_lines=int(conv().get("history", 12)))
    recorded = engine.add_line(speaker, res["text"], script_id=script_id)
    if not recorded:
        return {"cancelled": True}
    if mode == "huddle_summary" and res.get("text"):
        engine.record_huddle(item.get("huddle"), res["text"], script_id=script_id)
    if res.get("error"):
        engine._log("llm_error", bot=speaker, error=res["error"])
    return {**res, "recorded": True}


# ---------------------------------------------------------------------------- HTTP
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml"}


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
                "evidence_ids": C.EVIDENCE_IDS, "total_moves": C.TOTAL_MOVES,
                "content_version": C.CONTENT_VERSION})
        if path == "/api/settings":
            return self._send(200, self._settings())
        if path == "/api/botconfig":
            return self._send(200, bot_config_view())
        if path == "/api/hw/status":
            return self._send(200, {"available": bridge.available, "boards": bridge.status(),
                                    "bindings": engine.config["bindings"], "flash": flash_status})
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
        if path == "/api/stt":
            # Raw recorded audio from the page (any browser) → ElevenLabs speech-to-text
            n = int(self.headers.get("Content-Length") or 0)
            audio = self.rfile.read(n) if n else b""
            text, err = stt(audio, self.headers.get("Content-Type") or "audio/webm")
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
            return r
        if path == "/api/game/start":
            return e.start_introduction()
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
            controller["id"] = b.get("client_id")
            broadcast({"type": "controller", "id": controller["id"]})
            return {"ok": True, "controller": controller["id"]}
        if path == "/api/report_done":
            if controller["id"] and b.get("client_id") != controller["id"]:
                return {"ok": False, "ignored": "not the game window", "narration": []}
            return e.report_done(int(b.get("move") or 0))
        if path == "/api/interrupt":
            return e.interrupt()
        if path == "/api/replay":
            r = e.replay_info(b.get("bot_id"))
            if not r["ok"]:
                return r
            ev = r["evidence"]
            sid = e.new_script()
            return {"ok": True, "script": {"id": sid, "purpose": "replay", "items": [
                {"speaker": "narrator", "kind": "fixed", "text": f"{ev['location_name']}｜{ev['id']} {ev['title']}"},
                {"speaker": r["bot_id"], "kind": "fixed", "text": ev["text"]}]}}
        # --- dialogue
        if path == "/api/ask":
            text = (b.get("text") or "").strip()
            if not text:
                return 400, {"error": "empty"}
            if e.state.get("visit") and D.addressed_partner_at_start(text):
                # Talking to a partner at the door doesn't spend one of the resident's questions
                return make_ask_script(text, D.addressed_partner_at_start(text))
            if e.state.get("visit"):
                # A door is open: the question goes to the resident (max two per visit)
                e.add_line("player", text, kind="player")
                turn = D.npc_turn(e, text)
                if turn.get("error"):
                    e._log("llm_error", npc=e.state["visit"]["npc"], error=turn["error"])
                return e.npc_answer(turn["topics"], turn["reply"])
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
            return e.clear_registration(b.get("location"))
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
            if bid in C.BOTS:
                dev = device_for_bot(bid)
                if dev and bot_cfg["bots"][bid].get("pulse_ring", True):
                    bridge.ring(dev, "TALK", hex_rgb(bot_cfg["bots"][bid]["ring_color"]))
            else:
                ring_idle_all()
            return {"ok": True}
        if path == "/api/hw/level":
            dev = device_for_bot(b.get("bot_id"))
            return {"ok": bool(dev) and bridge.level(dev, b.get("level", 0))}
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


def main():
    bridge.start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    try:   # Windows consoles may not be UTF-8; never crash on a printed symbol
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(f"Who Stole the Moon? → http://localhost:{PORT}   bot debug page → http://localhost:{PORT}/bots")
    print(f"  model={D.MODEL}  claude={'on' if os.environ.get('ANTHROPIC_API_KEY') else 'OFF (template lines)'}"
          f"  elevenlabs={'on' if os.environ.get('ELEVENLABS_API_KEY') else 'OFF (browser voices)'}"
          f"  serial={'on' if bridge.available else 'pyserial missing'}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
