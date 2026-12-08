// Session recording: one MP3 per game, made by the window that plays the game, saved by the game server in the
// "recordings" folder on the game computer.
//   - the game's own sound, taken inside the page (every voice, sound effect and background loop: everything that
//     goes through Speech.out), never through a microphone
//   - the player's voice, ONLY while they talk to the game (the mic button): the same microphone
//     stream the voice input uses (author, 2026-12-08: the DJI mic had been open all game and recorded the
//     speakers as well). The microphone is the one chosen in the Record window (the DJI receiver when found),
//     and voice input uses it too.
// Automatic (default on, per device): starts when a game starts and stops when it ends (or on Restart).
// The Record window (gear menu) also has a manual Start / Stop.
//
// Mix:  Speech.out ──────────────────► gameGain ─┐
//                                                 ├─► tap (ScriptProcessor) ─► mp3_worker.js ─► server ─► …mp3
//       voice-input mic (while talking) ► micGain ─┘
// The microphone is never sent to the speakers (no feedback); the tap's own output is silent.

const SessionRec = {
  active: false,
  part: null,            // "mix" | "game" | "mic"
  id: null,              // the server's id for the open file
  name: "",
  folder: "",
  worker: null,
  started: 0,
  paused: false,         // the game is paused: nothing is written (the same file carries on at Resume)
  _pausedAt: 0,
  _pausedMs: 0,
  bytes: 0,            // MP3 bytes made
  sent: 0,               // MP3 bytes the server has saved
  KBPS: 192,
  nodes: {},
  micStream: null,
  _pending: [],
  _upload: Promise.resolve(),
  _timer: null,

  // Microphones by name (names only appear once the browser has been allowed to use the microphone)
  async listMics() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return [];
    let devs = await navigator.mediaDevices.enumerateDevices();
    if (!devs.some((d) => d.kind === "audioinput" && d.label)) {
      try { (await navigator.mediaDevices.getUserMedia({ audio: true })).getTracks().forEach((t) => t.stop()); } catch (e) {}
      if (typeof AudioRoute !== "undefined") AudioRoute.play();     // back to the connected speaker (iPad)
      devs = await navigator.mediaDevices.enumerateDevices();
    }
    return devs.filter((d) => d.kind === "audioinput" && d.deviceId !== "communications");
  },

  isDji(label) { return /dji|mic ?3|wireless mic|\brx\b|receiver/i.test(label || ""); },

  async _openMic(micId) {
    if (micId === "none" || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return null;
    try {
      // Raw: no echo cancelling / noise suppression / auto gain (they would pump the voices)
      return await navigator.mediaDevices.getUserMedia({ audio: {
        deviceId: micId ? { exact: micId } : undefined, channelCount: { ideal: 2 },
        echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
    } catch (e) {
      return null;           // no mic here (or not allowed): record without it
    }
  },

  // withGame: record the game's sound (only the window that plays it). Returns the file name, or null if there is
  // nothing to record (no game sound and no microphone).
  async start({ withGame = true, micId, gameLevel = 1, micLevel = 1, gameId } = {}) {
    if (this.active || this._starting) return this.name;
    this._starting = true;
    try { return await this._start({ withGame, micId, gameLevel, micLevel, gameId }); }
    finally { this._starting = false; }
  },

  async _start({ withGame, micId, gameLevel, micLevel, gameId }) {
    const out = Speech.audioOut();
    const ac = Speech.ctx;
    // Before any tap the browser keeps the audio engine stopped and resume() waits: don't wait for it (the
    // recording runs as soon as the engine does)
    if (ac.state === "suspended") { try { await Promise.race([ac.resume(), new Promise((r) => setTimeout(r, 500))]); } catch (e) {} }
    if (!withGame) return null;            // only the window that plays the game records (the player talks there)
    this.micId = micId;                    // "none" = don't record the player's voice
    const part = micId === "none" ? "game" : "mix";

    const r = await api("/api/rec/start", { part, game_id: gameId });
    this.gameId = gameId;
    if (!r || !r.ok) throw new Error("the game server didn't open a file");
    Object.assign(this, { id: r.id, name: r.name, folder: r.folder, part, bytes: 0, sent: 0, _pending: [], _upload: Promise.resolve() });

    // The encoder
    this.worker = new Worker("/web/mp3_worker.js");
    this.worker.postMessage({ cmd: "init", rate: ac.sampleRate, kbps: this.KBPS });
    this.worker.onmessage = (e) => {
      if (e.data.mp3) { this.bytes += e.data.mp3.length; this._pending.push(e.data.mp3); }
      if (e.data.done && this._onFlushed) this._onFlushed();
    };

    // The mix
    const n = this.nodes = {};
    n.mix = ac.createGain();
    if (withGame) {
      n.game = ac.createGain(); n.game.gain.value = gameLevel;
      out.connect(n.game); n.game.connect(n.mix);
      n.gameMeter = ac.createAnalyser(); n.gameMeter.fftSize = 1024; n.game.connect(n.gameMeter);
    }
    // The voice: connected only while the player talks (talk(), called by the voice input)
    n.mic = ac.createGain(); n.mic.gain.value = micLevel;
    n.mic.connect(n.mix);
    n.micMeter = ac.createAnalyser(); n.micMeter.fftSize = 1024; n.mic.connect(n.micMeter);
    n.tap = ac.createScriptProcessor(4096, 2, 2);
    n.tap.onaudioprocess = (ev) => {
      if (!this.active || this.paused) return;
      const ib = ev.inputBuffer;
      const left = new Float32Array(ib.getChannelData(0));
      const right = new Float32Array(ib.numberOfChannels > 1 ? ib.getChannelData(1) : ib.getChannelData(0));
      this.worker.postMessage({ cmd: "pcm", left, right }, [left.buffer, right.buffer]);
    };
    n.silent = ac.createGain(); n.silent.gain.value = 0;
    n.mix.connect(n.tap); n.tap.connect(n.silent); n.silent.connect(ac.destination);

    this.active = true;
    this.started = Date.now();
    this.paused = false; this._pausedMs = 0;
    this._timer = setInterval(() => this._send(), 1500);
    return this.name;
  },

  // Send what has been encoded so far, in order (a failed send is kept and tried again next time)
  _send() {
    if (!this._pending.length || !this.id) return this._upload;
    const chunks = this._pending; this._pending = [];
    const size = chunks.reduce((a, c) => a + c.length, 0);
    const body = new Uint8Array(size);
    let o = 0; for (const c of chunks) { body.set(c, o); o += c.length; }
    const id = this.id;
    this._upload = this._upload.then(() => fetch(`/api/rec/chunk?id=${id}`, { method: "POST", body })
      .then((r) => r.json()).then((j) => {
        if (j.ok) this.sent = j.bytes;
        else if (j.error === "no_recording") { if (this.id === id && this.onDropped) this.onDropped(); }   // closed by the server
        else throw new Error(j.error);
      })
      .catch((e) => { this._pending.unshift(body); if (this.onError) this.onError(e); }));
    return this._upload;
  },

  // Pause / resume with the game (the paused time is left out of the file)
  setPaused(on) {
    on = !!on;
    if (!this.active || on === this.paused) return;
    this.paused = on;
    if (on) this._pausedAt = Date.now();
    else this._pausedMs += Date.now() - this._pausedAt;
  },

  // Seconds recorded so far, paused time not counted
  seconds() {
    const pausedNow = this.paused ? Date.now() - this._pausedAt : 0;
    return Math.max(0, Math.round((Date.now() - this.started - this._pausedMs - pausedNow) / 1000));
  },

  // The microphone the voice input should use: the one chosen for recording ("" = the device's default)
  voiceMicId() {
    let v = this.micId;
    if (v === undefined) { try { v = localStorage.getItem("moonRecMic") || ""; } catch (e) { v = ""; } }
    return v === "none" ? "" : (v || "");
  },

  // The player starts / stops talking to the game. stream: the voice input's own microphone stream; "open": the
  // voice input has none to share (the browser's speech recognition), so open the microphone here; null: done.
  async talk(stream) {
    const n = this.nodes;
    const seq = this._talkSeq = (this._talkSeq || 0) + 1;
    if (n.micSrc) { try { n.micSrc.disconnect(); } catch (e) {} n.micSrc = null; }
    if (this._ownMic) { this._ownMic.getTracks().forEach((t) => t.stop()); this._ownMic = null; }
    if (!stream || !this.active || !n.mic || this.micId === "none") return;
    if (stream === "open") {
      stream = await this._openMic(this.voiceMicId());
      if (!stream) return;
      if (seq !== this._talkSeq || !this.active) { stream.getTracks().forEach((t) => t.stop()); return; }   // already done talking
      this._ownMic = stream;
    }
    try { n.micSrc = Speech.ctx.createMediaStreamSource(stream); n.micSrc.connect(n.mic); } catch (e) {}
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

  // Stops, finishes the MP3 and closes the file on the server. Returns {name, folder, bytes, seconds}.
  async stop() {
    if (!this.active) return null;
    const seconds = this.seconds();
    this.active = false;
    this.paused = false;
    clearInterval(this._timer);
    const n = this.nodes;
    try { if (n.game) Speech.out.disconnect(n.game); } catch (e) {}
    try { n.mix.disconnect(); n.tap.disconnect(); n.silent.disconnect(); if (n.micSrc) n.micSrc.disconnect(); } catch (e) {}
    if (this._ownMic) { this._ownMic.getTracks().forEach((t) => t.stop()); this._ownMic = null; }
    await new Promise((r) => { this._onFlushed = r; this.worker.postMessage({ cmd: "flush" }); setTimeout(r, 5000); });
    this._onFlushed = null;
    this.worker.terminate(); this.worker = null;
    await this._send();
    if (this._pending.length) await this._send();          // one more try for anything that failed
    const done = await api("/api/rec/stop", { id: this.id }).catch(() => null);
    const res = { name: this.name, folder: this.folder, bytes: this.bytes, seconds,
                  empty: !!(done && done.empty), dropped: !!(done && done.error === "no_recording") };
    this.id = null; this.nodes = {};
    return res;
  },
};

// ------------------------------------------------------------------ the Record window, and the automatic recording
(function recordUi() {
  const $ = (s) => document.querySelector(s);
  if (!$("#recModal")) return;
  const fmtTime = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  const fmtSize = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.round(b / 1e3)} KB`;
  const store = { get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } },
                  set(k, v) { try { localStorage.setItem(k, v); } catch (e) {} } };
  let timer = null, lastStatus = "";

  const status = (t, bad) => { lastStatus = t; $("#recStatus").textContent = t; $("#recStatus").classList.toggle("bad", !!bad); };
  const levels = () => [Number($("#recGameLvl").value) / 100, Number($("#recMicLvl").value) / 100];
  const auto = () => $("#recAuto").checked;
  // The microphone for the player's voice (recorded only while they talk; voice input uses it too): the one chosen
  // in the Record window on this device; if none was ever chosen, the DJI receiver when it is plugged in, else the
  // device's default microphone. "none" = don't record the voice.
  const micChoice = async () => {
    const v = store.get("moonRecMic", "");
    if (v) return v;
    try { const dji = (await SessionRec.listMics()).find((m) => SessionRec.isDji(m.label)); return dji ? dji.deviceId : ""; }
    catch (e) { return ""; }
  };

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
      const none = document.createElement("option"); none.value = "none"; none.textContent = "Don't record my voice (game sound only)";
      sel.appendChild(none);
      const dji = mics.find((m) => SessionRec.isDji(m.label));
      sel.value = keep && [...sel.options].some((o) => o.value === keep) ? keep : (dji ? dji.deviceId : (mics[0] ? mics[0].deviceId : "none"));
      $("#recDjiHint").classList.toggle("hidden", !!dji || !mics.length);
      $("#recNoMicHint").classList.toggle("hidden", mics.length > 0);
    } catch (e) {
      $("#recNoMicHint").classList.remove("hidden");
    }
  }

  function paint() {
    const on = SessionRec.active;
    $("#recToggle").textContent = on ? "■ Stop recording" : "● Start recording";
    $("#recToggle").classList.toggle("on", on);
    $("#recBadge").classList.toggle("hidden", !on);
    $("#recFile").textContent = on ? SessionRec.name : (SessionRec.folder || "the recordings folder on the game computer");
  }

  function tick() {
    if (!SessionRec.active) return;
    const s = SessionRec.seconds();
    $("#recBadgeTime").textContent = fmtTime(s);
    $("#recBadgeLabel").textContent = SessionRec.paused ? "PAUSED" : "REC";
    $("#recBadge").classList.toggle("paused", SessionRec.paused);
    const what = SessionRec.micId === "none" ? "game sound" : "game sound + your voice while you talk";
    status(SessionRec.paused ? `Paused with the game (${fmtTime(s)} recorded) · carries on into the same file at Resume`
                             : `Recording ${what}… ${fmtTime(s)} · ${fmtSize(SessionRec.sent)} saved`);
    const l = SessionRec.levels();
    $("#recGameMeter").style.width = `${Math.round((l.game || 0) * 100)}%`;
    $("#recMicMeter").style.width = `${Math.round((l.mic || 0) * 100)}%`;
  }

  // start: from the window's button or automatically; this window records game sound only if it plays the game
  async function startRec(why) {
    if (SessionRec.active) return;
    const playsGame = typeof isController === "undefined" ? true : isController;
    try {
      const [gameLevel, micLevel] = levels();
      const name = await SessionRec.start({ withGame: playsGame, micId: await micChoice(), gameLevel, micLevel,
                                            gameId: (typeof S !== "undefined" && S) ? S.game_id : undefined });
      if (!name) { if (why === "button") status("This window doesn't play the game: the window that plays it records (game sound + your voice while you talk).", true); return; }
      if (typeof S !== "undefined" && S && S.paused) SessionRec.setPaused(true);
      timer = setInterval(tick, 200);
      paint(); tick();
      // Say what is being recorded: "game sound only" was easy to miss (2026-12-08: the iPad recorded no mic and
      // the player only found out afterwards)
      if (why !== "button" && typeof toast === "function") {
        toast(SessionRec.micId === "none"
          ? "● Recording game sound only (your voice is off: ⚙ → Record audio… → choose the microphone)"
          : "● Recording: game sound + your voice while you talk", SessionRec.micId === "none" ? 7000 : 3000);
      }
    } catch (e) {
      status("Couldn't start recording: " + e.message, true);
      paint();
    }
  }

  async function stopRec(why) {
    if (!SessionRec.active) return;
    $("#recToggle").disabled = true;
    status("Finishing the MP3…");
    clearInterval(timer);
    try {
      const r = await SessionRec.stop();
      if (r.dropped) status("Not recording here: the window that plays the game records the microphone.");
      else if (r.empty) status("Nothing was recorded, so no file was kept.");
      else {
        status(`Saved ${fmtTime(r.seconds)} (${fmtSize(r.bytes)}): ${r.name}`);
        if (why === "auto" && typeof toast === "function") toast(`Recording saved: ${r.name}`, 5000);
      }
    } catch (e) { status("Stopping failed: " + e.message, true); }
    $("#recToggle").disabled = false;
    paint();
  }

  // Automatic: a game starts (or the page opens in the middle of one) → record; it ends or restarts → stop
  const LIVE = ["introduction", "investigation", "final_discussion", "answer_confirmation", "nora_decision", "reveal"];
  let lastPhase = null;
  SessionRec.onState = (st) => {
    if (!st) return;
    const ph = st.phase, was = lastPhase;
    lastPhase = ph;
    // The game's Pause pauses any recording (automatic or started by hand), in every window
    if (SessionRec.active && !!st.paused !== SessionRec.paused) {
      SessionRec.setPaused(st.paused);
      if (typeof toast === "function") toast(st.paused ? "⏸ Recording paused" : "● Recording resumed");
    }
    if (!auto()) return;
    const live = LIVE.includes(ph);
    // A new game while this window was recording the last one (it may never have seen the short "setup" state,
    // e.g. a window in the background): close that file and start the new game's
    if (live && SessionRec.active && st.game_id && SessionRec.gameId && st.game_id !== SessionRec.gameId) {
      stopRec("auto").then(() => startRec("auto"));
      return;
    }
    if (live && !SessionRec.active && (was === null || !LIVE.includes(was))) startRec("auto");
    else if (!live && SessionRec.active && was !== null && LIVE.includes(was)) stopRec("auto");
  };
  // This window starts / stops playing the game's sound (speaker mode, 2026-12-09): the window that plays records
  SessionRec.onRole = (plays) => {
    if (plays && auto() && LIVE.includes(lastPhase) && !SessionRec.active) startRec("auto");
    else if (!plays && SessionRec.active) stopRec("role");
  };

  async function open() {
    $("#recModal").classList.remove("hidden");
    paint();
    if (!SessionRec.active) {
      await fillMics();
      if (!SessionRec.folder) { const r = await api("/api/rec/info", {}).catch(() => null); if (r) SessionRec.folder = r.folder; paint(); }
      if (!lastStatus) status("");
    }
  }

  $("#btnRecord").addEventListener("click", open);
  $("#recBadge").addEventListener("click", open);
  $("#recClose").onclick = () => $("#recModal").classList.add("hidden");
  $("#recRefresh").onclick = fillMics;
  // Choosing another microphone counts from the next time the player talks (also while recording)
  $("#recMic").onchange = () => {
    store.set("moonRecMic", $("#recMic").value);
    if (SessionRec.active) SessionRec.micId = $("#recMic").value;
  };
  $("#recAuto").checked = store.get("moonRecAuto", "1") === "1";
  $("#recAuto").onchange = () => store.set("moonRecAuto", $("#recAuto").checked ? "1" : "0");
  for (const id of ["#recGameLvl", "#recMicLvl"]) {
    const el = $(id);
    el.value = store.get("moonRec" + id.slice(4), el.value);
    const show = () => { el.nextElementSibling.textContent = `${el.value}%`; };
    show();
    el.oninput = () => { show(); store.set("moonRec" + id.slice(4), el.value); SessionRec.setLevels(...levels()); };
  }
  SessionRec.onDropped = () => stopRec("dropped");
  SessionRec.onError = () => status("The game server didn't get the last part yet; trying again…", true);
  $("#recToggle").onclick = () => SessionRec.active ? stopRec("button") : startRec("button");
  window.addEventListener("beforeunload", (e) => { if (SessionRec.active) { e.preventDefault(); e.returnValue = "A recording is running."; } });
  navigator.mediaDevices && navigator.mediaDevices.addEventListener &&
    navigator.mediaDevices.addEventListener("devicechange", () => { if (!SessionRec.active && !$("#recModal").classList.contains("hidden")) fillMics(); });
})();
