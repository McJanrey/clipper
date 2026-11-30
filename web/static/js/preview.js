// Editor live preview: plays the SOURCE footage with the output frame drawn over it as a crop window,
// captions rendered live, and the manual-reframe keyframe tools. Everything here is front-end only;
// the render pipeline reads the same crop_path / cam_box / game_box when the user re-renders.
import { h, api, icon, clear, fmtTime, capSample, seg, switchEl } from "./core.js";

const OUT = { "9:16": [1080, 1920], "1:1": [1080, 1080], "16:9": [1920, 1080] };
const CAP_FS = { "9:16": 1, "1:1": 0.9, "16:9": 0.62 };
const CAP_M = { "9:16": [0.27, 0.17], "1:1": [0.12, 0.17], "16:9": [0.09, 0.16] }; // bottom, top (mirrors layout.caption_layout)
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const ease = (u) => (1 - Math.cos(Math.PI * u)) / 2;
const r3 = (v) => Math.round(v * 1000) / 1000;

// Crop-window position at clip time t: ease-in-out between keyframes, held before the first and after the last.
export function pathAt(path, t) {
  if (!path.length) return { x: 0.5, y: 0.5, zoom: 1 };
  if (t <= path[0].t) return path[0];
  for (let i = 0; i < path.length - 1; i++) {
    const a = path[i], b = path[i + 1];
    if (t < b.t) {
      const u = ease((t - a.t) / Math.max(1e-3, b.t - a.t));
      return { x: a.x + (b.x - a.x) * u, y: a.y + (b.y - a.y) * u, zoom: a.zoom + (b.zoom - a.zoom) * u };
    }
  }
  return path[path.length - 1];
}

// Window size as fractions of the source frame (mirrors layout.crop_size, shrunk by zoom).
function winFrac(aspect, sw, sh, zoom) {
  const [ow, oh] = OUT[aspect], r = ow / oh;
  const [w, hh] = sw / sh > r ? [sh * r, sh] : [sw, sw / r];
  return { w: w / sw / zoom, h: hh / sh / zoom };
}

