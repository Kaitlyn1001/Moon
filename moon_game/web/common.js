// Shared front-end helpers: API calls, the one-voice-at-a-time speech player, and the
// push-to-talk recorder. Nothing in here changes game rules; it only calls server endpoints.

// iPad / Safari: once the microphone has been used, Safari keeps the page in "play and record" mode, which sends the
// sound to the iPad's own speaker instead of a connected speaker (2026-12-09). The page asks for plain "playback"
// except while the microphone is open (Safari 16.4+ Audio Session API; ignored elsewhere).
const AudioRoute = {
  set(type) { try { if (navigator.audioSession && navigator.audioSession.type !== type) navigator.audioSession.type = type; } catch (e) {} },
  play() { this.set("playback"); },
  record() { this.set("play-and-record"); },
};
AudioRoute.play();

const api = async (path, body) => {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const ct = r.headers.get("Content-Type") || "";
  if (ct.includes("json")) {
    const j = await r.json();
    if (!r.ok) j._status = r.status;
    return j;
  }
  return r;
};

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// ------------------------------------------------------------------ speech player
// Plays one line at a time. Every script run is a job; cancel() stops the audio and drops
// every line that has not been played yet.
const Speech = {
  job: 0,
  audio: null,
  speaking: null,          // speaker id currently talking
  muted: {},               // bot_id -> true (text only)
  lang: "zh",
  onSpeaker: () => {},     // (speaker|null) for faces / highlights
  onLine: () => {},        // (speaker, text, source)
  onTtsError: (speaker, msg) => console.warn("TTS", speaker, msg),   // shown to the user by each page
  ttsOk: null,             // null unknown, true ElevenLabs works, false fall back to browser
  ctx: null,
  out: null,               // every game sound goes through this node to the speakers (the session recorder taps it)
  lastLevelSent: 0,

  // The page's one audio graph: voices, sound effects and background loops all end in Speech.out
  audioOut() {
    this.ctx = this.ctx || new (window.AudioContext || window.webkitAudioContext)();
    if (!this.out) { this.out = this.ctx.createGain(); this.out.connect(this.ctx.destination); }
    return this.out;
  },

  // Pause / resume (the gear menu's Pause): the voice stops mid-line and the script waits; resume carries on
  paused: false,
  _resumeWaiters: [],
  pause() {
    this.paused = true;
    if (this.voice && this.ctx) { this._ctxPaused = true; this.ctx.suspend().catch(() => {}); }   // freezes the voice mid-word
    if (this.audio) { try { this.audio.pause(); } catch (e) {} }
    try { if (window.speechSynthesis) speechSynthesis.pause(); } catch (e) {}
  },
  resume() {
    this.paused = false;
    if (this._ctxPaused && this.ctx) { this._ctxPaused = false; this.ctx.resume().catch(() => {}); }
    if (this.audio) { this.audio.play().catch(() => {}); }
    try { if (window.speechSynthesis) speechSynthesis.resume(); } catch (e) {}
    const w = this._resumeWaiters; this._resumeWaiters = [];
    w.forEach((r) => r());
  },
  waitWhilePaused() {
    return this.paused ? new Promise((r) => this._resumeWaiters.push(r)) : Promise.resolve();
  },

  cancel() {
    this.paused = false;
    const w = this._resumeWaiters; this._resumeWaiters = []; w.forEach((r) => r());
    this.job++;
    if (this._ctxPaused && this.ctx) { this._ctxPaused = false; this.ctx.resume().catch(() => {}); }
    if (this.voice) { const v = this.voice; this.voice = null; try { v.src.stop(); } catch (e) {} }
    if (this.audio) { try { this.audio.pause(); } catch (e) {} this.audio = null; }
    if (this.sfxAudio) { try { this.sfxAudio.pause(); } catch (e) {} this.sfxAudio = null; }
    if (this._ttsCache) this._ttsCache.clear();      // voices fetched ahead for lines that won't play now
    if (window.speechSynthesis) speechSynthesis.cancel();
    this._setSpeaker(null);
  },

  _setSpeaker(s) {
    this.speaking = s;
    this.onSpeaker(s);
    api("/api/hw/speaking", { bot_id: s && s !== "narrator" ? s : null }).catch(() => {});
  },

  // Speak a line; resolves when finished or cancelled. Never overlaps another line.
  async say(speaker, text, job = this.job) {
    // Strictly one voice at a time: every line waits for the line before it to finish.
    // cancel() stops the current line, and lines queued under an old job then drop out.
    const before = this._chain || Promise.resolve();
    let release;
    const mine = new Promise((r) => { release = r; });
    this._chain = before.then(() => mine);
    await before;
    try {
      if (job !== this.job || !text) return;
      if (this.muted[speaker]) return;
      // While the player is talking to the game, a line waits until they're done (it used to be skipped: the iPad's
      // mic stayed open and every line "slid past" silently, 2026-12-08)
      // (remoteListening: the player is talking on the iPad while this computer plays the sound)
      while ((Recorder.active || Recorder.remoteListening) && job === this.job) await new Promise((r) => setTimeout(r, 150));
      if (job !== this.job) return;
      this._setSpeaker(speaker);
      try {
        let played = false;
        if (this.ttsOk !== false) played = await this._eleven(speaker, text, job);
        if (!played && job === this.job) await this._browser(speaker, text, job);
      } finally {
        if (job === this.job) this._setSpeaker(null);
      }
    } finally {
      release();
    }
  },

  // A line's voice is fetched as soon as its text is known (see run), so it is ready when its turn comes
  _ttsCache: new Map(),
  prefetchTts(speaker, text) {
    const key = speaker + "\n" + text;
    if (!this._ttsCache.has(key)) {
      this._ttsCache.set(key, fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ speaker, text }) })
        .then(async (r) => r.ok ? { blob: await r.blob() } : { error: ((await r.json().catch(() => ({}))).error) || "ElevenLabs voice failed" })
        .catch(() => ({ error: null })));
      if (this._ttsCache.size > 12) this._ttsCache.delete(this._ttsCache.keys().next().value);
    }
    return this._ttsCache.get(key);
  },

  async _eleven(speaker, text, job) {
    const got = await this.prefetchTts(speaker, text);
    this._ttsCache.delete(speaker + "\n" + text);
    if (!got.blob) {
      if (got.error) this.onTtsError(speaker, got.error);
      return false;
    }
    this.ttsOk = true;
    const blob = got.blob;
    if (job !== this.job) return true;
    // Preferred: decode and play through Web Audio (works on the iPad without a tap per line; nothing else can
    // pause it). Falls back to an <audio> element if decoding fails or the audio engine can't be woken.
    const buf = await this._decode(blob);
    if (job !== this.job) return true;
    if (buf && await this._ready()) return this._playBuffer(speaker, buf, job);
    const url = URL.createObjectURL(blob);
    const a = new Audio(url);
    this.audio = a;
    let analyser = null, data = null;
    try {
      const out = this.audioOut();
      if (this.ctx.state === "suspended") this.ctx.resume();
      const src = this.ctx.createMediaElementSource(a);
      analyser = this.ctx.createAnalyser();
      analyser.fftSize = 512;
      src.connect(analyser); analyser.connect(out);
      data = new Uint8Array(analyser.fftSize);
    } catch (e) { analyser = null; }
    this.peak = 6;
    return new Promise((resolve) => {
      let raf;
      const tick = () => {
        if (analyser) {
          analyser.getByteTimeDomainData(data);
          let s = 0; for (const v of data) s += (v - 128) * (v - 128);
          const raw = Math.sqrt(s / data.length);
          // Auto-gain: quiet and loud voices both swing the ring from dark to full between words
          // (a fixed scale left quiet voices barely flickering on the bots).
          this.peak = Math.max(this.peak * 0.997, raw, 6);
          const level = raw < 1.5 ? 0 : Math.min(100, (raw / this.peak) * 115);
          document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level } }));
          this._ringLevel(speaker, level);
        }
      };
      const done = () => { clearInterval(raf); URL.revokeObjectURL(url); document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level: 0 } })); this._ringLevel(speaker, 0, true); resolve(true); };
      a.onended = done; a.onerror = done; a.onpause = () => { if (!this.paused) done(); };   // a pause is not the end
      // A timer, not requestAnimationFrame: that stops when the window is minimised or behind another tab (the PC
      // playing the sound for the iPad), and the ring then froze at one brightness (2026-12-09)
      a.play().then(() => { raf = setInterval(tick, 50); tick(); }).catch((e) => {
        if (e && e.name === "NotAllowedError") this.onTtsError(speaker, "the browser blocked sound. Click anywhere on the page once to allow it.");
        done();
      });
    });
  },

  // ---- Web Audio playback (voices and sound effects)
  async _decode(blob) {
    try {
      this.audioOut();
      const ab = await blob.arrayBuffer();
      return await new Promise((res, rej) => this.ctx.decodeAudioData(ab, res, rej));   // callback form: older Safari
    } catch (e) { return null; }
  },
  // The audio engine must be running (iOS stops it when the screen locks or another app plays sound)
  async _ready() {
    if (!this.ctx) return false;
    if (this.ctx.state !== "running") {
      try { await Promise.race([this.ctx.resume(), new Promise((r) => setTimeout(r, 400))]); } catch (e) {}
    }
    return this.ctx.state === "running";
  },
  _playBuffer(speaker, buf, job) {
    const ctx = this.ctx, out = this.audioOut();
    const src = ctx.createBufferSource();
    src.buffer = buf;
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    src.connect(analyser); analyser.connect(out);
    const data = new Uint8Array(analyser.fftSize);
    this.peak = 6;
    return new Promise((resolve) => {
      let raf, fin = false;
      const tick = () => {
        analyser.getByteTimeDomainData(data);
        let s = 0; for (const v of data) s += (v - 128) * (v - 128);
        const raw = Math.sqrt(s / data.length);
        this.peak = Math.max(this.peak * 0.997, raw, 6);
        const level = raw < 1.5 ? 0 : Math.min(100, (raw / this.peak) * 115);
        document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level } }));
        this._ringLevel(speaker, level);
      };
      const done = () => {
        if (fin) return; fin = true;
        clearInterval(raf);
        if (this.voice && this.voice.src === src) this.voice = null;
        try { src.disconnect(); analyser.disconnect(); } catch (e) {}
        document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level: 0 } }));
        this._ringLevel(speaker, 0, true);
        resolve(true);
      };
      src.onended = done;
      this.voice = { src };
      src.start();
      raf = setInterval(tick, 50);     // (a timer, not requestAnimationFrame: see _eleven)
      tick();
    });
  },
  _sfxBuf: {},
  async _sfxBuffer(file) {
    if (!this._sfxBuf[file]) {
      this._sfxBuf[file] = fetch(`/web/sfx/${file}`).then((r) => r.ok ? r.blob() : null)
        .then((b) => b ? this._decode(b) : null).catch(() => null);
    }
    const buf = await this._sfxBuf[file];
    if (!buf) delete this._sfxBuf[file];
    return buf;
  },

  // How loud a partner is speaking → its NeoPixel ring; a resident (ben / iris / nora) → their LED on the
  // NPC lights board (about 11 updates a second; always the final 0)
  _ringLevel(speaker, level, force) {
    if (!/^(bot_|ben$|iris$|nora$)/.test(speaker)) return;
    if (this.paused) level = 0;          // paused mid-line: the light goes dark instead of holding one brightness
    const now = performance.now();
    if (!force && now - this.lastLevelSent < 90) return;
    this.lastLevelSent = now;
    api("/api/hw/level", { bot_id: speaker, level: Math.round(level) }).catch(() => {});
  },

  genders: {},             // speaker -> "male" | "female", set by the page from /api/content

  // Browser stand-in voice of the speaker's gender (playtest: the Detective got a woman's voice)
  _pickVoice(speaker) {
    const all = speechSynthesis.getVoices().filter((v) => v.lang.startsWith(this.lang === "zh" ? "zh" : "en"));
    if (!all.length) return null;
    const FEMALE = /female|zira|aria|jenny|hazel|susan|samantha|victoria|karen|moira|tessa|fiona|libby|sonia|michelle|emma|ava|allison|natasha|clara|google us english/i;
    const MALE = /\bmale\b|david|mark|guy|george|ryan|daniel|alex|fred|thomas|oliver|arthur|christopher|eric|roger|james|william|liam/i;
    const want = this.genders[speaker];
    const pool = want === "female" ? all.filter((v) => FEMALE.test(v.name))
      : want === "male" ? all.filter((v) => MALE.test(v.name) && !/female/i.test(v.name)) : all;
    const list = pool.length ? pool : all;
    const order = ["narrator", "bot_1", "bot_2", "bot_3", "ben", "iris", "nora"].filter((s) => this.genders[s] === want);
    const idx = Math.max(0, order.indexOf(speaker));
    return list[idx % list.length];
  },

  _browser(speaker, text, job) {
    if (!window.speechSynthesis) return new Promise((r) => setTimeout(r, Math.min(6000, text.length * 120)));
    return new Promise((resolve) => {
      const u = new SpeechSynthesisUtterance(text);
      u.lang = this.lang === "zh" ? "zh-CN" : "en-US";
      const voice = this._pickVoice(speaker);
      if (voice) u.voice = voice;
      u.pitch = { narrator: 1, bot_1: 0.9, bot_2: 1.2, bot_3: 1.1, ben: 0.85, iris: 1.1, nora: 1.3 }[speaker] || 1;
      u.rate = 1.05;
      // No audio to measure here: the face and the bot's ring flicker in a speech-like rhythm instead
      let flap = setInterval(() => {
        const level = Math.random() < 0.25 ? 0 : 35 + Math.random() * 65;
        document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level } }));
        this._ringLevel(speaker, level);
      }, 120);
      let fin = false; const done = () => { if (fin) return; fin = true; clearInterval(flap); clearInterval(guard); document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level: 0 } })); this._ringLevel(speaker, 0, true); resolve(); };
      u.onend = done; u.onerror = done;
      const deadline = Date.now() + 4000 + text.length * 300;   // some browsers never fire onend
      const guard = setInterval(() => { if (job !== this.job || (!this.paused && Date.now() > deadline)) { clearInterval(guard); speechSynthesis.cancel(); done(); } }, 200);
      speechSynthesis.speak(u);
    });
  },

  // Recorded sound effects in web/sfx/, each played once; the script waits until it has finished
  // (the resident only speaks after the door has opened).
  SFX: { knock: "*knock knock knock*", door_open: "*the door opens*", door_close: "*the door closes*" },
  // Files that aren't <name>.mp3 (door_close.mp3 is the author's recording since 2026-12-08)
  SFX_FILE: {},

  // A short interface sound (web/sfx/<name>.wav, e.g. mic_on / mic_off), played at once, not waited for
  async blip(name) {
    try {
      this.audioOut();
      const buf = await this._sfxBuffer(name + ".wav");
      if (!buf || !this.ctx || this._ctxPaused) return;
      if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
      const src = this.ctx.createBufferSource();
      src.buffer = buf; src.connect(this.audioOut()); src.start();
    } catch (e) {}
  },

  async sfx(name, job = this.job) {
    if (this.SFX[name]) this.onLine("narrator", this.SFX[name], "sfx");
    const file = this.SFX_FILE[name] || name + ".mp3";
    const buf = await this._sfxBuffer(file);
    if (job !== this.job) return;
    if (buf && await this._ready()) {
      // Through Web Audio, like the voices (iPad); never longer than 6 s
      const src = this.ctx.createBufferSource();
      src.buffer = buf; src.connect(this.audioOut());
      this.sfxAudio = { pause: () => { try { src.stop(); } catch (e) {} } };
      await new Promise((resolve) => {
        let fin = false;
        const done = () => { if (fin) return; fin = true; clearInterval(guard); resolve(); };
        src.onended = done;
        const deadline = Date.now() + 6000;
        const guard = setInterval(() => { if (job !== this.job || Date.now() > deadline) { try { src.stop(); } catch (e) {} done(); } }, 150);
        src.start();
      });
      return;
    }
    return new Promise((resolve) => {
      const a = new Audio(`/web/sfx/${this.SFX_FILE[name] || name + ".mp3"}`);
      this.sfxAudio = a;
      try {                                      // through the page's audio graph, so a session recording has it
        const out = this.audioOut();
        if (this.ctx.state === "suspended") this.ctx.resume();
        this.ctx.createMediaElementSource(a).connect(out);
      } catch (e) {}
      let fin = false;
      const done = () => { if (fin) return; fin = true; clearInterval(guard); resolve(); };
      a.onended = done; a.onerror = done;
      // never hang the script: give up after 6 s, or as soon as the script is cancelled
      const deadline = Date.now() + 6000;
      const guard = setInterval(() => { if (job !== this.job || Date.now() > deadline) { try { a.pause(); } catch (e) {} done(); } }, 150);
      a.play().catch(done);
    });
  },

  // Run a server script: show and speak each line in order. Lines are prepared up to LOOKAHEAD ahead of
  // the one being spoken, strictly one after another (each sees the lines before it), and each line's
  // voice is fetched as soon as its text arrives (playtest: long silences waiting for Claude + ElevenLabs).
  LOOKAHEAD: 3,
  async run(script) {
    this.cancel();
    const job = this.job;
    const items = script.items || [];
    const results = [];
    let chain = Promise.resolve();
    const fetchLine = (i) => {
      const it = items[i];
      chain = chain.then(() => job !== this.job ? { cancelled: true }
        : it.kind === "sfx" ? { sfx: it.sfx } : api("/api/line", { script_id: script.id, item: { ...it, _i: i } }).catch(() => null));
      results[i] = chain.then((res) => {
        if (res && res.text && !res.cancelled && this.ttsOk !== false && !this.muted[it.speaker] && job === this.job)
          this.prefetchTts(it.speaker, res.text);
        return res;
      });
    };
    let queued = 0;
    const fill = (upTo) => { while (queued < items.length && queued <= upTo) fetchLine(queued++); };
    for (let i = 0; i < items.length; i++) {
      fill(i + this.LOOKAHEAD);
      this.runScript = script; this.runIndex = i;      // where a pause leaves off (see game.js pauseDiscussion)
      const res = await results[i];
      if (job !== this.job) return "cancelled";
      if (res && res.sfx) { await this.sfx(res.sfx, job); if (job !== this.job) return "cancelled"; continue; }
      await this.waitWhilePaused();
      if (job !== this.job) return "cancelled";
      if (!res || res.cancelled || !res.text) continue;
      if (this.onItem) this.onItem(items[i]);
      // Show the words when the voice is ready, so text and voice start together (playtest: the text often
      // appeared seconds before the voice). Never wait more than VOICE_WAIT_MS.
      const sp = items[i].speaker;
      if (this.ttsOk !== false && !this.muted[sp] && !Recorder.active)
        await Promise.race([this.prefetchTts(sp, res.text), new Promise((r) => setTimeout(r, this.VOICE_WAIT_MS))]);
      if (job !== this.job) return "cancelled";
      if (this.onShow) this.onShow(items[i]);      // the moment the line is shown and spoken
      this.onLine(sp, res.text, res.source);
      await this.say(sp, res.text, job);
      if (job !== this.job) return "cancelled";
      // A short breath between two lines (playtest: they ran straight into each other)
      if (i < items.length - 1) await new Promise((r) => setTimeout(r, items[i].gap_ms || this.LINE_GAP_MS));
      await this.waitWhilePaused();
      if (job !== this.job) return "cancelled";
    }
    return "done";
  },
  VOICE_WAIT_MS: 8000,
  LINE_GAP_MS: 600,
};

