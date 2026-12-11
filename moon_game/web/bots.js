// Bot debug page: one column per investigation partner (see 'Bot设置界面功能及设定.png').
// Test lines asked here are NOT recorded as game dialogue and never change game state.

const BOTS = ["bot_1", "bot_2", "bot_3"];
let CFG = null, HW = { boards: [], bindings: {} }, SET = null;
const HEAR = { zh: "你好，我是你的调查伙伴。", en: "Hello, I'm your investigation partner. Let's find the moon lantern together." };

function toast(msg, ms = 3500) {
  const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

function slider(bot, key, label, min, max, step, val) {
  return `<div class="slider"><span>${label}</span><input type="range" data-bot="${bot}" data-voice="${key}" min="${min}" max="${max}" step="${step}" value="${val}"><span>${Number(val).toFixed(2)}</span></div>`;
}

function columnHTML(b) {
  const c = CFG.bots[b], m = c.meta, v = c.voice;
  return `<div class="bcol" id="col_${b}" style="--c:${c.ring_color}">
    <h3>${esc(m.en)}</h3><div class="id">${b} · ${esc(m.tendency_en)}</div>
    <div class="face"><div class="eye l"></div><div class="eye r"></div><div class="mouth" id="mouth_${b}"></div></div>
    <div class="toggle"><span>Stop talking</span><label class="switch"><input type="checkbox" data-mute="${b}" ${c.muted ? "" : "checked"}><span></span></label><span>Continue talking</span></div>
    <div class="sec"><h4>Ask me a question</h4>
      <div class="btnrow"><button class="mic" style="width:44px;height:44px;font-size:18px" data-rec="${b}">🎙</button><input data-q="${b}" placeholder="Type a question, press Enter" style="flex:1;min-width:0"></div>
      <div class="btnrow" style="margin-top:8px"><button data-intro="${b}">Test intro line</button></div>
      <div class="reply" id="reply_${b}"></div>
    </div>
    <div class="sec"><h4>System prompt</h4>
      <div><span class="tag ${c.prompt_formal ? "formal" : "test"}">${c.prompt_formal ? "Formal prompt" : "Test role"}</span> <span class="small">${esc(c.prompt_label)} · ${c.prompt_chars} chars</span></div>
      <details><summary class="small" style="cursor:pointer;margin-top:6px">Preview</summary><pre class="preview">${esc(c.prompt_preview)}…</pre></details>
      <div class="drop" data-drop="${b}">Drop a TXT / MD file here, or click to choose<input type="file" accept=".txt,.md,.markdown,text/plain" hidden data-file="${b}"></div>
      <div class="btnrow" style="margin-top:8px"><button data-paste="${b}">Paste text</button><button data-reset="${b}">Restore folder prompt</button></div>
    </div>
    <div class="sec"><h4>Knowledge base</h4>
      <p class="small">Off for this game: partners only know the clues the game master has unlocked, so nothing about the solution can leak early.</p>
    </div>
    <div class="sec"><h4>Voice · ElevenLabs</h4>
      <input data-voiceid="${b}" value="${esc(v.voice_id)}" style="width:100%;margin-bottom:6px" placeholder="voice_id">
      ${slider(b, "speed", "Speed", 0.7, 1.2, 0.01, v.speed)}
      ${slider(b, "stability", "Steady", 0, 1, 0.01, v.stability)}
      ${slider(b, "style", "Expression", 0, 1, 0.01, v.style)}
      ${slider(b, "similarity_boost", "Boost", 0, 1, 0.01, v.similarity_boost)}
      <div class="toggle" style="justify-content:flex-start"><label class="switch"><input type="checkbox" data-sboost="${b}" ${v.use_speaker_boost ? "checked" : ""}><span></span></label><span>Speaker boost</span></div>
      <div class="toggle" style="justify-content:flex-start;margin-top:4px"><label class="switch"><input type="checkbox" data-pulse="${b}" ${c.pulse_ring ? "checked" : ""}><span></span></label><span>Pulse NeoPixel with voice</span></div>
      <div class="btnrow" style="margin-top:8px"><button data-hear="${b}">🔈 Hear this voice</button></div>
    </div>
    <div class="sec"><h4>ESP32</h4>
      <div class="btnrow"><span class="small">Device</span><select data-bind="${b}" style="flex:1"></select></div>
      <div class="small" id="hwstat_${b}" style="margin-top:6px"></div>
      <div class="btnrow" style="margin-top:8px"><button data-led="${b}">Hold to light LED</button><button data-flash="${b}">Flash firmware</button></div>
      <h4 style="margin-top:14px">NFC reader</h4><div class="small mono" id="nfc_${b}">—</div>
      <h4 style="margin-top:14px">9-DoF IMU</h4>
      <div><div class="cube-wrap"><div class="cube" id="cube_${b}"></div></div><div class="compass"><div class="needle" id="needle_${b}"></div></div></div>
      <table class="imu" id="imu_${b}"></table>
      <div class="btnrow" style="margin-top:6px"><button data-cal="${b}">Calibrate accel</button></div>
      <h4 style="margin-top:14px">NeoPixel ring</h4>
      <div class="btnrow"><div class="ledring" id="ring_${b}" style="--rc:${c.ring_color}"></div><input type="color" data-color="${b}" value="${c.ring_color}"></div>
      <div class="btnrow" style="margin-top:8px"><button data-ring="${b}" data-mode="SOLID">Solid</button><button data-ring="${b}" data-mode="BREATHE">Breathe</button><button data-ring="${b}" data-mode="ROTATE">Rotate</button><button data-ring="${b}" data-mode="OFF">Off</button></div>
      <div class="btnrow" style="margin-top:8px"><input placeholder="WiFi IP (later)" disabled style="flex:1;min-width:0"><button disabled>Flash</button></div>
    </div>
  </div>`;
}

async function saveBot(b, patch) {
  CFG = await api("/api/botconfig", { bots: { [b]: patch } });
}

async function setPrompt(b, text, source) {
  const r = await api("/api/botconfig/prompt", { bot_id: b, text, source });
  if (r.error) { toast(r.error); return; }
  CFG = r; renderCols(); toast(`${CFG.bots[b].meta.en}: prompt updated from ${source}`);
}

function renderCols() {
  $("#cols").innerHTML = BOTS.map(columnHTML).join("");
  BOTS.forEach((b) => { Speech.muted[b] = !!CFG.bots[b].muted; });
  wireCols();
  renderHW();
}

function wireCols() {
  $$("[data-mute]").forEach((x) => x.onchange = () => { const b = x.dataset.mute; Speech.muted[b] = !x.checked; saveBot(b, { muted: !x.checked }); });
  $$("[data-voice]").forEach((x) => {
    x.oninput = () => { x.nextElementSibling.textContent = Number(x.value).toFixed(2); };
    x.onchange = () => saveBot(x.dataset.bot, { voice: { [x.dataset.voice]: Number(x.value) } });
  });
  $$("[data-voiceid]").forEach((x) => x.onchange = async () => {
    const b = x.dataset.voiceid;
    await saveBot(b, { voice: { voice_id: x.value.trim() } });
    x.value = CFG.bots[b].voice.voice_id;          // a pasted ElevenLabs link becomes just the id
    toast(CFG.bots[b].meta.en + ": voice set to " + x.value);
  });
  $$("[data-sboost]").forEach((x) => x.onchange = () => saveBot(x.dataset.sboost, { voice: { use_speaker_boost: x.checked } }));
  $$("[data-pulse]").forEach((x) => x.onchange = () => saveBot(x.dataset.pulse, { pulse_ring: x.checked }));
  $$("[data-hear]").forEach((x) => x.onclick = () => { Speech.cancel(); Speech.say(x.dataset.hear, HEAR[Speech.lang]); });
  $$("[data-intro]").forEach((x) => x.onclick = () => testLine(x.dataset.intro, "intro", null));
  $$("[data-q]").forEach((x) => x.onkeydown = (e) => { if (e.key === "Enter" && x.value.trim()) { testLine(x.dataset.q, "answer", x.value.trim()); x.value = ""; } });
  $$("[data-rec]").forEach((x) => x.onclick = () => {
    if (Recorder.active) { Recorder.stop(); return; }
    if (!Recorder.supported) { toast("Speech recognition isn't available here — use Chrome, or type."); return; }
    Recorder.bot = x.dataset.rec;
    Recorder.start(Speech.lang);
  });
  $$("[data-drop]").forEach((d) => {
    const b = d.dataset.drop, input = $(`[data-file="${b}"]`);
    d.onclick = () => input.click();
    input.onchange = () => input.files[0] && readPromptFile(b, input.files[0]);
    d.ondragover = (e) => { e.preventDefault(); d.classList.add("over"); };
    d.ondragleave = () => d.classList.remove("over");
    d.ondrop = (e) => { e.preventDefault(); d.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) readPromptFile(b, f); };
  });
  $$("[data-paste]").forEach((x) => x.onclick = () => { const t = prompt("Paste the full system prompt for this partner:"); if (t && t.trim()) setPrompt(x.dataset.paste, t, "pasted"); });
  $$("[data-reset]").forEach((x) => x.onclick = async () => { CFG = await api("/api/botconfig/prompt", { bot_id: x.dataset.reset, reset: true }); renderCols(); });
  $$("[data-bind]").forEach((s) => s.onchange = async () => { await api("/api/settings/binding", { device_id: s.value, bot_id: s.dataset.bind }); await loadHW(); });
  $$("[data-led]").forEach((x) => {
    const dev = () => devOf(x.dataset.led);
    x.onpointerdown = () => api("/api/hw/led", { device_id: dev(), on: true });
    x.onpointerup = x.onpointerleave = () => api("/api/hw/led", { device_id: dev(), on: false });
  });
  $$("[data-flash]").forEach((x) => x.onclick = () => flash(x.dataset.flash));
  $$("[data-cal]").forEach((x) => x.onclick = async () => { const r = await api("/api/hw/calibrate", { device_id: devOf(x.dataset.cal) }); toast(r.ok ? "Calibrated: the still reading is now zero." : (r.error || "Failed")); });
  $$("[data-color]").forEach((x) => {
    x.oninput = () => { $(`#ring_${x.dataset.color}`).style.setProperty("--rc", x.value); api("/api/hw/ring", { device_id: devOf(x.dataset.color), mode: "SOLID", color: x.value, restore_after: 2 }); };
    x.onchange = () => saveBot(x.dataset.color, { ring_color: x.value }).then(renderCols);
  });
  $$("[data-ring]").forEach((x) => x.onclick = () => api("/api/hw/ring", { device_id: devOf(x.dataset.ring), mode: x.dataset.mode, color: CFG.bots[x.dataset.ring].ring_color }));
}

