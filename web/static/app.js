// Clipper web app — AI Clipping flow against the FastAPI backend.
const $ = (s) => document.querySelector(s);

const TOOLS = [
  { icon: "✂️", label: "AI Clipping", active: true },
  { icon: "🔍", label: "Find Moments" },
  { icon: "🎬", label: "AI Video" },
  { icon: "🎞️", label: "Video Editor" },
  { icon: "📝", label: "Video Summary" },
  { icon: "📄", label: "Transcripts" },
  { icon: "💬", label: "AI Subtitles" },
  { icon: "🎚️", label: "Speech Enhancer" },
  { icon: "🖼️", label: "AI Reframe" },
  { icon: "🌅", label: "AI Thumbnail" },
  { icon: "🎥", label: "B-roll" },
  { icon: "🪝", label: "AI Hook" },
];
const CAPTIONS = [
  { id: "karaoke", name: "Karaoke", hi: "#f0e000" },
  { id: "beasty", name: "Beasty", hi: "#00ff00" },
  { id: "pod", name: "Pod P", hi: "#00ffff" },
  { id: "bounce", name: "Bounce", hi: "#f0a000" },
  { id: "fire", name: "Fire", hi: "#ff4500" },
  { id: "pop", name: "Pop-in", hi: "#fff000" },
  { id: "box", name: "Box", hi: "#ffe000" },
  { id: "twoline", name: "Two-line", hi: "#fff000" },
  { id: "emoji", name: "Emoji bold", hi: "#ffd700" },
  { id: "minimal", name: "Minimal", hi: "#ffffff" },
  { id: "hype", name: "Gaming hype", hi: "#ff00ff" },
];
let captionStyle = "karaoke";
let lastInfo = {};
let curJob = null;  // last processed/opened video — what the tool cards act on

// tool grid
const tpl = $("#tool-tpl");
TOOLS.forEach((t) => {
  const node = tpl.content.cloneNode(true);
  const btn = node.querySelector(".tool");
  node.querySelector("span").textContent = t.icon;
  node.querySelector(".label").textContent = t.label;
  if (t.active) { btn.classList.add("border-brand"); btn.querySelector(".label").classList.add("text-brand"); }
  btn.onclick = () => {
    if (t.active) { $("#source").focus(); $("#source").scrollIntoView({ behavior: "smooth", block: "center" }); return; }
    const fn = TOOL_FN[t.label];
    if (fn) fn(); else toast(`${t.label} — coming soon`);
  };
  $("#tools").appendChild(node);
});

// caption swatches
CAPTIONS.forEach((c) => {
  const b = document.createElement("button");
  b.className = "cap px-3 py-2 rounded-lg bg-ink-800 border border-ink-700 flex items-center gap-2 text-xs";
  b.innerHTML = `<span class="w-3 h-3 rounded-full" style="background:${c.hi}"></span>${c.name}`;
  b.onclick = () => {
    captionStyle = c.id;
    document.querySelectorAll(".cap").forEach((x) => x.classList.remove("border-brand", "text-brand"));
    b.classList.add("border-brand", "text-brand");
  };
  if (c.id === captionStyle) b.classList.add("border-brand", "text-brand");
  $("#captions").appendChild(b);
});

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.add("hidden"), 2200);
}
const fmtDur = (s) => s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "--:--";
const fmtEta = (s) => !s ? "" : s > 90 ? `ETA ${Math.round(s / 60)}m` : `ETA ${s}s`;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

$("#opts-toggle").onclick = () => $("#opts").classList.toggle("hidden");
document.querySelectorAll(".src-btn").forEach((b) => b.onclick = () => { $("#source").focus(); toast("Paste the link above, then hit →"); });

// mode toggle (viral vs interval)
$("#o-mode").onchange = () => {
  const interval = $("#o-mode").value === "interval";
  $("#wrap-interval").classList.toggle("hidden", !interval);
  $("#wrap-length").classList.toggle("hidden", interval);
  $("#viral-adv").classList.toggle("hidden", interval);
};

