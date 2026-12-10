import { h, api, icon, clear, toast, fmtTime, fmtDur, clipUrl, capBlock, seg, switchEl, aspectIcon, menu, errorState, skeletons, copyText } from "./core.js";
import { livePreview } from "./preview.js";
import { timeline } from "./timeline.js";
import { clipFamilies, scoreBars, ytText } from "./project.js";

const PAD = 20; // seconds of context shown around the clip so the trim can be widened
const r2 = (t) => Math.round(t * 100) / 100;

export async function render(page, pid, fname) {
  const P = encodeURIComponent(pid);
  page.append(h("div", { class: "ed" }, h("div", { class: "skel", style: { aspectRatio: "9/16", borderRadius: "12px" } }), h("div", { class: "stack" }, ...skeletons(3, "skel", { height: "160px", borderRadius: "12px" }))));
  let entry, project, tr = null, options;
  try {
    [entry, project, options] = await Promise.all([api(`/api/clips/${P}/${encodeURIComponent(fname)}`), api(`/api/projects/${P}`), api("/api/options")]);
  } catch (e) { clear(page).append(h("a", { class: "back", href: `#/project/${P}` }, icon("left"), "Project"), errorState(e.message, () => render(clear(page), pid, fname))); return; }
  try { tr = await api(`/api/clip/${P}/transcript?clip=${encodeURIComponent(fname)}`); } catch { tr = null; }

  const spec = entry.spec || {};
  const voiceOk = !options || options.voice_available !== false;
  const cleanups = [];
  const dur = (tr && tr.duration) || 0;
  let srcOk = false, lp = null;
  const cur = {
    start: +(spec.start ?? entry.start), end: +(spec.end ?? entry.end),
    title: entry.title || "", showTitle: spec.show_title !== false,
    caption: spec.caption_style || entry.caption_style || "karaoke",
    aspects: spec.aspects || Object.keys(entry.files || { "9:16": entry.file }),
    reframe: spec.reframe || entry.reframe_used || "auto",
    cam: spec.cam_box || null, game: spec.game_box || null,
    path: (spec.crop_path || []).map((p) => ({ t: +p.t, x: +p.x, y: +p.y, zoom: +p.zoom })),
    position: (spec.style && spec.style.position) || "bottom", size: (spec.style && spec.style.size) || 1,
    silence: spec.silence_ms || 0, fillers: !!spec.remove_fillers,
    edits: spec.edits || [], // zoom/sfx, source seconds
    showStats: spec.show_stats !== false, showVerdict: spec.show_verdict !== false, showVoice: spec.show_voice !== false,
  };
  const renderedCuts = (spec.cuts || []).map((c) => [+c[0], +c[1]]);
  const renderedStart = cur.start, renderedEnd = cur.end;

  // ---- words ----
  const saved = new Map((spec.words || []).map((w) => [r2(w.start), w.word]));
  const lo = Math.max(0, cur.start - PAD), hi = Math.min(dur || cur.end + PAD, cur.end + PAD);
  const words = ((tr && tr.words) || []).filter((w) => w.end > lo && w.start < hi).map((w) => ({ ...w, text: saved.get(r2(w.start)) ?? w.word, loaded: saved.get(r2(w.start)) ?? w.word,
    cut: renderedCuts.some(([a, b]) => w.start >= a - 0.02 && w.end <= b + 0.02) }));
  if (!words.length && !tr) words.push(...(spec.words || []).map((w) => ({ ...w, text: w.word, loaded: w.word, cut: false }))); // live clips: captions only
  const extraCuts = renderedCuts.filter(([a, b]) => !words.some((w) => w.start >= a - 0.02 && w.end <= b + 0.02));

  // ---- player ----
  const files = entry.files || { "9:16": entry.file };
  let shown = Object.keys(files).includes("9:16") ? "9:16" : Object.keys(files)[0];
  const video = h("video", { controls: true, playsinline: true, preload: "metadata", poster: clipUrl(pid, (entry.posters || {})[shown] || entry.poster || "x.jpg"), "aria-label": "Clip preview" });
  const playerBox = h("div", { class: "player" }, video);
  const setShown = (a) => { shown = a; video.src = clipUrl(pid, files[a]); playerBox.classList.toggle("p9", a === "9:16"); video.load(); };
  const tcLeft = h("span", null, "0:00.0"), tcRight = h("span", null, "");
  video.addEventListener("loadedmetadata", () => { tcRight.textContent = fmtTime(video.duration, true); });
  const keep = () => { // source ranges that survive in the rendered file
    const out = []; let c = renderedStart;
    renderedCuts.slice().sort((x, y) => x[0] - y[0]).forEach(([a, b]) => { if (a > c) out.push([c, Math.min(a, renderedEnd)]); c = Math.max(c, b); });
    if (c < renderedEnd) out.push([c, renderedEnd]);
    return out;
  };
  const toSource = (t) => { let acc = 0; for (const [a, b] of keep()) { if (t <= acc + (b - a)) return a + (t - acc); acc += b - a; } return renderedEnd; };
  const toClip = (s) => { let acc = 0; for (const [a, b] of keep()) { if (s >= a && s <= b) return acc + (s - a); acc += b - a; } return null; };
  video.addEventListener("timeupdate", () => {
    tcLeft.textContent = fmtTime(video.currentTime, true);
    const s = toSource(video.currentTime);
    trimUI.head(s);
    let idx = -1;
    for (let i = 0; i < wEls.length; i++) { if (words[i].start <= s && words[i].end > s) { idx = i; break; } }
    if (!(srcOk && view === "live")) tl.tick(s, false, false);
    if (idx !== nowIdx) { if (wEls[nowIdx]) wEls[nowIdx].classList.remove("now"); nowIdx = idx; if (wEls[idx]) wEls[idx].classList.add("now"); }
  });
  let nowIdx = -1, vraf = 0;
  video.addEventListener("play", () => { const step = () => { if (video.paused) return; if (!(srcOk && view === "live")) tl.tick(toSource(video.currentTime), false, false); vraf = requestAnimationFrame(step); }; vraf = requestAnimationFrame(step); });
  cleanups.push(() => cancelAnimationFrame(vraf));
  const seekSrc = (s) => { // timeline click: move whichever preview is showing
    if (srcOk && view === "live") { lp.seekTo(s); return; }
    const c = toClip(s) ?? (s < renderedStart ? 0 : null);
    video.currentTime = c ?? (video.duration || 0);
  };
  const aspectSeg = Object.keys(files).length > 1 ? seg(Object.keys(files).map((a) => [a, a]), shown, setShown, "Preview size") : null;

  // ---- trim ----
  const trimUI = (() => {
    const el = h("div", { class: "trim", role: "group", "aria-label": "Trim" });
    const ticks = h("div", { class: "ticks" }, words.map((w) => h("i", { style: { left: `${((w.start - lo) / (hi - lo)) * 100}%` } })));
    const sel = h("div", { class: "sel" }), head = h("div", { class: "head" });
    const mk = (label, which) => {
      const b = h("button", { class: "hd", type: "button", role: "slider", "aria-label": label, "aria-valuemin": String(lo), "aria-valuemax": String(hi) });
      b.addEventListener("pointerdown", (e) => { b.setPointerCapture(e.pointerId); b.dataset.drag = "1"; e.preventDefault(); });
      b.addEventListener("pointermove", (e) => { if (b.dataset.drag) set(which, snap(which, lo + ((e.clientX - el.getBoundingClientRect().left) / el.clientWidth) * (hi - lo))); });
      b.addEventListener("pointerup", () => { delete b.dataset.drag; });
      b.addEventListener("keydown", (e) => {
        const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (!d) return;
        e.preventDefault(); set(which, cur[which] + d * (e.shiftKey ? 1 : 0.1));
      });
      return b;
    };
    const hs = mk("Clip start", "start"), he = mk("Clip end", "end");
    const nums = h("div", { class: "trim-nums" }), lenEl = h("span");
    el.append(ticks, sel, head, hs, he);
    function snap(which, t) {
      let best = t, d = 0.35;
      words.forEach((w) => { const c = which === "start" ? w.start : w.end; if (Math.abs(c - t) < d) { d = Math.abs(c - t); best = c; } });
      return best;
    }
    function set(which, t) {
      t = Math.round(t * 100) / 100;
      if (which === "start") cur.start = Math.max(lo, Math.min(t, cur.end - 1)); else cur.end = Math.min(hi, Math.max(t, cur.start + 1));
      draw(); paintWords(); dirty();
    }
    function draw() {
      const p = (t) => `${((t - lo) / (hi - lo)) * 100}%`;
      sel.style.left = p(cur.start); sel.style.width = `${((cur.end - cur.start) / (hi - lo)) * 100}%`;
      hs.style.left = p(cur.start); he.style.left = p(cur.end);
      hs.setAttribute("aria-valuenow", String(cur.start)); he.setAttribute("aria-valuenow", String(cur.end));
      clear(nums).append(h("span", null, `Start ${fmtTime(cur.start, true)}`), lenEl, h("span", null, `End ${fmtTime(cur.end, true)}`));
      lenEl.textContent = `${(cur.end - cur.start).toFixed(1)} s`;
    }
    draw();
    return { el, nums, set, draw, head: (s) => { head.style.left = `${((s - lo) / (hi - lo)) * 100}%`; } };
  })();

  // ---- transcript ----
  let mode = "cut", lastIdx = null;
  const wEls = [];
  const box = h("div", { class: "words", role: "group", "aria-label": "Transcript" });
  const inRange = (w) => w.end > cur.start && w.start < cur.end;
  function paintWords() {
    words.forEach((w, i) => {
      const e = wEls[i];
      e.classList.toggle("pad", !inRange(w)); e.classList.toggle("out", w.cut && inRange(w));
      e.classList.toggle("edited", w.text !== w.loaded);
      e.setAttribute("aria-pressed", String(w.cut));
    });
    const n = words.filter((w) => w.cut && inRange(w)).length;
    cutCount.textContent = n ? `${n} ${n === 1 ? "word" : "words"} cut` : "No cuts";
  }
  words.forEach((w, i) => {
    const e = h("button", { class: "w", type: "button", title: fmtTime(w.start, true) }, w.text);
    e.addEventListener("click", (ev) => {
      if (!inRange(w)) { // a faded word outside the clip: extend the trim to include it
        if (w.start < cur.start) trimUI.set("start", w.start); else trimUI.set("end", w.end); return;
      }
      if (mode === "edit") { editWord(i, e); return; }
      if (ev.shiftKey && lastIdx != null) {
        const [a, b] = [Math.min(lastIdx, i), Math.max(lastIdx, i)], to = !w.cut;
        for (let k = a; k <= b; k++) if (inRange(words[k])) words[k].cut = to;
      } else { w.cut = !w.cut; }
      lastIdx = i; paintWords(); dirty();
    });
    wEls.push(e); box.append(e, " ");
  });
  function editWord(i, btn) {
    const w = words[i];
    const inp = h("input", { class: "w-input", value: w.text, "aria-label": "Word text", maxlength: 40 });
    let done = false;
    const fin = (save) => { if (done) return; done = true; const t = inp.value.trim(); if (save && t) { w.text = t; btn.textContent = t; } inp.replaceWith(btn); paintWords(); dirty(); };
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") fin(true); if (e.key === "Escape") fin(false); });
    inp.addEventListener("blur", () => fin(true));
    btn.replaceWith(inp); inp.focus(); inp.select();
  }
  const cutCount = h("span", { class: "muted num" });
  const modeSeg = seg([["cut", "Cut words"], ["edit", "Fix spelling"]], mode, (v) => { mode = v; }, "Click action");
  const noTr = !tr || !words.length;

  // ---- settings ----
  const sizeVal = h("span", { class: "mono muted" }, `${Math.round(cur.size * 100)}%`);
  const size = h("input", { type: "range", min: 0.6, max: 1.6, step: 0.05, value: cur.size, "aria-label": "Caption size", oninput: (ev) => { cur.size = +ev.target.value; sizeVal.textContent = `${Math.round(cur.size * 100)}%`; cb.setSize(cur.size); dirty(); } });
  const cb = capBlock({ options: options.caption_templates, id: cur.caption, position: cur.position, size: cur.size, onId: (v) => { cur.caption = v; dirty(); }, onPos: (v) => { cur.position = v; dirty(); },
    extra: h("div", { class: "stack", style: { gap: "4px" } }, h("div", { class: "row between" }, h("span", { class: "muted" }, "Size"), sizeVal), size) });
  cleanups.push(cb.stop);

  const aspectEls = ["9:16", "1:1", "16:9"].map((a) => {
    const i = h("input", { type: "checkbox", checked: cur.aspects.includes(a), onchange: () => {
      const on = ["9:16", "1:1", "16:9"].filter((x, k) => aspectEls[k].querySelector("input").checked);
      if (!on.length) { i.checked = true; return; }
      cur.aspects = on; dirty();
    } });
    return h("label", { class: "check-pill" }, i, h("span", null, aspectIcon(a), a));
  });
  const camHost = h("div", { class: "stack", style: { gap: "8px" } });
  function drawCam() {
    clear(camHost);
    if (cur.reframe !== "split" || srcOk) return; // with source footage the boxes are edited on the live preview
    const bg = (entry.posters || {})["16:9"] || null;
    // old live clips: no source footage and no full-width frame, so there is nothing to draw the webcam on
    if (!bg) { camHost.append(h("p", { class: "hint" }, "No full frame is stored for this clip, so the webcam cannot be marked by hand. Split finds it automatically. Live clips made from now on keep their footage and can be framed on the preview.")); return; }
    const cam = h("div", { class: "camedit", style: bg ? { backgroundImage: `url("${clipUrl(pid, bg)}")` } : {}, "aria-label": "Draw the webcam area" });
    const boxEl = h("div", { class: "box" }); cam.append(boxEl);
    const show = () => { boxEl.style.display = cur.cam ? "block" : "none"; if (cur.cam) Object.assign(boxEl.style, { left: `${cur.cam.x * 100}%`, top: `${cur.cam.y * 100}%`, width: `${cur.cam.w * 100}%`, height: `${cur.cam.h * 100}%` }); };
    let a = null;
    const pt = (e) => { const r = cam.getBoundingClientRect(); return [Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)), Math.max(0, Math.min(1, (e.clientY - r.top) / r.height))]; };
    cam.addEventListener("pointerdown", (e) => { cam.setPointerCapture(e.pointerId); a = pt(e); });
    cam.addEventListener("pointermove", (e) => { if (!a) return; const b = pt(e); cur.cam = { x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]), w: Math.abs(a[0] - b[0]), h: Math.abs(a[1] - b[1]) }; show(); });
    cam.addEventListener("pointerup", () => { if (a && cur.cam && (cur.cam.w < 0.05 || cur.cam.h < 0.05)) cur.cam = null; a = null; show(); dirty(); });
    show();
    camHost.append(h("span", { class: "hint" }, "Drag on the frame to mark the webcam. The rest becomes the game area. Leave empty to detect it."), cam,
      h("div", null, h("button", { class: "btn sm", type: "button", onclick: () => { cur.cam = null; show(); dirty(); } }, "Clear box")));
  }
  const reframeHost = h("div");
  const drawReframe = () => clear(reframeHost).append(seg([["auto", "Face track"], ["center", "Center"], ["split", "Split"], ...(srcOk || cur.reframe === "manual" ? [["manual", "Manual"]] : [])], cur.reframe, (v) => { cur.reframe = v; drawCam(); drawReframe(); dirty(); }, "Reframe"));
  const srcNote = h("p", { class: "hint", "aria-live": "polite" }, "Preparing the live preview");
  drawReframe(); drawCam();
  const edEl = h("div", { class: "ed" });
  let view = "rendered";
  const applyView = () => {
    liveWrap.classList.toggle("hidden", !srcOk || view !== "live");
    renderedWrap.classList.toggle("hidden", srcOk && view === "live");
    viewSeg.classList.toggle("hidden", !srcOk);
    edEl.classList.toggle("live", srcOk);
    if (view === "live") video.pause(); else if (lp) lp.pause();
  };
  const viewSeg = h("div", { class: "hidden" });
  const drawView = () => clear(viewSeg).append(seg([["live", "Live preview"], ["rendered", "Rendered clip"]], view, (v) => { view = v; applyView(); }, "Preview"));
  lp = livePreview({ P, fname, cur, words, renderedStart, dur, inRange: (w) => inRange(w),
    onChange: dirty,
    onManual: () => { cur.reframe = "manual"; drawReframe(); drawCam(); dirty(); },
    onSource: (ok, note) => { srcOk = ok; srcNote.textContent = ok ? "" : `${note || "No source footage."} Framing is limited to the options below, and the preview shows the rendered clip.`;
      if (ok) view = "live"; drawView(); drawReframe(); drawCam(); applyView(); lp.redraw(); } });
  cleanups.push(lp.destroy);
  const tl = timeline({ P: pid, fname: entry.file, cur, words, extraCuts, inRange: (w) => inRange(w), seekSrc, onChange: () => dirty(true) });
  tl.ready = true;
  cleanups.push(tl.destroy);
  lp.zoomFn = (s) => tl.zoomAt(s);
  lp.onSeek = () => tl.seeking();
  lp.onPaint = (s, playing) => { if (view === "live") tl.tick(s, true, playing); };

  const hook = h("input", { class: "input", value: cur.title, maxlength: 80, "aria-label": "Hook title", oninput: (e) => { cur.title = e.target.value; dirty(); } });
  const hookBtn = h("button", { class: "btn", type: "button", onclick: async () => {
    hookBtn.setAttribute("aria-busy", "true");
    try { const d = await api("/api/hook", { method: "POST", body: { job_id: pid, start: cur.start, end: cur.end } }); if (d.title) { hook.value = d.title; cur.title = d.title; dirty(); toast("New hook ready"); } else toast("The model returned no hook", "error"); }
    catch (e) { toast(e.message, "error"); } finally { hookBtn.removeAttribute("aria-busy"); }
  } }, icon("zap"), "Suggest hook");
  const silence = h("input", { type: "range", min: 0, max: 2000, step: 100, value: cur.silence, "aria-label": "Cut pauses longer than", oninput: (e) => { cur.silence = +e.target.value; silVal.textContent = cur.silence ? `${cur.silence} ms` : "Off"; dirty(); } });
  const silVal = h("span", { class: "mono muted" }, cur.silence ? `${cur.silence} ms` : "Off");

  // ---- versions + render ----
  const fam = clipFamilies(project.clips).find((f) => f.list.some((c) => c.file === entry.file || Object.values(c.files || {}).includes(fname))) || { list: [entry] };
  const verBox = h("div", { class: "vers" }, fam.list.slice().reverse().map((c) => h("a", { class: "ver-row", href: `#/clip/${P}/${encodeURIComponent(c.file)}`, "aria-current": String(c.file === entry.file) },
    h("img", { src: clipUrl(pid, c.poster || c.file.replace(/\.mp4$/, ".jpg")), alt: "", loading: "lazy" }),
    h("div", null, h("div", null, `Version ${c.version || 1}`), h("div", { class: "faint num", style: { fontSize: "12px" } }, `${fmtDur(c.duration)} ${c.caption_style || ""}`)),
    h("span", { class: "faint num" }, c.score ? String(c.score) : ""))));

  const status = h("span", { class: "muted", "aria-live": "polite" });
  const storyBtn = h("button", { class: "btn", disabled: noTr, onclick: async () => {
    storyBtn.setAttribute("aria-busy", "true"); status.textContent = "Building storyline (about a minute)";
    try {
      const out = await api(`/api/clips/${P}/${encodeURIComponent(entry.file)}/storyline`, { method: "POST", body: {} });
      toast("Storyline rendered");
      location.hash = `#/clip/${P}/${encodeURIComponent(out.file)}`;
    } catch (e) { toast(e.message, "error"); status.textContent = e.message; }
    finally { storyBtn.removeAttribute("aria-busy"); }
  } }, icon("film"), "Make storyline");
  const renderBtn = h("button", { class: "btn primary lg", disabled: noTr, onclick: doRender }, icon("scissors"), "Render new version");
  let isDirty = false;
  function dirty(fromTl) { if (!isDirty) { isDirty = true; status.textContent = "Unrendered changes"; } if (lp) lp.redraw(); if (!fromTl && tl.ready) tl.redraw(); }
  async function doRender() {
    const edits = words.filter((w) => w.text !== w.loaded).map((w) => ({ start: w.start, word: w.text }));
    const ranges = [...words.filter((w) => w.cut && inRange(w)).map((w) => [w.start, w.end]), ...extraCuts.filter(([a, b]) => a >= cur.start && b <= cur.end)];
    const body = {
      start: cur.start, end: cur.end, title: cur.showTitle ? cur.title.trim() : "", word_edits: edits, remove_ranges: ranges, reset_cuts: true,
      caption_style: cur.caption, aspects: cur.aspects, reframe: cur.reframe, cam_box: cur.cam, game_box: cur.game, crop_path: cur.reframe === "manual" ? cur.path : null, style: { position: cur.position, size: cur.size },
      silence_ms: cur.silence, remove_fillers: cur.fillers, edits: tl.payload(), nvenc: true,
      show_stats: cur.showStats, show_verdict: cur.showVerdict, show_voice: cur.showVoice,
    };
    renderBtn.setAttribute("aria-busy", "true");
    const t0 = Date.now();
    const tick = setInterval(() => { status.textContent = `Rendering, ${Math.round((Date.now() - t0) / 1000)} s`; }, 500);
    status.textContent = "Rendering";
    try {
      const out = await api(`/api/clips/${P}/${encodeURIComponent(entry.file)}/edit`, { method: "POST", body });
      toast(`Version ${out.version || ""} rendered`);
      location.hash = `#/clip/${P}/${encodeURIComponent(out.file)}`;
    } catch (e) { toast(e.message, "error"); status.textContent = e.message; }
    finally { clearInterval(tick); renderBtn.removeAttribute("aria-busy"); }
  }

  const dlBtn = h("button", { class: "btn", "aria-haspopup": "menu", onclick: () => {
    const items = Object.entries(files).map(([a, f]) => ({ label: `Video ${a}`, icon: "film", href: clipUrl(pid, f), download: true }));
    if (entry.srt) items.push({ sep: true }, { label: "Captions (.srt)", icon: "file", href: clipUrl(pid, entry.srt), download: true });
    items.push({ sep: true }, { label: "Copy title", icon: "type", onClick: async () => { try { await copyText((await ytText(pid, entry)).title, "Title"); } catch (e) { toast(e.message, "error"); } } },
      { label: "Copy description", icon: "file", onClick: async () => { try { await copyText((await ytText(pid, entry)).description, "Description"); } catch (e) { toast(e.message, "error"); } } });
    menu(dlBtn, items);
  } }, icon("download"), "Download");

  const sect = (title, sub, ...kids) => h("section", { class: `panel stack${title === "Captions" || title === "Frame" ? " span2" : ""}` }, h("div", null, h("h2", null, title), sub ? h("p", { class: "sub" }, sub) : null), ...kids);
  const liveWrap = h("div", { class: "hidden" }, lp.el);
  const renderedWrap = h("div", { class: "stack", style: { gap: "12px" } }, playerBox,
    h("div", { class: "timecode" }, tcLeft, tcRight), aspectSeg ? h("div", { class: "row", style: { justifyContent: "center" } }, aspectSeg) : null);
  const left = h("div", { class: "player-wrap" }, viewSeg, liveWrap, renderedWrap,
    h("div", { class: "card", style: { padding: "12px", display: "grid", gap: "8px" } }, h("div", { class: "row between" }, h("span", { class: "muted" }, "Score"), h("span", { class: `num ${entry.score >= 85 ? "" : ""}`, style: { color: entry.score >= 85 ? "var(--accent)" : "" } }, String(entry.score || 0))),
      scoreBars(entry) || h("p", { class: "hint" }, "No score breakdown for this clip"), entry.score_reason ? h("p", { class: "hint" }, entry.score_reason) : null));

  const rightTop = h("div", { class: "stack-lg", style: { minWidth: 0 } },
    sect("Trim and transcript", "Drag the amber handles, or focus one and use the arrow keys. Shift moves a full second.",
      trimUI.el, trimUI.nums,
      noTr ? h("div", { class: "notice" }, icon("info"), h("p", null, "This project has no saved transcript, so words cannot be cut or fixed and new versions cannot be rendered. Re-run the video from Home to enable editing.")) : null,
      h("div", { class: "row between wrap" }, modeSeg, cutCount),
      box, h("p", { class: "hint" }, "Click a word to cut it, shift-click to cut a range. Faded words are outside the clip: click one to extend the trim to it.")));
  const rest = h("div", { class: "stack-lg ed-rest" },
    h("div", { class: "ed-settings" },
      sect("Captions", null, cb.el),
      sect("Frame", null, h("div", { class: "field" }, h("span", null, "Output sizes"), h("div", { class: "checks" }, aspectEls)),
        h("div", { class: "field" }, h("span", null, "Reframe"), reframeHost), srcNote, lp.controls, camHost),
      sect("Hook and cleanup", null,
        h("label", { class: "field" }, h("span", null, "Hook title shown at the start"), hook),
        h("div", { class: "row between wrap" }, switchEl("Show hook", cur.showTitle, (v) => { cur.showTitle = v; dirty(); }).el, hookBtn),
        h("div", { class: "stack", style: { gap: "4px" } }, h("div", { class: "row between" }, h("span", { class: "muted" }, "Cut pauses longer than"), silVal), silence),
        switchEl("Remove filler words (um, uh)", cur.fillers, (v) => { cur.fillers = v; dirty(); }).el),
      sect("Our commentary", "Our own take on top of the clip, so the Short is more than a re-cut.",
        switchEl("Money pop-ups (amounts said in the clip)", cur.showStats, (v) => { cur.showStats = v; dirty(); }).el,
        switchEl("Verdict card at the end", cur.showVerdict, (v) => { cur.showVerdict = v; dirty(); }).el,
        voiceOk ? switchEl("Our voice (spoken intro and verdict)", cur.showVoice, (v) => { cur.showVoice = v; dirty(); }).el
          : h("div", { class: "stack", style: { gap: "2px", minWidth: 0 } }, h("label", { class: "switch", style: { opacity: ".5" } }, h("input", { type: "checkbox", disabled: true }), h("i"), h("span", null, "Our voice (spoken intro and verdict)")), h("span", { class: "hint", style: { overflowWrap: "anywhere" } }, "Voice needs Kokoro (Python 3.14)")),
        h("div", { class: "row between wrap" }, h("span", { class: "muted" }, "Story: 3 moments from this episode, joined with narrator captions"), storyBtn)),
      sect("Versions", "Rendering never overwrites a clip. Each render adds a version.", verBox)),
    h("div", { class: "ed-bar row between wrap" }, status, renderBtn));

  clear(page).append(
    h("a", { class: "back", href: `#/project/${P}` }, icon("left"), "Project"),
    h("div", { class: "page-head" }, h("div", null, h("h1", null, entry.title || "Clip"), h("p", { class: "num" }, `Version ${entry.version || 1}, ${fmtDur(entry.duration)}`)), h("div", { class: "actions" }, dlBtn)),
    edEl);
  edEl.append(left, rightTop, tl.el, rest);
  setShown(shown);
  paintWords();
  return { destroy() { cleanups.forEach((f) => f()); video.pause(); } };
}