Speech.onTtsError = (speaker, msg) => {
  // Say clearly that the browser voice is a stand-in, not the configured ElevenLabs voice
  const now = Date.now();
  if (now - (Speech._lastTtsWarn || 0) > 8000) { Speech._lastTtsWarn = now; toast("⚠ Browser voice used instead of ElevenLabs — " + msg, 9000); }
};
Recorder.onInterim = (t) => { if (Recorder.bot) $(`#reply_${Recorder.bot}`).textContent = "🎤 " + t; };
Recorder.onState = (on, text, reason) => {
  if (on) return;
  if (!text) { $(`#reply_${Recorder.bot}`).textContent = reason || "No speech recognised."; return; }
  testLine(Recorder.bot, "answer", text);
};

function readPromptFile(b, f) {
  if (/\.pdf$/i.test(f.name)) { toast("PDF isn't supported yet — export it as TXT/MD, or use Paste text."); return; }
  const r = new FileReader();
  r.onload = () => setPrompt(b, r.result, f.name);
  r.readAsText(f, "utf-8");
}

async function testLine(b, mode, text) {
  $(`#reply_${b}`).textContent = "…";
  const r = await api("/api/bot/test_line", { bot_id: b, mode, text });
  $(`#reply_${b}`).innerHTML = `${text ? `<b>You:</b> ${esc(text)}<br>` : ""}<b>${esc(CFG.bots[b].meta.en)}:</b> ${esc(r.text)} <span class="small">[${r.source}${r.error ? " · " + esc(r.error) : ""}]</span>`;
  Speech.cancel();
  Speech.say(b, r.text);
}

