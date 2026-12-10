// Shared helpers. Untrusted text (titles, yt-dlp output, LLM text) only ever goes through text nodes:
// h() has no HTML-string path, so nothing here can inject markup.
import { icon } from "./icons.js";

export { icon };

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked" || k === "disabled" || k === "selected" || k === "open") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  append(el, kids);
  return el;
}
export function append(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}
export const $ = (s, r = document) => r.querySelector(s);
export const $$ = (s, r = document) => [...r.querySelectorAll(s)];
export const clear = (el) => { el.replaceChildren(); return el; };

// ---------- formatting ----------
export function fmtTime(s, ms = false) {
  s = Math.max(0, +s || 0);
  const m = Math.floor(s / 60), sec = s - m * 60;
  const t = ms ? sec.toFixed(1).padStart(4, "0") : String(Math.floor(sec)).padStart(2, "0");
  return `${m}:${t}`;
}
export function fmtDur(s) {
  s = Math.round(+s || 0);
  if (!s) return "";
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  return hh ? `${hh}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}` : `${mm}:${String(ss).padStart(2, "0")}`;
}
export const fmtEta = (s) => (!s ? "" : s > 90 ? `about ${Math.round(s / 60)} min left` : `about ${s} s left`);
export function fmtDate(t) {
  if (!t) return "";
  const d = new Date(t * 1000);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}
export const fmtNum = (n) => (+n || 0).toLocaleString();

