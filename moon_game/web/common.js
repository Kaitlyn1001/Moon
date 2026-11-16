// Shared front-end helpers: API calls, the one-voice-at-a-time speech player, and the
// push-to-talk recorder. Nothing in here changes game rules; it only calls server endpoints.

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
  lastLevelSent: 0,

  cancel() {
    this.job++;
    if (this.audio) { try { this.audio.pause(); } catch (e) {} this.audio = null; }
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
      if (Recorder.active) return;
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

  async _eleven(speaker, text, job) {
    let r;
    try { r = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ speaker, text }) }); }
    catch (e) { return false; }
    if (!r.ok) {
      let msg = "ElevenLabs voice failed";
      try { msg = (await r.json()).error || msg; } catch (e) {}
      this.onTtsError(speaker, msg);
      return false;
    }
    this.ttsOk = true;
    const blob = await r.blob();
    if (job !== this.job) return true;
    const url = URL.createObjectURL(blob);
    const a = new Audio(url);
    this.audio = a;
    let analyser = null, data = null;
    try {
      this.ctx = this.ctx || new (window.AudioContext || window.webkitAudioContext)();
      if (this.ctx.state === "suspended") this.ctx.resume();
      const src = this.ctx.createMediaElementSource(a);
      analyser = this.ctx.createAnalyser();
      analyser.fftSize = 512;
      src.connect(analyser); analyser.connect(this.ctx.destination);
      data = new Uint8Array(analyser.fftSize);
    } catch (e) { analyser = null; }
    return new Promise((resolve) => {
      let raf;
      const tick = () => {
        if (analyser) {
          analyser.getByteTimeDomainData(data);
          let s = 0; for (const v of data) s += (v - 128) * (v - 128);
          const level = Math.min(100, Math.sqrt(s / data.length) * 2.2);
          document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level } }));
          const now = performance.now();
          if (speaker !== "narrator" && now - this.lastLevelSent > 120) { this.lastLevelSent = now; api("/api/hw/level", { bot_id: speaker, level }).catch(() => {}); }
        }
        raf = requestAnimationFrame(tick);
      };
      const done = () => { cancelAnimationFrame(raf); URL.revokeObjectURL(url); document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level: 0 } })); resolve(true); };
      a.onended = done; a.onerror = done; a.onpause = done;
      a.play().then(tick).catch((e) => {
        if (e && e.name === "NotAllowedError") this.onTtsError(speaker, "the browser blocked sound. Click anywhere on the page once to allow it.");
        done();
      });
    });
  },

  _browser(speaker, text, job) {
    if (!window.speechSynthesis) return new Promise((r) => setTimeout(r, Math.min(6000, text.length * 120)));
    return new Promise((resolve) => {
      const u = new SpeechSynthesisUtterance(text);
      u.lang = this.lang === "zh" ? "zh-CN" : "en-US";
      const voices = speechSynthesis.getVoices().filter((v) => v.lang.startsWith(this.lang === "zh" ? "zh" : "en"));
      const idx = { narrator: 0, bot_1: 1, bot_2: 2, bot_3: 3, bot_4: 4, ben: 5, iris: 6, nora: 7 }[speaker] || 0;
      if (voices.length) u.voice = voices[idx % voices.length];
      u.pitch = { narrator: 1, bot_1: 0.9, bot_2: 1.3, bot_3: 1.1, bot_4: 0.7, ben: 0.8, iris: 1.2, nora: 1.4 }[speaker] || 1;
      u.rate = 1.05;
      let flap = setInterval(() => document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level: 30 + Math.random() * 50 } })), 120);
      let fin = false; const done = () => { if (fin) return; fin = true; clearInterval(flap); clearInterval(guard); document.dispatchEvent(new CustomEvent("mouth", { detail: { speaker, level: 0 } })); resolve(); };
      u.onend = done; u.onerror = done;
      const deadline = Date.now() + 4000 + text.length * 300;   // some browsers never fire onend
      const guard = setInterval(() => { if (job !== this.job || Date.now() > deadline) { clearInterval(guard); speechSynthesis.cancel(); done(); } }, 200);
      speechSynthesis.speak(u);
    });
  },

  // Run a server script: fetch each line in order (the next one is requested while the
  // current one plays), show it, speak it. Returns "done" or "cancelled".
  // Three knocks on a wooden door, synthesised (no audio file needed). Each knock is a short
  // burst of filtered noise (the "tock") plus a 220-330 Hz body, so laptop speakers can play it.
  async knock() {
    this.onLine("narrator", "*knock knock knock*", "sfx");
    try {
      this.ctx = this.ctx || new (window.AudioContext || window.webkitAudioContext)();
      const ctx = this.ctx;
      if (ctx.state === "suspended") await ctx.resume();
      const t0 = ctx.currentTime + 0.05;
      const noise = ctx.createBuffer(1, Math.floor(ctx.sampleRate * 0.08), ctx.sampleRate);
      const d = noise.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / d.length, 3);
      [0, 0.24, 0.48].forEach((dt, k) => {
        const t = t0 + dt;
        const n = ctx.createBufferSource(); n.buffer = noise;
        const bp = ctx.createBiquadFilter(); bp.type = "bandpass"; bp.frequency.value = 900 - k * 60; bp.Q.value = 1.2;
        const ng = ctx.createGain(); ng.gain.value = 1.6;
        n.connect(bp); bp.connect(ng); ng.connect(ctx.destination); n.start(t);
        const o = ctx.createOscillator(), og = ctx.createGain();
        o.type = "sine"; o.frequency.setValueAtTime(330 - k * 20, t); o.frequency.exponentialRampToValueAtTime(220, t + 0.09);
        og.gain.setValueAtTime(0.0001, t); og.gain.exponentialRampToValueAtTime(0.7, t + 0.004);
        og.gain.exponentialRampToValueAtTime(0.0001, t + 0.13);
        o.connect(og); og.connect(ctx.destination); o.start(t); o.stop(t + 0.15);
      });
    } catch (e) {}
    await new Promise((r) => setTimeout(r, 1100));
  },

  async run(script) {
    this.cancel();
    const job = this.job;
    const items = script.items || [];
    const fetchLine = (it) => it.kind === "sfx" ? Promise.resolve({ sfx: it.sfx }) : api("/api/line", { script_id: script.id, item: it });
    let next = items.length ? fetchLine(items[0]) : null;
    for (let i = 0; i < items.length; i++) {
      const res = await next;
      if (job !== this.job) return "cancelled";
      next = i + 1 < items.length ? fetchLine(items[i + 1]) : null;
      if (res && res.sfx === "knock") { await this.knock(); continue; }
      if (!res || res.cancelled || !res.text) continue;
      this.onLine(items[i].speaker, res.text, res.source);
      await this.say(items[i].speaker, res.text, job);
      if (job !== this.job) return "cancelled";
    }
    return "done";
  },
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
  "network": "Speech recognition needs an internet connection. Check the network, or type your question.",
  "no-speech": "I didn't hear anything. Press the mic, speak, then press it again.",
};