// ------------------------------------------------------------------ hardware
function devOf(b) { return Object.keys(HW.bindings || {}).find((d) => HW.bindings[d] === b) || null; }
function boardOf(b) { const d = devOf(b); return (HW.boards || []).find((x) => x.device_id === d && x.connected); }

async function loadHW() { HW = await api("/api/hw/status"); renderHW(); renderShakeLive(); renderNpcLeds(); }

// ------------------------------------------------------------------ place lights (npc-lights board)
const PLACE_LEDS = [["bakery", "Bakery"], ["bell_tower", "Bell Tower"], ["warehouse", "Repair Shop"], ["garden", "Garden"], ["theater", "Theater"]];
const LED_PINS = [4, 5, 7, 8, 12, 13, 14, 15, 19, 20, 21, 22, 25, 26];     // the firmware's TEST_OK list
// The names printed on the Feather ESP32 V2 board next to those pins
const PIN_LABEL = { 4: "A5", 5: "SCK", 7: "RX", 8: "TX", 19: "MO", 20: "SCL", 21: "MI", 22: "SDA", 25: "A1", 26: "A0" };
const pinName = (p) => PIN_LABEL[p] ? `${PIN_LABEL[p]} (GPIO${p})` : `GPIO${p}`;

async function testPin(pin) {
  const r = await api("/api/hw/raw", { device_id: "npc-lights", line: `PINTEST ${pin}` });
  if (!r.ok) toast("The residents' lights board isn't connected.");
}