// ------------------------------------------------------------------ push-to-talk recorder
// Press once to start, again to stop. Bot audio is stopped while recording, so the speaker
// is never transcribed as the player.
// Two engines:
//  - "browser": Chrome/Edge's built-in speech recognition (free, shows words while you speak)
//  - "server":  records the microphone and sends the audio to the game server, which asks
//               ElevenLabs to turn it into text. Works in every browser (Safari, Firefox…).
// Every failure is reported with a reason through onState(false, "", reason).
const SR_CLASS = window.SpeechRecognition || window.webkitSpeechRecognition;
const IS_CHROMIUM = /Chrome|Edg/.test(navigator.userAgent) && !/OPR/.test(navigator.userAgent);
const SR_ERRORS = {
  "not-allowed": "The microphone is blocked. Click the camera/mic icon in the address bar, allow the microphone for this page, then try again.",
  "service-not-allowed": "This browser won't do speech recognition here. Use Chrome, or type your question.",
  "audio-capture": "No microphone was found. Check that one is connected.",
  "network": "Chrome's speech recognition can't reach Google's speech service from this network. Open the game in Microsoft Edge instead (its speech recognition works here), or type your question.",
  "no-speech": "I didn't hear anything. Press the mic, speak, then press it again.",
};

const Recorder = {
  active: false,
  rec: null,
  media: null,
  pcm: [],
  finalText: "",
  // "browser": Chrome/Edge's online recognition; "server": WAV recorded here and turned into text by the
  // game server (offline Vosk when set up, else ElevenLabs). The page switches to "server" when the
  // server says local recognition is ready (Windows playtest: the online services gave nothing back).
  engine: (SR_CLASS && IS_CHROMIUM) ? "browser" : "server",
  onState: () => {},
  onInterim: () => {},
  supported: !!(SR_CLASS || (navigator.mediaDevices && (window.AudioContext || window.webkitAudioContext))),

  // autoStop (a tap on the mic button, e.g. on the iPad, which has no Space bar): listening ends by itself ~1.5 s
  // after the player stops speaking, after 8 s with no speech, or after 30 s (2026-12-08: the iPad kept listening
  // after the player said their name, and every line the game played meanwhile was skipped).
  start(lang, { autoStop = false } = {}) {
    if (!this.supported) return false;
    Speech.cancel();
    this.finalText = "";
    this.error = null;
    this.cancelled = false;
    this.autoStop = autoStop;
    return this.engine === "browser" ? this._startBrowser(lang) : this._startServer();
  },

  // Stop listening and throw away what was heard (the player typed instead)
  cancel() {
    if (!this.active) return;
    this.cancelled = true;
    this.stop();
  },

  stop() {
    if (!this.active) return;
    this.active = false;
    clearInterval(this.watch);
    if (this.engine === "browser" && typeof SessionRec !== "undefined") SessionRec.talk(null);
    if (this.engine === "browser") {
      const rec = this.rec;
      rec.onend = () => this.cancelled ? this.onState(false, "", null)
        : this.onState(false, this.finalText.trim(), this.error && SR_ERRORS[this.error]);
      try { rec.stop(); } catch (e) { this.onState(false, this.finalText.trim()); }
    } else if (this.media) {
      this._finishServer();
    }
  },

  _startBrowser(lang) {
    this.rec = new SR_CLASS();
    this.rec.lang = lang === "zh" ? "zh-CN" : "en-US";
    this.rec.continuous = true;
    this.rec.interimResults = true;
    this.rec.onresult = (ev) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        if (ev.results[i].isFinal) this.finalText += ev.results[i][0].transcript;
        else interim += ev.results[i][0].transcript;
      }
      this.onInterim(this.finalText + interim);
    };
    this.rec.onerror = (e) => { this.error = e.error; };
    this.rec.onend = () => {
      if (!this.active) return;
      this.active = false;
      if (typeof SessionRec !== "undefined") SessionRec.talk(null);
      // The browser engine refused to work here: switch to recording + server transcription
      if (["service-not-allowed", "network"].includes(this.error) && navigator.mediaDevices) this.engine = "server";
      this.onState(false, this.finalText.trim(), this.error && SR_ERRORS[this.error]);
    };
    this.active = true;
    try { this.rec.start(); } catch (e) { this.active = false; return false; }
    // The browser's recognition shares no stream: the session recording opens the microphone while the player talks
    if (typeof SessionRec !== "undefined") SessionRec.talk("open");
    this.onState(true);
    return true;
  },

  async _startServer() {
    let stream;
    if (!window.isSecureContext) {      // plain http on another device (the iPad): no microphone allowed there
      this.onState(false, "", `The microphone only works on the game's secure address. Open http://${location.hostname}:${location.port || 80}/ipad on this device and follow the steps.`);
      return false;
    }
    // The microphone chosen in the Record window (the DJI receiver), else the default one
    const rec = typeof SessionRec !== "undefined" ? SessionRec : null;
    const micId = rec ? rec.voiceMicId() : "";
    const opts = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
    AudioRoute.record();
    // Wake the audio engine while the tap is still being handled (iOS allows resume() only then)
    Speech.audioOut();
    if (Speech.ctx.state !== "running" && !Speech._ctxPaused) Speech.ctx.resume().catch(() => {});
    try {
      try { stream = await navigator.mediaDevices.getUserMedia({ audio: micId ? { ...opts, deviceId: { exact: micId } } : opts }); }
      catch (e) { if (!micId) throw e; stream = await navigator.mediaDevices.getUserMedia({ audio: opts }); }   // unplugged: default
    } catch (e) {
      AudioRoute.play();
      this.onState(false, "", SR_ERRORS["not-allowed"]);
      return false;
    }
    if (rec) rec.talk(stream);          // the session recording takes the voice while the player talks
    // Raw samples straight from the microphone (no codec), so the server gets a plain WAV file. Through the game's
    // own audio engine, which a tap has already woken: a new engine made here (after the tap was handled) stays
    // switched off on the iPad, and nothing was heard (2026-12-08). Its output is silent (nothing is written).
    // 2026-12-12: on the iPad switching to "play and record" interrupted this engine after the first block, so each
    // request carried 0.09 s of sound ("couldn't make out any words"). Now: wait for it to run again, keep a
    // MediaRecorder copy of the same microphone as a backup (it doesn't need the engine), and a watchdog timer.
    const ctx = Speech.ctx;
    if (ctx.state !== "running" && !Speech._ctxPaused) {
      await Promise.race([ctx.resume().catch(() => {}), new Promise((r) => setTimeout(r, 800))]);
    }
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    this.pcm = [];
    this.peak = 0;
    this.blocks = 0;
    this.backup = null;
    try {
      if (window.MediaRecorder) {
        const mr = new MediaRecorder(stream);
        const parts = [];
        mr.ondataavailable = (ev) => { if (ev.data && ev.data.size) parts.push(ev.data); };
        mr.start(500);
        this.backup = { mr, parts, type: mr.mimeType || "audio/mp4" };
      }
    } catch (e) { this.backup = null; }
    let shown = 0;
    const t0 = performance.now();
    this.t0 = t0;
    let noise = null, spoke = false, lastLoud = 0, lastBlock = t0;
    // Watchdog: if the engine stalls, still stop by itself (no speech detection then: 8 s, or the player's tap)
    this.watch = setInterval(() => {
      if (!this.active) return;
      const now = performance.now();
      if (now - lastBlock < 1000) return;
      this.onInterim("Listening… (tap the mic when you're done)");
      if (this.autoStop && now - t0 > (spoke ? 30000 : 8000)) this.stop();
    }, 250);
    proc.onaudioprocess = (e) => {
      if (!this.active) return;
      lastBlock = performance.now();
      this.blocks++;
      const d = e.inputBuffer.getChannelData(0);
      this.pcm.push(new Float32Array(d));
      let s = 0; for (let i = 0; i < d.length; i++) s += d[i] * d[i];
      const rms = Math.sqrt(s / d.length);
      this.peak = Math.max(this.peak, rms);
      const now = performance.now();
      // End of speech: louder than the room's own noise (measured in the first half second), then quiet again
      if (now - t0 < 500) noise = noise === null ? rms : Math.min(noise, rms);
      // (capped: if the player starts talking at once, the "room noise" sample is their voice)
      // (not in the first 0.3 s: the start sound, mic_on, may still be heard)
      if (now - t0 > 300 && rms > Math.max(0.02, Math.min((noise || 0) * 4, 0.05))) { spoke = true; lastLoud = now; }
      if (this.autoStop && ((spoke && now - lastLoud > 1500) || (!spoke && now - t0 > 8000) || now - t0 > 30000)) {
        this.stop();
        return;
      }
      if (now - shown > 120) {
        shown = now;
        const bars = Math.min(12, Math.round(rms * 120));
        this.onInterim("Listening… " + "▮".repeat(bars) + "▯".repeat(12 - bars) +
          (this.autoStop ? "  (stops when you stop talking, or tap the mic)" : "  (press the mic again when you're done)"));
      }
    };
    src.connect(proc);
    proc.connect(ctx.destination);      // a ScriptProcessor only runs while connected; its output is silent
    this.media = { stream, ctx, src, proc, rate: ctx.sampleRate };
    this.active = true;
    this.onInterim("Listening… press the mic again when you're done.");
    this.onState(true);
    return true;
  },

  async _finishServer() {
    const m = this.media;
    this.media = null;
    clearInterval(this.watch);
    if (typeof SessionRec !== "undefined") SessionRec.talk(null);
    try { m.proc.disconnect(); m.src.disconnect(); } catch (e) {}
    m.proc.onaudioprocess = null;
    const secs = (performance.now() - this.t0) / 1000;
    const bk = this.backup;
    this.backup = null;
    const backupBlob = bk ? await new Promise((res) => {
      if (bk.mr.state === "inactive") return res(new Blob(bk.parts, { type: bk.type }));
      bk.mr.onstop = () => res(new Blob(bk.parts, { type: bk.type }));
      try { bk.mr.stop(); } catch (e) { res(new Blob(bk.parts, { type: bk.type })); }
      setTimeout(() => res(new Blob(bk.parts, { type: bk.type })), 1500);
    }) : null;
    m.stream.getTracks().forEach((t) => t.stop());          // the game's audio engine stays on
    AudioRoute.play();                                     // sound back to the connected speaker (iPad)
    if (this.cancelled) { this.onState(false, "", null); return; }
    // The engine got less than 60% of the time the mic was open: use the MediaRecorder copy instead
    let pcm = this.pcm, rate = m.rate, used = "engine";
    const got = pcm.reduce((n, c) => n + c.length, 0) / rate;
    if (got < secs * 0.6 && backupBlob && backupBlob.size > 1000) {
      try {
        const OAC = window.OfflineAudioContext || window.webkitOfflineAudioContext;
        const bytes = await backupBlob.arrayBuffer();
        const buf = await new Promise((res, rej) => {         // callback form too: older Safari
          const p = new OAC(1, 1, 16000).decodeAudioData(bytes, res, rej);
          if (p && p.then) p.then(res, rej);
        });
        pcm = [buf.getChannelData(0)]; rate = buf.sampleRate; used = "backup";
        let pk = 0; const d = pcm[0];
        for (let i = 0; i < d.length; i += 1024) { let s = 0, n = 0; for (let j = i; j < Math.min(d.length, i + 1024); j++, n++) s += d[j] * d[j]; pk = Math.max(pk, Math.sqrt(s / n)); }
        this.peak = pk;
      } catch (e) { used = "backup_failed:" + (e && e.name); }
    }
    try {
      api("/api/client_log", { event: "voice", info: { secs: +secs.toFixed(1), engine_s: +got.toFixed(2), blocks: this.blocks,
        ctx: m.ctx.state, used, backup_bytes: backupBlob ? backupBlob.size : 0, peak: +this.peak.toFixed(4) } }).catch(() => {});
    } catch (e) {}
    if (this.peak < 0.004) {
      this.onState(false, "", "The microphone only picked up silence. In Windows Settings → System → Sound → Input, check the microphone and its volume, then try again.");
      return;
    }
    this.onInterim("Turning your words into text…");
    const wav = encodeWav(pcm, rate, 16000);
    let text = "", reason = null;
    try {
      const r = await fetch("/api/stt", { method: "POST", headers: { "Content-Type": "audio/wav" }, body: wav });
      const j = await r.json();
      if (r.ok) text = j.text || "";
      else reason = j.error === "missing_permission"
        ? "Voice input isn't set up on this computer yet (run setup_voice.py), and the ElevenLabs key has no 'Speech to Text' permission. For now, type your question."
        : j.error === "no_key" ? "Voice input isn't set up on this computer yet (run setup_voice.py). For now, type your question."
        : j.error === "too_short" ? SR_ERRORS["no-speech"] : "Voice input failed: " + j.error;
    } catch (e) { reason = "Voice input failed: the game server didn't answer."; }
    if (!text && !reason) reason = "I heard you, but couldn't make out any words. Speak a little closer to the microphone and try again.";
    this.onState(false, text, reason);
  },
};

