// MP3 encoder for the session recording, off the page's main thread so the game never stutters.
// In:  {cmd: "init", rate, kbps}  ·  {cmd: "pcm", left: Float32Array, right: Float32Array}  ·  {cmd: "flush"}
// Out: {mp3: Uint8Array} chunks, then {done: true} after a flush.
importScripts("/web/vendor/lame.min.js");   // lamejs 1.2.1 (LGPL), vendored

let enc = null;

function toInt16(f) {
  const out = new Int16Array(f.length);
  for (let i = 0; i < f.length; i++) {
    const x = Math.max(-1, Math.min(1, f[i]));
    out[i] = x < 0 ? x * 0x8000 : x * 0x7fff;
  }
  return out;
}

function send(buf) {
  if (buf && buf.length) {
    const copy = new Uint8Array(buf.length);
    copy.set(new Uint8Array(buf.buffer, buf.byteOffset, buf.length));
    postMessage({ mp3: copy }, [copy.buffer]);
  }
}

onmessage = (e) => {
  const m = e.data;
  if (m.cmd === "init") {
    enc = new lamejs.Mp3Encoder(2, m.rate, m.kbps || 192);
  } else if (m.cmd === "pcm" && enc) {
    const l = toInt16(m.left), r = toInt16(m.right);
    // lamejs wants blocks of 1152 samples per channel
    for (let i = 0; i < l.length; i += 1152) send(enc.encodeBuffer(l.subarray(i, i + 1152), r.subarray(i, i + 1152)));
  } else if (m.cmd === "flush" && enc) {
    send(enc.flush());
    enc = null;
    postMessage({ done: true });
  }
};