// nav
document.querySelectorAll(".nav-item").forEach((n) => n.onclick = () => {
  const v = n.dataset.view;
  $("#view-home").classList.toggle("hidden", v !== "home");
  $("#view-library").classList.toggle("hidden", v !== "library");
  $("#view-sources").classList.toggle("hidden", v !== "sources");
  $("#view-live").classList.toggle("hidden", v !== "live");
  if (v === "live") loadLive();
  if (v === "library") loadLibrary();
  if (v === "sources") loadSources();
});

// preview metadata
let infoTimer;
$("#source").addEventListener("input", () => {
  clearTimeout(infoTimer);
  const v = $("#source").value.trim();
  if (!/^https?:\/\//i.test(v)) { $("#preview").classList.add("hidden"); lastInfo = {}; return; }
  infoTimer = setTimeout(() => loadInfo(v), 600);
});
async function loadInfo(url) {
  try {
    const r = await fetch(`/api/info?url=${encodeURIComponent(url)}`);
    const d = await r.json();
    if (!d.title) return;
    lastInfo = d;
    $("#pv-thumb").src = d.thumbnail || "";
    $("#pv-title").textContent = d.title;
    $("#pv-up").textContent = d.uploader || "";
    $("#pv-dur").textContent = fmtDur(d.duration);
    $("#preview").classList.remove("hidden");
  } catch {}
}

$("#go").onclick = startClip;
$("#source").addEventListener("keydown", (e) => { if (e.key === "Enter") startClip(); });

async function startClip() {
  const source = $("#source").value.trim();
  if (!source) { toast("Paste a video link first"); return; }

  const interval = $("#o-mode").value === "interval" ? (+$("#o-interval").value || 60) : 0;
  const [min_s, max_s] = $("#o-length").value.split(",").map(Number);
  const from = $("#o-from").value.trim(), to = $("#o-to").value.trim();
  const section = from && to ? `${from}-${to}` : null;

  const body = {
    source,
    interval,
    clips: +$("#o-clips").value || 0,
    min_score: +$("#o-minscore").value || 72,
    model: $("#o-model").value,
    llm_model: $("#o-llm").value.trim() || "llama3.1:8b",
    nvenc: $("#o-nvenc").checked,
    title: $("#o-title").checked,
    min_s, max_s, section,
    prompt: $("#o-prompt").value.trim() || null,
    caption_style: captionStyle,
    aspects: $("#o-aspects").value.split(","),
    reframe: $("#o-reframe").value,
    silence_ms: +$("#o-silence").value || 0,
    remove_fillers: $("#o-fillers").checked,
    vid_title: lastInfo.title || null,
    vid_thumb: lastInfo.thumbnail || null,
    uploader: lastInfo.uploader || null,
    duration: lastInfo.duration || 0,
  };

  $("#go").disabled = true;
  $("#results").classList.add("hidden");
  $("#gallery").innerHTML = "";
  if (!$("#preview").classList.contains("hidden")) $("#pv-overlay").classList.remove("hidden");
  showProgress(interval ? "Starting (interval mode)…" : "Starting…", 2, 0);

  let id;
  try {
    const r = await fetch("/api/clip", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(await r.text());
    id = (await r.json()).id;
  } catch (e) {
    showProgress("Failed to start the job", 0, 0, true);
    $("#go").disabled = false; return;
  }

  let settled = false;
  const done = (status) => { if (settled) return; settled = true; es.close(); finish(id, status); };
  const es = new EventSource(`/api/events/${id}`);
  es.onmessage = (ev) => {
    const d = JSON.parse(ev.data);
    showProgress(d.stage, d.pct, d.eta, d.status === "failed");
    if (d.status === "done" || d.status === "failed") done(d.status);
  };
  // a dropped stream isn't terminal — poll the job before deciding
  es.onerror = async () => {
    if (settled) return;
    try { const j = await (await fetch(`/api/jobs/${id}`)).json(); if (j.status !== "running") done(j.status); }
    catch {}
  };
}

function showProgress(stage, pct, eta = 0, failed = false) {
  $("#progress").classList.remove("hidden");
  $("#stage").textContent = stage;
  $("#pct").textContent = `${pct}%`;
  $("#eta").textContent = failed ? "" : fmtEta(eta);
  $("#bar").style.width = `${pct}%`;
  $("#bar").classList.toggle("bg-red-500", failed);
  $("#bar").classList.toggle("bg-brand", !failed);
  $("#pv-pct").textContent = `${pct}%`;
  $("#pv-eta").textContent = failed ? "failed" : fmtEta(eta);
}

async function finish(id, status) {
  $("#go").disabled = false;
  $("#pv-overlay").classList.add("hidden");
  const r = await fetch(`/api/jobs/${id}`);
  const job = await r.json();
  if (status === "failed" || !job.clips || !job.clips.length) {
    showProgress("No clips produced — check the server log", 100, 0, true);
    return;
  }
  setTimeout(() => $("#progress").classList.add("hidden"), 600);
  curJob = id;
  renderInto($("#gallery"), id, job.clips);
  $("#results").classList.remove("hidden");
  $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
}

function makeCard(g, id, c) {
  const poster = `/clips/${id}/${encodeURIComponent(c.poster)}`;
  const video = `/clips/${id}/${encodeURIComponent(c.file)}`;
  const score = c.score ?? 0;
  const hue = score >= 85 ? "bg-brand text-ink-950" : score >= 70 ? "bg-yellow-400 text-ink-950" : "bg-ink-700 text-gray-200";
  const badge = score > 0 ? `<span class="absolute top-2 left-2 ${hue} text-xs font-bold px-2 py-0.5 rounded-full">★ ${score}</span>` : "";
  const tip = c.hook == null ? "" : `Hook ${c.hook} · Flow ${c.flow} · Value ${c.value} · Trend ${c.trend}${c.score_reason ? " — " + c.score_reason : ""}`;
  const el = document.createElement("div");
  el.title = tip;
  el.className = "card-hover bg-ink-850 border border-ink-800 rounded-xl overflow-hidden";
  el.innerHTML = `
    <div class="relative aspect-[9/16] bg-black cursor-pointer">
      <img src="${poster}" class="w-full h-full object-cover" onerror="this.style.opacity=.2" />
      ${badge}
    </div>
    <div class="p-2.5">
      <p class="text-xs font-semibold leading-snug line-clamp-2">${esc(c.title || "Clip")}</p>
      <div class="mt-2 flex gap-1.5">
        <a href="${video}" download class="flex-1 text-center text-xs bg-ink-800 hover:bg-brand hover:text-ink-950 rounded-md py-1.5">Download</a>
        <button class="ed-btn text-xs bg-ink-800 hover:bg-ink-700 rounded-md py-1.5 px-2">✏️ Edit</button>
      </div>
      ${c.yt_title ? `<div class="mt-1.5 flex gap-1.5">
        <button class="cp-title flex-1 text-xs bg-ink-800 hover:bg-ink-700 rounded-md py-1.5">Copy title</button>
        <button class="cp-desc flex-1 text-xs bg-ink-800 hover:bg-ink-700 rounded-md py-1.5">Copy description</button>
      </div>` : ""}
    </div>`;
  el.querySelector(".relative").onclick = () => openModal(video, c.title || "Clip");
  el.querySelector(".ed-btn").onclick = () => openEditor(id, c, g);
  if (c.yt_title) {
    el.querySelector(".cp-title").onclick = () => copyText(c.yt_title, "Title");
    el.querySelector(".cp-desc").onclick = () => copyText(c.yt_description, "Description");
  }
  return el;
}

function renderInto(g, id, clips) {
  g.innerHTML = "";
  clips.forEach((c) => g.appendChild(makeCard(g, id, c)));
}

// ---- Video Editor ----
let edCtx = { id: null, gallery: null };
(function initEditorCaptions() {
  const sel = $("#ed-cap");
  CAPTIONS.forEach((c) => sel.appendChild(new Option(c.name, c.id)));
})();

function openEditor(id, c, gallery) {
  edCtx = { id, gallery, clip: c };
  curJob = id;
  $("#ed-player").src = `/clips/${id}/${encodeURIComponent(c.file)}`;
  $("#ed-title").value = c.title || "";
  $("#ed-start").value = (c.start ?? 0).toFixed(1);
  $("#ed-end").value = (c.end ?? 0).toFixed(1);
  $("#ed-cap").value = CAPTIONS.some((x) => x.id === c.caption_style) ? c.caption_style : "karaoke";
  $("#ed-nvenc").checked = true;
  $("#ed-status").textContent = "";
  $("#editor").classList.remove("hidden");
}

$("#ed-render").onclick = async () => {
  const start = parseFloat($("#ed-start").value), end = parseFloat($("#ed-end").value);
  if (!(end > start)) { $("#ed-status").textContent = "End must be after start."; return; }
  $("#ed-render").disabled = true;
  $("#ed-status").textContent = "Re-rendering…";
  try {
    const r = await fetch("/api/edit", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: edCtx.id, start, end,
        caption_style: $("#ed-cap").value,
        title: $("#ed-title").value.trim() || null,
        nvenc: $("#ed-nvenc").checked,
      }),
    });
    const d = await r.json();
    if (!r.ok) { $("#ed-status").textContent = d.error || "Render failed"; return; }
    $("#ed-status").textContent = "Done — added a new clip.";
    if (edCtx.gallery) edCtx.gallery.prepend(makeCard(edCtx.gallery, edCtx.id, d));
    $("#ed-player").src = `/clips/${edCtx.id}/${encodeURIComponent(d.file)}`;
  } catch (e) {
    $("#ed-status").textContent = "Render failed.";
  } finally {
    $("#ed-render").disabled = false;
  }
};