function renderPlaceLeds() {
  const cfg = CFG.place_leds || {};
  $("#pinFinder").innerHTML = LED_PINS.map((p) => `<button data-pintest="${p}" title="Light ${pinName(p)} for 2 s">${pinName(p)}</button>`).join("");
  $$("[data-pintest]").forEach((b) => b.onclick = () => testPin(b.dataset.pintest));
  $("#placeLeds").innerHTML = PLACE_LEDS.map(([loc, name]) => `<div class="placeled"><b>${name}</b>
      <select data-placeled="${loc}"><option value="-1">— no light —</option>${LED_PINS.map((p) => `<option value="${p}" ${Number(cfg[loc]) === p ? "selected" : ""}>${pinName(p)}</option>`).join("")}</select>
      <button data-placetest="${loc}">Test</button></div>`).join("");
  $$("[data-placeled]").forEach((sel) => sel.onchange = async () => {
    CFG = await api("/api/botconfig", { place_leds: { [sel.dataset.placeled]: Number(sel.value) } });
    toast("Saved");
  });
  $$("[data-placetest]").forEach((b) => b.onclick = () => {
    const pin = Number($(`[data-placeled="${b.dataset.placetest}"]`).value);
    if (pin < 0) toast("Choose a pin first."); else testPin(pin);
  });
}

// The residents' lights board ("npc-lights", firmware/npc_lights): one badge on each resident's card
function renderNpcLeds() {
  const on = (HW.boards || []).some((b) => b.device_id === "npc-lights" && b.connected);
  $$("[data-npcled]").forEach((el) => {
    el.classList.toggle("on", on);
    el.classList.toggle("off", !on);
    el.textContent = on ? "LED connected" : "LED not connected";
    el.title = on ? "Its light flickers when you press Listen" : "Plug in the residents' lights board (USB)";
  });
}

