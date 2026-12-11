// Companion screen for the physical table. It displays server state and plays scripts;
// every rule decision (moves, clues, phase, verdict) is made by the server's game engine.

const PHASES = { setup: "Setup", introduction: "Opening", investigation: "Investigating", final_discussion: "Final discussion",
  answer_confirmation: "Confirming answer", nora_decision: "Your decision", reveal: "Reveal", ended: "Case closed" };
const VERDICT = { solved: "Case solved", wrong: "Case failed", police: "Case failed" };
// What the accuse button does right now (the ending, author 2026-11-24)
const ACCUSE_LABEL = { early: "Accuse (one chance)", final: "Final accusation", none: "Accusation used" };

let S = null;          // public state from the server
let K = null;          // content (names, colours, places)
let HW = { boards: [], bindings: {} };
let SETTINGS = null;
let runningScript = null;
let recTarget = null;  // "ask" | "answer"
let lastUnlocked = new Set();

function toast(msg, ms = 4500) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

const colorOf = (s) => (K && K.bots[s] ? K.bots[s].color : K && K.npcs && K.npcs[s] ? K.npcs[s].color : s === "player" ? "#9cc2ff" : "#f2c14e");
const initialOf = (s) => s === "narrator" ? "☾" : s === "player" ? "You" : (K && K.bots[s] ? K.bots[s].name.replace(/^The /, "")[0] : K && K.npcs && K.npcs[s] ? K.npcs[s].name[0] : "?");
function speakerName(s) {
  if (s === "narrator") return "Narrator";
  if (s === "player") return "You";
  if (K && K.npcs && K.npcs[s]) return K.npcs[s].name;
  return (K && K.bots[s] && K.bots[s].name) || s;
}
const placeName = (id) => (K.locations[id] || {}).name || (K.doors || {})[id] || id;

function addLog(speaker, text, source) {
  const d = document.createElement("div");
  d.className = "ln " + (speaker === "player" ? "player" : speaker === "narrator" ? "narrator" : "");
  d.style.setProperty("--c", colorOf(speaker));
  const src = source === "fallback" ? `<span class="src">template</span>` : "";
  d.innerHTML = `<div class="bar"></div><div><div class="who">${esc(speakerName(speaker))}</div><div class="txt">${esc(text)}${src}</div></div>`;
  $("#log").appendChild(d);
  $("#log").scrollTop = 1e9;
}