// ---- Library ----
async function loadLibrary() {
  $("#lib-clips").classList.add("hidden");
  $("#lib-grid").classList.remove("hidden");
  const g = $("#lib-grid");
  g.innerHTML = `<p class="text-gray-500">Loading…</p>`;
  let items = [];
  try { items = await (await fetch("/api/library")).json(); } catch {}
  if (!items.length) { g.innerHTML = `<p class="text-gray-500">No videos yet — make some clips first.</p>`; return; }
  g.innerHTML = "";
  items.forEach((m) => {
    const el = document.createElement("div");
    el.className = "card-hover bg-ink-850 border border-ink-800 rounded-xl overflow-hidden cursor-pointer";
    const statusBadge = m.status !== "done"
      ? `<span class="absolute top-2 left-2 bg-yellow-500/90 text-ink-950 text-xs px-2 py-0.5 rounded">${esc(m.status)}</span>` : "";
    el.innerHTML = `
      <div class="relative aspect-video bg-ink-800">
        <img src="${esc(m.thumbnail || "")}" class="w-full h-full object-cover" onerror="this.style.opacity=.15" />
        <span class="absolute bottom-2 right-2 bg-black/80 text-xs px-2 py-0.5 rounded">${m.clip_count} clips</span>
        ${statusBadge}
      </div>
      <div class="p-3">
        <p class="font-semibold text-sm line-clamp-2">${esc(m.title)}</p>
        <p class="text-gray-500 text-xs mt-1">${esc(m.uploader || "")} · ${esc(m.mode)}</p>
      </div>`;
    el.onclick = () => openLibJob(m);
    g.appendChild(el);
  });
}
async function openLibJob(m) {
  if (!m.clip_count) { toast(m.status === "done" ? "No clips in this video" : `Still ${m.status}…`); return; }
  curJob = m.id;
  const job = await (await fetch(`/api/jobs/${m.id}`)).json();
  $("#lib-title").textContent = m.title;
  renderInto($("#lib-gallery"), m.id, job.clips || []);
  $("#lib-grid").classList.add("hidden");
  $("#lib-clips").classList.remove("hidden");
}
$("#lib-back").onclick = () => { $("#lib-clips").classList.add("hidden"); $("#lib-grid").classList.remove("hidden"); };