function renderHW() {
  if (!CFG) return;
  const known = new Set(["esp32-1", "esp32-2", "esp32-3", ...Object.keys(HW.bindings || {}), ...(HW.boards || []).map((x) => x.device_id).filter(Boolean)]);
  const cal = (SET && SET.imu_calibration) || {};
  for (const b of BOTS) {
    const sel = $(`[data-bind="${b}"]`);
    if (sel && document.activeElement !== sel) {
      const cur = devOf(b) || "";
      sel.innerHTML = `<option value="">— no device —</option>` + [...known].sort().map((d) => {
        const on = (HW.boards || []).some((x) => x.device_id === d && x.connected);
        return `<option value="${d}">${d}${on ? " ●" : ""}</option>`;
      }).join("");
      sel.value = cur;
    }
    const bd = boardOf(b);
    const st = $(`#hwstat_${b}`);
    if (!st) continue;
    st.innerHTML = !devOf(b) ? '<span class="bad">No device bound</span>' :
      bd ? `<span class="ok">● Connected</span> · ${esc(bd.port)}<br>Identifies as <b>${esc(bd.device_id)}</b> · ${esc(bd.info || "")}` :
        `<span class="bad">● Not connected</span> — ${esc(devOf(b))} isn't on USB, or no board has this name yet`;
    $(`#nfc_${b}`).textContent = !bd ? "—" : bd.nfc_reader === false ? "Reader not found (I2C 0x24)" : (bd.nfc_uid ? `Tag ${bd.nfc_uid}` : "Tag removed — waiting");
    const imu = bd && bd.imu;
    $(`#imu_${b}`).innerHTML = imu ? `<tr><th></th><th>X</th><th>Y</th><th>Z</th></tr>
      <tr><td>Accel (g)</td><td>${imu[0].toFixed(2)}</td><td>${imu[1].toFixed(2)}</td><td>${imu[2].toFixed(2)}</td></tr>
      <tr><td>Gyro (°/s)</td><td>${imu[3].toFixed(1)}</td><td>${imu[4].toFixed(1)}</td><td>${imu[5].toFixed(1)}</td></tr>
      <tr><td>Mag (µT)</td><td>${imu[6].toFixed(1)}</td><td>${imu[7].toFixed(1)}</td><td>${imu[8].toFixed(1)}</td></tr>` :
      `<tr><td class="small">${bd ? (bd.imu_ok === false ? "IMU not found" : "Waiting for IMU data…") : "Live values appear once connected"}</td></tr>`;
    if (imu) {
      const [ax, ay, az] = imu;
      const roll = Math.atan2(ay, az) * 180 / Math.PI, pitch = Math.atan2(-ax, Math.hypot(ay, az)) * 180 / Math.PI;
      $(`#cube_${b}`).style.transform = `rotateX(${-roll}deg) rotateZ(${pitch}deg)`;
      const heading = Math.atan2(imu[7], imu[6]) * 180 / Math.PI;
      $(`#needle_${b}`).style.transform = `rotate(${-heading}deg)`;
    }
  }
}

async function flash(b) {
  const num = Number(prompt(`Board number for ${CFG.bots[b].meta.en}? (1-4, becomes esp32-N)`, b.slice(-1)));
  if (![1, 2, 3, 4].includes(num)) return;
  const ports = (HW.boards || []).map((x) => `${x.port} (${x.device_id || "?"})`);
  const port = prompt("USB port (only the board you mean to flash should be plugged in):\n" + ports.join("\n"), (boardOf(b) || HW.boards[0] || {}).port || "");
  if (!port) return;
  const r = await api("/api/hw/flash", { port: port.split(" ")[0], board_num: num });
  if (r.error) { toast(r.error); return; }
  toast("Compiling and uploading firmware — about 1–2 minutes…", 120000);
  const poll = setInterval(async () => {
    const s = await api("/api/hw/status");
    if (!s.flash.running) { clearInterval(poll); toast(s.flash.ok ? "✓ Firmware flashed" : "✗ Flashing failed — see the browser console", 8000); console.log(s.flash.log); }
  }, 3000);
}

