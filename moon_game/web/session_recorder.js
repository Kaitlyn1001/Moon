// Session recording: TWO MP3s per game (author, 2026-12-09), made by the window that plays the game and saved by the
// game server in the "recordings" folder on the game computer:
//   …-game.mp3   the game's own sound, taken inside the page (every voice, sound effect and background loop:
//                everything that goes through Speech.out), never through a microphone
//   …-voice.mp3  the microphone chosen in the Record window (the DJI receiver when found), the WHOLE game
// Both files come from the same audio frames, so they start together, have the same length and line up exactly
// on two tracks in an editor (the game's Pause leaves the same stretch out of both).
// Automatic (default on, per device): starts when a game starts and stops when it ends (or on Restart).
// The Record window (gear menu) also has a manual Start / Stop.
//
//   Speech.out ─► gameGain ─► split ─► merge ch 0,1 ─┐
//   microphone ─► micGain  ─► split ─► merge ch 2,3 ─┴─► tap (ScriptProcessor, 4 in) ─► 0,1 → worker A → …-game.mp3
//                                                                                   └─► 2,3 → worker B → …-voice.mp3
// The microphone is never sent to the speakers (no feedback); the tap's own output is silent.

// One MP3 file being written: its encoder, and the pieces not yet saved by the server
function RecTrack(part) {
  this.part = part; this.id = null; this.name = ""; this.worker = null;
  this.bytes = 0; this.sent = 0; this._pending = []; this._upload = Promise.resolve(); this._onFlushed = null;
}
RecTrack.prototype.open = async function (rate, kbps, gameId, stamp, onDropped, onError) {
  const r = await api("/api/rec/start", { part: this.part, game_id: gameId, stamp });
  if (!r || !r.ok) throw new Error("the game server didn't open a file");
  Object.assign(this, { id: r.id, name: r.name, folder: r.folder, onDropped, onError });
  this.worker = new Worker("/web/mp3_worker.js");
  this.worker.postMessage({ cmd: "init", rate, kbps });
  this.worker.onmessage = (e) => {
    if (e.data.mp3) { this.bytes += e.data.mp3.length; this._pending.push(e.data.mp3); }
    if (e.data.done && this._onFlushed) this._onFlushed();
  };
};
RecTrack.prototype.pcm = function (left, right) { this.worker.postMessage({ cmd: "pcm", left, right }, [left.buffer, right.buffer]); };
// Send what has been encoded so far, in order (a failed send is kept and tried again next time)
RecTrack.prototype.send = function () {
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
};
RecTrack.prototype.close = async function () {
  if (this.worker) {
    await new Promise((r) => { this._onFlushed = r; this.worker.postMessage({ cmd: "flush" }); setTimeout(r, 5000); });
    this._onFlushed = null;
    this.worker.terminate(); this.worker = null;
  }
  await this.send();
  if (this._pending.length) await this.send();          // one more try for anything that failed
  const done = this.id ? await api("/api/rec/stop", { id: this.id }).catch(() => null) : null;
  const res = { name: this.name, bytes: this.bytes, empty: !!(done && done.empty), dropped: !!(done && done.error === "no_recording") };
  this.id = null;
  return res;
};