// version + update banner
(async () => {
  try {
    const v = await (await fetch("/api/version")).json();
    const ver = $("#ver");
    ver.textContent = `v${v.current}`;
    if (v.update) {
      ver.title = `Update available: v${v.latest}`;
      ver.classList.remove("bg-brand", "text-ink-950");
      ver.classList.add("bg-yellow-500", "text-ink-950");
      $("#update-text").textContent = `New version v${v.latest} available — you're on v${v.current}`;
      $("#update-banner").classList.remove("hidden");
      $("#update-btn").onclick = () => { fetch("/api/open-release"); toast("Opening the download page…"); };
    } else {
      ver.title = v.latest ? "Up to date" : "Version check unavailable";
    }
  } catch {}
})();

// ---- transcript-backed tools ----
function showPanel(title, bodyHTML, actionsHTML = "") {
  $("#panel-title").textContent = title;
  $("#panel-actions").innerHTML = actionsHTML;
  $("#panel-body").innerHTML = bodyHTML;
  $("#panel").classList.remove("hidden");
}
function needJob() {
  if (!curJob) { toast("Make or open a video first"); return false; }
  return true;
}

async function openTranscript() {
  if (!needJob()) return;
  showPanel("Transcript", `<p class="text-gray-500">Loading…</p>`);
  const r = await fetch(`/api/clip/${curJob}/txt`);
  if (!r.ok) { showPanel("Transcript", `<p class="text-gray-500">No transcript — re-make this video (older job).</p>`); return; }
  const txt = await r.text();
  const actions = `
    <a href="/api/clip/${curJob}/srt" class="px-3 py-1.5 rounded bg-ink-800 hover:bg-brand hover:text-ink-950">Download .srt</a>
    <a href="/api/clip/${curJob}/txt" class="px-3 py-1.5 rounded bg-ink-800 hover:bg-brand hover:text-ink-950">Download .txt</a>`;
  showPanel("Transcript", `<p class="whitespace-pre-wrap">${esc(txt)}</p>`, actions);
}