// ---------- api ----------
export async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) { o.body = JSON.stringify(opts.body); o.headers["Content-Type"] = "application/json"; }
  let r;
  try { r = await fetch(path, o); } catch { throw new Error("Cannot reach the Clipper server"); }
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json().catch(() => ({})) : await r.text();
  if (!r.ok) {
    const msg = (data && (data.error || (data.errors && data.errors.join(", ")) || data.detail)) || `Request failed (${r.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}
export const clipUrl = (pid, f) => `/clips/${encodeURIComponent(pid)}/${encodeURIComponent(f)}`;

// ---------- feedback ----------
export function toast(msg, kind = "ok") {
  const host = $("#toasts");
  const t = h("div", { class: `toast ${kind}`, role: kind === "error" ? "alert" : "status" }, icon(kind === "error" ? "alert" : "check"), h("span", null, msg));
  host.append(t);
  setTimeout(() => t.remove(), kind === "error" ? 6000 : 3200);
}
export async function copyText(text, what, message) {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
    else {
      const ta = h("textarea", { value: text, style: { position: "fixed", opacity: "0" } });
      document.body.append(ta); ta.select(); document.execCommand("copy"); ta.remove();
    }
    toast(message || `${what} copied`);
  } catch { toast("Copy failed", "error"); }
}

export function modal(content, { wide = false, label = "Dialog" } = {}) {
  const dlg = h("dialog", { class: wide ? "wide" : "", "aria-label": label }, content);
  document.body.append(dlg);
  const close = () => { dlg.close(); };
  dlg.addEventListener("close", () => dlg.remove());
  dlg.showModal();
  return { dlg, close };
}
export function confirmDialog({ title, body, confirm = "Confirm", danger = false }) {
  return new Promise((res) => {
    let ok = false;
    const { dlg, close } = modal(h("div", { class: "dlg" },
      h("h2", null, title), h("p", { class: "muted" }, body),
      h("div", { class: "foot" },
        h("button", { class: "btn", onclick: () => close() }, "Cancel"),
        h("button", { class: `btn ${danger ? "danger" : "primary"}`, autofocus: true, onclick: () => { ok = true; close(); } }, confirm))), { label: title });
    dlg.addEventListener("close", () => res(ok));
  });
}
export function promptDialog({ title, label, value = "", confirm = "Save" }) {
  return new Promise((res) => {
    let out = null;
    const input = h("input", { class: "input", value, maxlength: 120, "aria-label": label });
    const submit = () => { if (input.value.trim()) { out = input.value.trim(); close(); } };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
    const { dlg, close } = modal(h("div", { class: "dlg" }, h("h2", null, title),
      h("label", { class: "field" }, h("span", null, label), input),
      h("div", { class: "foot" }, h("button", { class: "btn", onclick: () => close() }, "Cancel"),
        h("button", { class: "btn primary", onclick: submit }, confirm))), { label: title });
    dlg.addEventListener("close", () => res(out));
    input.select();
  });
}

let openMenuEl = null;
export function closeMenu() { if (openMenuEl) { openMenuEl.remove(); openMenuEl = null; } }
document.addEventListener("click", (e) => { if (openMenuEl && !openMenuEl.contains(e.target)) closeMenu(); }, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
export function menu(anchor, items) {
  closeMenu();
  const m = h("div", { class: "menu", role: "menu" }, items.map((it) => {
    if (it.sep) return h("div", { class: "sep" });
    const tag = it.href ? "a" : "button";
    return h(tag, { role: "menuitem", href: it.href, download: it.download ? "" : false, target: it.external ? "_blank" : false, onclick: () => { closeMenu(); it.onClick && it.onClick(); } },
      it.icon ? icon(it.icon) : null, it.label);
  }));
  document.body.append(m);
  const r = anchor.getBoundingClientRect(), mr = m.getBoundingClientRect();
  m.style.top = `${Math.min(r.bottom + 4, window.innerHeight - mr.height - 8)}px`;
  m.style.left = `${Math.max(8, Math.min(r.right - mr.width, window.innerWidth - mr.width - 8))}px`;
  openMenuEl = m;
  m.querySelector("button, a")?.focus();
}

// ---------- states ----------
export function skeletons(n, cls = "skel", style = {}) {
  return Array.from({ length: n }, () => h("div", { class: cls, style, "aria-hidden": "true" }));
}
export function emptyState({ ic = "film", title, text, action }) {
  return h("div", { class: "empty" }, icon(ic), h("h3", null, title), text ? h("p", null, text) : null, action || null);
}
export function errorState(msg, retry) {
  return h("div", { class: "error-state", role: "alert" }, icon("alert"),
    h("div", { class: "stack", style: { gap: "8px" } }, h("p", null, msg || "Something went wrong"),
      retry ? h("div", null, h("button", { class: "btn sm", onclick: retry }, icon("refresh"), "Try again")) : null));
}

// ---------- caption templates (swatch look only; the render itself is server side) ----------
export const CAPS = {
  karaoke: { name: "Karaoke", hi: "#fff000", font: "'Arial Black', Arial, sans-serif", up: true },
  beasty: { name: "Beasty", hi: "#00ff00", font: "Impact, 'Arial Narrow', sans-serif", up: true },
  pod: { name: "Pod", hi: "#ffff00", font: "'Arial Black', Arial, sans-serif", up: true },
  bounce: { name: "Bounce", hi: "#00a0f0", font: "'Arial Black', Arial, sans-serif", up: true },
  fire: { name: "Fire", hi: "#ff4500", font: "Impact, 'Arial Narrow', sans-serif", up: true },
  pop: { name: "Pop in", hi: "#fff000", font: "'Arial Black', Arial, sans-serif", up: true },
  box: { name: "Box", hi: "#ffe000", font: "'Arial Black', Arial, sans-serif", up: true, box: true },
  twoline: { name: "Two line", hi: "#fff000", font: "'Arial Black', Arial, sans-serif", up: true },
  emoji: { name: "Bold", hi: "#ffd700", font: "'Segoe UI', sans-serif", up: false, bold: true },
  minimal: { name: "Minimal", hi: "#ffffff", font: "Arial, sans-serif", up: false },
  hype: { name: "Gaming", hi: "#ff00ff", font: "Impact, 'Arial Narrow', sans-serif", up: true },
};
export function capSample(id, words = ["Clip", "this", "now"], hiIdx = 1) {
  const c = CAPS[id] || CAPS.karaoke;
  const wrap = h("b", { style: { fontFamily: c.font, fontWeight: c.bold ? 700 : 400, textTransform: c.up ? "uppercase" : "none", WebkitTextStroke: id === "minimal" ? "0" : "3px #000", paintOrder: "stroke fill", color: "#fff" } });
  words.forEach((w, i) => {
    const s = h("span", { style: i === hiIdx ? { color: c.hi, background: c.box ? "rgba(0,0,0,.65)" : "none", padding: c.box ? "0 3px" : "0" } : {} }, w);
    wrap.append(s, i < words.length - 1 ? " " : "");
  });
  return wrap;
}
export function capPicker(options, value, onChange) {
  const box = h("div", { class: "caps", role: "group", "aria-label": "Caption template" });
  const draw = (v) => {
    clear(box);
    options.forEach((id) => {
      const c = CAPS[id] || { name: id };
      box.append(h("button", { type: "button", class: "cap", "aria-pressed": String(id === v), onclick: () => { onChange(id); draw(id); } },
        h("div", { class: "sw" }, capSample(id, ["Clip", "this"], 1)), h("span", { class: "nm" }, c.name)));
    });
  };
  draw(value);
  return box;
}

export function aspectIcon(a) {
  const [w, hh] = a.split(":").map(Number), k = 14 / Math.max(w, hh);
  return h("i", { class: "aspect-ico", style: { width: `${w * k}px`, height: `${hh * k}px` } });
}

// small controls
export function switchEl(label, checked, onChange) {
  const input = h("input", { type: "checkbox", checked: !!checked, onchange: (e) => onChange && onChange(e.target.checked) });
  return { el: h("label", { class: "switch" }, input, h("i"), h("span", null, label)), input };
}
export function seg(options, value, onChange, label) {
  const el = h("div", { class: "seg", role: "group", "aria-label": label || "Options" });
  const draw = (v) => {
    clear(el);
    options.forEach(([val, text]) => el.append(h("button", { type: "button", "aria-pressed": String(val === v), onclick: () => { onChange(val); draw(val); } }, text)));
  };
  draw(value);
  return el;
}
export const LLMS = [
  { id: "llama3.1:8b", name: "Llama 3.1 8B", note: "Default. Best at picking moments and writing hooks, fits in 8 GB of video memory." },
  { id: "qwen2.5-coder:7b", name: "Qwen 2.5 Coder 7B", note: "Faster on short clips, weaker at titles. Also fits in 8 GB." },
];
export const store = {
  get(k, d) { try { const v = localStorage.getItem("clipper." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("clipper." + k, JSON.stringify(v)); } catch { /* storage may be blocked */ } },
};

export function thumbEl(src, fallbackIcon = "film", dur) {
  const t = h("div", { class: "thumb" });
  if (src) {
    const img = h("img", { src, alt: "", loading: "lazy", decoding: "async" });
    img.addEventListener("error", () => { img.remove(); t.prepend(icon(fallbackIcon)); });
    t.append(img);
  } else t.append(icon(fallbackIcon));
  if (dur) t.append(h("span", { class: "dur" }, fmtDur(dur)));
  return t;
}

// Looping sample caption in a 9:16 frame; redraw() after the template/position/size changes.
export function capPreview(get) {
  const el = h("div", { class: "cap-preview", "aria-hidden": "true" });
  const line = h("div", { class: "line" });
  el.append(line);
  const words = ["Watch", "what", "happens", "next"];
  let hi = 0, timer = null;
  const redraw = () => {
    const s = get();
    clear(line).append(capSample(s.id, words, hi % words.length));
    line.className = `line ${s.position || "bottom"}`;
    line.style.fontSize = `${13 * (s.size || 1)}px`;
  };
  redraw();
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) timer = setInterval(() => { hi++; redraw(); }, 700);
  return { el, redraw, stop: () => clearInterval(timer) };
}

// Template picker + live preview + position control, shared by Home, Settings and the editor.
export function capBlock({ options, id, position, size = 1, onId, onPos, extra }) {
  const state = { id, position, size };
  const pv = capPreview(() => state);
  const picker = capPicker(options, id, (v) => { state.id = v; pv.redraw(); onId(v); });
  const posSeg = seg([["top", "Top"], ["middle", "Middle"], ["bottom", "Bottom"]], position, (v) => { state.position = v; pv.redraw(); onPos(v); }, "Caption position");
  const el = h("div", { class: "stack" }, picker,
    h("div", { class: "cap-row" }, pv.el, h("div", { class: "stack" }, h("div", { class: "field" }, h("span", null, "Caption position"), posSeg), extra || null,
      h("p", { class: "hint" }, "The preview steps through the words the way captions play."))));
  return { el, stop: pv.stop, setSize(v) { state.size = v; pv.redraw(); } };
}