export function livePreview({ P, fname, cur, words, renderedStart, dur, inRange, onChange, onManual, onSource }) {
  let src = null, aspect = (cur.aspects || ["9:16"])[0] || "9:16", outputOnly = false, sel = -1, raf = 0, capKey = "";
  const host = h("div", { class: "lp stack", style: { gap: "8px" } });
  const controls = h("div", { class: "stack", style: { gap: "10px" } });
  const status = h("p", { class: "hint", "aria-live": "polite" }, "Preparing the live preview");
  host.append(status);
  const state = { el: host, controls, available: false, destroy() { cancelAnimationFrame(raf); if (video) video.pause(); }, redraw() { paint(); drawControls(); } };
  let video = null;

  api(`/api/clips/${P}/${encodeURIComponent(fname)}/source`).then((r) => {
    if (!r.available) { clear(host).append(h("div", { class: "notice" }, icon("info"), h("p", null, `${r.note || "No source footage."} Showing the rendered clip. Framing tools are off.`))); onSource(false, r.note); drawControls(); return; }
    src = r; state.available = true; build(); onSource(true); drawControls();
  }).catch((e) => { clear(host).append(h("div", { class: "notice" }, icon("info"), h("p", null, `${e.message}. Showing the rendered clip.`))); onSource(false, e.message); drawControls(); });

  const ctl = { stage: null, crop: null, capwin: null, line: null, tl: null, head: null, tcl: null, pts: null, play: null, boxes: {} };
  const proxyT = (rel) => src.t0 + (cur.start - renderedStart) + rel;       // clip-relative -> proxy video time
  const relT = () => video.currentTime - src.t0 - (cur.start - renderedStart); // proxy video time -> clip-relative
  const len = () => Math.max(1, cur.end - cur.start);
  const sdim = () => [video.videoWidth || 16, video.videoHeight || 9];

  function build() {
    video = h("video", { class: "lp-video", playsinline: true, preload: "auto", muted: false, src: src.url, "aria-label": "Source footage preview" });
    ctl.crop = h("div", { class: "lp-crop", tabindex: "0", role: "group", "aria-label": "Output frame. Arrow keys move it, plus and minus zoom." });
    ctl.line = h("div", { class: "lp-line" });
    ctl.capwin = h("div", { class: "lp-capwin", "aria-hidden": "true" }, ctl.line);
    ctl.stage = h("div", { class: "lp-stage" }, video, ctl.crop, ctl.capwin);
    ctl.boxes = {};
    for (const k of ["cam", "game"]) {
      const b = h("div", { class: `lp-box ${k}`, tabindex: "0", role: "group", "aria-label": k === "cam" ? "Webcam area. Arrow keys move it." : "Game area. Arrow keys move it." }, h("span", { class: "lp-tag" }, k === "cam" ? "Webcam" : "Game"), h("i", { class: "rs", "aria-hidden": "true" }));
      ctl.boxes[k] = b; ctl.stage.append(b); wireBox(k, b);
    }
    ctl.play = h("button", { class: "btn sm", type: "button", "aria-label": "Play", onclick: () => (video.paused ? play() : video.pause()) }, icon("play"));
    ctl.tcl = h("span", { class: "mono muted" }, "0:00.0");
    const aspSeg = seg(["9:16", "1:1", "16:9"].map((a) => [a, a]), aspect, (a) => { aspect = a; paint(); }, "Output frame");
    const only = switchEl("Show output only", false, (v) => { outputOnly = v; paint(); });
    ctl.only = only;
    ctl.head = h("div", { class: "lp-head" });
    ctl.pts = h("div", { class: "lp-pts" });
    ctl.tl = h("div", { class: "lp-tl", role: "group", "aria-label": "Clip timeline. Click to seek." }, ctl.pts, ctl.head);
    wireTimeline();
    clear(host).append(h("div", { class: "row between wrap" }, aspSeg, only.el), ctl.stage,
      h("div", { class: "row between" }, ctl.play, ctl.tcl, h("span", { class: "mono muted" }, fmtTime(len(), true))), ctl.tl);
    video.addEventListener("loadedmetadata", () => { ctl.stage.style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`; seek(0); });
    video.addEventListener("play", () => { setPlayIcon(); loop(); });
    video.addEventListener("pause", () => { setPlayIcon(); paint(); });
    video.addEventListener("seeked", paint);
    video.addEventListener("seeking", () => state.onSeek && state.onSeek());
    wireCrop();
    new ResizeObserver(paint).observe(ctl.stage);
    drawPoints(); paint();
  }
  const setPlayIcon = () => { clear(ctl.play).append(icon(video.paused ? "play" : "pause")); ctl.play.setAttribute("aria-label", video.paused ? "Play" : "Pause"); };
  function play() { if (relT() >= len() - 0.05 || relT() < -0.05) seek(0); video.play().catch(() => {}); }
  function seek(rel) { video.currentTime = proxyT(clamp(rel, 0, len())); }
  function loop() {
    cancelAnimationFrame(raf);
    const step = () => {
      if (video.paused) return;
      if (relT() >= len()) { video.pause(); seek(len()); return; }
      paint(); raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
  }

  // ---- painting ----
  function win(rel) {
    const p = cur.reframe === "manual" ? pathAt(cur.path, rel) : { x: 0.5, y: 0.5, zoom: 1 };
    const [sw, sh] = sdim(), f = winFrac(aspect, sw, sh, p.zoom);
    return { ...f, cx: clamp(p.x, f.w / 2, 1 - f.w / 2), cy: clamp(p.y, f.h / 2, 1 - f.h / 2) };
  }
  function paint() {
    if (!video || !ctl.stage) return;
    const rel = clamp(relT(), 0, len()), split = cur.reframe === "split" && aspect !== "16:9";
    const w = win(rel), full = outputOnly && !split, pc = (v) => `${r3(v * 100)}%`;
    ctl.only.input.disabled = split;
    ctl.stage.classList.toggle("out", full);
    ctl.stage.style.aspectRatio = full ? OUT[aspect].join(" / ") : `${sdim()[0]} / ${sdim()[1]}`;
    ctl.stage.style.maxWidth = `${64 * (full ? OUT[aspect][0] / OUT[aspect][1] : sdim()[0] / sdim()[1])}vh`;
    Object.assign(video.style, full ? { width: pc(1 / w.w), height: pc(1 / w.h), left: pc(-(w.cx - w.w / 2) / w.w), top: pc(-(w.cy - w.h / 2) / w.h) } : { width: "100%", height: "100%", left: "0", top: "0" });
    // timeline zoom edit at this moment ({z, cx, cy} or null): scale the picture in output view, shrink the frame outline otherwise
    const zz = state.zoomFn ? state.zoomFn(cur.start + rel) : null;
    // split view has no single output frame, so there the footage itself is scaled as an approximation
    if (zz && (full || split)) { video.style.transformOrigin = full ? `${pc((zz.cx + (w.cx - w.w / 2) / w.w) * w.w)} ${pc((zz.cy + (w.cy - w.h / 2) / w.h) * w.h)}` : `${pc(zz.cx)} ${pc(zz.cy)}`; video.style.transform = `scale(${r3(zz.z)})`; }
    else { video.style.transform = ""; video.style.transformOrigin = ""; }
    const zs = zz && !full && !split ? { l: zz.cx * w.w * (1 - 1 / zz.z), t: zz.cy * w.h * (1 - 1 / zz.z), k: 1 / zz.z } : { l: 0, t: 0, k: 1 };
    ctl.crop.style.display = full || split ? "none" : "block";
    Object.assign(ctl.crop.style, { left: pc(w.cx - w.w / 2 + zs.l), top: pc(w.cy - w.h / 2 + zs.t), width: pc(w.w * zs.k), height: pc(w.h * zs.k) });
    ctl.crop.classList.toggle("fixed", cur.reframe !== "manual");
    Object.assign(ctl.capwin.style, full ? { left: "0", top: "0", width: "100%", height: "100%" } : { left: pc(w.cx - w.w / 2), top: pc(w.cy - w.h / 2), width: pc(w.w), height: pc(w.h) });
    ctl.capwin.style.display = split ? "none" : "block";
    for (const k of ["cam", "game"]) {
      const b = cur[k], el = ctl.boxes[k];
      el.style.display = split && (b || (k === "game")) ? "block" : "none";
      const bb = b || { x: 0, y: 0, w: 1, h: 1 };
      Object.assign(el.style, { left: pc(bb.x), top: pc(bb.y), width: pc(bb.w), height: pc(bb.h) });
      el.classList.toggle("auto", !b);
    }
    paintCaption();
    const t = relT();
    ctl.head.style.left = pc(clamp(t, 0, len()) / len());
    ctl.tcl.textContent = fmtTime(clamp(t, 0, len()), true);
    if (state.onPaint) state.onPaint(cur.start + clamp(t, 0, len()), !video.paused);
  }
  function paintCaption() {
    const m = CAP_M[aspect], [ow, oh] = OUT[aspect], hgt = ctl.capwin.clientHeight;
    const vis = words.filter((w) => inRange(w) && !w.cut);
    const s = cur.start + relT();
    let idx = -1;
    for (let i = 0; i < vis.length; i++) { if (vis[i].start <= s) idx = i; else break; }
    if (idx >= 0 && s > vis[idx].end + 0.6) idx = -1;
    const n = 3, g = idx < 0 ? null : vis.slice(Math.floor(idx / n) * n, Math.floor(idx / n) * n + n), hi = idx < 0 ? 0 : idx - Math.floor(idx / n) * n;
    const key = `${g ? g.map((x) => x.text).join("|") : ""}#${hi}#${cur.caption}`;
    const fs = hgt * (90 * CAP_FS[aspect] * cur.size) / oh;
    const side = ow === 1080 ? 7.5 : 16;
    Object.assign(ctl.line.style, { fontSize: `${fs}px`, left: `${side}%`, right: `${side}%`, top: cur.position === "top" ? `${m[1] * 100}%` : cur.position === "middle" ? "50%" : "auto",
      bottom: cur.position === "bottom" ? `${m[0] * 100}%` : "auto", transform: cur.position === "middle" ? "translateY(-50%)" : "none" });
    if (key !== capKey) { capKey = key; clear(ctl.line); if (g) ctl.line.append(capSample(cur.caption, g.map((x) => x.text), hi)); }
  }

  // ---- keyframes ----
  const sorted = () => { const s = sel >= 0 ? cur.path[sel] : null; cur.path.sort((a, b) => a.t - b.t); sel = s ? cur.path.indexOf(s) : -1; };
  function edit() { // the point being edited; creates one at the playhead when none is selected
    if (cur.reframe !== "manual") onManual();
    if (sel < 0 || !cur.path[sel]) {
      if (cur.path.length >= 50) return cur.path[cur.path.length - 1];
      addPoint(); }
    return cur.path[sel];
  }
  function addPoint() {
    if (cur.reframe !== "manual") onManual();
    const t = r3(clamp(relT(), 0, len())), near = cur.path.findIndex((p) => Math.abs(p.t - t) < 0.05);
    if (near >= 0) { sel = near; } else {
      if (cur.path.length >= 50) return;
      const p = pathAt(cur.path, t); cur.path.push({ t, x: r3(p.x), y: r3(p.y), zoom: r3(p.zoom) }); sorted(); sel = cur.path.findIndex((q) => q.t === t);
    }
    changed();
  }
  function delPoint() { if (sel < 0) return; cur.path.splice(sel, 1); sel = -1; changed(); }
  function changed() { drawPoints(); paint(); drawControls(); onChange(); }
  function drawPoints() {
    if (!ctl.pts) return;
    clear(ctl.pts);
    cur.path.forEach((p, i) => {
      const b = h("button", { class: "lp-pt", type: "button", "aria-pressed": String(i === sel), "aria-label": `Keyframe ${i + 1} at ${fmtTime(p.t, true)}. Arrow keys retime, Delete removes.`, style: { left: `${(p.t / len()) * 100}%` } });
      b.addEventListener("pointerdown", (e) => {
        e.stopPropagation(); b.setPointerCapture(e.pointerId); sel = i; seek(p.t); b.dataset.drag = "1"; b.dataset.moved = "";
        [...ctl.pts.children].forEach((c, k) => c.setAttribute("aria-pressed", String(k === i))); drawControls();
      });
      b.addEventListener("pointermove", (e) => {
        if (!b.dataset.drag) return;
        const r = ctl.tl.getBoundingClientRect(); p.t = r3(clamp((e.clientX - r.left) / r.width, 0, 1) * len());
        b.dataset.moved = "1"; b.style.left = `${(p.t / len()) * 100}%`; seek(p.t);
      });
      b.addEventListener("pointerup", () => { if (b.dataset.drag && b.dataset.moved) { sorted(); onChange(); drawPoints(); } delete b.dataset.drag; });
      b.addEventListener("keydown", (e) => {
        if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); sel = i; delPoint(); return; }
        const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (!d) return;
        e.preventDefault(); sel = i; p.t = r3(clamp(p.t + d * (e.shiftKey ? 1 : 0.1), 0, len())); sorted(); seek(p.t); changed();
        ctl.pts.children[sel] && ctl.pts.children[sel].focus();
      });
      ctl.pts.append(b);
    });
  }
  function wireTimeline() {
    let down = false;
    const to = (e) => { const r = ctl.tl.getBoundingClientRect(); video.pause(); seek(clamp((e.clientX - r.left) / r.width, 0, 1) * len()); };
    ctl.tl.addEventListener("pointerdown", (e) => { down = true; ctl.tl.setPointerCapture(e.pointerId); sel = -1; drawPoints(); drawControls(); to(e); });
    ctl.tl.addEventListener("pointermove", (e) => { if (down) to(e); });
    ctl.tl.addEventListener("pointerup", () => { down = false; });
  }

  // ---- dragging the crop window / split boxes ----
  function wireCrop() {
    const c = ctl.crop;
    let st = null;
    const nudge = (dx, dy, dz) => {
      const p = edit(); if (!p) return;
      if (dz) p.zoom = r3(clamp(p.zoom + dz, 1, 2));
      p.x = r3(clamp(p.x + dx, 0, 1)); p.y = r3(clamp(p.y + dy, 0, 1)); changed();
    };
    c.addEventListener("pointerdown", (e) => {
      c.setPointerCapture(e.pointerId); video.pause();
      const p = edit(); if (!p) return;
      st = { x: e.clientX, y: e.clientY, px: p.x, py: p.y, p, r: ctl.stage.getBoundingClientRect() };
      e.preventDefault();
    });
    c.addEventListener("pointermove", (e) => {
      if (!st) return;
      st.p.x = r3(clamp(st.px + (e.clientX - st.x) / st.r.width, 0, 1)); st.p.y = r3(clamp(st.py + (e.clientY - st.y) / st.r.height, 0, 1));
      paint(); drawControls(); onChange();
    });
    c.addEventListener("pointerup", () => { st = null; drawPoints(); });
    // output-only: dragging the picture pans the window the opposite way
    ctl.stage.addEventListener("pointerdown", (e) => {
      if (!ctl.stage.classList.contains("out")) return;
      ctl.stage.setPointerCapture(e.pointerId); video.pause();
      const p = edit(); if (!p) return;
      const w = win(clamp(relT(), 0, len()));
      st = { x: e.clientX, y: e.clientY, px: p.x, py: p.y, p, r: ctl.stage.getBoundingClientRect(), w, out: true };
    });
    ctl.stage.addEventListener("pointermove", (e) => {
      if (!st || !st.out) return;
      st.p.x = r3(clamp(st.px - ((e.clientX - st.x) / st.r.width) * st.w.w, 0, 1)); st.p.y = r3(clamp(st.py - ((e.clientY - st.y) / st.r.height) * st.w.h, 0, 1));
      paint(); drawControls(); onChange();
    });
    ctl.stage.addEventListener("pointerup", () => { if (st && st.out) { st = null; drawPoints(); } });
    c.addEventListener("keydown", (e) => {
      const s = e.shiftKey ? 0.05 : 0.01;
      const m = { ArrowLeft: [-s, 0, 0], ArrowRight: [s, 0, 0], ArrowUp: [0, -s, 0], ArrowDown: [0, s, 0], "+": [0, 0, 0.05], "=": [0, 0, 0.05], "-": [0, 0, -0.05] }[e.key];
      if (m) { e.preventDefault(); nudge(...m); } else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); delPoint(); }
    });
  }
  function wireBox(k, el) {
    let st = null;
    const get = () => cur[k] || { x: 0, y: 0, w: 1, h: 1 };
    const set = (b) => { cur[k] = { x: r3(clamp(b.x, 0, 1 - b.w)), y: r3(clamp(b.y, 0, 1 - b.h)), w: r3(clamp(b.w, 0.05, 1)), h: r3(clamp(b.h, 0.05, 1)) }; paint(); onChange(); };
    el.addEventListener("pointerdown", (e) => { el.setPointerCapture(e.pointerId); st = { x: e.clientX, y: e.clientY, b: { ...get() }, rs: e.target.classList.contains("rs"), r: ctl.stage.getBoundingClientRect() }; e.preventDefault(); });
    el.addEventListener("pointermove", (e) => {
      if (!st) return;
      const dx = (e.clientX - st.x) / st.r.width, dy = (e.clientY - st.y) / st.r.height;
      set(st.rs ? { ...st.b, w: Math.min(st.b.w + dx, 1 - st.b.x), h: Math.min(st.b.h + dy, 1 - st.b.y) } : { ...st.b, x: st.b.x + dx, y: st.b.y + dy });
    });
    el.addEventListener("pointerup", () => { st = null; drawControls(); });
    el.addEventListener("keydown", (e) => {
      const s = e.shiftKey ? 0.05 : 0.01, b = { ...get() };
      const d = { ArrowLeft: [-s, 0], ArrowRight: [s, 0], ArrowUp: [0, -s], ArrowDown: [0, s] }[e.key]; if (!d) return;
      e.preventDefault();
      if (e.altKey) set({ ...b, w: b.w + d[0], h: b.h + d[1] }); else set({ ...b, x: b.x + d[0], y: b.y + d[1] });
    });
  }

  // ---- controls shown in the Frame section ----
  function drawControls() {
    clear(controls);
    if (!src) return;
    if (cur.reframe === "split") {
      controls.append(h("p", { class: "hint" }, "Drag the webcam and game boxes on the preview. Drag a corner handle to resize, or use the arrow keys (Alt with arrows resizes). Applies to 9:16 and 1:1; 16:9 stays a plain crop."),
        h("div", { class: "row wrap" },
          h("button", { class: "btn sm", type: "button", onclick: () => { cur.cam = cur.cam || { x: 0.02, y: 0.02, w: 0.25, h: 0.25 }; paint(); drawControls(); onChange(); } }, cur.cam ? "Webcam box set" : "Mark webcam"),
          h("button", { class: "btn sm", type: "button", disabled: !cur.cam, onclick: () => { cur.cam = null; paint(); drawControls(); onChange(); } }, "Clear webcam"),
          h("button", { class: "btn sm", type: "button", disabled: !!cur.game, onclick: () => { cur.game = { x: 0.15, y: 0.15, w: 0.7, h: 0.7 }; paint(); drawControls(); onChange(); } }, "Mark game area"),
          h("button", { class: "btn sm", type: "button", disabled: !cur.game, onclick: () => { cur.game = null; paint(); drawControls(); onChange(); } }, "Game: full frame")));
      return;
    }
    if (cur.reframe !== "manual") { controls.append(h("p", { class: "hint" }, cur.reframe === "auto" ? "Face tracking runs when you render, so this preview shows a centred frame. Pick Manual to place the frame yourself." : "Pick Manual to place the frame yourself.")); return; }
    const p = sel >= 0 ? cur.path[sel] : null;
    const zoom = h("input", { type: "range", min: 100, max: 200, step: 5, value: Math.round((p ? p.zoom : pathAt(cur.path, clamp(relT(), 0, len())).zoom) * 100), "aria-label": "Zoom",
      oninput: (e) => { const q = edit(); if (!q) return; q.zoom = r3(+e.target.value / 100); zv.textContent = `${e.target.value}%`; paint(); onChange(); drawPoints(); } });
    const zv = h("span", { class: "mono muted" }, `${zoom.value}%`);
    controls.append(
      h("p", { class: "hint" }, cur.path.length ? `${cur.path.length} ${cur.path.length === 1 ? "keyframe" : "keyframes"}${p ? `, point ${sel + 1} selected` : ""}. ${cur.path.length === 1 ? "One point keeps a fixed frame for the whole clip." : "The frame glides between points."}` : "Drag the frame on the preview to set it. Add more points at other times to make it pan."),
      h("div", { class: "stack", style: { gap: "4px" } }, h("div", { class: "row between" }, h("span", { class: "muted" }, "Zoom"), zv), zoom),
      h("div", { class: "row wrap" },
        h("button", { class: "btn sm", type: "button", onclick: addPoint }, icon("plus"), "Add point"),
        h("button", { class: "btn sm", type: "button", disabled: sel < 0, onclick: delPoint }, icon("trash"), "Remove point"),
        h("button", { class: "btn sm", type: "button", disabled: !cur.path.length, onclick: () => { cur.path.length = 0; sel = -1; changed(); } }, "Clear all")));
  }
  state.paint = paint; state.pause = () => video && video.pause();
  // timeline hooks: source-second clock, seek and play state of the preview (null/false until the footage is ready)
  state.time = () => (video && ctl.stage ? cur.start + clamp(relT(), 0, len()) : null);
  state.seekTo = (s) => { if (video && ctl.stage) seek(clamp(s - cur.start, 0, len())); };
  state.playing = () => !!video && !video.paused;
  state.onPaint = null; state.onSeek = null; state.zoomFn = null;
  return state;
}
