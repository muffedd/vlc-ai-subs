"use strict";
const $ = (id) => document.getElementById(id);

const LANGS = [
  ["ta", "Tamil"], ["en", "English"], ["hi", "Hindi"], ["te", "Telugu"], ["ml", "Malayalam"],
  ["kn", "Kannada"], ["bn", "Bengali"], ["mr", "Marathi"], ["gu", "Gujarati"], ["pa", "Punjabi"],
  ["ur", "Urdu"], ["si", "Sinhala"], ["ne", "Nepali"], ["ar", "Arabic"], ["zh", "Chinese"],
  ["nl", "Dutch"], ["fr", "French"], ["de", "German"], ["id", "Indonesian"], ["it", "Italian"],
  ["ja", "Japanese"], ["ko", "Korean"], ["ms", "Malay"], ["fa", "Persian"], ["pl", "Polish"],
  ["pt", "Portuguese"], ["ru", "Russian"], ["es", "Spanish"], ["sw", "Swahili"], ["th", "Thai"],
  ["tr", "Turkish"], ["uk", "Ukrainian"], ["vi", "Vietnamese"],
];
const nameOf = (code) => (LANGS.find((l) => l[0] === code) || [code, code])[1];

let video = null;      // { path, name }
let setup = { groq_key: false, ffmpeg: true, local: false };
let timer = null;

function fillSelects() {
  const spoken = $("spoken"), subs = $("subtitles");
  spoken.add(new Option("Detect automatically", "auto"));
  subs.add(new Option("Same as spoken", "same"));
  for (const [code, name] of LANGS) {
    spoken.add(new Option(name, code));
    subs.add(new Option(name, code));
  }
  const saved = JSON.parse(localStorageGet("aisubs") || "{}");
  if (saved.spoken) spoken.value = saved.spoken;
  if (saved.subtitles) subs.value = saved.subtitles;
  if (saved.engine) {
    const r = document.querySelector(`input[name=engine][value=${saved.engine}]`);
    if (r) r.checked = true;
  }
}
function localStorageGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function localStorageSet(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } }

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) throw new Error(data.error || "Something went wrong. Try again.");
  return data;
}

function engine() { return document.querySelector("input[name=engine]:checked").value; }

function updateKeyBox() {
  const online = engine() === "online";
  $("key-box").hidden = !online || setup.groq_key;
  $("key-ok").hidden = !online || !setup.groq_key;
}

function showError(msg) {
  const el = $("form-error");
  el.textContent = msg;
  el.hidden = !msg;
}

function setVideo(v, note = "") {
  video = v;
  $("chosen-name").textContent = v.name;
  $("chosen-note").textContent = note;
  $("chosen").hidden = false;
  $("drop").hidden = true;
  showError("");
}

function clearVideo() {
  video = null;
  $("chosen").hidden = true;
  $("drop").hidden = false;
  $("pick").focus();
}

function sizeText(bytes) {
  if (bytes > 1e9) return (bytes / 1e9).toFixed(1) + " GB";
  return Math.max(1, Math.round(bytes / 1e6)) + " MB";
}

function upload(file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", "/api/upload?name=" + encodeURIComponent(file.name));
    $("upload").hidden = false;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) $("upload-bar").value = Math.round((e.loaded / e.total) * 100);
    };
    xhr.onload = () => {
      $("upload").hidden = true;
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      xhr.status === 200 ? resolve(data) : reject(new Error(data.error || "Could not read that file."));
    };
    xhr.onerror = () => { $("upload").hidden = true; reject(new Error("Could not read that file.")); };
    xhr.send(file);
  });
}

async function takeFile(file) {
  if (!file) return;
  try {
    const data = await upload(file);
    setVideo(data, `${sizeText(file.size)} · Subtitles will be saved in Videos › AI Subtitles`);
  } catch (e) { showError(e.message); }
}

async function pick() {
  try {
    const data = await api("/api/pick", { method: "POST", body: {} });
    if (data.fallback) { $("file").click(); return; }
    if (data.path) setVideo(data, "Subtitles will be saved next to this video");
  } catch (e) { showError(e.message); }
}