const Recorder = {
  active: false,
  rec: null,
  media: null,
  chunks: [],
  finalText: "",
  engine: (SR_CLASS && IS_CHROMIUM) ? "browser" : "server",
  onState: () => {},
  onInterim: () => {},
  supported: !!(SR_CLASS || (navigator.mediaDevices && window.MediaRecorder)),

  start(lang) {
    if (!this.supported) return false;
    Speech.cancel();
    this.finalText = "";
    this.error = null;
    return this.engine === "browser" ? this._startBrowser(lang) : this._startServer();
  },

  stop() {
    if (!this.active) return;
    this.active = false;
    if (this.engine === "browser") {
      const rec = this.rec;
      rec.onend = () => this.onState(false, this.finalText.trim(), this.error && SR_ERRORS[this.error]);
      try { rec.stop(); } catch (e) { this.onState(false, this.finalText.trim()); }
    } else if (this.media) {
      try { this.media.stop(); } catch (e) { this.onState(false, "", "The recording could not be stopped."); }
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
      // The browser engine refused to work here: switch to recording + server transcription
      if (["service-not-allowed", "network"].includes(this.error) && navigator.mediaDevices) this.engine = "server";
      this.onState(false, this.finalText.trim(), this.error && SR_ERRORS[this.error]);
    };
    this.active = true;
    try { this.rec.start(); } catch (e) { this.active = false; return false; }
    this.onState(true);
    return true;
  },

  async _startServer() {
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      this.onState(false, "", SR_ERRORS["not-allowed"]);
      return false;
    }
    this.chunks = [];
    this.media = new MediaRecorder(stream);
    this.media.ondataavailable = (e) => { if (e.data && e.data.size) this.chunks.push(e.data); };
    this.media.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      const blob = new Blob(this.chunks, { type: this.media.mimeType || "audio/webm" });
      this.onInterim("Turning your words into text…");
      let text = "", reason = null;
      try {
        const r = await fetch("/api/stt", { method: "POST", headers: { "Content-Type": blob.type }, body: blob });
        const j = await r.json();
        if (r.ok) text = j.text || "";
        else reason = j.error === "missing_permission"
          ? "Voice input needs the 'Speech to Text' permission on your ElevenLabs API key (or use Chrome). For now, type your question."
          : j.error === "no_key" ? "Voice input needs an ElevenLabs key (Bot console → API keys), or use Chrome."
          : j.error === "too_short" ? SR_ERRORS["no-speech"] : "Voice input failed: " + j.error;
      } catch (e) { reason = "Voice input failed: the game server didn't answer."; }
      if (!text && !reason) reason = SR_ERRORS["no-speech"];
      this.onState(false, text, reason);
    };
    this.media.start();
    this.active = true;
    this.onInterim("Listening… press the mic again when you're done.");
    this.onState(true);
    return true;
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

document.addEventListener("pointerdown", () => {
  try {
    Speech.ctx = Speech.ctx || new (window.AudioContext || window.webkitAudioContext)();
    if (Speech.ctx.state === "suspended") Speech.ctx.resume();
  } catch (e) {}
}, { once: true });