function dlSubs() {
  if (!needJob()) return;
  window.location = `/api/clip/${curJob}/srt`;
  toast("Downloading subtitles (.srt)…");
}

async function openSummary() {
  if (!needJob()) return;
  showPanel("Video Summary", `<p class="text-gray-500">Summarizing… (a few seconds)</p>`);
  try {
    const d = await (await fetch("/api/summary", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job_id: curJob }) })).json();
    if (!d.summary || !d.summary.length) { showPanel("Video Summary", `<p class="text-gray-500">Couldn't summarize (no transcript or model busy).</p>`); return; }
    showPanel("Video Summary", `<ul class="list-disc pl-5 space-y-2">${d.summary.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>`);
  } catch { showPanel("Video Summary", `<p class="text-gray-500">Summary failed.</p>`); }
}

function openFind() {
  if (!needJob()) return;
  showPanel("Find Moments",
    `<input id="find-q" placeholder="Search what was said… (e.g. money, lie, job)" class="w-full bg-ink-800 rounded px-3 py-2 outline-none mb-3" />
     <div id="find-res" class="space-y-2"></div>`);
  const run = async () => {
    const q = $("#find-q").value.trim();
    if (!q) { $("#find-res").innerHTML = ""; return; }
    const d = await (await fetch("/api/find", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job_id: curJob, query: q }) })).json();
    const res = d.results || [];
    $("#find-res").innerHTML = res.length
      ? res.map((m) => `<button class="find-hit block w-full text-left bg-ink-850 hover:bg-ink-800 rounded p-2" data-s="${+m.start}" data-e="${+m.end}"><span class="text-brand text-xs">${fmtDur(Math.round(m.start))}</span> ${esc(m.text)}</button>`).join("")
      : `<p class="text-gray-500">No matches.</p>`;
    document.querySelectorAll(".find-hit").forEach((b) => b.onclick = () => {
      $("#panel").classList.add("hidden");
      openEditor(curJob, { file: "", start: +b.dataset.s, end: Math.min(+b.dataset.s + 30, +b.dataset.e + 25), title: "" }, $("#gallery"));
    });
  };
  $("#find-q").oninput = run;
  $("#find-q").focus();
}

const TOOL_FN = {
  "Transcripts": openTranscript,
  "AI Subtitles": dlSubs,
  "Video Summary": openSummary,
  "Find Moments": openFind,
  "AI Hook": () => toast("Open a clip → ✏️ Edit → ✨ Hook to regenerate the title"),
  "Video Editor": () => {
    const has = $("#gallery").children.length;
    toast(has ? "Hit ✏️ Edit on any clip below" : "Make clips first, then Edit any of them");
    if (has) $("#results").scrollIntoView({ behavior: "smooth" });
  },
};