// Opening subtitles: a long line is shown one piece (a sentence or two) at a time, following the voice:
// when the audio has played past a piece, it fades out and the next one fades in.
function subtitlePieces(text, max = 110) {
  const sentences = (text.match(/[^.!?…]+[.!?…]+["'”’)]*\s*|[^.!?…]+$/g) || [text]).map((x) => x.trim()).filter(Boolean);
  const pieces = [];
  for (const s of sentences) {
    const last = pieces[pieces.length - 1];
    if (last && (last + " " + s).length <= max) pieces[pieces.length - 1] = last + " " + s;
    else pieces.push(s);
  }
  return pieces.length ? pieces : [text];
}
let subtitleTimer = null;
function setStage(speaker, text) {
  const av = $("#stageAv");
  av.style.setProperty("--c", colorOf(speaker));
  $("#stageInit").textContent = initialOf(speaker);
  $("#stageWho").textContent = speakerName(speaker);
  const line = $("#stageLine");
  line.classList.remove("empty");
  clearInterval(subtitleTimer);
  const pieces = subtitlePieces(text);
  if (pieces.length === 1) { line.classList.remove("fading"); line.textContent = text; return; }
  const total = pieces.reduce((n, p) => n + p.length, 0);
  const ends = []; let acc = 0;
  for (const p of pieces) { acc += p.length; ends.push(acc / total); }   // share of the voice each piece takes
  const started = performance.now();
  let shown = -1, audio = null;
  const show = (i) => {
    if (i === shown) return;
    shown = i;
    line.classList.add("fading");
    setTimeout(() => { line.textContent = pieces[i]; line.classList.remove("fading"); }, shown === 0 ? 0 : 350);
  };
  line.textContent = pieces[0]; shown = 0; line.classList.remove("fading");
  subtitleTimer = setInterval(() => {
    // how far through the line the voice is: the real audio when it plays, else ~14 characters a second
    if (!audio && Speech.audio && Speech.speaking === speaker) audio = Speech.audio;
    let p;
    if (audio && isFinite(audio.duration) && audio.duration > 0) p = audio.currentTime / audio.duration;
    else p = (performance.now() - started) / 1000 / (text.length / 14);
    const i = Math.min(pieces.length - 1, ends.findIndex((e) => p < e - 0.02) === -1 ? pieces.length - 1 : ends.findIndex((e) => p < e - 0.02));
    show(i);
    if (i === pieces.length - 1) clearInterval(subtitleTimer);
  }, 150);
}

Speech.onLine = (speaker, text, source) => {
  addLog(speaker, text, source); setStage(speaker, text);
  showRemote("line", { speaker, text, source });          // speaker mode: the iPad shows it too
};
Speech.onTtsError = (speaker, msg) => {
  // Say clearly that the browser voice is a stand-in, not the configured ElevenLabs voice
  const now = Date.now();
  if (now - (Speech._lastTtsWarn || 0) > 8000) { Speech._lastTtsWarn = now; toast("⚠ Browser voice used instead of ElevenLabs — " + msg, 9000); }
};
function speakerShown(s) { $("#stageAv").classList.toggle("on", !!s); $("#moonLogo").classList.toggle("talking", s === "narrator"); renderPartners(); if (S && K) renderTripBar(); }
Speech.onSpeaker = (s) => { speakerShown(s); updateAmbience(); showRemote("speaker", s || null); };

// ------------------------------------------------------------------ the picture behind the page
// Opening and reveal: the square at night with the lantern. Otherwise the place the player is at:
// a resident's house while their door is open, the place of the partner they're with, or the square.
const SCENES = ["square_day", "square_night", "bakery", "bell_tower", "warehouse", "garden", "theater", "house_ben", "house_iris", "house_nora"];
SCENES.forEach((n) => { const i = new Image(); i.src = `/web/img/${n}.jpg`; });
let sceneNow = null, sceneLayer = 0, morningNow = false;
// The narrator names a place in the opening: its LED on the table fades in and out once
function showItem(it) {
  if (it.show_cards && it.show_cards.length) showClues(it.show_cards);     // a clue was found: its picture, big
  // The partner points at the board: it opens while they speak, then goes back to its tab (glowing) when the next
  // line starts, unless the player has started using it
  if (it.open_board && openBoard) { closeClues(); openBoard(true); boardByTip = true; boardTouched = false; }
  else if (boardByTip && !boardTouched) { closeTipBoard(); $("#drawerTab").classList.add("ping"); }
}
Speech.onShow = (it) => {
  showItem(it);
  showRemote("show", { show_cards: it.show_cards || null, open_board: !!it.open_board });
  if (it.places_flash) api("/api/hw/places_flash", {}).catch(() => {});
  if (it.place_light) api("/api/hw/place_pulse", { location: it.place_light }).catch(() => {});
  if (it.npc_light) api("/api/hw/npc_glow", { npc: it.npc_light, on: true }).catch(() => {});   // on, and stays on
  if (it.npc_lights_off) api("/api/hw/npc_glow", { npc: "all", on: false }).catch(() => {});
};
Speech.onItem = (it) => {
  if (it.scene === "square_day" && !morningNow) { morningNow = true; setScene(); }
  if (it.scene) showRemote("item", { scene: it.scene });
};
function sceneFor() {
  if (!S) return "square_night";
  // The opening is at night until the narrator says the team came back in the morning (item "scene"); the placement
  // practice keeps the square in view (author, 2026-11-25)
  if (S.phase === "introduction") return (runningScript && runningScript.purpose === "intro" && !morningNow) ? "square_night" : "square_day";
  if (["setup", "reveal", "ended"].includes(S.phase)) return "square_night";
  if (S.visit && S.visit.npc) return "house_" + S.visit.npc;
  const b = S.active;
  const loc = b && S.bots[b] ? S.bots[b].location : "square";
  return SCENES.includes(loc) ? loc : "square_day";
}
function setScene() {
  const name = sceneFor();
  document.body.classList.toggle("cinema", !!S && ["setup", "introduction"].includes(S.phase));
  document.body.classList.toggle("setupMode", !!S && S.phase === "setup");
  if (name === sceneNow) return;
  sceneNow = name;
  sceneLayer = 1 - sceneLayer;
  const on = sceneLayer ? $("#bgB") : $("#bgA"), off = sceneLayer ? $("#bgA") : $("#bgB");
  on.style.backgroundImage = `url(/web/img/${name}.jpg)`;
  on.classList.add("on"); off.classList.remove("on");
}

// ------------------------------------------------------------------ background sounds
// The place where the player is (with the partner they're with; the Town Square when that partner is back
// there or nobody is out) has its sound looping; changing place cross-fades. At a resident's house: no sound. At the Bell Tower the bell rings on top every N seconds. From the end of the opening
// to the end of the game. Levels (normal, and while someone speaks) and the bell's interval are set in the Bot
// console → Background sounds; the player's voice input always silences them. (2026-12-08: one sound per place.)
const DOOR_PLACE = { door_ben: "bakery", door_iris: "theater", door_nora: "garden" };
const amb = { name: null, cur: null, fading: [], target: 0, cfg: {},
              bell: null, bellNext: 0, bellTarget: 0 };

function ambiencePlace() {
  if (!S || !isController || !["investigation", "final_discussion", "answer_confirmation", "nora_decision"].includes(S.phase)) return null;
  const b = S.active && S.bots[S.active] ? S.bots[S.active] : null;
  // At a resident's house (their picture is shown): no background sound (author, 2026-12-08)
  if (S.visit && S.visit.npc) return null;
  let loc = (b && b.location) || "square";
  loc = DOOR_PLACE[loc] || loc;
  return AMB_FILE[loc] && loc !== "bell" ? loc : "square";
}

// The background music: from the opening to the end of the reveal, in the window that plays the sound
const MUSIC_PHASES = ["introduction", "investigation", "final_discussion", "answer_confirmation", "nora_decision", "reveal"];
function updateMusic() {
  const on = !!(S && isController && MUSIC_PHASES.includes(S.phase));
  Music.set(amb.cfg.music ? amb.cfg.music.volume : 0.5);
  if (on && !Music.playing) Music.start();
  else if (!on && Music.playing) Music.stop();
}

function updateAmbience() {
  updateMusic();
  const want = ambiencePlace();
  if (want !== amb.name) {
    if (amb.cur) amb.fading.push(amb.cur);
    amb.cur = null;
    amb.name = want;
    if (want) {
      amb.cur = loopSound(want);
      amb.cur.play();                    // blocked until the page has been clicked once: retried below
    }
  }
  // Paused: everything fades out and stops (the interval below pauses the files at silence; Resume plays on)
  const paused = !!(S && S.paused);
  const lvl = (c) => (c && !paused ? (Recorder.active || Recorder.remoteListening ? 0 : (Speech.speaking ? c.under_speech : c.volume)) : 0);
  if (!paused) {
    if (amb.cur && amb.cur.audio.paused) amb.cur.play();
    if (amb.bell && amb.bell.audio.paused && !amb.bell.audio.ended) amb.bell.play();
  }
  amb.target = lvl(amb.cfg[amb.name] || { volume: 1, under_speech: 0.4 });
  amb.bellTarget = lvl(amb.cfg.bell || { volume: 1, under_speech: 0.6 });
  if (amb.name === "bell_tower") { if (!amb.bellNext) amb.bellNext = Date.now() + 4000; }   // first ring soon after arriving
  else amb.bellNext = 0;
}

// The bell: one ring every `every` seconds while the player is at the Bell Tower; leaving fades a ring out
function bellTick(now) {
  if (amb.bellNext && now >= amb.bellNext && !Speech.paused) {
    if (amb.bell) amb.fading.push(amb.bell);
    amb.bell = loopSound("bell", false);
    amb.bell.set(amb.bellTarget);
    amb.bell.play();
    amb.bellNext = now + ((amb.cfg.bell && amb.cfg.bell.every) || 60) * 1000;
  }
  if (amb.bell) {
    if (!amb.bellNext) { amb.fading.push(amb.bell); amb.bell = null; }
    else if (amb.bell.audio.ended) amb.bell = null;
    else amb.bell.set(amb.bellTarget);
  }
}

setInterval(() => {                     // gentle fades (about a second from silent to full)
  const step = 0.05;
  const now = Date.now();
  if (S && S.paused) { if (amb.bellNext) amb.bellNext += 50; }        // the bell's wait doesn't run while paused
  else bellTick(now);
  if (amb.cur) amb.cur.set(Math.max(0, amb.cur.level + Math.max(-step, Math.min(step, amb.target - amb.cur.level))));
  if (S && S.paused) {
    if (amb.cur && amb.cur.level === 0 && !amb.cur.audio.paused) amb.cur.audio.pause();
    if (amb.bell) { amb.bell.set(Math.max(0, amb.bell.level - step)); if (amb.bell.level === 0 && !amb.bell.audio.paused) amb.bell.audio.pause(); }
  }
  amb.fading = amb.fading.filter((n) => {
    n.set(Math.max(0, n.level - step));
    if (n.level > 0) return true;
    n.stop();
    return false;
  });
}, 50);
document.addEventListener("pointerdown", () => { if (amb.cur && amb.cur.audio.paused) amb.cur.play(); });

async function refresh() {
  S = await api("/api/state");
  Speech.lang = S.language;
  render();
}
async function loadContent() { K = await api("/api/content"); Speech.genders = K.voice_gender || {}; }

// ------------------------------------------------------------------ rendering
function render() {
  if (!S || !K) return;
  if (typeof SessionRec !== "undefined" && SessionRec.onState) SessionRec.onState(S);   // automatic recording
  $("#phase").textContent = PHASES[S.phase] || S.phase;
  $("#moves").textContent = S.places_searched;
  setScene();
  renderTripBar();
  $("#pips").innerHTML = Array.from({ length: S.places_total }, (_, i) => `<span class="pip ${i < S.places_searched ? "" : "used"}"></span>`).join("");
  $("#btnPause").textContent = S.paused ? "Resume" : "Pause";
  // the cheat only once the opening is over, and not after the case is decided
  $("#btnCheat").disabled = !(S.phase === "investigation" && !S.practice && !S.awaiting_name);
  // The game was paused / resumed in another window (the iPad in speaker mode): the voice here follows
  if (isController && S.paused && !Speech.paused) Speech.pause();
  else if (isController && !S.paused && Speech.paused) Speech.resume();
  $("#pausedBanner").classList.toggle("hidden", !S.paused);
  $("#setup").classList.toggle("hidden", S.phase !== "setup");
  // The name prompt shows once the narrator has asked (not while the intro is still playing)
  const pr = S.phase === "introduction" && S.practice && !runningScript;
  $("#practiceBanner").classList.toggle("hidden", !pr);
  if (pr) $("#practiceText").innerHTML = S.practice === "back"
    ? "<b>Practice:</b> now set the Detective back on the <b>Town Square</b>."
    : `<b>Practice:</b> pick up the <b>Detective</b> and set him down at the <b>${esc(placeName("theater"))}</b>.`;
  $("#nameBanner").classList.toggle("hidden", !(S.awaiting_name && !(runningScript && runningScript.purpose === "intro")));
  // the how-to-move hint waits until the kickoff talk is over (it would push "Your turn" off a small screen)
  $("#firstMoveHint").classList.toggle("hidden", !(S.phase === "investigation" && S.move_seq === 0 && !S.huddle_wait && !runningScript));
  $("#updatedBanner").classList.toggle("hidden", !(S.content_updated && S.phase === "setup"));
  // An open door: questions go to the resident, two per visit
  const v = S.visit;
  $("#visitBanner").classList.toggle("hidden", !v);
  if (v && v.knocked === false) $("#visitText").innerHTML = `<b>At ${esc(v.npc_name)}'s door with ${esc(speakerName(v.bot_id))}.</b> Before knocking: who asks ${esc(v.npc_name)}? Say it, or pick below.`;
  else if (v) $("#visitText").innerHTML = `<b>At ${esc(v.npc_name)}'s door with ${esc(speakerName(v.bot_id))}.</b> Ask ${esc(v.npc_name)} below — ${v.questions_left} question${v.questions_left === 1 ? "" : "s"} left. Stuck? Ask ${esc(speakerName(v.bot_id))} to ask one ("you ask ${esc(v.npc_name)}"), or start with a partner's name to talk to them instead.`;
  $("#visitChoice").classList.toggle("hidden", !(v && !v.choice && !runningScript));
  $("#askTarget").classList.toggle("hidden", !!v);
  $("#txt").placeholder = v ? `Tap the microphone to ask ${v.npc_name}, or type here…` : "Tap the microphone to talk, or type here…";
  $("#btnSubmit").disabled = !S.can_submit || S.reporting;
  $("#btnSubmit").textContent = ACCUSE_LABEL[S.accuse_mode] || "Submit conclusion";
  $("#btnSubmit").title = S.accuse_mode === "none" ? "You've used your one early accusation. Find the remaining clues; then the team will ask for your final accusation." : "";
  $("#btnSubmit").classList.toggle("final", S.accuse_mode === "final");
  $("#decisionModal").classList.toggle("hidden", !(S.phase === "nora_decision" && !runningScript));
  $("#reportingHint").classList.toggle("hidden", !S.reporting);
  $("#huddleBanner").classList.toggle("hidden", !(S.huddle_wait && !runningScript && !asking));
  $("#thinkingBanner").classList.toggle("hidden", !asking);
  $("#pausedTalkBanner").classList.toggle("hidden", !(paused && !runningScript && !asking));
  $("#btnRec").classList.toggle("live", Recorder.active && recTarget === "ask");
  $("#nameRec").classList.toggle("live", Recorder.active && recTarget === "ask");
  $("#ansRec").classList.toggle("live", Recorder.active && recTarget === "answer");
  const rb = $("#restored");
  if (S.restored_needs_check) {
    rb.innerHTML = `<span><b>Game restored.</b> Check the partners on the table match: ` +
      Object.entries(S.bots).map(([b, v]) => `${esc(speakerName(b))} → <b>${esc(placeName(v.location))}</b>`).join(" · ") +
      `</span><span class="spacer"></span><button id="restoredOk">They match</button>`;
    rb.classList.remove("hidden");
    $("#restoredOk").onclick = async () => { await api("/api/game/restored_ok", {}); refresh(); };
  } else rb.classList.add("hidden");
  renderPartners(); renderEvidence(); renderResult(); renderDev(); updateAmbience();
  if (S.pending_confirm) showConfirm(S.pending_confirm); else $("#confirmModal").classList.add("hidden");
  $("#answerModal").classList.toggle("hidden", S.phase !== "answer_confirmation");
  if (S.phase !== "answer_confirmation") answerFormReady = false;
  else if (!answerFormReady) fillAnswerForm();
}

function deviceInfo(bot) {
  const dev = Object.entries(HW.bindings || {}).find(([d, b]) => b === bot);
  if (!dev) return { label: "Bot not set up", ok: false };
  const board = (HW.boards || []).find((x) => x.device_id === dev[0] && x.connected);
  // Player-facing wording; the device name (esp32-N) stays in the Developer panel and Bot console
  return { label: board ? "Bot connected" : "Bot not connected", ok: !!board };
}

function renderPartners() {
  if (!S || !K) return;
  const visited = new Set(S.visited);
  $("#partners").innerHTML = Object.keys(S.bots).map((b) => {
    const d = deviceInfo(b), c = K.bots[b].color;
    const out = S.bots[b].location !== "square";
    const nOut = Object.values(S.bots).filter((x) => x.location !== "square").length;
    const roads = S.bots[b].legal_destinations.filter((x) => x !== "square")
      .map((x) => `<span class="chip ${visited.has(x) ? "done" : ""}">${esc(placeName(x))}</span>`).join("");
    let dests;
    if (!out) dests = nOut >= K.max_out ? `<span class="chip done">At the square · ${K.max_out} partners already out</span>` : roads;
    else if (S.bots[b].tired) dests = `<span class="chip done">Resting</span><button class="mini" data-goto="${b}">Go back to them</button>`;
    else if (S.active === b) dests = `<span class="chip go">With you</span>` + roads;
    else dests = `<span class="chip">Waiting for you</span><button class="mini" data-goto="${b}">Go back to them</button>`;
    return `<div class="partner ${b === S.selected_bot_id ? "sel" : ""}" data-bot="${b}" style="--c:${c}">
      <div class="ringav small ${Speech.speaking === b ? "on" : ""}" style="--c:${c}"><div class="core">${esc(initialOf(b))}</div></div>
      <div>
        <div class="name">${esc(K.bots[b].name)}</div>
        <div class="role">${esc(K.bots[b].role)}</div>
        <div class="at">At <b>${esc(placeName(S.bots[b].location))}</b></div>
        ${S.phase === "investigation" ? `<div class="chips">${dests}</div>` : ""}
        <div class="dev"><span class="dev-dot ${d.ok ? "on" : ""}"></span>${esc(d.label)}</div>
      </div></div>`;
  }).join("");
  $$("#partners .partner").forEach((el) => el.onclick = async () => { await api("/api/select", { bot_id: el.dataset.bot }); refresh(); });
  // Going back to a partner who is out (same as patting it on the table); its line arrives as a "focus" event
  $$("#partners [data-goto]").forEach((el) => el.onclick = async (e) => {
    e.stopPropagation();
    const r = await api("/api/focus", { bot_id: el.dataset.goto });
    if (!r.ok && r.message) toast(r.message);
  });
  const tgt = $("#askTarget"), cur = tgt.value;
  tgt.innerHTML = `<option value="">Ask: selected partner</option>` + Object.keys(S.bots).map((b) => `<option value="${b}">Ask: ${esc(K.bots[b].name)}</option>`).join("");
  tgt.value = cur;
}

function renderTripBar() {
  const n = S.places_searched, total = S.places_total;
  $("#tripLeft").textContent = n;
  $("#tripTotal").textContent = total;
  $("#tripPips").innerHTML = Array.from({ length: total }, (_, i) => `<span class="pip ${i < n ? "" : "used"}"></span>`).join("");
  const bar = $("#tripBar");
  bar.classList.toggle("hidden", !["investigation", "final_discussion", "answer_confirmation"].includes(S.phase));
  bar.classList.toggle("low", !!S.time_warning);
  const out = Object.keys(S.bots).filter((b) => S.bots[b].location !== "square");
  const where = (b) => `<b>${esc(speakerName(b))}</b> at the <b>${esc(placeName(S.bots[b].location))}</b>${S.bots[b].tired ? " (resting)" : ""}`;
  let now;
  if (S.active) {
    now = `You're with ${where(S.active)}.`;
    const other = out.find((b) => b !== S.active);
    if (other) now += ` Also out: ${where(other)} · shake them to go back to them.`;
  } else if (out.length) now = `You're at the Town Square. Out investigating: ${out.map(where).join(", ")} · shake one to go back to them, or send someone else out.`;
  else now = `Everyone is at the Town Square. Set a partner down where you want to search.`;
  if (S.time_up) now += " <b>The festival is about to begin: time to decide.</b>";
  else if (S.time_warning) now += " <b>The festival starts soon.</b>";
  const step = currentStep();
  $("#tripNow").innerHTML = (step ? `<span class="stepnow"><b>${esc(step[0])}</b> ${esc(step[1])}</span><br>` : "") + now;
}

// What the player is meant to do right now, in a few words (author, 2026-11-24: "say which stage we're in")
// Pause = everyone stops talking right where they are; nothing moves on until Resume (author, 2026-11-25)
async function setGamePaused(on) {
  if (on) Speech.pause(); else Speech.resume();
  await api("/api/game/pause", { paused: on });
  await refresh();
}

function currentStep() {
  if (!S || !["investigation", "final_discussion"].includes(S.phase)) return null;
  if (S.paused) return ["Paused:", "press Resume to carry on."];
  if (runningScript || asking) return ["Listening…", "a partner is talking. Wait until they finish."];
  if (S.visit) {
    if (!S.visit.choice) return ["At the door:", `tell ${speakerName(S.visit.bot_id)} who asks ${S.visit.npc_name} the two questions.`];
    return ["At the door:", `ask ${S.visit.npc_name} your question (tap the microphone or type).`];
  }
  if (S.huddle_wait) return ["Team talk:", "the team is waiting for you. Say what you think (tap the microphone or type), or press Skip."];
  if (S.phase === "final_discussion") return ["Decide:", "talk it over, then press Submit conclusion."];
  if (S.time_up) return ["Time's up:", "do one last thing here if you must, then bring everyone back to the Town Square."];
  if (S.active) return ["Your move:", "talk with your partner, walk on along a road, knock on a door here, or come back to the Town Square."];
  return ["Your move:", "say where you'd like to go, then pick up a partner and set them down there."];
}

function huddleNotes(id) {
  return (S.huddles || []).filter((h) => h.evidence === id).map((h) => {
    const when = h.kickoff ? "Before setting off" : `After trip ${h.move}${h.place ? " · " + esc(placeName(h.place)) : ""}${h.partner ? " with " + esc(speakerName(h.partner)) : ""}`;
    return `<div class="huddle"><div class="hk">Team huddle · ${when}</div><div class="ht"><b>${esc(speakerName(h.speaker))}:</b> ${esc(h.text)}</div></div>`;
  }).join("");
}

// ------------------------------------------------------------------ case file board (author's design, 2026-12-01)
// The found clues as cards; drag one onto the 8:00–9:00 timeline (it snaps to the nearest ten minutes) or back
// into the tray. Only a thinking aid: where cards sit is saved with the game but never checked.
const cardImg = (c) => c.img ? `/web/clues/${c.img}` : null;
const cardById = (id) => (S && S.cards || []).find((c) => c.id === id);
const SLOT_X = (i) => 4 + i * (92 / 6);          // % of the timeline's width (matches the CSS line: 4% to 96%)
let freshCards = new Set();

function cardHtml(c) {
  const src = cardImg(c);
  const pic = !src ? "" : c.cutout
    ? `<img class="ci cut ${c.id === "E5" ? "wide" : ""}" src="${src}" alt="">`
    : `<img class="ci photo" src="${src}" alt="">`;
  return `<div class="ccard ${freshCards.has(c.id) ? "fresh" : ""}" data-card="${c.id}">
    <div class="ct">${esc(c.title)}</div><div class="cs">${esc(c.teaser)}</div>${pic}</div>`;
}

function renderBoard() {
  if (!K || !S) return;
  const slots = K.timeline_slots || [];
  if (!$("#tlLine").children.length) {
    $("#tlLine").innerHTML = slots.map((t, i) => `<div class="tlTick" style="left:${SLOT_X(i)}%"><span>${t}</span></div>`).join("");
  }
  const cards = S.cards || [];
  const tl = S.timeline || {};
  $("#caseCount").textContent = `${cards.length} of ${(K.card_ids || []).length} clues`;
  const inTray = cards.filter((c) => tl[c.id] === undefined);
  const empties = Math.max(0, (K.card_ids || []).length - inTray.length - Object.keys(tl).filter((k) => cardById(k)).length);
  $("#tray").innerHTML = inTray.map(cardHtml).join("") + '<div class="ccard empty"></div>'.repeat(empties);
  // cards on the timeline: centred under their mark; several on one mark stack downwards
  const bySlot = {};
  $("#tlZone").innerHTML = cards.filter((c) => tl[c.id] !== undefined).map((c) => {
    const s = tl[c.id], n = (bySlot[s] = (bySlot[s] || 0) + 1) - 1;
    return cardHtml(c).replace('class="ccard', `style="left:calc(${SLOT_X(s)}% - var(--cw) / 2 + ${n * 14}px);top:calc(${n} * 58 * var(--u));z-index:${n + 1}" class="ccard`);
  }).join("");
  $$("#drawer .ccard[data-card]").forEach(makeDraggable);
}

function makeDraggable(el) {
  el.onpointerdown = (e) => {
    if (e.button !== 0) return;
    const id = el.dataset.card, start = { x: e.clientX, y: e.clientY };
    let ghost = null;
    const rect = el.getBoundingClientRect();
    const move = (ev) => {
      if (!ghost && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) < 6) return;
      if (!ghost) {
        ghost = el.cloneNode(true);
        ghost.classList.add("dragging");
        ghost.style.setProperty("--drag-w", rect.width + "px");
        $("#drawer").appendChild(ghost);
        el.classList.add("ghost");
      }
      ghost.style.left = ev.clientX - rect.width / 2 + "px";
      ghost.style.top = ev.clientY - rect.height / 3 + "px";
      const z = $(".board .tl").getBoundingClientRect(), t = $("#tray").getBoundingClientRect();
      $("#tlZone").classList.toggle("over", ev.clientY >= z.top && ev.clientY <= z.bottom);
      $("#tray").classList.toggle("over", ev.clientY >= t.top - 10 && ev.clientY <= t.bottom);
    };
    const up = async (ev) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      $("#tlZone").classList.remove("over"); $("#tray").classList.remove("over");
      if (!ghost) { showClues([id], true); return; }          // a click: look at the card
      ghost.remove(); el.classList.remove("ghost");
      const z = $(".board .tl").getBoundingClientRect(), t = $("#tray").getBoundingClientRect();
      let slot;
      if (ev.clientY >= z.top && ev.clientY <= z.bottom) {
        const pct = ((ev.clientX - z.left) / z.width) * 100;
        slot = Math.max(0, Math.min(6, Math.round((pct - 4) / (92 / 6))));
      } else if (ev.clientY >= t.top - 10 && ev.clientY <= t.bottom) slot = null;
      else return;                                           // dropped elsewhere: stays where it was
      S.timeline = { ...(S.timeline || {}) };
      if (slot === null) delete S.timeline[id]; else S.timeline[id] = slot;
      renderBoard();
      const r = await api("/api/timeline/place", { card: id, slot });
      if (!r.ok) refresh();
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
}

// ------------------------------------------------------------------ a clue shown big
// When a clue is found its picture(s) appear in the middle and stay until the player clicks (next picture / close)
// or starts talking. Clicking a card on the board shows it the same way, with its full text.
let cluePages = [], clueDetail = false;
let openBoard = null, boardByTip = false, boardTouched = false;       // the case-file board, opened by a partner's tip until the player talks
function closeTipBoard() { if (boardByTip && openBoard) openBoard(false); boardByTip = false; }
async function showClues(ids, detail = false) {
  if (!ids || !ids.length) return;
  if (ids.some((id) => !cardById(id))) await refresh();
  cluePages = ids.map(cardById).filter(Boolean).filter((c) => detail || c.img);
  clueDetail = detail;
  if (!cluePages.length) return;
  showCluePage();
}
function showCluePage() {
  const c = cluePages[0];
  const src = cardImg(c);
  $("#cvPanel").classList.toggle("noPic", !src);
  if (src) { $("#cvImg").src = src; $("#cvImg").classList.toggle("cut", !!c.cutout); }
  $("#cvText").classList.toggle("hidden", !clueDetail);
  if (clueDetail) $("#cvText").innerHTML = `<h3>${esc(c.title)}</h3><div>${esc(c.text)}</div>${huddleNotes(c.evidence)}`;
  $("#cvHint").textContent = cluePages.length > 1 ? "Click for the next picture" : "Click to close";
  $("#clueView").classList.remove("hidden");
}
function closeClues() { cluePages = []; $("#clueView").classList.add("hidden"); }
function nextClue() { cluePages.shift(); if (cluePages.length) showCluePage(); else closeClues(); }

function renderEvidence() {
  const got = new Map(S.unlocked.map((e) => [e.id, e]));
  const before = new Set((renderEvidence.cards || []));
  const now = (S.cards || []).map((c) => c.id);
  freshCards = new Set(before.size ? now.filter((id) => !before.has(id)) : []);
  renderEvidence.cards = now;
  renderBoard();
  if (lastUnlocked.size && [...got.keys()].some((id) => !lastUnlocked.has(id))) {
    // a new clue: the drawer tab glows until the case file is opened
    $("#drawerTab").classList.add("ping");
  }
  lastUnlocked = new Set(got.keys());
}

function renderResult() {
  const card = $("#resultCard");
  const r = S.result;
  $("#resultWrap").classList.toggle("hidden", !r);
  if (!r) return;
  const sub = r.level === "solved" ? "You named Nora and believed her: she only wanted to repair the lantern. Nobody stole the moon."
    : r.level === "police" ? "You named Nora, but handed her over to the police. She really did only want to repair it."
    : `You named ${esc(r.who_name)}. It's an easy mistake: ${esc(r.who_name)} had a reason to look suspicious. Here is how the clues point to Nora.`;
  card.innerHTML = `<div class="verdict ${r.level}">${VERDICT[r.level]}</div><div class="small">${sub}</div>
    <div class="facts">
      <div class="fact"><div class="k">You chose</div><div class="v">${r.who_ok ? "✓" : "✗"} ${esc(r.who_name)}</div></div>
      <div class="fact"><div class="k">Who moved it</div><div class="v">Nora</div><div class="c">the gardener</div></div>
      <div class="fact"><div class="k">Where it is</div><div class="v">Repair Shop</div></div>
      <div class="fact"><div class="k">Why</div><div class="v">Safety repair</div><div class="c">not a theft</div></div>
    </div>
    ${r.answer.reason ? `<p class="small"><b>Your reasoning:</b> ${esc(r.answer.reason)}</p>` : ""}
    <h3>How the clues fit together</h3><ul class="reasoning">${r.reasoning.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <h3>What really happened</h3><ul class="timeline">${r.timeline.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <p class="small"><b>Clues found:</b> ${r.found.map((e) => esc(r.evidence_titles[e])).join(" · ")}</p>
    <p class="small"><b>Key clues missed:</b> ${r.missed_key.length ? r.missed_key.map((e) => esc(r.evidence_titles[e])).join(" · ") : "none"}</p>
    ${r.nora_confessed ? `<p class="small">Nora confessed during your visit.</p>` : ""}
    <div class="row"><button class="primary" id="btnAgain">Play again</button></div>`;
  $("#btnAgain").onclick = newGame;
}

// ------------------------------------------------------------------ pausing a discussion
// Shaking the partner who is talking (or Stop & pause) stops their voice and drops everything queued after
// it, lines still being prepared included. The floor goes to the player; the mic is NOT opened.
// "Continue discussion" lets the partners who hadn't spoken yet carry on with fresh lines; asking
// something or the next trip simply starts a new response. Nothing in the game state changes.
let paused = null;          // { script, from }: the interrupted script and the first line not yet played

function pauseDiscussion() {
  if (isRemote) { toSpeaker("pause_discussion"); return; }
  const script = runningScript || Speech.runScript;
  if (script && Speech.runScript === script) {
    paused = { script, from: (Speech.runIndex || 0) + 1 };
    // lines prepared ahead but never heard are taken back out of the conversation record
    api("/api/discussion/pause", { script_id: script.id, from: paused.from }).catch(() => {});
  }
  Speech.cancel();
  render();
}

async function continueDiscussion() {
  const p = paused;
  paused = null;
  render();
  if (isRemote) { toSpeaker("continue"); return; }
  if (!p) return;
  const r = await api("/api/discussion/continue", { items: p.script.items.slice(p.from), purpose: p.script.purpose, move: p.script.move });
  if (!r.ok) { toast("There's nothing left in that discussion. Ask something, or set a partner down somewhere."); return; }
  if (["move", "huddle", "huddle2", "huddle3", "finale"].includes(r.script.purpose)) playMove({ script: r.script });
  else playScript(r.script).then(refresh);
}

// ------------------------------------------------------------------ scripts
async function playScript(script) {
  if (!script) return;
  if (isRemote) {           // speaker mode: the computer with the speaker plays it
    remoteRunning(true, script.purpose); render();
    if (await toSpeaker("script", script)) return "remote";
    remoteRunning(false);
  }
  paused = null;            // any new response ends a pause
  runningScript = script;
  showRemote("running", { on: true, purpose: script.purpose });
  const outcome = await Speech.run(script);
  if (runningScript === script) runningScript = null;
  showRemote("running", { on: !!runningScript, purpose: runningScript && runningScript.purpose, paused: !!paused });
  if (paused) render();     // show "Discussion paused" as soon as the voice has stopped
  if (outcome !== "cancelled" && !paused && ["npc", "visit_choice"].includes(script.purpose)) afterVisitTurn();
  return outcome;
}

// At a door the player chose who asks (author, 2026-11-24): "partner" = the partner asks both, "each" = the player
// asks the first and the partner the second. When it's the partner's turn, it asks on its own.
async function afterVisitTurn() {
  await refresh();
  const v = S && S.visit;
  if (!v || !isController || v.questions_left <= 0) return;
  if (v.choice === "partner" || (v.choice === "each" && v.asked >= 1)) {
    asking = speakerName(v.bot_id);
    $("#thinkingText").textContent = `${asking} is thinking…`;
    render();
    let r;
    try { r = await api("/api/visit/partner_ask", {}); } finally { asking = null; render(); }
    if (r && r.script) playScript(r.script).then(refresh);
  }
}

async function chooseVisit(choice) {
  const r = await api("/api/visit/choice", { choice });
  if (r && r.script) playScript(r.script).then(refresh);
}

// Second half of the opening, after the player said their name: welcome, first clue, people, first question
async function finishIntro(script) {
  if (isRemote) { remoteRunning(true, script && script.purpose); render(); if (await toSpeaker("intro", script)) return; remoteRunning(false); }
  await refresh();
  await playScript(script);
  await api("/api/game/intro_done", {});
  refresh();
}

async function playMove(res) {
  if (isRemote) { remoteRunning(true, res.script && res.script.purpose); render(); if (await toSpeaker("move", { script: res.script })) return; remoteRunning(false); }
  const outcome = await playScript(res.script);
  // Paused during the closing scene: the reveal waits for "Continue discussion" (any other pause still
  // reports the move as done, so the next card always works)
  if (outcome === "cancelled" && paused && paused.script === res.script && res.script.purpose === "finale") { refresh(); return; }
  // Whether finished or interrupted, the committed move stands; tell the master the report is over.
  const done = await api("/api/report_done", { move: res.script.move, client_id: CLIENT_ID });
  for (const t of done.narration || []) { addLog("narrator", t); setStage("narrator", t); await Speech.say("narrator", t); }
  if (done.reveal && done.reveal.script) {
    // Nora confessed and the team closed the case: straight on to the reveal
    await refresh();
    $("#resultCard").scrollIntoView({ behavior: "smooth" });
    await playScript(done.reveal.script);
    await api("/api/reveal_done", {});
  }
  refresh();
}

// Short notices (wrong place, out of trips…). The same notice within 10 s is shown and
// spoken once, so a reader flickering on a card can't make the narrator repeat itself.
const recentNotices = new Map();
async function narrate(text) {
  if (isRemote && await toSpeaker("narrate", text)) return;      // the speaker shows and says it (and sends it back)
  const now = Date.now();
  if (now - (recentNotices.get(text) || 0) < 10000) return;
  recentNotices.set(text, now);
  addLog("narrator", text);
  setStage("narrator", text);
  if (!runningScript && !Recorder.active && !Speech.speaking) await Speech.say("narrator", text);
}

// Only one open game window plays reports and tells the server a report is finished;
// the most recently opened window takes over, the others become display-only.
const CLIENT_ID = Math.random().toString(36).slice(2, 10);
let isController = false;      // until the server says this window plays (claimWindow at start)

// Speaker mode (2026-12-09): the PC with the speaker plays all the sound ("speaker" window) while the game is played on
// the iPad ("remote" window: screen, microphone, typing). The remote sends what is to be played to the speaker
// (toSpeaker → /api/remote/play → "remote_play" event); the speaker sends back what it shows (lines, pictures, who is
// talking: /api/remote/show → "remote_show"). Gear menu → "Play the sound on this computer" turns it on (remembered).
let isRemote = false;          // this window is played, another one plays the sound
let speakerMode = false;       // the controller is a speaker window
const SPEAKER_KEY = "moon.speakerWindow";
const wantSpeaker = () => localStorage.getItem(SPEAKER_KEY) === "1";

async function claimWindow(force = false) {
  const r = await api("/api/claim", { client_id: CLIENT_ID, speaker: wantSpeaker(), force });
  setController(r.controller === CLIENT_ID, !!r.speaker);
}

function setController(on, speaker = false) {
  const was = isController;
  isController = on;
  if (was !== on && typeof SessionRec !== "undefined" && SessionRec.onRole) SessionRec.onRole(on);
  speakerMode = speaker;
  isRemote = !on && speaker;
  $("#passiveBanner").classList.toggle("hidden", on || isRemote);
  $("#speakerBanner").classList.toggle("hidden", !(on && speaker));
  $("#btnSpeaker").textContent = on && speaker ? "Stop playing the sound here" : "Play the sound on this computer";
  if (!on) Speech.cancel();
  if (!on) { amb.name = null; if (amb.cur) { amb.fading.push(amb.cur); amb.cur = null; } }
  if (!isRemote) { remoteRunning(false); }
  render();
}

// The speaker window says it is alive, so the iPad keeps sending it the sound
setInterval(() => { if (isController && speakerMode) api("/api/remote/alive", { client_id: CLIENT_ID }).catch(() => {}); }, 5000);

// Gear menu → All lights on / off (every light on the table except the bots)
let allLightsOn = false;
function showAllLights(on) {
  allLightsOn = !!on;
  $("#btnAllLights").textContent = on ? "All lights off" : "All lights on";
}

async function toggleSpeaker() {
  if (isController && speakerMode) {
    localStorage.removeItem(SPEAKER_KEY);
    await api("/api/claim", { client_id: CLIENT_ID, release: true });
    setController(false, false);
    toast("This computer no longer plays the sound. The iPad (or the newest window) plays it now.");
  } else {
    localStorage.setItem(SPEAKER_KEY, "1");
    await claimWindow(true);
    Speech.audioOut();
    if (Speech.ctx && Speech.ctx.state === "suspended") Speech.ctx.resume().catch(() => {});
    toast("This computer now plays all the sound. Play the game on the iPad.");
  }
}

// --- remote (iPad) side: ask the speaker to play; if it's gone, this window takes over and plays itself
async function toSpeaker(kind, data) {
  if (!isRemote) return false;
  let r;
  try { r = await api("/api/remote/play", { kind, data }); } catch (e) { r = { ok: false }; }
  if (r && r.ok) return true;
  toast("The computer playing the sound isn't answering, so the iPad plays the sound now.", 7000);
  await claimWindow(true);
  return false;
}
function stopVoices() { Speech.cancel(); if (isRemote) toSpeaker("cancel"); }
function remoteRunning(on, purpose) {
  runningScript = on ? { purpose, remote: true } : (runningScript && runningScript.remote ? null : runningScript);
}

// --- speaker side: tell the iPad what is happening
function showRemote(kind, data) { if (isController && speakerMode) api("/api/remote/show", { kind, data }).catch(() => {}); }

function onRemotePlay(ev) {
  if (!(isController && speakerMode)) return;
  const d = ev.data;
  if (ev.kind === "script") playScript(d).then(refresh);
  else if (ev.kind === "move") playMove(d);
  else if (ev.kind === "intro") finishIntro(d);
  else if (ev.kind === "reveal") playReveal(d);
  else if (ev.kind === "narrate") narrate(d);
  else if (ev.kind === "say") { Speech.cancel(); Speech.say("narrator", d); }
  else if (ev.kind === "cancel") Speech.cancel();
  else if (ev.kind === "player") { Speech.cancel(); addLog("player", d); }
  else if (ev.kind === "pause_discussion") pauseDiscussion();
  else if (ev.kind === "continue") continueDiscussion();
  else if (ev.kind === "listening") {
    // The player is talking on the iPad: the voices wait, the background goes quiet, the start / end sound plays
    // here (the recording here records this computer's microphone, the DJI receiver, all game anyway)
    Recorder.remoteListening = !!d;
    clearTimeout(onRemotePlay._t);          // never wait forever if the iPad goes away mid-sentence (it stops at 30 s)
    if (d) onRemotePlay._t = setTimeout(() => { Recorder.remoteListening = false; updateAmbience(); }, 40000);
    Speech.blip(d ? "mic_on" : "mic_off");
    if (typeof SessionRec !== "undefined" && SessionRec.talk) SessionRec.talk(d ? "open" : null);
    updateAmbience();
  }
}

function onRemoteShow(ev) {
  if (!isRemote) return;
  const d = ev.data || {};
  if (ev.kind === "line") { addLog(d.speaker, d.text, d.source); setStage(d.speaker, d.text); }
  else if (ev.kind === "show") showItem(d);
  else if (ev.kind === "item") Speech.onItem(d);
  else if (ev.kind === "speaker") { Speech.speaking = d || null; speakerShown(d); }
  else if (ev.kind === "running") { remoteRunning(!!d.on, d.purpose); if (d.paused) paused = { remote: true }; else if (d.on) paused = null; render(); }
}

function onScanResult(ev) {
  if (ev.status === "duplicate") return;
  if (ev.status === "already_here") { if (ev.source !== "hardware-sync") toast(ev.message); return; }   // shown, not spoken
  if (ev.status === "registered") { toast("✓ Card registered: " + ev.message); loadSettings(); return; }
  if (!isController) { refresh(); return; }   // another window plays the reports
  if (ev.status === "moved" || ev.status === "returned") { refresh(); playMove(ev); return; }
  if (ev.status === "needs_confirm") { refresh(); return; }
  if (ev.status === "door_ask" || ev.status === "knock_open" || ev.status === "knock_no_answer") { refresh(); playScript(ev.script).then(refresh); return; }
  // opening placement practice: the Detective's lines; once he is back, the rest of the opening
  if (ev.status === "practice" || ev.status === "practice_hint") { refresh(); playScript(ev.script).then(refresh); return; }
  if (ev.status === "practice_finished") { finishIntro(ev.script); return; }
  if (ev.status === "busy" || ev.status === "retry") { toast(ev.message); return; }
  if (ev.status === "paused") { toast(ev.message, 4000); return; }      // shown, never spoken while paused
  if (ev.message) { toast(ev.message, 6000); narrate(ev.message); }
}

function showConfirm(p) {
  const m = $("#confirmModal");
  if (!m.classList.contains("hidden") && m.dataset.id === p.id) return;
  m.dataset.id = p.id;
  $("#confirmText").textContent = `${speakerName(p.bot_id)} → ${placeName(p.location)}. This place was already searched. Going back only repeats its clue and still uses 1 trip (worth it to knock on a resident's door there).`;
  m.classList.remove("hidden");
  narrate("This place was already searched. Going back only repeats its clue and still uses one trip. Go anyway?");
}

async function answerConfirm(accept) {
  const id = $("#confirmModal").dataset.id;
  $("#confirmModal").classList.add("hidden");
  const r = await api("/api/confirm", { pending_id: id, accept });
  if (r.status === "cancelled") narrate(r.message);
  refresh();
}

// ------------------------------------------------------------------ asking
// One question at a time. While the answer is being prepared the page says who is thinking,
// and a slow or failed answer is reported instead of leaving the player with silence.
let asking = null;
async function ask(text, botId) {
  text = (text || "").trim();
  if (!text) return;
  if (Recorder.active) Recorder.cancel();          // typed while the mic was listening: the typed words count
  if (S && S.paused) { toast("The game is paused. Press Resume to carry on."); return; }
  if (asking) { toast(`Still waiting for ${asking} to answer…`); return; }
  closeClues();                                   // talking puts the big picture away
  closeTipBoard();
  Speech.cancel();
  if (isRemote) toSpeaker("player", text);        // speaker mode: stop the voices there, show the question there too
  addLog("player", text);
  const target = botId || $("#askTarget").value;
  // Out on a trip, only the partner with the player answers
  const who = S && S.visit ? S.visit.npc_name
    : (S && S.huddle_wait ? "The team" : speakerName((S && S.away_bot) || target || (S && S.selected_bot_id) || "bot_1"));
  asking = who;
  $("#thinkingText").textContent = `${who} is thinking…`;
  render();
  const slow = setTimeout(() => { if (asking) $("#thinkingText").textContent = `${who} is taking a while to answer… (slow connection?)`; }, 8000);
  let r;
  try {
    r = await api("/api/ask", { text, bot_id: botId || $("#askTarget").value || null });
  } catch (e) {
    r = { error: "network" };
  } finally {
    clearTimeout(slow);
    asking = null;
    render();
  }
  if (!r || r.error || r._status) {
    toast(`${who} didn't answer (${(r && r.error) || "connection problem"}). Your question wasn't used up; please ask again.`, 9000);
    return;
  }
  if (r.suggest_submit) { openAnswer(); return; }
  if (r.result) { playReveal(r); return; }        // "I believe her" / "the police", said out loud
  if (r.script) {
    if (r.script.purpose === "intro2") { await finishIntro(r.script); return; }
    if (["huddle2", "huddle3"].includes(r.script.purpose)) { S.huddle_wait = false; render(); refresh(); playMove({ script: r.script }); return; }
    playScript(r.script).then(refresh);
  }
}

Recorder.onInterim = (t) => { $(recTarget === "answer" ? "#ansInterim" : "#interim").textContent = t; };
let micBeeped = false;        // a short sound when listening starts and when it ends
Recorder.onState = (on, finalText, reason) => {
  if (!!on !== micBeeped) {
    micBeeped = !!on;
    // speaker mode: the sound (and the recording of the player's voice) is on the computer with the speaker
    if (isRemote) toSpeaker("listening", !!on); else Speech.blip(on ? "mic_on" : "mic_off");
  }
  render();
  if (on) return;
  $(recTarget === "answer" ? "#ansInterim" : "#interim").textContent = "";
  if (Recorder.cancelled) return;                  // the player typed instead
  if (!finalText) { toast(reason || "No speech was recognised, so nothing was done. Try again or type instead.", 9000); return; }
  if (recTarget === "answer") { $("#ansText").value = finalText; parseAnswer(); }
  else ask(finalText, Recorder.botOverride);
  Recorder.botOverride = null;
};

async function toggleRec(target, botOverride, opts = {}) {
  if (Recorder.active) { Recorder.stop(); return; }
  if (S && S.paused) { toast("The game is paused. Press Resume to carry on."); return; }
  if (!Recorder.supported) { toast("Speech recognition isn't available in this browser — use Chrome, or type."); return; }
  recTarget = target;
  closeClues();
  closeTipBoard();
  Recorder.botOverride = botOverride || null;
  stopVoices();                          // stop bot audio and drop queued lines (on the speaker too)
  await api("/api/interrupt", {});
  await Recorder.start(S.language, opts);
  render();
}

// The mic buttons (the only way to talk on the iPad): a tap starts listening, which ends by itself when the player
// stops talking (or at a second tap); pressing and holding also works (release = done).
function micButton(el, target) {
  let downAt = 0, holdTimer = null, mine = false;
  el.onclick = (e) => e.preventDefault();
  el.addEventListener("pointerdown", async (e) => {
    e.preventDefault();
    if (Recorder.active) { Recorder.stop(); mine = false; return; }     // a tap while listening = done
    downAt = Date.now(); mine = true;
    holdTimer = setTimeout(() => { if (Recorder.active) Recorder.autoStop = false; }, 600);   // held: wait for release
    await toggleRec(target, null, { autoStop: true });
  });
  const up = () => {
    clearTimeout(holdTimer);
    if (mine && Date.now() - downAt > 600 && Recorder.active) Recorder.stop();
    mine = false;
  };
  el.addEventListener("pointerup", up);
  el.addEventListener("pointercancel", up);
}

// (Hold Space to talk was removed on 2026-12-08: the game is played on the iPad, by tapping the microphone.)

// ------------------------------------------------------------------ final answer
// "Who moved the moon lantern?" — Nora / Ben / Iris. The choice is read back and must be confirmed.
let answerFormReady = false;
function fillAnswerForm() {
  const early = S && S.accuse_mode === "early";
  $("#ansTitle").textContent = early ? "Accuse someone now?" : "Final accusation: who moved the moon lantern?";
  $("#ansHelp").textContent = early
    ? "You get ONE accusation before all the clues are in. Name the wrong person and they won't speak to you again. If you name Nora, say which clues prove it."
    : "Pick one person. You can say it or type it. Nothing is revealed until you confirm.";
  $("#ansReason").placeholder = early ? "Which clues prove it? (needed if you name Nora now)" : "e.g. which clues convinced you, and why…";
  $$("#ansWho input").forEach((x) => { x.checked = false; x.onchange = () => updateReadback(true); });
  $("#ansReason").value = "";
  $("#ansText").value = "";
  $("#ansReadback").textContent = "Pick a person and I'll read your answer back before anything is revealed.";
  $("#ansConfirm").disabled = true;
  answerFormReady = true;
}

function formAnswer() {
  const picked = $$("#ansWho input").find((x) => x.checked);
  return { who: picked ? picked.value : "", reason: $("#ansReason").value.trim() };
}

async function updateReadback(speak) {
  const r = await api("/api/answer/readback", { answer: formAnswer() });
  $("#ansReadback").textContent = r.ok ? r.message : "Pick Nora, Ben or Iris first.";
  $("#ansConfirm").disabled = !r.ok;
  if (speak && r.ok) sayNarrator(r.message);
  return r;
}

async function openAnswer() {
  const r = await api("/api/answer/open", {});
  if (!r.ok) {
    toast(r.error === "need_one_move" ? "Search at least one place before giving your conclusion."
      : r.error === "reporting" ? "A clue is still being reported — one moment."
      : r.error === "early_used" ? "You've used your one early accusation. Find the remaining clues first."
      : r.error);
    return;
  }
  await refresh();
  fillAnswerForm();
}

async function parseAnswer() {
  const text = $("#ansText").value.trim();
  if (!text) return;
  const r = await api("/api/answer/parse", { text });
  $$("#ansWho input").forEach((x) => x.checked = x.value === r.draft.who);
  if (!$("#ansReason").value.trim()) $("#ansReason").value = text;
  addLog("player", text);
  await updateReadback(false);
  addLog("narrator", r.message);
  sayNarrator(r.message);
}

async function submitAnswer() {
  const rb = await updateReadback();
  if (!rb.ok) return;
  const r = await api("/api/answer/submit", { answer: formAnswer(), confirmed: true });
  if (!r.ok) {
    toast(r.fields && r.fields.includes("reason") ? "Naming Nora now needs a reason: which clues prove it?" : r.error);
    return;
  }
  $("#answerModal").classList.add("hidden");
  await refresh();
  if (r.early || r.decision) {
    // The early accusation (the game goes on), or Nora explaining before your decision
    await playScript(r.script);
    refresh();
    return;
  }
  await playReveal(r);
}

// A narrator line said now (the answer form's read-back): on the speaker in speaker mode
function sayNarrator(text) {
  Speech.cancel();
  if (isRemote) toSpeaker("say", text); else Speech.say("narrator", text);
}

async function playReveal(r) {
  if (isRemote) {
    await refresh();
    $("#resultCard").scrollIntoView({ behavior: "smooth" });
    remoteRunning(true, "reveal"); render();
    if (await toSpeaker("reveal", { script: r.script })) return;
    remoteRunning(false);
  }
  await refresh();
  $("#resultCard").scrollIntoView({ behavior: "smooth" });
  await playScript(r.script);
  await api("/api/reveal_done", {});
  refresh();
}

async function decide(believe) {
  $("#decisionModal").classList.add("hidden");
  const r = await api("/api/answer/decide", { believe });
  if (!r.ok) { toast(r.error); refresh(); return; }
  await playReveal(r);
}

// ------------------------------------------------------------------ developer panel
async function loadSettings() {
  SETTINGS = await api("/api/settings");
  // Offline recognition on the game server is more reliable than the browser's online service
  if (SETTINGS.stt_local && !Recorder.active) Recorder.engine = "server";
  HW = await api("/api/hw/status");
  renderDev();
  renderPartners();
}

function renderDev() {
  if (!K || !S) return;
  const bots = Object.keys(S.bots);
  const fillSel = (sel, items) => { const v = sel.value; sel.innerHTML = items; if (v) sel.value = v; };
  fillSel($("#simBot"), bots.map((b) => `<option value="${b}">${esc(K.bots[b].name)}</option>`).join(""));
  // Places and the three resident doors (a door = knock, never costs a visit)
  const cards = [...Object.entries(K.locations).map(([k, v]) => [k, v.name]), ...Object.entries(K.doors || {})];
  fillSel($("#simLoc"), cards.map(([k, n]) => `<option value="${k}">${esc(n)}</option>`).join(""));
  fillSel($("#bindBot"), `<option value="">— unbind —</option>` + bots.map((b) => `<option value="${b}">${esc(K.bots[b].name)}</option>`).join(""));
  if (!SETTINGS) return;
  const reg = SETTINGS.nfc_registry;
  const uidsOf = (loc) => Object.keys(reg).filter((u) => reg[u] === loc);
  const multi = K.multi_card || {};
  $("#regTable").innerHTML = `<tr><th>Place / door</th><th>Card UID</th><th></th></tr>` + cards.map(([k, name]) => {
    const uids = uidsOf(k), max = multi[k] || 1;
    if (max > 1) {
      // The Town Square has several standing spots, each with its own card; any partner on any spot
      const list = uids.map((u) => `${esc(u)} <button class="mini" data-clearuid="${esc(u)}" data-loc="${k}" title="Forget this card">✕</button>`).join("<br>");
      return `<tr><td>${esc(name)}<div class="small">${uids.length} of ${max} spots</div></td><td class="mono">${list || '<span class="bad">not registered</span>'}</td>
        <td><button data-reg="${k}">${uids.length >= max ? "Scan (replaces oldest)" : "Scan another"}</button> <button data-manual="${k}">Type</button> <button data-clear="${k}">Clear all</button></td></tr>`;
    }
    return `<tr><td>${esc(name)}</td><td class="mono">${esc(uids[0] || "") || '<span class="bad">not registered</span>'}</td>
     <td><button data-reg="${k}">Scan</button> <button data-manual="${k}">Type</button> <button data-clear="${k}">Clear</button></td></tr>`;
  }).join("");
  $$("[data-clearuid]").forEach((b) => b.onclick = async () => { await api("/api/settings/unregister", { location: b.dataset.loc, uid: b.dataset.clearuid }); loadSettings(); });
  $("#regWaiting").textContent = S.register_target ? `Waiting for a card for ${placeName(S.register_target)} — place it on any reader.` : "";
  $$("[data-reg]").forEach((b) => b.onclick = async () => { await api("/api/settings/register", { location: b.dataset.reg }); refresh(); });
  $$("[data-manual]").forEach((b) => b.onclick = async () => {
    const uid = prompt("Card UID (hex)"); if (!uid) return;
    const r = await api("/api/settings/register_uid", { uid, location: b.dataset.manual }); if (!r.ok) toast("That UID doesn't look right (hex only)."); loadSettings();
  });
  $$("[data-clear]").forEach((b) => b.onclick = async () => { await api("/api/settings/unregister", { location: b.dataset.clear }); loadSettings(); });
  const boards = HW.boards || [];
  const devs = new Set([...Object.keys(SETTINGS.bindings), ...boards.map((x) => x.device_id).filter(Boolean)]);
  $("#devTable").innerHTML = `<tr><th>Device</th><th>Partner</th><th>Status</th><th>Tag</th></tr>` + [...devs].sort().map((d) => {
    const bd = boards.find((x) => x.device_id === d);
    const bot = SETTINGS.bindings[d];
    return `<tr><td class="mono">${esc(d)}</td><td>${bot ? esc(K.bots[bot].name) : "—"}</td><td>${bd ? `<span class="ok">● ${esc(bd.port)}</span>` : '<span class="bad">● offline</span>'}</td><td class="mono">${esc(bd && bd.nfc_uid || "")}</td></tr>`;
  }).join("") + boards.filter((x) => !x.device_id).map((x) => `<tr><td colspan=4 class="mono">${esc(x.port)} identifying…</td></tr>`).join("");
}

async function simPost(body) {
  const r = await api("/api/sim/scan", body);
  $("#simOut").textContent = `${r.status}: ${r.message || ""}`;
}

async function newGame() {
  if (!confirm("Start a new game? Positions, clues, the answer and this conversation are cleared. Device bindings, NFC cards, voices and prompts are kept.\n\nPut all three partners back on the Town Square.")) return;
  stopVoices();
  await api("/api/game/new", {});
  $("#log").innerHTML = "";
  lastUnlocked = new Set();
  $("#stageLine").textContent = "The town square is quiet. The moon lantern is gone.";
  $("#stageLine").classList.add("empty");
  await refresh();
}

// ------------------------------------------------------------------ wiring
function wire() {
  $("#btnStart").onclick = async () => {
    const r = await api("/api/game/start", {});
    if (!r.ok) return;
    runningScript = r.script;      // hides the name prompt until the narrator has actually asked
    await refresh();
    await playScript(r.script);    // ends with the narrator asking for the player's name
    refresh();                     // shows the name prompt; the game waits for the answer
  };
  const sendName = async (name) => {
    if (Recorder.active) Recorder.cancel();          // typed instead of saying it
    const r = await api("/api/game/name", { name });
    if (r.ok) { if (name) addLog("player", name); await finishIntro(r.script); }
  };
  $("#nameOk").onclick = () => { const v = $("#nameInput").value.trim(); if (v) sendName(v); };
  $("#nameInput").onkeydown = (e) => { if (e.key === "Enter") $("#nameOk").click(); };
  $("#nameSkip").onclick = () => sendName("");
  $("#practiceSkip").onclick = async () => {
    const r = await api("/api/game/practice_skip", {});
    if (r.script) finishIntro(r.script); else refresh();
  };
  $("#btnNew").onclick = () => { if (confirm("Restart and start a new game? The current game will be cleared.")) newGame(); };
  $("#btnPause").onclick = () => setGamePaused(!S.paused);
  $("#btnResume").onclick = () => setGamePaused(false);
  micButton($("#btnRec"), "ask");
  if ($("#nameRec")) micButton($("#nameRec"), "ask");
  $("#btnSend").onclick = () => { ask($("#txt").value); $("#txt").value = ""; };
  $$("[data-vchoice]").forEach((b) => b.onclick = () => chooseVisit(b.dataset.vchoice));
  $("#huddleSkip").onclick = async () => {
    const r = await api("/api/huddle/skip", {});
    if (r.script) { S.huddle_wait = false; render(); refresh(); playMove({ script: r.script }); } else refresh();
  };
  $("#txt").onkeydown = (e) => { if (e.key === "Enter") $("#btnSend").click(); };
  $("#btnStop").onclick = () => pauseDiscussion();      // the pause call also stops lines still being prepared
  $("#btnContinue").onclick = continueDiscussion;
  $("#btnReplay").onclick = async () => { const r = await api("/api/replay", { bot_id: S.selected_bot_id }); if (r.script) playScript(r.script); };
  $("#btnSubmit").onclick = openAnswer;
  $("#decBelieve").onclick = () => decide(true);
  $("#decPolice").onclick = () => decide(false);
  $("#confirmYes").onclick = () => answerConfirm(true);
  $("#confirmNo").onclick = () => answerConfirm(false);
  $("#ansParse").onclick = parseAnswer;
  $("#ansText").onkeydown = (e) => { if (e.key === "Enter") parseAnswer(); };
  micButton($("#ansRec"), "answer");
  $("#ansConfirm").onclick = submitAnswer;
  $("#visitLeave").onclick = async () => { const r = await api("/api/visit/leave", {}); if (r.script) playScript(r.script).then(refresh); refresh(); };
  $("#ansCancel").onclick = async () => { await api("/api/answer/cancel", {}); refresh(); };
  $("#simTap").onclick = () => simPost({ bot_id: $("#simBot").value, location: $("#simLoc").value });
  $("#simHold").onclick = () => simPost({ bot_id: $("#simBot").value, location: $("#simLoc").value, hold: true });
  $("#simShake").onclick = async () => {
    const r = await api("/api/sim/shake", { bot_id: $("#simBot").value });
    $("#simOut").textContent = r.ok ? `shake: ${r.status}` : `shake ignored (${r.status || "?"})`;
  };
  $("#simLift").onclick = async () => { await api("/api/sim/lift", { bot_id: $("#simBot").value }); $("#simOut").textContent = "lifted"; };
  $("#simUnknownCard").onclick = () => simPost({ bot_id: $("#simBot").value, uid: "SIM:UNKNOWN" });
  $("#simUnknownDev").onclick = () => simPost({ device_id: "sim:unknown", location: $("#simLoc").value });
  $("#simBoth").onclick = async () => {
    const r = await api("/api/sim/simultaneous", { a: { bot_id: "bot_1", location: S.bots.bot_1.legal_destinations[0] }, b: { bot_id: "bot_2", location: S.bots.bot_2.legal_destinations[1] || S.bots.bot_2.legal_destinations[0] } });
    $("#simOut").textContent = r.results.map((x) => `${x.bot_id || "?"}: ${x.status}`).join(" | ");
  };
  $("#bindBtn").onclick = async () => { await api("/api/settings/binding", { device_id: $("#bindDev").value.trim(), bot_id: $("#bindBot").value || null }); loadSettings(); };
  $("#dev").ontoggle = () => { if ($("#dev").open) pollLog(); };
  // settings menu (gear): pause, restart, stop talking, replay, developer panel
  const menu = (open) => { $("#gearMenu").classList.toggle("hidden", !open); $("#menuShade").classList.toggle("hidden", !open); };
  $("#btnGear").onclick = () => menu($("#gearMenu").classList.contains("hidden"));
  $("#menuShade").onclick = () => menu(false);
  $$("#gearMenu button").forEach((b) => b.addEventListener("click", () => menu(false)));
  $("#btnDev").onclick = () => { $("#dev").open = true; };
  $("#dev summary .closeX").onclick = (e) => { e.preventDefault(); $("#dev").open = false; };
  // case file drawer
  const drawer = (open) => { $("#drawer").classList.toggle("open", open); if (open) $("#drawerTab").classList.remove("ping"); if (!open) boardByTip = false; };
  openBoard = drawer;
  $("#drawer").addEventListener("pointerdown", () => { if (boardByTip) boardTouched = true; });
  $("#drawerTab").onclick = () => drawer(!$("#drawer").classList.contains("open"));
  $("#drawerClose").onclick = () => drawer(false);
  $("#clueView").onclick = (e) => { if (!e.target.closest(".cvText")) nextClue(); };
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#clueView").classList.contains("hidden")) { closeClues(); return; }    // the big picture first
    drawer(false); menu(false);
  });
}

async function pollLog() {
  if (!$("#dev").open) return;
  const r = await api("/api/log");
  $("#evlog").innerHTML = r.events.slice().reverse().map((e) => esc(new Date(e.t * 1000).toLocaleTimeString() + " " + e.kind + " " + JSON.stringify(Object.fromEntries(Object.entries(e).filter(([k]) => k !== "t" && k !== "kind"))))).join("<br>");
  setTimeout(pollLog, 2000);
}

// ------------------------------------------------------------------ tabs: Game / Bot console on one address
function showTab() {
  const tab = location.hash === "#bots" ? "bots" : "game";
  $$(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  $$(".game-only").forEach((el) => el.classList.toggle("hidden", tab !== "game"));
  $("#gameView").classList.toggle("hidden", tab !== "game");
  const f = $("#botsFrame");
  if (tab === "bots" && !f.src) f.src = "/bots";      // load the console the first time it's opened
  f.classList.toggle("hidden", tab !== "bots");
  // Back to the game: the console stays loaded, so stop any "▶ Listen" preview there (it kept playing over the game,
  // through Pause and Restart: 2026-12-08)
  if (tab !== "bots") { try { f.contentWindow && f.contentWindow.stopAmbPreview && f.contentWindow.stopAmbPreview(); } catch (e) {} }
}
window.addEventListener("hashchange", showTab);
showTab();

(async function init() {
  wire();
  await loadContent();
  await refresh();
  for (const t of S.transcript) addLog(t.speaker, t.text);
  const last = S.transcript[S.transcript.length - 1];
  if (last) setStage(last.speaker, last.text);
  await loadSettings();
  try { amb.cfg = (await api("/api/botconfig")).ambience || amb.cfg; } catch (e) {}
  await claimWindow();
  $("#btnClaim").onclick = () => claimWindow(true);
  $("#btnSpeaker").onclick = toggleSpeaker;
  $("#btnCheat").onclick = async () => {
    if (!confirm("Cheat: collect every clue now and go straight to the final accusation?\n\nPut all three partners back on the Town Square.")) return;
    stopVoices();
    closeClues();
    const r = await api("/api/game/cheat_all", {});
    if (!r.ok) { toast(r.message || r.error); return; }
    toast("Cheat: every clue is in the case file. Put all three partners back on the Town Square.", 7000);
    await refresh();
    playMove({ script: r.script });
  };
  $("#btnAllLights").onclick = async () => {
    const r = await api("/api/hw/all_lights", { on: !allLightsOn });
    showAllLights(r.on);
    toast(r.on ? "All lights on (the places and the residents' houses). Turn it off in the same menu." : "Lights back to normal.");
  };
  api("/api/hw/status").then((h) => showAllLights(!!h.lights_all)).catch(() => {});
  setInterval(async () => { HW = await api("/api/hw/status"); renderPartners(); if ($("#dev").open) loadSettings(); }, 3000);
  connectEvents((ev) => {
    if (ev.type === "scan_result") onScanResult(ev);
    else if (ev.type === "state") refresh();
    else if (ev.type === "controller") {
      setController(ev.id === CLIENT_ID, !!ev.speaker);
      if (!ev.id) claimWindow();        // the speaker window let go: a window here plays the sound again
    }
    else if (ev.type === "lights_all") showAllLights(ev.on);
    else if (ev.type === "remote_play") onRemotePlay(ev);
    else if (ev.type === "remote_show") onRemoteShow(ev);
    else if (ev.type === "ambience") { amb.cfg = ev.ambience; updateAmbience(); }   // changed in the Bot console
    else if (ev.type === "discussion_paused" && isController) pauseDiscussion();      // the speaking bot was shaken
    else if (ev.type === "focus") {   // a partner out was shaken / picked on screen, or the square was woken up
      refresh();
      if (isController && ev.script) {
        if (ev.script.purpose === "huddle") playMove({ script: ev.script }); else playScript(ev.script).then(refresh);
      }
    }
    else if (ev.type === "hw") {
      if (ev.event === "button" && ev.button === "BTN" && ev.down) toggleRec("ask", (SETTINGS && SETTINGS.bindings[ev.device_id]) || null);
      loadSettings();
    }
  });
})();