// ------------------------------------------------------------------ page-level controls
function renderConversationControls() {
  const c = CFG.conversation;
  const hist = [6, 12, 24];
  $("#cvFollow").value = c.followups; $("#cvFollowV").textContent = c.followups;
  $("#cvLen").value = c.length === "long" ? 1 : 0; $("#cvLenV").textContent = c.length === "long" ? "long" : "short";
  $("#cvHist").value = Math.max(0, hist.indexOf(Number(c.history))); $("#cvHistV").textContent = c.history;
  const save = (patch) => api("/api/botconfig", { conversation: patch }).then((r) => { CFG = r; renderConversationControls(); });
  $("#cvFollow").onchange = () => save({ followups: Number($("#cvFollow").value) });
  $("#cvLen").onchange = () => save({ length: $("#cvLen").value === "1" ? "long" : "short" });
  $("#cvHist").onchange = () => save({ history: hist[Number($("#cvHist").value)] });
  $("#narVoice").value = CFG.narrator.voice.voice_id;
  $("#narSave").onclick = () => api("/api/botconfig", { narrator_voice: { voice_id: $("#narVoice").value.trim() } }).then((r) => { CFG = r; toast("Saved"); });
  $("#narHear").onclick = () => { Speech.cancel(); Speech.say("narrator", Speech.lang === "zh" ? "欢迎来到月亮节。" : "Welcome to the Moon Festival."); };
  const NPC_HEAR = { ben: "Yes? What is it? I've got bread in the oven.", iris: "If this is about my moon again, it's a flat board.", nora: "Oh... hello. Is something wrong?" };
  const showNpcVoice = (n) => {
    const id = (CFG.npcs && CFG.npcs[n]) ? CFG.npcs[n].voice.voice_id : "";
    $(`[data-npcnow="${n}"]`).textContent = id ? "Now: " + id : "No voice set";
  };
  $$("[data-npcvoice]").forEach((x) => { x.value = ""; showNpcVoice(x.dataset.npcvoice); });
  $$("[data-npcsave]").forEach((btn) => btn.onclick = async () => {
    const n = btn.dataset.npcsave, input = $(`[data-npcvoice="${n}"]`);
    if (!input.value.trim()) { toast("Paste a voice link or ID first."); return; }
    CFG = await api("/api/botconfig", { npc_voices: { [n]: { voice_id: input.value.trim() } } });
    input.value = "";
    showNpcVoice(n);
    toast(n[0].toUpperCase() + n.slice(1) + "'s voice saved. Press Listen to check it.");
  });
  $$("[data-npchear]").forEach((x) => x.onclick = () => { Speech.cancel(); Speech.say(x.dataset.npchear, NPC_HEAR[x.dataset.npchear]); });
}

// ------------------------------------------------------------------ background sounds
// Two levels per sound (normal, and while someone speaks), 0-300%. Saved when a slider is let go;
// Listen plays the loop at that level, and follows the slider while you drag it.
let ambPreview = null;      // { name, key, node }
function stopAmbPreview() {
  if (ambPreview) ambPreview.node.stop();
  ambPreview = null;
  $$("[data-ambplay]").forEach((b) => b.classList.remove("on"));
}

// One card per sound (2026-12-08: a sound for every place, the bell at the Bell Tower)
const AMB_CARDS = [
  ["square", "Town Square", "at the Town Square (also when everyone is back)"],
  ["bakery", "Bakery", "at the Bakery and Ben's door"],
  ["bell_tower", "Bell Tower", "at the Bell Tower (the garden recording; the bell rings on top)"],
  ["bell", "Bell", "rings at the Bell Tower"],
  ["warehouse", "Repair Shop", "at the Repair Shop"],
  ["garden", "Garden", "at the Garden and Nora's door"],
  ["theater", "Theater", "at the Theater and Iris's door"],
  ["music", "Music", "the six songs, one after another, from the opening to the end"],
];
function ambCardsHtml() {
  const grid = $("#ambGrid");
  if (!grid || grid.childElementCount) return;
  const sl = (label, k) => `<div class="slider"><span>${label}</span><input type="range" min="0" max="300" step="5" data-ambk="${k}"><span data-ambv="${k}"></span></div>`;
  grid.innerHTML = AMB_CARDS.map(([name, title, where]) => `
    <div class="ambcard" data-amb="${name}">
      <div class="npchead"><b>${title}</b><span class="small">${where}</span></div>
      ${sl("Volume", "volume")}${name === "music" ? "" : sl("While someone speaks", "under_speech")}
      ${name === "bell" ? `<div class="slider"><span>Rings every</span><input type="range" min="30" max="600" step="5" data-ambk="every" data-unit="s"><span data-ambv="every"></span></div>` : ""}
      <div class="btnrow">${name === "music" ? `<button data-ambplay="volume">▶ Listen</button>` : name === "bell"
        ? `<button data-ambplay="volume">▶ Ring once</button><button data-ambplay="under_speech">▶ Ring (while speaking)</button>`
        : `<button data-ambplay="volume">▶ Listen</button><button data-ambplay="under_speech">▶ Listen (while speaking)</button>`}</div>
    </div>`).join("");
}