// editor: regenerate hook title
$("#ed-hook").onclick = async () => {
  $("#ed-status").textContent = "Generating hook…";
  try {
    const d = await (await fetch("/api/hook", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: edCtx.id, start: parseFloat($("#ed-start").value) || 0, end: parseFloat($("#ed-end").value) || 0 }) })).json();
    if (d.title) { $("#ed-title").value = d.title; $("#ed-status").textContent = "New hook ready — Re-render to apply."; }
    else $("#ed-status").textContent = "Couldn't generate a hook.";
  } catch { $("#ed-status").textContent = "Hook failed."; }
};

function openModal(video, title) {
  $("#player").src = video;
  $("#m-title").textContent = title;
  $("#m-dl").href = video;
  $("#modal").classList.remove("hidden");
  $("#player").play().catch(() => {});
}

// ---- YouTube Shorts: sources / batch queue / tracker ----
const jsonHdr = { "Content-Type": "application/json" };
function copyText(text, what) {
  const done = () => toast(`${what} copied`);
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
  } else fallbackCopy(text, done);
}
function fallbackCopy(text, done) {
  const ta = document.createElement("textarea");
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand("copy"); done(); } catch { toast("Copy failed"); }
  ta.remove();
}

CAPTIONS.forEach((c) => $("#sf-cap").appendChild(new Option(c.name, c.id)));
let srcEditing = null;  // profile being edited (null = new)
let srcPoll = null;

function fillForm(p) {
  p = p || { name: "", channel_url: "", links: [], credit_template: "Clip from {name}, full video: {link}", hashtags: [],
    description_template: "{title}\n\n{credit}\n\n{hashtags}", min_s: 15, max_s: 59, min_score: 72, caption_style: "karaoke",
    prompt: "", notes: "", policy: "" };
  srcEditing = p.slug ? p : null;
  $("#sf-heading").textContent = p.slug ? `Edit ${p.name}` : "New source";
  $("#sf-name").value = p.name; $("#sf-channel").value = p.channel_url;
  $("#sf-links").value = p.links.join("\n"); $("#sf-credit").value = p.credit_template;
  $("#sf-tags").value = p.hashtags.map((t) => "#" + t).join(" ");
  $("#sf-desc").value = p.description_template;
  $("#sf-min").value = p.min_s; $("#sf-max").value = p.max_s; $("#sf-score").value = p.min_score;
  $("#sf-cap").value = p.caption_style; $("#sf-prompt").value = p.prompt;
  $("#sf-policy").value = p.policy; $("#sf-notes").value = p.notes;
  $("#sf-errors").textContent = "";
  $("#src-form").classList.remove("hidden");
  $("#src-form").scrollIntoView({ behavior: "smooth", block: "start" });
}

$("#src-new").onclick = () => fillForm(null);
$("#sf-cancel").onclick = () => $("#src-form").classList.add("hidden");
$("#sf-save").onclick = async () => {
  const body = {
    name: $("#sf-name").value, channel_url: $("#sf-channel").value.trim(),
    links: $("#sf-links").value.split("\n"), credit_template: $("#sf-credit").value,
    hashtags: $("#sf-tags").value, description_template: $("#sf-desc").value,
    min_s: $("#sf-min").value, max_s: $("#sf-max").value, min_score: $("#sf-score").value,
    caption_style: $("#sf-cap").value, prompt: $("#sf-prompt").value,
    policy: $("#sf-policy").value, notes: $("#sf-notes").value,
    time_spent_min: srcEditing ? srcEditing.time_spent_min : 0,
  };
  const url = srcEditing ? `/api/sources/${srcEditing.slug}` : "/api/sources";
  const r = await fetch(url, { method: srcEditing ? "PUT" : "POST", headers: jsonHdr, body: JSON.stringify(body) });
  const d = await r.json();
  if (!r.ok) { $("#sf-errors").textContent = (d.errors || ["Could not save"]).join("\n"); return; }
  $("#src-form").classList.add("hidden");
  toast("Source saved");
  loadSources();
};

