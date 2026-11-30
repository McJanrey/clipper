// Editor timeline: Video / Captions / Zoom / SFX tracks, a playhead synced with the preview, drag/resize/delete,
// AI edit, and the live zoom + sound preview. Edit times are SOURCE seconds (same base as words and cur.start/end),
// exactly the model in clipper/edits.py: {id, type:"zoom"|"sfx", t, dur, params}. `why` is UI-only and never sent.
import { h, api, icon, clear, fmtTime, seg, toast, confirmDialog, store } from "./core.js";

const r3 = (v) => Math.round(v * 1000) / 1000;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const uid = () => Math.random().toString(16).slice(2, 10);
const ZOOM_DUR = [0.2, 4], MAX_EDITS = 60, SNAP = 0.1, PUNCH_IN = 0.08, PUNCH_OUT = 0.25; // mirror clipper/edits.py
const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300];

export function timeline({ P, fname, cur, words, extraCuts, inRange, seekSrc, onChange }) {
  cur.edits = (cur.edits || []).map(norm);
  let sel = null, zoom = 1, headS = cur.start, sounds = [], density = store.get("aiDensity", "normal"), ctx = null, lastS = null, pickOpen = false;
  const bufs = new Map(), ready = new Map();
  const len = () => Math.max(1, cur.end - cur.start);
  const pct = (t) => `${((t - cur.start) / len()) * 100}%`;
  const get = (id) => cur.edits.find((e) => e.id === id);
  const sname = (id) => (sounds.find((s) => s.id === id) || { name: id }).name;
  const sortEdits = () => cur.edits.sort((a, b) => a.t - b.t);

  function norm(e) {
    const p = e.params || {}, z = e.type === "zoom";
    return { id: String(e.id || uid()), type: z ? "zoom" : "sfx", t: +e.t || 0, dur: +e.dur || (z ? 1 : 0.5), why: e.why || "",
      params: z ? { scale: +p.scale || 1.25, ease: p.ease === "smooth" ? "smooth" : "punch", cx: p.cx ?? 0.5, cy: p.cy ?? 0.38 } : { sound: p.sound, gain_db: p.gain_db ?? -6 } };
  }
  const payload = () => cur.edits.map(({ id, type, t, dur, params }) => ({ id, type, t: r3(t), dur: r3(dur), params }));

  // ---- audio (WebAudio, sounds decoded once) ----
  const AC = window.AudioContext || window.webkitAudioContext;
  function audio() { if (!ctx && AC) { try { ctx = new AC(); } catch { ctx = null; } } return ctx; }
  function load(id) {
    if (!id || bufs.has(id)) return;
    const c = audio(); if (!c) return;
    bufs.set(id, fetch(`/api/sfx/${encodeURIComponent(id)}.wav`).then((r) => r.arrayBuffer()).then((b) => c.decodeAudioData(b)).then((b) => ready.set(id, b)).catch(() => {}));
  }
  function playSfx(id, db) {
    const c = audio(), b = ready.get(id);
    if (!c) return;
    if (c.state === "suspended") c.resume().catch(() => {});
    if (!b) { load(id); return; }
    const s = c.createBufferSource(), g = c.createGain();
    s.buffer = b; g.gain.value = 10 ** ((db ?? -6) / 20); s.connect(g).connect(c.destination); s.start();
  }
  const preload = () => cur.edits.forEach((e) => e.type === "sfx" && load(e.params.sound));

  // ---- zoom curve, same shape as edits._zoom_term ----
  function zoomAt(s) {
    let z = 1, first = null;
    for (const e of cur.edits) {
      if (e.type !== "zoom") continue;
      first = first || e;
      const u = s - e.t, d = e.dur;
      if (u < 0 || u > d) continue;
      const a = e.params.ease === "punch" ? PUNCH_IN : d * 0.3, b = e.params.ease === "punch" ? Math.min(PUNCH_OUT, Math.max(d - PUNCH_IN, 0.02)) : d * 0.3;
      let k = clamp(Math.min(u / a, (d - u) / b), 0, 1);
      if (e.params.ease === "smooth") k = (1 - Math.cos(Math.PI * k)) / 2;
      z = Math.max(z, 1 + (e.params.scale - 1) * k);
    }
    return z > 1.001 && first ? { z, cx: first.params.cx, cy: first.params.cy } : null; // one anchor for all zooms, like the renderer
  }

  // ---- DOM ----
  const ruler = h("div", { class: "tl-ruler", "aria-label": "Time ruler. Click or drag to seek.", role: "presentation" });
  const rows = { video: h("div", { class: "tl-row" }), cap: h("div", { class: "tl-row" }), zoom: h("div", { class: "tl-row" }), sfx: h("div", { class: "tl-row" }) };
  const head = h("div", { class: "tl-head", "aria-hidden": "true" });
  const inner = h("div", { class: "tl-inner" }, ruler, rows.video, rows.cap, rows.zoom, rows.sfx, head);
  const scroll = h("div", { class: "tl-scroll", tabindex: "-1" }, inner);
  const labels = h("div", { class: "tl-labels", "aria-hidden": "true" }, h("div", { class: "tl-ruler-l" }), ...["Video", "Captions", "Zoom", "Sound"].map((n) => h("div", null, n)));
  const insp = h("div", { class: "tl-insp" });
  const pick = h("div", { class: "tl-pick hidden", role: "group", "aria-label": "Sounds" });
  const note = h("span", { class: "hint", "aria-live": "polite" });
  const timeEl = h("span", { class: "mono muted" }, "0:00.0");

  function draw(focusId) {
    const L = len(), W = Math.max(200, scroll.clientWidth) * zoom;
    inner.style.width = `${zoom * 100}%`;
    // ruler
    clear(ruler);
    const step = STEPS.find((s) => (s / L) * W >= 56) || STEPS[STEPS.length - 1];
    for (let s = 0; s <= L + 1e-6; s += step) ruler.append(h("span", { class: "tl-tick", style: { left: `${(s / L) * 100}%` } }, h("b"), fmtTime(s)));
    // video: the clip range, with cut words greyed
    clear(rows.video).append(h("div", { class: "tl-clip" }, "Clip"));
    const cuts = [...words.filter((w) => w.cut && inRange(w)).map((w) => [w.start, w.end]), ...extraCuts.filter(([a, b]) => b > cur.start && a < cur.end)].sort((a, b) => a[0] - b[0]);
    const merged = [];
    for (const c of cuts) { const l = merged[merged.length - 1]; if (l && c[0] <= l[1] + 0.05) l[1] = Math.max(l[1], c[1]); else merged.push([...c]); }
    merged.forEach(([a, b]) => { a = Math.max(a, cur.start); b = Math.min(b, cur.end); rows.video.append(h("div", { class: "tl-cut", title: "Cut", style: { left: pct(a), width: `${((b - a) / L) * 100}%` } })); });
    // captions
    clear(rows.cap);
    words.forEach((w, i) => {
      if (!inRange(w)) return;
      const a = Math.max(w.start, cur.start), b = Math.min(w.end, cur.end);
      const el = h("button", { class: `tl-w${w.cut ? " cut" : ""}`, type: "button", tabindex: "-1", "aria-label": `Word ${w.text} at ${(w.start - cur.start).toFixed(1)} s`, title: w.text, style: { left: pct(a), width: `${((b - a) / L) * 100}%` } }, w.text);
      el.addEventListener("click", () => seekSrc(w.start));
      rows.cap.append(el);
    });
    // edits
    clear(rows.zoom); clear(rows.sfx);
    cur.edits.forEach((e) => (e.type === "zoom" ? rows.zoom : rows.sfx).append(block(e)));
    for (const [r, k] of [[rows.zoom, "zoom"], [rows.sfx, "sfx"]]) if (!cur.edits.some((e) => e.type === k)) r.append(h("span", { class: "tl-empty" }, k === "zoom" ? "No zooms. Use + Zoom or AI edit." : "No sounds. Use + Sound or AI edit."));
    placeHead(headS);
    if (focusId) { const b = inner.querySelector(`[data-id="${focusId}"]`); if (b) b.focus({ preventScroll: true }); }
    preload();
  }

  const label = (e) => (e.type === "zoom" ? `Zoom at ${(e.t - cur.start).toFixed(1)} s` : `Sound ${sname(e.params.sound)} at ${(e.t - cur.start).toFixed(1)} s`);
  function place(b, e) {
    b.style.left = pct(e.t);
    b.style.width = `${(e.dur / len()) * 100}%`;
    b.setAttribute("aria-label", label(e));
  }
  function block(e) {
    const nm = e.type === "zoom" ? `${e.params.scale.toFixed(2)}x` : sname(e.params.sound);
    const b = h("button", { class: `tl-blk ${e.type}`, type: "button", "data-id": e.id, "aria-pressed": String(sel === e.id), title: e.why || (e.type === "zoom" ? `Zoom ${nm}` : nm) },
      h("span", { class: "nm" }, nm), e.type === "zoom" ? h("i", { class: "rz", "aria-hidden": "true", title: "Drag to resize" }) : null);
    place(b, e);
    b.addEventListener("pointerdown", (ev) => down(ev, e, b));
    b.addEventListener("click", () => select(e.id, true)); // also fires for Enter/Space
    b.addEventListener("keydown", (ev) => {
      if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); remove(e.id); return; }
      const d = { ArrowLeft: -1, ArrowRight: 1 }[ev.key]; if (!d) return;
      ev.preventDefault();
      e.t = r3(clamp(e.t + d * (ev.shiftKey ? 1 : 0.1), cur.start, cur.end - 0.05));
      sortEdits(); draw(e.id); drawInsp(); onChange(); seekSrc(e.t);
    });
    return b;
  }

  function select(id, seek) {
    sel = id;
    inner.querySelectorAll(".tl-blk").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === id)));
    drawInsp();
    const e = get(id);
    if (seek && e) seekSrc(e.type === "zoom" ? e.t + Math.min(e.dur / 2, 1) : e.t);
  }
  function remove(id) {
    const i = cur.edits.findIndex((e) => e.id === id); if (i < 0) return;
    cur.edits.splice(i, 1); if (sel === id) sel = null;
    draw(); drawInsp(); onChange();
  }

  // snap to a word boundary when one is within SNAP seconds
  function snap(t) {
    let best = t, d = SNAP;
    for (const w of words) for (const c of [w.start, w.end]) if (Math.abs(c - t) < d) { d = Math.abs(c - t); best = c; }
    return best;
  }
  function down(ev, e, b) {
    if (ev.button > 0) return;
    ev.stopPropagation();
    b.setPointerCapture(ev.pointerId);
    select(e.id, false);
    const resize = ev.target.classList.contains("rz"), W = inner.getBoundingClientRect().width, st = { x: ev.clientX, t: e.t, dur: e.dur, moved: false };
    const move = (m) => {
      const dx = m.clientX - st.x;
      if (!st.moved && Math.abs(dx) < 3) return;
      st.moved = true;
      const dt = (dx / W) * len();
      if (resize) e.dur = r3(clamp(snap(st.t + st.dur + dt) - e.t, ZOOM_DUR[0], Math.min(ZOOM_DUR[1], cur.end - e.t)));
      else e.t = r3(clamp(snap(st.t + dt), cur.start, cur.end - (e.type === "zoom" ? ZOOM_DUR[0] : 0.05)));
      place(b, e); seekSrc(resize ? e.t + e.dur / 2 : e.t);
    };
    const up = () => {
      b.removeEventListener("pointermove", move); b.removeEventListener("pointerup", up); b.removeEventListener("pointercancel", up);
      if (st.moved) { sortEdits(); draw(e.id); drawInsp(); onChange(); }
    };
    b.addEventListener("pointermove", move); b.addEventListener("pointerup", up); b.addEventListener("pointercancel", up);
  }

  // ---- playhead ----
  function placeHead(s) {
    headS = clamp(s, cur.start, cur.end);
    head.style.left = pct(headS);
    timeEl.textContent = `${fmtTime(headS - cur.start, true)} / ${fmtTime(len(), true)}`;
  }
  // Called by the editor on every preview frame. `live`: the source preview is showing (zoom/sfx are previewed only there,
  // the rendered file already has its old edits baked in). `playing`: video is playing.
  function tick(s, live, playing) {
    placeHead(s);
    if (live && playing) {
      if (ctx && ctx.state === "suspended") ctx.resume().catch(() => {});
      // seeks reset lastS (noSeekFire); a jump over 2 s is a stall or loop, not playback: neither may fire the sounds it passes over
      if (lastS != null && s > lastS && s - lastS < 2) for (const e of cur.edits) if (e.type === "sfx" && e.t > lastS && e.t <= s) playSfx(e.params.sound, e.params.gain_db);
      lastS = s;
      const x = head.offsetLeft, v0 = scroll.scrollLeft, vw = scroll.clientWidth;
      if (zoom > 1 && (x < v0 || x > v0 + vw - 20)) scroll.scrollLeft = Math.max(0, x - vw * 0.2);
    } else lastS = null;
  }
  const seekAt = (ev) => { const r = inner.getBoundingClientRect(); const s = cur.start + clamp((ev.clientX - r.left) / r.width, 0, 1) * len(); placeHead(s); seekSrc(s); };
  let scrub = false;
  ruler.addEventListener("pointerdown", (e) => { scrub = true; ruler.setPointerCapture(e.pointerId); seekAt(e); });
  ruler.addEventListener("pointermove", (e) => { if (scrub) seekAt(e); });
  ruler.addEventListener("pointerup", () => { scrub = false; });
  rows.video.addEventListener("pointerdown", (e) => { if (e.target === rows.video || e.target.classList.contains("tl-clip")) seekAt(e); });
  for (const r of [rows.cap, rows.zoom, rows.sfx]) r.addEventListener("pointerdown", (e) => { if (e.target === r || e.target.classList.contains("tl-empty")) { sel = null; inner.querySelectorAll(".tl-blk").forEach((b) => b.setAttribute("aria-pressed", "false")); drawInsp(); } });

  // ---- timeline zoom ----
  function setZoom(z, clientX) {
    z = clamp(z, 1, 16); if (z === zoom) return;
    const sr = scroll.getBoundingClientRect(), ir = inner.getBoundingClientRect();
    const ax = clientX ?? sr.left + sr.width / 2, f = (ax - ir.left) / ir.width;
    zoom = z; draw();
    scroll.scrollLeft = f * inner.getBoundingClientRect().width - (ax - sr.left);
  }
  scroll.addEventListener("wheel", (e) => { if (!e.ctrlKey) return; e.preventDefault(); setZoom(zoom * (e.deltaY < 0 ? 1.25 : 0.8), e.clientX); }, { passive: false });
  new ResizeObserver(() => draw()).observe(scroll);

  // ---- adding ----
  function add(ed) {
    if (cur.edits.length >= MAX_EDITS) { toast(`Up to ${MAX_EDITS} edits per clip`, "error"); return; }
    cur.edits.push(ed); sortEdits(); sel = ed.id; draw(ed.id); drawInsp(); onChange();
  }
  const addZoom = () => add(norm({ type: "zoom", t: clamp(headS, cur.start, cur.end - 0.3), dur: Math.min(1, cur.end - headS), params: { scale: 1.25, ease: "punch" } }));
  function addSound(id) { add(norm({ type: "sfx", t: clamp(headS, cur.start, cur.end - 0.05), dur: (sounds.find((s) => s.id === id) || {}).dur || 0.5, params: { sound: id, gain_db: -6 } })); load(id); pickOpen = false; pick.classList.add("hidden"); }
  function drawPick() {
    clear(pick);
    if (!sounds.length) { pick.append(h("p", { class: "hint" }, "No sounds available.")); return; }
    sounds.forEach((s) => pick.append(h("div", { class: "tl-sound" },
      h("button", { class: "btn sm", type: "button", "aria-label": `Preview ${s.name}`, onclick: () => { load(s.id); playSfx(s.id, -6); } }, icon("play")),
      h("span", null, s.name), h("span", { class: "faint num" }, `${s.dur.toFixed(1)} s`),
      h("button", { class: "btn sm", type: "button", "aria-label": `Add ${s.name} at the playhead`, onclick: () => addSound(s.id) }, icon("plus"), "Add"))));
  }

  // ---- inspector ----
  function drawInsp() {
    clear(insp);
    const e = get(sel);
    if (!e) { insp.append(h("p", { class: "hint" }, "Select a block to edit it. Drag to move, drag the right edge of a zoom to resize, Delete removes it. Ctrl and scroll zooms the timeline.")); return; }
    const refresh = () => { const b = inner.querySelector(`[data-id="${e.id}"]`); if (b) { place(b, e); b.querySelector(".nm").textContent = e.type === "zoom" ? `${e.params.scale.toFixed(2)}x` : sname(e.params.sound); } };
    const rm = h("button", { class: "btn sm danger", type: "button", onclick: () => remove(e.id) }, icon("trash"), "Remove");
    if (e.type === "zoom") {
      const sv = h("span", { class: "mono muted" }, `${e.params.scale.toFixed(2)}x`), dv = h("span", { class: "mono muted" }, `${e.dur.toFixed(1)} s`);
      insp.append(
        h("div", { class: "field" }, h("div", { class: "row between" }, h("span", null, "Zoom"), sv),
          h("input", { type: "range", min: 1, max: 1.6, step: 0.05, value: e.params.scale, "aria-label": "Zoom amount", oninput: (ev) => { e.params.scale = +ev.target.value; sv.textContent = `${e.params.scale.toFixed(2)}x`; refresh(); onChange(); } })),
        h("div", { class: "field" }, h("span", null, "Ease"), seg([["punch", "Punch"], ["smooth", "Smooth"]], e.params.ease, (v) => { e.params.ease = v; onChange(); }, "Ease")),
        h("div", { class: "field" }, h("div", { class: "row between" }, h("span", null, "Length"), dv),
          h("input", { type: "range", min: ZOOM_DUR[0], max: ZOOM_DUR[1], step: 0.1, value: e.dur, "aria-label": "Zoom length", oninput: (ev) => { e.dur = Math.min(+ev.target.value, Math.max(ZOOM_DUR[0], cur.end - e.t)); dv.textContent = `${e.dur.toFixed(1)} s`; refresh(); onChange(); } })),
        rm);
    } else {
      const gv = h("span", { class: "mono muted" }, `${e.params.gain_db} dB`);
      const sel2 = h("select", { class: "select", "aria-label": "Sound", onchange: (ev) => { e.params.sound = ev.target.value; const s = sounds.find((x) => x.id === e.params.sound); if (s) e.dur = s.dur; load(e.params.sound); refresh(); onChange(); } },
        sounds.map((s) => h("option", { value: s.id, selected: s.id === e.params.sound }, s.name)));
      insp.append(
        h("label", { class: "field" }, h("span", null, "Sound"), sel2),
        h("div", { class: "field" }, h("div", { class: "row between" }, h("span", null, "Volume"), gv),
          h("input", { type: "range", min: -24, max: 6, step: 1, value: e.params.gain_db, "aria-label": "Sound volume in dB", oninput: (ev) => { e.params.gain_db = +ev.target.value; gv.textContent = `${e.params.gain_db} dB`; onChange(); } })),
        h("div", { class: "row" }, h("button", { class: "btn sm", type: "button", "aria-label": "Preview this sound", onclick: () => { load(e.params.sound); playSfx(e.params.sound, e.params.gain_db); } }, icon("play"), "Preview"), rm));
    }
    if (e.why) insp.append(h("p", { class: "hint tl-why" }, `Why: ${e.why}`));
  }

  // ---- AI edit ----
  const aiBtn = h("button", { class: "btn sm primary", type: "button", onclick: runAi }, icon("zap"), "AI edit");
  async function runAi() {
    if (cur.edits.length && !(await confirmDialog({ title: "Replace the current edits?", body: `The ${cur.edits.length} zoom and sound ${cur.edits.length === 1 ? "edit" : "edits"} on the timeline will be replaced by new AI suggestions.`, confirm: "Replace" }))) return;
    aiBtn.setAttribute("aria-busy", "true"); note.textContent = "Reading the transcript, this can take up to 20 s";
    try {
      const d = await api(`/api/clips/${encodeURIComponent(P)}/${encodeURIComponent(fname)}/ai-edit`, { method: "POST", body: { density } });
      cur.edits = (d.edits || []).map(norm); sortEdits(); sel = null;
      draw(); drawInsp(); onChange();
      note.textContent = "";
      toast(`${cur.edits.length} ${cur.edits.length === 1 ? "edit" : "edits"} added${d.source === "fallback" ? " (simple rules, the model was not used)" : ""}`);
    } catch (e) { note.textContent = ""; toast(e.message, "error"); }
    finally { aiBtn.removeAttribute("aria-busy"); }
  }

  const zbtn = (label, text, f) => h("button", { class: "btn sm", type: "button", "aria-label": label, title: label, onclick: f }, text);
  const bar = h("div", { class: "tl-bar" },
    aiBtn, seg([["light", "Light"], ["normal", "Normal"], ["heavy", "Heavy"]], density, (v) => { density = v; store.set("aiDensity", v); }, "AI edit density"),
    h("span", { class: "tl-gap" }),
    h("button", { class: "btn sm", type: "button", onclick: addZoom }, icon("plus"), "Zoom"),
    h("button", { class: "btn sm", type: "button", "aria-expanded": "false", onclick: (e) => { pickOpen = !pickOpen; pick.classList.toggle("hidden", !pickOpen); e.currentTarget.setAttribute("aria-expanded", String(pickOpen)); } }, icon("plus"), "Sound"),
    h("span", { class: "tl-gap" }),
    zbtn("Zoom timeline out", "−", () => setZoom(zoom * 0.8)), zbtn("Fit timeline to width", "Fit", () => setZoom(1)), zbtn("Zoom timeline in", "+", () => setZoom(zoom * 1.25)),
    timeEl);

  const el = h("section", { class: "panel tl", "aria-label": "Timeline" },
    h("div", null, h("h2", null, "Timeline"), h("p", { class: "sub" }, "Zoom punch-ins and sound effects. The live preview shows them without rendering.")),
    bar, note, pick, h("div", { class: "tl-grid" }, labels, scroll), insp);

  api("/api/sfx").then((l) => { sounds = Array.isArray(l) ? l : []; drawPick(); drawInsp(); draw(); }).catch(() => { drawPick(); });

  const onKey = (e) => {
    if ((e.key !== "Delete" && e.key !== "Backspace") || !sel || e.defaultPrevented) return;
    const a = document.activeElement;
    if (a && (/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) || a.isContentEditable)) return;
    if (a && a !== document.body && !el.contains(a)) return; // focus is on some other control: leave Delete to it
    e.preventDefault(); remove(sel);
  };
  document.addEventListener("keydown", onKey);

  drawPick(); drawInsp(); draw();
  return { el, tick, zoomAt, seeking: () => { lastS = null; }, payload, redraw: () => draw(), destroy() { document.removeEventListener("keydown", onKey); if (ctx) ctx.close().catch(() => {}); } };
}