function show(id) {
  for (const s of ["form", "work", "done", "failed"]) $(s).hidden = s !== id;
  const el = $(id);
  if (id !== "form") el.focus();
}

async function start(ev) {
  ev.preventDefault();
  showError("");
  if (!video) { showError("Choose a video first (step 1)."); $("pick").focus(); return; }
  if (engine() === "online" && !setup.groq_key) {
    showError("Paste your free Groq key in step 3, then press Save key.");
    $("key").focus(); return;
  }
  if (engine() === "private" && !setup.local) {
    showError("The private option is not set up on this computer yet. Use “Fast, online”, or run setup first.");
    return;
  }
  const body = { path: video.path, spoken: $("spoken").value, subtitles: $("subtitles").value, engine: engine() };
  localStorageSet("aisubs", JSON.stringify({ spoken: body.spoken, subtitles: body.subtitles, engine: body.engine }));
  try {
    await api("/api/run", { method: "POST", body });
  } catch (e) { showError(e.message); return; }
  $("work-file").textContent = video.name;
  $("bar").removeAttribute("value");
  $("status").textContent = "Starting…";
  $("preview").hidden = true;
  $("preview-text").lang = body.subtitles === "same" ? (body.spoken === "auto" ? "" : body.spoken) : body.subtitles;
  show("work");
  timer = setInterval(poll, 1000);
}

function friendly(msg) {
  if (!msg) return "";
  return msg.replace(/^Backend:.*$/, "Getting ready…");
}

async function poll() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  if (s.state === "running") {
    if (s.progress > 0) $("bar").value = Math.round(s.progress * 100);
    const pct = s.progress > 0 ? ` (${Math.round(s.progress * 100)}%)` : "";
    $("status").textContent = (friendly(s.message) || "Working…") + pct;
    if (s.last) { $("preview").hidden = false; $("preview-text").textContent = s.last; }
    return;
  }
  clearInterval(timer);
  if (s.state === "done") {
    const subs = $("subtitles").value;
    const lang = subs === "same" ? "the spoken language" : nameOf(subs);
    $("done-info").textContent = `${s.cues} subtitle lines in ${lang}, saved as “${s.srt_name}”.`;
    show("done");
  } else if (s.state === "cancelled") {
    show("form");
  } else {
    $("failed-msg").textContent = s.error || "Something went wrong.";
    show("failed");
  }
}

function wire() {
  $("pick").addEventListener("click", pick);
  $("change").addEventListener("click", clearVideo);
  $("file").addEventListener("change", (e) => takeFile(e.target.files[0]));
  const drop = $("drop");
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); takeFile(e.dataTransfer.files[0]); });
  document.querySelectorAll("input[name=engine]").forEach((r) => r.addEventListener("change", updateKeyBox));
  $("save-key").addEventListener("click", async () => {
    try {
      await api("/api/key", { method: "POST", body: { key: $("key").value } });
      setup.groq_key = true; $("key").value = ""; updateKeyBox(); showError("");
      $("key-ok").focus?.();
    } catch (e) { showError(e.message); }
  });
  $("change-key").addEventListener("click", () => {
    setup.groq_key = false; updateKeyBox(); $("key").focus();
  });
  $("form").addEventListener("submit", start);
  $("cancel").addEventListener("click", async () => { await api("/api/cancel", { method: "POST", body: {} }); });
  $("open").addEventListener("click", () => api("/api/open-folder", { method: "POST", body: {} }));
  $("again").addEventListener("click", () => { clearVideo(); show("form"); });
  $("retry").addEventListener("click", async () => {
    show("form");
    try { setup = await api("/api/setup"); } catch { /* keep old */ }
    updateKeyBox();
  });
}

(async function init() {
  fillSelects();
  wire();
  try { setup = await api("/api/setup"); } catch { /* server warming up */ }
  updateKeyBox();
  if (!setup.ffmpeg) showError("FFmpeg is missing. Install it once: open PowerShell and type  winget install ffmpeg");
})();