async function loadSources() {
  const g = $("#src-list");
  let items = [];
  try { items = await (await fetch("/api/sources")).json(); } catch {}
  if (!items.length) { g.innerHTML = `<p class="text-gray-500">No sources yet. Click "New source".</p>`; }
  else {
    g.innerHTML = "";
    items.forEach((p) => {
      const el = document.createElement("div");
      el.className = "bg-ink-850 border border-ink-800 rounded-xl p-4";
      el.innerHTML = `
        <p class="font-semibold">${esc(p.name)}</p>
        <p class="text-gray-500 text-xs mt-1">${p.links.length} link${p.links.length === 1 ? "" : "s"} · ${p.min_s}-${p.max_s}s · score ${p.min_score}+</p>
        <p class="text-gray-500 text-xs mt-1 line-clamp-2">${p.policy ? esc(p.policy) : "No permission/policy noted"}</p>
        <div class="mt-3 flex gap-1.5 flex-wrap text-xs">
          <button class="run px-3 py-1.5 rounded-md bg-brand text-ink-950 font-semibold">▶ Run source</button>
          <button class="clips px-3 py-1.5 rounded-md bg-ink-800 hover:bg-ink-700">Clips</button>
          <button class="edit px-3 py-1.5 rounded-md bg-ink-800 hover:bg-ink-700">Edit</button>
          <button class="del px-3 py-1.5 rounded-md bg-ink-800 hover:bg-red-600">Delete</button>
        </div>`;
      el.querySelector(".run").onclick = () => runSource(p);
      el.querySelector(".clips").onclick = () => showSourceClips(p);
      el.querySelector(".edit").onclick = () => fillForm(p);
      el.querySelector(".del").onclick = async () => {
        if (!confirm(`Delete source "${p.name}"? Clips and tracker rows are kept.`)) return;
        await fetch(`/api/sources/${p.slug}`, { method: "DELETE" });
        loadSources(); loadTracker();
      };
      g.appendChild(el);
    });
  }
  loadTracker();
}

async function runSource(p) {
  const r = await fetch(`/api/sources/${p.slug}/run`, { method: "POST" });
  const d = await r.json();
  if (!r.ok) { toast((d.errors || ["Could not start"])[0]); return; }
  $("#sb-title").textContent = `Running ${p.name}`;
  $("#src-batch").classList.remove("hidden");
  clearInterval(srcPoll);
  const tick = async () => {
    let b;
    try { b = await (await fetch(`/api/batches/${d.id}`)).json(); } catch { return; }
    const icon = { queued: "⏳", running: "⚙️", done: "✅", failed: "❌" };
    $("#sb-items").innerHTML = b.items.map((it, i) => `
      <div class="bg-ink-800 rounded-lg p-3">
        <div class="flex items-center gap-2"><span>${icon[it.status] || ""}</span>
          <span class="truncate flex-1">${i + 1}. ${esc(it.url)}</span>
          <span class="text-gray-400 text-xs">${esc(it.status)}${it.status === "done" ? ` · ${it.clips} clips` : ""}</span></div>
        <div class="h-1.5 bg-ink-700 rounded-full mt-2 overflow-hidden"><div class="h-full ${it.status === "failed" ? "bg-red-500" : "bg-brand"}" style="width:${+it.pct || 0}%"></div></div>
        <p class="text-xs text-gray-500 mt-1">${esc(it.error || it.stage || "")}</p>
      </div>`).join("");
    if (b.status === "done") {
      clearInterval(srcPoll);
      const failed = b.items.filter((x) => x.status === "failed").length;
      $("#sb-title").textContent = `Finished ${p.name}: ${b.items.length - failed} done, ${failed} failed`;
      loadTracker();
    }
  };
  srcPoll = setInterval(tick, 1500); tick();
}