// "▶ Listen" for the music: the first song from its start, through its own gain (same shape as loopSound's node)
function musicPreview() {
  const ctx = Speech.ctx || (Speech.audioOut(), Speech.ctx);
  const gain = ctx.createGain(); gain.gain.value = 0; gain.connect(Speech.audioOut());
  let src = null, stopped = false;
  const node = { level: 0, audio: { paused: false, ended: false, onended: null } };
  node.set = (v) => { node.level = v; gain.gain.value = v * AMB_MASTER; };
  node.play = async () => {
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    const buf = await Music._decode(0).catch(() => null);
    if (!buf || stopped) return;
    src = ctx.createBufferSource(); src.buffer = buf; src.connect(gain); src.start();
  };
  node.stop = () => { stopped = true; if (src) { try { src.stop(); } catch (e) {} } try { gain.disconnect(); } catch (e) {} };
  return node;
}

// A preview stops when this page is hidden (another browser tab, or the Game tab: game.js calls stopAmbPreview)
document.addEventListener("visibilitychange", () => { if (document.hidden) stopAmbPreview(); });

function renderAmbience() {
  ambCardsHtml();
  $$(".ambcard").forEach((card) => {
    const name = card.dataset.amb;
    const cur = (CFG.ambience || {})[name] || { volume: 1, under_speech: 0.4, every: 60 };
    card.querySelectorAll("[data-ambk]").forEach((input) => {
      const k = input.dataset.ambk;
      const secs = input.dataset.unit === "s";            // the bell's interval, in seconds (not a level)
      const label = card.querySelector(`[data-ambv="${k}"]`);
      const show = () => { label.textContent = secs ? `${input.value} s` : input.value + "%"; };
      input.value = secs ? (cur[k] || 60) : Math.round(cur[k] * 100);
      show();
      input.oninput = () => {
        show();
        if (!secs && ambPreview && ambPreview.name === name && ambPreview.key === k) ambPreview.node.set(input.value / 100);
      };
      input.onchange = async () => { CFG = await api("/api/botconfig", { ambience: { [name]: { [k]: secs ? Number(input.value) : input.value / 100 } } }); };
    });
    card.querySelectorAll("[data-ambplay]").forEach((btn) => btn.onclick = () => {
      const k = btn.dataset.ambplay;
      const same = ambPreview && ambPreview.name === name && ambPreview.key === k;
      stopAmbPreview();
      if (same) return;                          // a second click stops it
      const node = name === "music" ? musicPreview() : loopSound(name, name !== "bell");     // the bell rings once
      if (name === "bell") node.audio.onended = () => { if (ambPreview && ambPreview.node === node) stopAmbPreview(); };
      node.set(card.querySelector(`[data-ambk="${k}"]`).value / 100);
      node.play();
      ambPreview = { name, key: k, node };
      btn.classList.add("on");
    });
  });
}

// ------------------------------------------------------------------ shake to interrupt
const SHK_FMT = { gyro: (v) => v + "°/s", reversals: (v) => "×" + v, window: (v) => Number(v).toFixed(1) + " s", cooldown: (v) => Number(v).toFixed(1) + " s" };

function renderShake() {
  const s = CFG.shake || {};
  $("#shkOn").checked = s.enabled !== false;
  $("#shkOn").onchange = async () => { CFG = await api("/api/botconfig", { shake: { enabled: $("#shkOn").checked } }); };
  $$("[data-shk]").forEach((input) => {
    const k = input.dataset.shk, label = $(`[data-shkv="${k}"]`);
    input.value = s[k];
    label.textContent = SHK_FMT[k](input.value);
    input.oninput = () => { label.textContent = SHK_FMT[k](input.value); renderShakeLive(); };
    input.onchange = async () => { CFG = await api("/api/botconfig", { shake: { [k]: Number(input.value) } }); };
  });
}

