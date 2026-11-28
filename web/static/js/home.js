import { h, api, icon, clear, toast, fmtDur, thumbEl, capPicker, capSample, CAPS, seg, switchEl, aspectIcon, store, LLMS, skeletons, fmtDate } from "./core.js";

const LENGTHS = [["20,90", "Auto, up to 90 s"], ["10,30", "Under 30 s"], ["30,60", "30 to 60 s"], ["60,90", "60 to 90 s"], ["90,180", "90 s to 3 min"], ["180,600", "Over 3 min"]];

export async function render(page) {
  const timers = [];
  let opts = { aspects: ["9:16"], reframe: "auto", caption_style: "karaoke", position: "bottom", silence_ms: 0, remove_fillers: false };
  let optionList = ["karaoke"];
  try {
    const [s, o] = await Promise.all([api("/api/settings"), api("/api/options")]);
    opts = { ...opts, ...s.defaults };
    optionList = o.caption_templates;
  } catch { /* defaults above are fine; the start call reports any server problem */ }
  const st = { length: "20,90", mode: "viral", interval: 60, model: "base", minScore: 72, maxClips: 0, from: "", to: "", nvenc: true, hook: true, prompt: "", llm: store.get("llm", LLMS[0].id) };
  let info = {};

  // ---- source box ----
  const input = h("input", { class: "input", placeholder: "Paste a video link or a file path", "aria-label": "Video link or file path", autocomplete: "off", spellcheck: "false" });
  const startBtn = h("button", { class: "btn primary lg", disabled: true }, icon("scissors"), "Start clipping");
  const pickBtn = h("button", { class: "btn lg hidden", onclick: pick }, icon("upload"), "Choose file");
  const previewHost = h("div");
  const drop = h("div", { class: "drop", "aria-label": "Video source" },
    h("div", { class: "source-row" }, input, pickBtn, startBtn),
    h("div", { class: "source-hint" }, h("span", null, "YouTube, Twitch and Kick links"), h("span", null, "Local files: drop one here or paste its full path")),
    previewHost);
  const syncReady = () => { startBtn.disabled = !input.value.trim(); };
  function pickReady() { if (window.pywebview && window.pywebview.api && window.pywebview.api.pick_file) pickBtn.classList.remove("hidden"); }
  pickReady(); window.addEventListener("pywebviewready", pickReady);
  async function pick() {
    try { const p = await window.pywebview.api.pick_file("video"); if (p) { input.value = p; onInput(); } } catch { toast("Could not open the file dialog", "error"); }
  }
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => {
    const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    const text = e.dataTransfer && e.dataTransfer.getData("text");
    if (f) {
      if (f.pywebviewFullPath) { input.value = f.pywebviewFullPath; onInput(); }
      else { input.value = ""; syncReady(); toast(`The window did not share the path of ${f.name}. Paste its full path instead.`, "error"); }
    } else if (text) { input.value = text.trim(); onInput(); }
  });
  let infoTimer, infoSeq = 0;
  function onInput() {
    syncReady();
    clearTimeout(infoTimer);
    const v = input.value.trim();
    info = {};
    if (!v) { clear(previewHost); return; }
    infoTimer = setTimeout(async () => {
      const seq = ++infoSeq;
      const isUrl = /^https?:\/\//i.test(v);
      clear(previewHost).append(previewCard({ loading: true }));
      try {
        const d = await api(`/api/info?url=${encodeURIComponent(v)}`);
        if (seq !== infoSeq) return;
        info = d;
        clear(previewHost).append(d.title ? previewCard(d) : h("p", { class: "hint" }, isUrl ? "No preview available. You can still start clipping." : ""));
      } catch { if (seq === infoSeq) clear(previewHost); }
    }, 500);
  }
  input.addEventListener("input", onInput);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") start(); });
  startBtn.addEventListener("click", start);
  function previewCard(d) {
    if (d.loading) return h("div", { class: "preview-card" }, h("div", { class: "thumb skel" }), h("div", { class: "stack", style: { gap: "8px" } }, h("div", { class: "skel", style: { height: "16px" } }, ""), h("div", { class: "skel", style: { height: "12px", width: "40%" } })));
    return h("div", { class: "preview-card" }, thumbEl(d.thumbnail, "film", d.duration),
      h("div", { class: "stack", style: { gap: "4px" } }, h("h3", null, d.title), d.uploader ? h("p", { class: "muted" }, d.uploader) : null,
        d.duration ? h("p", { class: "faint mono" }, fmtDur(d.duration)) : null));
  }

  async function start() {
    const source = input.value.trim();
    if (!source) return;
    const [min_s, max_s] = st.length.split(",").map(Number);
    const body = {
      source, interval: st.mode === "interval" ? st.interval : 0, clips: st.maxClips, min_score: st.minScore,
      model: st.model, llm_model: st.llm, nvenc: st.nvenc, title: st.hook, min_s, max_s,
      section: st.from && st.to ? `${st.from}-${st.to}` : null, prompt: st.prompt.trim() || null,
      caption_style: opts.caption_style, aspects: opts.aspects, reframe: opts.reframe, style: { position: opts.position },
      silence_ms: opts.silence_ms, remove_fillers: opts.remove_fillers,
      vid_title: info.title || null, vid_thumb: info.thumbnail || null, uploader: info.uploader || null, duration: info.duration || 0,
    };
    startBtn.setAttribute("aria-busy", "true");
    try {
      const { id } = await api("/api/clip", { method: "POST", body });
      location.hash = `#/project/${id}`;
    } catch (e) { toast(e.message, "error"); startBtn.removeAttribute("aria-busy"); }
  }

  const promptField = h("label", { class: "field" }, h("span", null, "Steering prompt (optional)"),
    h("input", { class: "input", placeholder: "For example: funniest moments, arguments, money tips", maxlength: 300, oninput: (e) => (st.prompt = e.target.value) }));

  // ---- options ----
  const prev = h("div", { class: "cap-preview", "aria-hidden": "true" });
  let hi = 0;
  const line = h("div", { class: `line ${opts.position}` });
  prev.append(line);
  const words = ["Watch", "what", "happens", "next"];
  const drawPrev = () => {
    clear(line).append(capSample(opts.caption_style, words, hi % words.length));
    line.className = `line ${opts.position}`;
  };
  drawPrev();
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) timers.push(setInterval(() => { hi++; drawPrev(); }, 700));

  const aspectChecks = [];
  ["9:16", "1:1", "16:9"].forEach((a) => aspectChecks.push([a, null]));
  const aspectEls = ["9:16", "1:1", "16:9"].map((a) => {
    const i = h("input", { type: "checkbox", checked: opts.aspects.includes(a) });
    aspectChecks.find((x) => x[0] === a)[1] = i;
    i.addEventListener("change", () => {
      const on = aspectChecks.filter(([, el]) => el.checked).map(([x]) => x);
      if (!on.length) { i.checked = true; return; }
      opts.aspects = on;
    });
    return h("label", { class: "check-pill" }, i, h("span", null, aspectIcon(a), a));
  });

  const silence = h("input", { type: "range", min: 0, max: 2000, step: 100, value: opts.silence_ms, "aria-label": "Cut pauses longer than" });
  const silenceVal = h("span", { class: "mono muted" }, "");
  const showSil = () => { silenceVal.textContent = +silence.value ? `${silence.value} ms` : "Off"; };
  silence.addEventListener("input", () => { opts.silence_ms = +silence.value; showSil(); });
  showSil();

  const mode = seg([["viral", "Best moments"], ["interval", "Fixed length"]], st.mode, (v) => { st.mode = v; syncMode(); }, "Mode");
  const lenSel = h("select", { class: "select", "aria-label": "Clip length", onchange: (e) => (st.length = e.target.value) }, LENGTHS.map(([v, l]) => h("option", { value: v }, l)));
  const intIn = h("input", { class: "input", type: "number", min: 15, max: 600, value: st.interval, "aria-label": "Interval in seconds", onchange: (e) => (st.interval = +e.target.value || 60) });
  const lenField = h("label", { class: "field" }, h("span", null, "Clip length"), lenSel);
  const intField = h("label", { class: "field hidden" }, h("span", null, "Seconds per clip"), intIn);
  function syncMode() { lenField.classList.toggle("hidden", st.mode === "interval"); intField.classList.toggle("hidden", st.mode !== "interval"); }

  const num = (label, key, min, max, hint) => h("label", { class: "field" }, h("span", null, label),
    h("input", { class: "input", type: "number", min, max, value: st[key], onchange: (e) => (st[key] = +e.target.value || 0) }), hint ? h("small", null, hint) : null);

  const modelSel = h("select", { class: "select", onchange: (e) => (st.model = e.target.value) }, ["tiny", "base", "small", "medium"].map((m) => h("option", { value: m }, m)));
  modelSel.value = st.model;
  const llmSel = h("select", { class: "select", onchange: (e) => { st.llm = e.target.value; store.set("llm", st.llm); } }, LLMS.map((m) => h("option", { value: m.id }, m.name)));
  llmSel.value = st.llm;

  const optsPanel = h("div", { class: "panel opts" },
    h("div", null, h("h2", null, "Clip settings"), h("p", { class: "sub" }, "Saved defaults come from Settings")),
    h("div", { class: "opt-group" }, mode, h("div", { class: "grid cols-2" }, lenField, intField,
      h("div", { class: "field" }, h("span", null, "Reframe"), seg([["auto", "Face track"], ["center", "Center"], ["split", "Split"]], opts.reframe, (v) => (opts.reframe = v), "Reframe")))),
    h("div", { class: "field" }, h("span", null, "Output sizes"), h("div", { class: "checks" }, aspectEls)),
    h("div", { class: "opt-group" }, h("span", { class: "label" }, "Caption template"),
      h("div", { class: "grid", style: { gridTemplateColumns: "minmax(0,1fr) 168px", alignItems: "start" } },
        capPicker(optionList, opts.caption_style, (v) => { opts.caption_style = v; drawPrev(); }), prev),
      h("div", { class: "row between wrap" }, h("span", { class: "muted" }, "Caption position"),
        seg([["top", "Top"], ["middle", "Middle"], ["bottom", "Bottom"]], opts.position, (v) => { opts.position = v; drawPrev(); }, "Caption position"))),
    h("div", { class: "opt-group" },
      h("div", { class: "row between" }, h("span", { class: "label" }, "Cut pauses longer than"), silenceVal), silence,
      switchEl("Remove filler words (um, uh)", opts.remove_fillers, (v) => (opts.remove_fillers = v)).el),
    h("details", { class: "adv" }, h("summary", null, icon("right"), "More options"),
      h("div", { class: "adv-body" },
        h("div", { class: "grid cols-2" }, num("Minimum score", "minScore", 0, 100), num("Maximum clips", "maxClips", 0, 40, "0 keeps every moment above the score")),
        h("div", { class: "grid cols-2" }, h("label", { class: "field" }, h("span", null, "Process from (mm:ss)"), h("input", { class: "input", placeholder: "00:00", oninput: (e) => (st.from = e.target.value.trim()) })),
          h("label", { class: "field" }, h("span", null, "to"), h("input", { class: "input", placeholder: "20:00", oninput: (e) => (st.to = e.target.value.trim()) }))),
        h("div", { class: "grid cols-2" }, h("label", { class: "field" }, h("span", null, "Transcription model"), modelSel), h("label", { class: "field" }, h("span", null, "Language model"), llmSel)),
        h("div", { class: "row wrap", style: { gap: "24px" } }, switchEl("GPU encode", st.nvenc, (v) => (st.nvenc = v)).el, switchEl("Hook title on clips", st.hook, (v) => (st.hook = v)).el))));

  // ---- recent ----
  const recentHost = h("div", { class: "pgrid", style: { gridTemplateColumns: "repeat(auto-fill, minmax(200px, 1fr))" } }, skeletons(3, "skel", { height: "150px" }));
  const recent = h("section", null, h("div", { class: "section-title" }, h("span", null, "Recent projects"), h("a", { class: "btn ghost sm", href: "#/projects" }, "View all", icon("right"))), recentHost);
  api("/api/projects").then((items) => {
    clear(recentHost);
    if (!items.length) { recentHost.replaceWith(h("p", { class: "muted" }, "Nothing yet. Your finished projects show up here.")); return; }
    items.slice(0, 6).forEach((p) => recentHost.append(h("a", { class: "pcard", href: `#/project/${encodeURIComponent(p.id)}` },
      thumbEl(p.thumbnail, "film"), h("div", { class: "body" }, h("h3", null, p.title),
        h("div", { class: "meta" }, h("span", null, p.status === "done" ? `${p.clip_count} clips` : p.status), h("span", null, fmtDate(p.created)))))));
  }).catch(() => { clear(recentHost).append(h("p", { class: "muted" }, "Could not load recent projects")); });

  page.append(
    h("div", { style: { marginBottom: "24px" } }, h("h1", { class: "hero-title" }, "Turn a long video into short clips"),
      h("p", { class: "hero-sub" }, "Paste a link or drop a file. Clips are found, scored and captioned on this computer, and nothing is uploaded.")),
    h("div", { class: "home" }, h("div", { class: "stack-lg" }, drop, h("div", { class: "panel" }, promptField), recent), optsPanel));
  input.focus();
  return { destroy() { timers.forEach(clearInterval); clearTimeout(infoTimer); window.removeEventListener("pywebviewready", pickReady); } };
}