// Float samples at `rate` → 16-bit mono WAV at `outRate` (averaging down-sampler: speech only needs 16 kHz)
function encodeWav(chunks, rate, outRate) {
  const n = chunks.reduce((a, c) => a + c.length, 0);
  const all = new Float32Array(n);
  let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
  const ratio = rate / outRate, len = Math.floor(n / ratio);
  const buf = new ArrayBuffer(44 + len * 2), v = new DataView(buf);
  const str = (p, s) => { for (let i = 0; i < s.length; i++) v.setUint8(p + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + len * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, outRate, true);
  v.setUint32(28, outRate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, len * 2, true);
  for (let i = 0; i < len; i++) {
    const a = Math.floor(i * ratio), b = Math.min(n, Math.floor((i + 1) * ratio));
    let s = 0; for (let j = a; j < b; j++) s += all[j];
    const x = Math.max(-1, Math.min(1, s / Math.max(1, b - a)));
    v.setInt16(44 + i * 2, x < 0 ? x * 0x8000 : x * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

// A looping background sound whose level can go above the file's own loudness (1 = as recorded, up to 3):
// played through a Web Audio gain, since an <audio> element's volume stops at 100%.
// Background sound name (a place, or "bell") → its file in web/sfx/ (the author's recordings, 2026-12-08).
// The Bell Tower plays the garden recording (with its own levels) and the bell on top.
const AMB_FILE = { square: "town_square", bakery: "bakery", bell_tower: "garden", warehouse: "repair_shop",
                   garden: "garden", theater: "theater", bell: "bell" };

// All background sounds are this much quieter than their slider says (author, 2026-12-08: "lower overall").
const AMB_MASTER = 0.5;
// Background sounds play as decoded Web Audio buffers, not <audio> elements: on the iPad an <audio> element's sound
// ignored the gain (5% was as loud as 100%, 2026-12-08). To keep memory small on the iPad a loop is decoded at
// 22.05 kHz, mixed to mono and cut to its first AMB_MAX_S seconds, with the end cross-faded into the start.
const AMB_MAX_S = 180, AMB_RATE = 22050, AMB_XFADE_S = 2;
const _ambBuffers = {};
function _ambBuffer(file, loop) {
  if (!_ambBuffers[file]) {
    _ambBuffers[file] = (async () => {
      const bytes = await (await fetch(`/web/sfx/${file}.mp3`)).arrayBuffer();
      const dec = await new Promise((ok, bad) =>
        new OfflineAudioContext(1, 1, AMB_RATE).decodeAudioData(bytes, ok, bad));
      const ch = dec.numberOfChannels, rate = dec.sampleRate;
      const xf = loop ? Math.floor(AMB_XFADE_S * rate) : 0;
      const take = Math.min(dec.length, Math.floor(AMB_MAX_S * rate) + xf);
      const len = Math.max(1, take - xf);
      const buf = Speech.ctx.createBuffer(1, len, rate);
      const outd = buf.getChannelData(0);
      const chans = [...Array(ch).keys()].map((c) => dec.getChannelData(c));
      const mono = (i) => { let s = 0; for (const d of chans) s += d[i]; return s / ch; };
      for (let i = 0; i < len; i++) outd[i] = mono(i);
      // the loop's end fades into its start, so the seam isn't heard
      for (let i = 0; i < xf && i < len && len + i < take; i++) {
        const t = i / xf;
        outd[i] = outd[i] * t + mono(len + i) * (1 - t);
      }
      return buf;
    })().catch((e) => { delete _ambBuffers[file]; throw e; });
  }
  return _ambBuffers[file];
}

// A background sound (a loop, or the bell once). Same shape as before: node.audio has paused / ended / onended /
// pause(), node.set(level), node.play(), node.stop().
function loopSound(name, loop = true) {
  const file = AMB_FILE[name] || name;
  const ctx = Speech.ctx || (Speech.audioOut(), Speech.ctx);
  const out = Speech.audioOut();
  const gain = ctx.createGain();
  gain.gain.value = 0;
  gain.connect(out);
  const state = { paused: true, ended: false, onended: null, pause: () => halt() };
  const node = { audio: state, gain, level: 0 };
  let src = null, startedAt = 0, offset = 0, buf = null, seq = 0;
  const halt = () => {
    seq++;
    if (src) {
      if (buf) offset = (offset + ctx.currentTime - startedAt) % buf.duration;
      try { src.onended = null; src.stop(); } catch (e) {}
      src = null;
    }
    state.paused = true;
  };
  node.set = (v) => { node.level = v; gain.gain.value = v * AMB_MASTER; };
  node.play = async () => {
    if (!state.paused || state.ended) return;
    state.paused = false;
    const my = ++seq;
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    try { buf = await _ambBuffer(file, loop); } catch (e) { state.paused = true; return; }
    if (my !== seq || state.paused) return;
    src = ctx.createBufferSource();
    src.buffer = buf;
    src.loop = loop;
    src.connect(gain);
    if (!loop) src.onended = () => { src = null; state.paused = true; state.ended = true; if (state.onended) state.onended(); };
    startedAt = ctx.currentTime;
    src.start(0, loop ? offset % buf.duration : offset);
  };
  node.stop = () => { halt(); try { gain.disconnect(); } catch (e) {} };
  return node;
}

// Background music (author, 2026-12-12): six songs in web/music/, played one after another and round again, from the
// opening to the end of the reveal. One level (Bot console → Background sounds → Music), the same while someone
// speaks. Goes through Speech.out, so it is in the recording's -game file; the game's Pause stops it with the rest
// (Pause suspends the audio engine). Each song is decoded at 44.1 kHz stereo (author, 2026-12-12: full quality) when
// it is needed (the next one a little ahead), and only the playing and the next song are kept (~60 MB each).
const MUSIC_FILES = ["1_background_piano", "2_among_peaks_and_breath", "3_coins_in_the_fountain",
                     "4_detective_documentary", "5_dreamers", "6_piano_arpeggios"];
const MUSIC_RATE = 44100;
// Per-song correction so the six sound about as loud as each other (measured 2026-12-12, gated average loudness:
// -19.3, -36.4, -15.1, -13.2, -17.0, -18.9 dB). All are brought to about -19 dB, the two piano pieces; song 2 is
// raised only +14 dB (its peaks reach -0.3 dB, more would clip) and stays a little quieter, at about -22 dB.
const MUSIC_GAIN_DB = [0, 14, -4, -6, -2, -0.5];
const Music = {
  playing: false,
  level: 0.5,              // the slider's value (1 = as recorded); AMB_MASTER applies, like the background sounds
  idx: 0,
  gain: null, src: null, _bufs: {}, _seq: 0,
  _decode(i) {
    if (!this._bufs[i]) {
      this._bufs[i] = fetch(`/web/music/${MUSIC_FILES[i]}.mp3`).then((r) => r.arrayBuffer())
        .then((bytes) => new Promise((ok, bad) => new OfflineAudioContext(2, 1, MUSIC_RATE).decodeAudioData(bytes, ok, bad)))
        .catch((e) => { delete this._bufs[i]; throw e; });
    }
    return this._bufs[i];
  },
  _keep(i) {               // forget every song except this one and the next
    const next = (i + 1) % MUSIC_FILES.length;
    for (const k of Object.keys(this._bufs)) if (+k !== i && +k !== next) delete this._bufs[k];
  },
  set(v) {
    v = Math.max(0, Number(v) || 0);
    if (v === this.level) return;          // (called on every screen update; only a change moves the gain)
    this.level = v;
    if (this.gain) this.gain.gain.setTargetAtTime(this.playing ? this.level * AMB_MASTER : 0, Speech.ctx.currentTime, 0.1);
  },
  async start() {
    if (this.playing) return;
    this.playing = true;
    const ctx = Speech.ctx || (Speech.audioOut(), Speech.ctx);
    if (!this.gain) { this.gain = ctx.createGain(); this.gain.connect(Speech.audioOut()); }
    this.gain.gain.cancelScheduledValues(ctx.currentTime);
    this.gain.gain.setValueAtTime(0, ctx.currentTime);
    this.gain.gain.linearRampToValueAtTime(this.level * AMB_MASTER, ctx.currentTime + 2);   // fades in
    this._play(this.idx, ++this._seq);
  },
  async _play(i, seq) {
    let buf;
    try { buf = await this._decode(i); } catch (e) { buf = null; }
    if (seq !== this._seq || !this.playing) return;
    if (!buf) { setTimeout(() => { if (seq === this._seq) this._play((i + 1) % MUSIC_FILES.length, seq); }, 1000); return; }
    const ctx = Speech.ctx;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    const trim = ctx.createGain();                       // this song's loudness correction
    trim.gain.value = Math.pow(10, (MUSIC_GAIN_DB[i] || 0) / 20);
    src.connect(trim); trim.connect(this.gain);
    src.onended = () => {
      try { trim.disconnect(); } catch (e) {}
      if (seq !== this._seq || this.src !== src) return;
      this.idx = (i + 1) % MUSIC_FILES.length;        // the next song, and round again after the sixth
      this._play(this.idx, seq);
    };
    this.src = src; this.idx = i;
    src.start();
    this._keep(i);
    setTimeout(() => { if (seq === this._seq && this.src === src) this._decode((i + 1) % MUSIC_FILES.length).catch(() => {}); }, 5000);
  },
  // Fades out (about 2 s) and stops; the next start() begins again with the first song
  stop() {
    if (!this.playing) return;
    this.playing = false;
    const seq = ++this._seq, src = this.src, ctx = Speech.ctx;
    this.gain.gain.cancelScheduledValues(ctx.currentTime);
    this.gain.gain.setTargetAtTime(0, ctx.currentTime, 0.5);
    setTimeout(() => { if (src) { try { src.onended = null; src.stop(); } catch (e) {} } if (this.src === src) this.src = null; }, 2500);
    this.idx = 0;
  },
};

function connectEvents(handler) {
  let es;
  const open = () => {
    es = new EventSource("/api/events");
    es.onmessage = (m) => { try { handler(JSON.parse(m.data)); } catch (e) {} };
    es.onerror = () => { es.close(); setTimeout(open, 2000); };
  };
  open();
}

// Any tap or click wakes the audio engine (the browser only allows sound after one; iOS also stops it when the
// screen locks or another app plays). The first one also plays a silent sound, which older iPads need to unlock.
// Not while the game is paused: Pause keeps the engine stopped.
let _audioUnlocked = false;
function wakeAudio() {
  try {
    Speech.audioOut();
    const ctx = Speech.ctx;
    if (ctx.state !== "running" && !Speech._ctxPaused) ctx.resume().catch(() => {});
    if (!_audioUnlocked) {
      _audioUnlocked = true;
      const s = ctx.createBufferSource();
      s.buffer = ctx.createBuffer(1, 1, 22050);
      s.connect(ctx.destination); s.start(0);
    }
  } catch (e) {}
}
["pointerdown", "touchend", "click", "keydown"].forEach((ev) => document.addEventListener(ev, wakeAudio, { passive: true }));