// One bar per bot: how fast it is turning now, against the strength needed; "SHAKE" for 1.5 s after one
function renderShakeLive() {
  if (!CFG || !$("#shkLive")) return;
  const need = Number($('[data-shk="gyro"]').value) || 180, full = Math.max(need * 2, 300);
  const now = Date.now() / 1000;
  $("#shkLive").innerHTML = Object.keys(CFG.bots).map((b) => {
    const dev = Object.keys(HW.bindings || {}).find((d) => HW.bindings[d] === b);
    const bd = (HW.boards || []).find((x) => x.device_id === dev && x.connected);
    const name = esc(CFG.bots[b].meta.en.replace(/^The /, ""));
    if (!bd) return `<div class="shkrow"><span>${name}</span><span class="small">not connected</span><span></span></div>`;
    if (bd.imu_ok === false) return `<div class="shkrow"><span>${name}</span><span class="bad small">motion sensor not found</span><span></span></div>`;
    const m = bd.motion || 0;
    const hit = bd.last_shake && now - bd.last_shake < 1.5;
    return `<div class="shkrow" style="--c:${CFG.bots[b].ring_color}"><span>${name}</span>
      <div class="shkbar"><i style="width:${Math.min(100, m / full * 100)}%"></i><b style="left:${need / full * 100}%"></b></div>
      <span class="${hit ? "shkhit" : "small"}">${hit ? "SHAKE" : Math.round(m) + "°/s"}</span></div>`;
  }).join("");
}

async function loadConvo() {
  const s = await api("/api/state");
  Speech.lang = s.language;
  const name = (x) => x === "narrator" ? "Narrator" : x === "player" ? "You" : (CFG.bots[x] ? CFG.bots[x].meta.en : x);
  $("#convo").innerHTML = s.transcript.map((t) => `<div class="ln" style="--c:${t.speaker in CFG.bots ? CFG.bots[t.speaker].ring_color : "#9497b8"}"><div class="bar"></div><div><div class="who">${esc(name(t.speaker))}</div><div class="txt">${esc(t.text)}</div></div></div>`).join("");
  $("#convo").scrollTop = 1e9;
}

document.addEventListener("mouth", (e) => {
  const m = $(`#mouth_${e.detail.speaker}`);
  if (m) m.style.height = (6 + e.detail.level * 0.25) + "px";
});

(async function init() {
  CFG = await api("/api/botconfig");
  SET = await api("/api/settings");
  $("#llmStatus").textContent = `Claude ${SET.keys.anthropic ? "on" : "off · template lines"} · ElevenLabs ${SET.keys.elevenlabs ? "on" : "off · browser voice"}`;
  renderCols();
  renderConversationControls();
  renderAmbience();
  renderShake();
  renderPlaceLeds();
  connectEvents((ev) => {
    if (ev.type !== "shake") return;
    const who = ev.bot_id && CFG.bots[ev.bot_id] ? CFG.bots[ev.bot_id].meta.en : "Unknown bot";
    $("#shkLast").textContent = `${new Date().toLocaleTimeString()} · ${who} was shaken: ` +
      (ev.acted ? "it woke up." : `nothing happened (${ev.status || "?"}).`);
  });
  await loadHW();
  loadConvo();
  setInterval(() => { if (!document.hidden) loadHW(); }, 300);
  setInterval(loadConvo, 4000);
  $("#btnShared").onclick = () => { $("#sharedText").value = CFG.shared_rules || ""; $("#sharedDefault").textContent = CFG.default_shared_rules.en; $("#sharedModal").classList.remove("hidden"); };
  $("#sharedClose").onclick = () => $("#sharedModal").classList.add("hidden");
  $("#sharedSave").onclick = async () => { CFG = await api("/api/botconfig", { shared_rules: $("#sharedText").value }); $("#sharedModal").classList.add("hidden"); toast("Saved"); };
  $("#btnKeys").onclick = () => {
    $("#keyAState").textContent = SET.keys.anthropic ? "✓ set" : "not set";
    $("#keyEState").textContent = SET.keys.elevenlabs ? "✓ set" : "not set";
    $("#modelInfo").textContent = `Model ${SET.model} · effort ${SET.effort} · TTS ${SET.eleven_model}`;
    $("#keysModal").classList.remove("hidden");
  };
  $("#keysClose").onclick = () => $("#keysModal").classList.add("hidden");
  $("#keysSave").onclick = async () => {
    const r = await api("/api/settings/keys", { anthropic: $("#keyA").value, elevenlabs: $("#keyE").value });
    $("#keyA").value = $("#keyE").value = "";
    SET.keys = r.keys; $("#keysModal").classList.add("hidden"); toast("Saved to .env");
    $("#llmStatus").textContent = `Claude ${SET.keys.anthropic ? "on" : "off"} · ElevenLabs ${SET.keys.elevenlabs ? "on" : "off"}`;
  };
})();
