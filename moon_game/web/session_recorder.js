// Session recording (2026-12-01): the game's own sound (every voice, sound effect and background loop, i.e.
// everything that goes through Speech.out) and a microphone (the DJI Mic 3 receiver, or any other input) are
// mixed in the page's audio graph and encoded to one MP3, which is written straight into a file the player
// picks on their hard drive (File System Access API, Chrome / Edge). Without that API the MP3 is kept in
// memory and downloaded when the recording stops.
//
// Mix:  Speech.out ──► gameGain ─┐
//                                 ├─► tap (ScriptProcessor) ─► mp3_worker.js ─► file
//       mic ──────────► micGain ──┘
// The microphone is never sent to the speakers (no feedback); the tap's own output is silent.
// Not captured: the browser's built-in stand-in voice (only used when ElevenLabs is unreachable).

const SessionRec = {
  active: false,
  handle: null,          // FileSystemFileHandle chosen by the player
  writable: null,
  memory: null,          // chunks kept in memory when the browser can't write to a file
  worker: null,
  started: 0,
  bytes: 0,
  KBPS: 192,
  nodes: {},
  micStream: null,
  _writes: Promise.resolve(),

  canPickFile() { return typeof window.showSaveFilePicker === "function"; },

  suggestedName() {
    const d = new Date(), p = (n) => String(n).padStart(2, "0");
    return `moon-session-${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}-${p(d.getMinutes())}.mp3`;
  },

  async chooseFile() {
    if (!this.canPickFile()) throw new Error("This browser can't save straight to a file; the MP3 will be downloaded when you stop.");
    this.handle = await window.showSaveFilePicker({
      suggestedName: this.suggestedName(),
      types: [{ description: "MP3 audio", accept: { "audio/mpeg": [".mp3"] } }],
    });
    return this.handle.name;
  },

  // Microphones by name (names only appear once the browser has been allowed to use the microphone)
  async listMics() {
    let devs = await navigator.mediaDevices.enumerateDevices();
    if (!devs.some((d) => d.kind === "audioinput" && d.label)) {
      try { (await navigator.mediaDevices.getUserMedia({ audio: true })).getTracks().forEach((t) => t.stop()); } catch (e) {}
      devs = await navigator.mediaDevices.enumerateDevices();
    }
    return devs.filter((d) => d.kind === "audioinput" && d.deviceId !== "communications");
  },

  isDji(label) { return /dji|mic ?3|wireless mic/i.test(label || ""); },

  async start({ micId, gameLevel = 1, micLevel = 1 } = {}) {
    if (this.active) return;
    const out = Speech.audioOut();
    const ac = Speech.ctx;
    if (ac.state === "suspended") await ac.resume();

    // The microphone: raw, no echo cancelling / noise suppression / auto gain (they would pump the voices)
    this.micStream = null;
    if (micId !== "none") {
      this.micStream = await navigator.mediaDevices.getUserMedia({ audio: {
        deviceId: micId ? { exact: micId } : undefined, channelCount: { ideal: 2 },
        echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
    }

    // The file (or memory)
    this.memory = null;
    if (this.handle) {
      this.writable = await this.handle.createWritable();      // replaces the file's old contents
    } else {
      this.writable = null; this.memory = [];
    }

    // The encoder
    this.worker = new Worker("/web/mp3_worker.js");
    this.worker.postMessage({ cmd: "init", rate: ac.sampleRate, kbps: this.KBPS });
    this.bytes = 0;
    this._writes = Promise.resolve();
    this.worker.onmessage = (e) => {
      if (e.data.mp3) {
        const chunk = e.data.mp3;
        this.bytes += chunk.length;
        if (this.writable) this._writes = this._writes.then(() => this.writable.write(chunk)).catch((err) => this._fail(err));
        else this.memory.push(chunk);
      }
      if (e.data.done && this._onFlushed) this._onFlushed();
    };

    // The mix
    const n = this.nodes = {};
    n.mix = ac.createGain();
    n.game = ac.createGain(); n.game.gain.value = gameLevel;
    out.connect(n.game); n.game.connect(n.mix);
    n.gameMeter = ac.createAnalyser(); n.gameMeter.fftSize = 1024; n.game.connect(n.gameMeter);
    if (this.micStream) {
      n.micSrc = ac.createMediaStreamSource(this.micStream);
      n.mic = ac.createGain(); n.mic.gain.value = micLevel;
      n.micSrc.connect(n.mic); n.mic.connect(n.mix);
      n.micMeter = ac.createAnalyser(); n.micMeter.fftSize = 1024; n.mic.connect(n.micMeter);
    }
    n.tap = ac.createScriptProcessor(4096, 2, 2);
    n.tap.onaudioprocess = (ev) => {
      if (!this.active) return;
      const ib = ev.inputBuffer;
      const left = new Float32Array(ib.getChannelData(0));
      const right = new Float32Array(ib.numberOfChannels > 1 ? ib.getChannelData(1) : ib.getChannelData(0));
      this.worker.postMessage({ cmd: "pcm", left, right }, [left.buffer, right.buffer]);
    };
    n.silent = ac.createGain(); n.silent.gain.value = 0;
    n.mix.connect(n.tap); n.tap.connect(n.silent); n.silent.connect(ac.destination);

    this.active = true;
    this.started = Date.now();
    window.addEventListener("beforeunload", this._warn);
  },

  setLevels(gameLevel, micLevel) {
    if (this.nodes.game) this.nodes.game.gain.value = gameLevel;
    if (this.nodes.mic) this.nodes.mic.gain.value = micLevel;
  },

  // 0-1 loudness of each source while recording (for the meters)
  levels() {
    const rms = (a) => {
      if (!a) return null;
      const d = new Float32Array(a.fftSize); a.getFloatTimeDomainData(d);
      let s = 0; for (const v of d) s += v * v;
      return Math.min(1, Math.sqrt(s / d.length) * 4);
    };
    return { game: rms(this.nodes.gameMeter), mic: rms(this.nodes.micMeter) };
  },

  // Stops, finishes the MP3 and closes the file. Returns {name, bytes, seconds, downloaded}.
  async stop() {
    if (!this.active) return null;
    this.active = false;
    window.removeEventListener("beforeunload", this._warn);
    const seconds = Math.round((Date.now() - this.started) / 1000);
    const n = this.nodes;
    try { Speech.out.disconnect(n.game); } catch (e) {}
    try { n.mix.disconnect(); n.tap.disconnect(); n.silent.disconnect(); if (n.micSrc) n.micSrc.disconnect(); } catch (e) {}
    if (this.micStream) this.micStream.getTracks().forEach((t) => t.stop());
    this.micStream = null;
    await new Promise((r) => { this._onFlushed = r; this.worker.postMessage({ cmd: "flush" }); setTimeout(r, 5000); });
    this._onFlushed = null;
    this.worker.terminate(); this.worker = null;
    let name, downloaded = false;
    if (this.writable) {
      await this._writes;
      await this.writable.close();          // the file only appears complete on disk once it is closed
      this.writable = null;
      name = this.handle.name;
    } else {
      name = this.suggestedName();
      const url = URL.createObjectURL(new Blob(this.memory, { type: "audio/mpeg" }));
      const a = document.createElement("a"); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      this.memory = null; downloaded = true;
    }
    this.nodes = {};
    return { name, bytes: this.bytes, seconds, downloaded };
  },

  _fail(err) {
    console.error("Session recording: writing the file failed", err);
    if (this.onError) this.onError(err);
  },

  _warn(e) { e.preventDefault(); e.returnValue = "A recording is running."; return e.returnValue; },
};

// ------------------------------------------------------------------ the Record window on the game page
(function recordUi() {
  const $ = (s) => document.querySelector(s);
  if (!$("#recModal")) return;
  const fmtTime = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  const fmtSize = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.round(b / 1e3)} KB`;
  const store = { get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } },
                  set(k, v) { try { localStorage.setItem(k, v); } catch (e) {} } };
  let timer = null;

  const status = (t, bad) => { $("#recStatus").textContent = t; $("#recStatus").classList.toggle("bad", !!bad); };
  const levels = () => [Number($("#recGameLvl").value) / 100, Number($("#recMicLvl").value) / 100];

  async function fillMics() {
    const sel = $("#recMic");
    const keep = sel.value || store.get("moonRecMic", "");
    try {
      const mics = await SessionRec.listMics();
      sel.innerHTML = "";
      for (const m of mics) {
        const o = document.createElement("option");
        o.value = m.deviceId; o.textContent = m.label || "Microphone";
        sel.appendChild(o);
      }
      const none = document.createElement("option"); none.value = "none"; none.textContent = "No microphone (game sound only)";
      sel.appendChild(none);
      const dji = mics.find((m) => SessionRec.isDji(m.label));
      sel.value = [...sel.options].some((o) => o.value === keep) ? keep : (dji ? dji.deviceId : (mics[0] ? mics[0].deviceId : "none"));
      $("#recDjiHint").classList.toggle("hidden", !!dji);
    } catch (e) {
      status("Couldn't list the microphones: " + e.message, true);
    }
  }

  function showFile() {
    $("#recFile").textContent = SessionRec.handle ? SessionRec.handle.name
      : (SessionRec.canPickFile() ? "No file chosen yet" : "This browser will download the MP3 when you stop");
  }

  function paint() {
    const on = SessionRec.active;
    $("#recToggle").textContent = on ? "■ Stop recording" : "● Start recording";
    $("#recToggle").classList.toggle("on", on);
    $("#recChoose").disabled = on; $("#recMic").disabled = on;
    $("#recBadge").classList.toggle("hidden", !on);
  }

  function tick() {
    if (!SessionRec.active) return;
    const s = Math.round((Date.now() - SessionRec.started) / 1000);
    $("#recBadgeTime").textContent = fmtTime(s);
    status(`Recording… ${fmtTime(s)} · ${fmtSize(SessionRec.bytes)}`);
    const l = SessionRec.levels();
    $("#recGameMeter").style.width = `${Math.round((l.game || 0) * 100)}%`;
    $("#recMicMeter").style.width = `${Math.round((l.mic || 0) * 100)}%`;
  }

  async function open() {
    $("#recModal").classList.remove("hidden");
    showFile(); paint();
    if (!SessionRec.active) { await fillMics(); status(""); }
  }

  $("#btnRecord").addEventListener("click", open);
  $("#recBadge").addEventListener("click", open);
  $("#recClose").onclick = () => $("#recModal").classList.add("hidden");
  $("#recRefresh").onclick = fillMics;
  $("#recMic").onchange = () => store.set("moonRecMic", $("#recMic").value);
  for (const id of ["#recGameLvl", "#recMicLvl"]) {
    const el = $(id);
    el.value = store.get("moonRec" + id.slice(4), el.value);
    const show = () => { el.nextElementSibling.textContent = `${el.value}%`; };
    show();
    el.oninput = () => { show(); store.set("moonRec" + id.slice(4), el.value); SessionRec.setLevels(...levels()); };
  }
  $("#recChoose").onclick = async () => {
    try { await SessionRec.chooseFile(); showFile(); status(""); }
    catch (e) { if (e.name !== "AbortError") status(e.message, true); }
  };
  SessionRec.onError = (e) => status("Writing the file failed: " + e.message + ". Stop and choose another file.", true);

  $("#recToggle").onclick = async () => {
    if (SessionRec.active) {
      $("#recToggle").disabled = true;
      status("Finishing the MP3…");
      clearInterval(timer);
      try {
        const r = await SessionRec.stop();
        status(r.downloaded ? `Saved ${fmtTime(r.seconds)} (${fmtSize(r.bytes)}) — downloaded as ${r.name}.`
                            : `Saved ${fmtTime(r.seconds)} (${fmtSize(r.bytes)}) to ${r.name}.`);
        SessionRec.handle = null;          // the next recording asks for a new file, so this one is never overwritten
        showFile();
      } catch (e) { status("Stopping failed: " + e.message, true); }
      $("#recToggle").disabled = false;
      paint();
      return;
    }
    try {
      if (!SessionRec.handle && SessionRec.canPickFile()) { await SessionRec.chooseFile(); showFile(); }
      const [gameLevel, micLevel] = levels();
      await SessionRec.start({ micId: $("#recMic").value, gameLevel, micLevel });
      timer = setInterval(tick, 100);
      paint(); tick();
    } catch (e) {
      if (e.name === "AbortError") return;           // the file dialog was closed
      status(e.name === "NotAllowedError" ? "The browser wasn't allowed to use the microphone or the file." : "Couldn't start: " + e.message, true);
      paint();
    }
  };
  navigator.mediaDevices && navigator.mediaDevices.addEventListener &&
    navigator.mediaDevices.addEventListener("devicechange", () => { if (!SessionRec.active && !$("#recModal").classList.contains("hidden")) fillMics(); });
})();