const SessionRec = {
  active: false,
  tracks: [],            // [game track, voice track (when a microphone is recorded)]
  name: "",              // the file names, for the Record window
  folder: "",
  started: 0,
  paused: false,         // the game is paused: nothing is written (the same files carry on at Resume)
  _pausedAt: 0,
  _pausedMs: 0,
  KBPS: 192,
  nodes: {},
  micStream: null,
  micOk: false,          // the microphone really opened
  _timer: null,
  get bytes() { return this.tracks.reduce((a, t) => a + t.bytes, 0); },
  get sent() { return this.tracks.reduce((a, t) => a + t.sent, 0); },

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

  // withGame: record (only the window that plays the game does). Returns the file name(s), or null.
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
    if (!withGame) return null;            // only the window that plays the game records
    this.micId = micId;                    // "none" = no voice file
    this.gameId = gameId;
    this.micStream = micId === "none" ? null : await this._openMic(micId || "");
    this.micOk = !!this.micStream;

    // Both files get the same time in their names, so they sort and pair up
    const d = new Date(), z = (x) => String(x).padStart(2, "0");
    const stamp = `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}_${z(d.getHours())}-${z(d.getMinutes())}-${z(d.getSeconds())}`;
    const dropped = () => { if (this.onDropped) this.onDropped(); };
    const err = (e) => { if (this.onError) this.onError(e); };
    const game = new RecTrack("game");
    await game.open(ac.sampleRate, this.KBPS, gameId, stamp, dropped, err);
    this.tracks = [game];
    if (this.micOk) {
      const voice = new RecTrack("voice");
      try { await voice.open(ac.sampleRate, this.KBPS, gameId, stamp, dropped, err); this.tracks.push(voice); }
      catch (e) { this.micStream.getTracks().forEach((t) => t.stop()); this.micStream = null; this.micOk = false; }
    }
    this.folder = game.folder;
    this.name = this.tracks.map((t) => t.name).join(" + ");

    // The graph: game sound on channels 0-1, the microphone on 2-3, one tap for both (same frames = aligned files)
    const n = this.nodes = {};
    const stereo = (node) => { node.channelCount = 2; node.channelCountMode = "explicit"; node.channelInterpretation = "speakers"; return node; };
    n.merge = ac.createChannelMerger(4);
    n.game = stereo(ac.createGain()); n.game.gain.value = gameLevel;
    out.connect(n.game);
    n.gameSplit = ac.createChannelSplitter(2); n.game.connect(n.gameSplit);
    n.gameSplit.connect(n.merge, 0, 0); n.gameSplit.connect(n.merge, 1, 1);
    n.gameMeter = ac.createAnalyser(); n.gameMeter.fftSize = 1024; n.game.connect(n.gameMeter);
    n.mic = stereo(ac.createGain()); n.mic.gain.value = micLevel;     // a mono microphone goes to both sides
    n.micSplit = ac.createChannelSplitter(2); n.mic.connect(n.micSplit);
    n.micSplit.connect(n.merge, 0, 2); n.micSplit.connect(n.merge, 1, 3);
    n.micMeter = ac.createAnalyser(); n.micMeter.fftSize = 1024; n.mic.connect(n.micMeter);
    if (this.micStream) { try { n.micSrc = ac.createMediaStreamSource(this.micStream); n.micSrc.connect(n.mic); } catch (e) {} }
    n.tap = ac.createScriptProcessor(4096, 4, 1);
    n.tap.channelCountMode = "explicit"; n.tap.channelInterpretation = "discrete";
    n.tap.onaudioprocess = (ev) => {
      if (!this.active || this.paused) return;
      const ib = ev.inputBuffer, ch = (i) => new Float32Array(ib.getChannelData(Math.min(i, ib.numberOfChannels - 1)));
      this.tracks[0].pcm(ch(0), ch(1));
      if (this.tracks[1]) this.tracks[1].pcm(ch(2), ch(3));
    };
    n.silent = ac.createGain(); n.silent.gain.value = 0;
    n.merge.connect(n.tap); n.tap.connect(n.silent); n.silent.connect(ac.destination);

    this.active = true;
    this.started = Date.now();
    this.paused = false; this._pausedMs = 0;
    this._timer = setInterval(() => this.tracks.forEach((t) => t.send()), 1500);
    return this.name;
  },

  // Pause / resume with the game (the paused time is left out of both files)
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

  // The voice input tells us when the player starts / stops talking. The voice file records the microphone all game
  // now (2026-12-09), so nothing changes here; kept so the callers stay simple.
  async talk(stream) {},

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

  // Stops, finishes both MP3s and closes the files on the server. Returns {name, folder, bytes, seconds, empty, dropped}.
  async stop() {
    if (!this.active) return null;
    const seconds = this.seconds();
    this.active = false;
    this.paused = false;
    clearInterval(this._timer);
    const n = this.nodes;
    try { if (n.game) Speech.out.disconnect(n.game); } catch (e) {}
    try { n.merge.disconnect(); n.tap.disconnect(); n.silent.disconnect(); if (n.micSrc) n.micSrc.disconnect(); } catch (e) {}
    if (this.micStream) { this.micStream.getTracks().forEach((t) => t.stop()); this.micStream = null; }
    const results = await Promise.all(this.tracks.map((t) => t.close()));
    const kept = results.filter((r) => !r.empty && !r.dropped);
    const res = { name: kept.map((r) => r.name).join(" + "), folder: this.folder, bytes: this.bytes, seconds,
                  empty: results.every((r) => r.empty), dropped: results.every((r) => r.dropped) };
    this.tracks = []; this.nodes = {};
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
  // The microphone for the voice file (recorded all game; voice input uses it too): the one chosen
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
    const what = SessionRec.micOk ? "game sound + microphone (two files)" : "game sound";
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
      if (!name) { if (why === "button") status("This window doesn't play the game: the window that plays it records (the game sound and the microphone, two files).", true); return; }
      if (typeof S !== "undefined" && S && S.paused) SessionRec.setPaused(true);
      timer = setInterval(tick, 200);
      paint(); tick();
      // Say what is being recorded: "game sound only" was easy to miss (2026-12-08: the iPad recorded no mic and
      // the player only found out afterwards)
      if (why !== "button" && typeof toast === "function") {
        toast(!SessionRec.micOk
          ? "● Recording game sound only (no microphone: ⚙ → Record audio… → choose the microphone)"
          : "● Recording two files: the game sound, and the microphone", !SessionRec.micOk ? 7000 : 3000);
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