async function showSourceClips(p) {
  $("#sc-title").textContent = `${p.name}: clips`;
  const g = $("#sc-gallery"); g.innerHTML = "";
  let jobs = [];
  try { jobs = await (await fetch(`/api/sources/${p.slug}/jobs`)).json(); } catch {}
  for (const m of jobs) {
    if (!m.clip_count) continue;
    const job = await (await fetch(`/api/jobs/${m.id}`)).json();
    (job.clips || []).forEach((c) => g.appendChild(makeCard(g, m.id, c)));
  }
  if (!g.children.length) g.innerHTML = `<p class="text-gray-500">No clips yet. Run the source first.</p>`;
  $("#src-clips").classList.remove("hidden");
  $("#src-clips").scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---- tracker ----
let trData = { rows: [], stats: { per_source: {}, best: [] } };
$("#tr-sort").onchange = renderTracker;
async function loadTracker() {
  try { trData = await (await fetch("/api/tracker")).json(); } catch { return; }
  renderTracker();
}
function renderTracker() {
  const per = trData.stats.per_source;
  $("#tr-totals").innerHTML = Object.entries(per).map(([slug, s]) => `
    <div class="bg-ink-850 border border-ink-800 rounded-xl p-4 text-sm">
      <p class="font-semibold">${esc(s.name)}</p>
      <p class="text-gray-400 text-xs mt-1">${s.clips} clips · ${s.posted} posted · ${s.views} views · ${s.likes} likes · +${s.subs} subs</p>
      <p class="text-xs mt-1"><span class="text-brand font-semibold">${s.avg_views}</span> avg views / Short ·
        <span class="text-brand font-semibold">${s.views_per_hour ?? "n/a"}</span> views / hour</p>
      <label class="text-xs text-gray-400 mt-2 flex items-center gap-2">Time spent (min)
        <input type="number" min="0" value="${+s.time_spent_min || 0}" data-slug="${esc(slug)}" class="tm w-24 bg-ink-800 rounded px-2 py-1 outline-none" /></label>
    </div>`).join("") || `<p class="text-gray-500 text-sm">No tracked clips yet.</p>`;
  document.querySelectorAll(".tm").forEach((i) => i.onchange = async () => {
    const r = await fetch(`/api/sources/${i.dataset.slug}/time`, { method: "PUT", headers: jsonHdr, body: JSON.stringify({ minutes: i.value }) });
    if (!r.ok) toast("Invalid time"); else { toast("Saved"); loadTracker(); }
  });
  const rows = trData.rows.slice();
  if ($("#tr-sort").value === "views") rows.sort((a, b) => (+b.views || 0) - (+a.views || 0));
  $("#tr-body").innerHTML = "";
  rows.forEach((r) => {
    const tr = document.createElement("tr");
    tr.className = "border-t border-ink-800";
    const inp = (f, w, type = "text") => `<input data-f="${f}" type="${type}" value="${esc(r[f])}" class="bg-ink-800 rounded px-2 py-1 outline-none ${w}" />`;
    tr.innerHTML = `
      <td class="p-2 max-w-[10rem] truncate" title="${esc(r.clip_file)}">${esc(r.clip_file)}</td>
      <td class="p-2">${esc((per[r.source] || {}).name || r.source)}</td>
      <td class="p-2">${inp("posted_url", "w-44")}</td><td class="p-2">${inp("posted_date", "w-28", "date")}</td>
      <td class="p-2">${inp("views", "w-20", "number")}</td><td class="p-2">${inp("likes", "w-16", "number")}</td>
      <td class="p-2">${inp("subs_gained", "w-16", "number")}</td>
      <td class="p-2"><button class="save px-2 py-1 rounded bg-ink-800 hover:bg-brand hover:text-ink-950">Save</button></td>`;
    tr.querySelector(".save").onclick = async () => {
      const body = { clip_file: r.clip_file, source: r.source };
      tr.querySelectorAll("input").forEach((i) => body[i.dataset.f] = i.value);
      const res = await fetch("/api/tracker/row", { method: "PUT", headers: jsonHdr, body: JSON.stringify(body) });
      const d = await res.json();
      if (!res.ok) { toast((d.errors || ["Could not save"])[0]); return; }
      toast("Saved"); loadTracker();
    };
    $("#tr-body").appendChild(tr);
  });
}
