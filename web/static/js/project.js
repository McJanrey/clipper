import { h, api, icon, clear, toast, copyText, fmtDate, fmtDur, fmtEta, thumbEl, skeletons, emptyState, errorState, confirmDialog, promptDialog, menu, modal, clipUrl, fmtTime } from "./core.js";
import { deleteProject } from "./projects.js";

// A clip and its re-rendered versions are separate entries linked by `parent` (base name).
export function clipFamilies(clips) {
  const byBase = new Map(clips.map((c) => [c.base || c.file, c]));
  const rootOf = (c) => { let n = 0; while (c.parent && byBase.has(c.parent) && n++ < 50) c = byBase.get(c.parent); return c.base || c.file; };
  const fam = new Map();
  clips.forEach((c) => { const r = rootOf(c); if (!fam.has(r)) fam.set(r, []); fam.get(r).push(c); });
  return [...fam.values()].map((list) => {
    list.sort((a, b) => (a.version || 1) - (b.version || 1));
    const latest = list[list.length - 1];
    const score = Math.max(...list.map((c) => c.score || 0));
    return { list, latest, root: list[0], score };
  }).sort((a, b) => b.score - a.score);
}

export async function ytText(pid, c) {
  if (c.yt_title) return { title: c.yt_title, description: c.yt_description || "" };
  const ex = await api(`/api/clips/${encodeURIComponent(pid)}/${encodeURIComponent(c.file)}/export`);
  const txt = (await (await fetch(ex.youtube_txt)).text()).replace(/\r\n/g, "\n"); // Windows writes CRLF
  const m = /^TITLE\n([\s\S]*?)\n\nDESCRIPTION\n([\s\S]*)$/.exec(txt.trim());
  return m ? { title: m[1].trim(), description: m[2].trim() } : { title: c.title || "", description: txt.trim() };
}

// Upload as a private Short that YouTube publishes at the chosen US Eastern time.
async function scheduleDialog(pid, c) {
  let st = {}, slot = {}, text = { title: c.title || "", description: "" };
  try { [st, slot, text] = await Promise.all([api("/api/youtube/status"), api(`/api/youtube/next-slot?pid=${encodeURIComponent(pid)}`), ytText(pid, c)]); }
  catch (e) { toast(e.message, "error"); return; }
  const block = !st.connected ? "Connect YouTube on the Sources page first." : !st.can_upload ? "Reconnect YouTube to allow scheduling." : slot.blocked;
  const count = (el, max) => h("small", { class: "num" }, `${el.value.length}/${max}`);
  const title = h("input", { class: "input", value: text.title, maxlength: 100, "aria-label": "YouTube title" });
  const desc = h("textarea", { class: "textarea", rows: 5, maxlength: 5000, "aria-label": "YouTube description" }, text.description);
  const when = h("input", { class: "input", type: "datetime-local", value: slot.et, "aria-label": "Publish time, Eastern time" });
  const tc = count(title, 100), dc = count(desc, 5000), msg = h("p", { class: "hint", role: "status" });
  title.addEventListener("input", () => { tc.textContent = `${title.value.length}/100`; });
  desc.addEventListener("input", () => { dc.textContent = `${desc.value.length}/5000`; });
  const go = h("button", { class: "btn primary", disabled: !!block, onclick: async () => {
    go.disabled = true; msg.textContent = "Uploading 0%";
    try {
      const { job } = await api("/api/youtube/schedule", { method: "POST", body: { pid, file: c.file, title: title.value, description: desc.value, publish_at: when.value } });
      for (;;) {
        await new Promise((r) => setTimeout(r, 1000));
        const j = await api(`/api/youtube/schedule/${job}`);
        if (j.status === "running") { msg.textContent = `Uploading ${j.pct}%`; continue; }
        if (j.status === "error") throw new Error(j.error);
        close();
        toast(j.result.warning || `Scheduled for ${j.result.label}`, j.result.warning ? "error" : "ok");
        return;
      }
    } catch (e) { msg.textContent = ""; go.disabled = !!block; toast(e.message, "error"); }
  } }, "Schedule Short");
  const { close } = modal(h("div", { class: "dlg" }, h("h2", null, "Schedule on YouTube"),
    block ? h("p", { class: "hint", role: "alert", style: { color: "#ff8a8e" } }, block) : null,
    h("label", { class: "field" }, h("span", null, "Title"), title, tc),
    h("label", { class: "field" }, h("span", null, "Description"), desc, dc),
    h("label", { class: "field" }, h("span", null, "Eastern time (ET)"), when, h("small", null, slot.learned ? `Suggested from your best slot: ${slot.label}` : `Suggested: ${slot.label}`)),
    h("p", { class: "hint" }, "Uploads now as private. YouTube makes it public at this time."), msg,
    h("div", { class: "foot" }, h("button", { class: "btn", onclick: () => close() }, "Cancel"), go)), { label: "Schedule on YouTube" });
}

const BARS = [["hook", "Hook"], ["flow", "Flow"], ["value", "Value"], ["trend", "Trend"]];

export function scoreBars(c) {
  return c.hook == null ? null : h("div", { class: "mini", title: c.score_reason || "" }, BARS.map(([k, l]) =>
    h("div", { class: (c[k] || 0) >= 85 ? "hi" : "" }, h("span", { class: "lab" }, l, h("b", null, String(c[k] ?? 0))),
      h("span", { class: "track" }, h("i", { style: { width: `${Math.max(0, Math.min(100, c[k] || 0))}%`, display: "block" } })))));
}

// Big centred player for one clip: sound on, native controls, full screen, Esc or click outside closes.
function openViewer(pid, c) {
  const v = h("video", { src: clipUrl(pid, c.file), controls: true, autoplay: true, playsinline: true, class: "viewer-video", "aria-label": c.title || "Clip" });
  const close = () => { v.pause(); dlg.close(); dlg.remove(); };
  const fs = h("button", { class: "btn sm", onclick: () => (v.requestFullscreen ? v.requestFullscreen() : null)?.catch?.(() => {}) }, icon("maximize"), "Full screen");
  const dlg = h("dialog", { class: "viewer", "aria-label": c.title || "Clip viewer" },
    h("div", { class: "viewer-box" }, v,
      h("div", { class: "viewer-bar" }, h("strong", { class: "viewer-title" }, c.title || "Clip"),
        h("div", { class: "row" }, fs, h("button", { class: "btn sm", onclick: close, "aria-label": "Close viewer" }, icon("x"), "Close")))));
  dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
  dlg.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
  document.body.append(dlg);
  dlg.showModal();
  v.play().catch(() => { v.muted = true; v.play().catch(() => {}); });
}

export function clipCard(pid, fam, onChange) {
  const c = fam.latest;
  const media = h("div", { class: "media" });
  const poster = h("img", { src: clipUrl(pid, c.poster || c.file.replace(/\.mp4$/, ".jpg")), alt: "", loading: "lazy", decoding: "async" });
  poster.addEventListener("error", () => { poster.style.opacity = "0"; });
  media.append(poster);
  let vid = null;
  // Hover previews muted; a click plays with sound (a click is the user gesture browsers need for audio).
  const playBtn = h("button", { class: "play", "aria-label": `Play ${c.title} with sound`, onclick: (e) => {
    e.stopPropagation();
    if (vid && !vid.muted && !hoverPlay) return stop();
    hoverPlay = false;   // a click means "keep playing with sound" even after the mouse leaves
    go(true);
  } }, icon("play"));
  function go(sound = false) {
    if (!vid) {
      vid = h("video", { src: clipUrl(pid, c.file), loop: true, playsinline: true, preload: "auto" });
      media.insertBefore(vid, playBtn);
    }
    vid.muted = !sound;
    if (sound) vid.currentTime = 0;
    vid.play().catch(() => {});
    playBtn.replaceChildren(icon("pause"));
    playBtn.setAttribute("aria-label", sound ? `Stop ${c.title}` : `Play ${c.title} with sound`);
  }
  function stop() { if (vid) { vid.pause(); vid.remove(); vid = null; playBtn.replaceChildren(icon("play")); playBtn.setAttribute("aria-label", `Play ${c.title} with sound`); } }
  // Hover plays with sound once the user has clicked anywhere in the app (browsers block audio
  // before that); before the first click it previews muted. Leaving the card stops a hover preview.
  let hoverPlay = false;
  media.addEventListener("mouseenter", () => {
    if (vid) return;
    hoverPlay = true;
    go(!!(navigator.userActivation && navigator.userActivation.hasBeenActive));
    vid && vid.play().catch(() => { if (vid) { vid.muted = true; vid.play().catch(() => {}); } });
  });
  media.addEventListener("mouseleave", () => { if (vid && (hoverPlay || vid.muted)) stop(); hoverPlay = false; });
  // Clicking the video (not the play button) opens a big centred viewer with sound + full screen.
  media.addEventListener("click", () => { stop(); openViewer(pid, c); });
  media.style.cursor = "zoom-in";
  media.append(playBtn);
  const s = c.score || 0;
  if (s > 0) media.append(h("span", { class: `score num ${s >= 85 ? "hi" : ""}`, title: c.score_reason || "" }, String(s), h("small", null, "/100")));
  if (fam.list.length > 1) media.append(h("span", { class: "chip ver mono" }, `v${c.version || 1}`));
  if (c.duration) media.append(h("span", { class: "dur" }, fmtDur(c.duration)));

  const bars = scoreBars(c);

  const dl = h("button", { class: "btn icon-btn sm", "aria-label": "Download", title: "Download", "aria-haspopup": "menu", onclick: () => {
    const items = Object.entries(c.files || { "9:16": c.file }).map(([a, f]) => ({ label: `Video ${a}`, icon: "film", href: clipUrl(pid, f), download: true }));
    if (c.srt) items.push({ sep: true }, { label: "Captions (.srt)", icon: "file", href: clipUrl(pid, c.srt), download: true });
    menu(dl, items);
  } }, icon("download"));
  const cp = h("button", { class: "btn icon-btn sm", "aria-label": "Copy title or description", title: "Copy title or description", "aria-haspopup": "menu", onclick: () => {
    const get = async (k, what) => { try { const t = await ytText(pid, c); await copyText(t[k], what); } catch (e) { toast(e.message, "error"); } };
    menu(cp, [{ label: "Copy title", icon: "type", onClick: () => get("title", "Title") }, { label: "Copy description", icon: "file", onClick: () => get("description", "Description") }]);
  } }, icon("copy"));
  const sch = h("button", { class: "btn icon-btn sm", "aria-label": "Schedule on YouTube", title: "Schedule on YouTube", onclick: () => scheduleDialog(pid, c) }, icon("calendar"));
  const del = h("button", { class: "btn icon-btn sm danger", "aria-label": "Delete clip", title: "Delete", onclick: async () => {
    const ok = await confirmDialog({ title: "Delete this clip?", body: `"${c.title}"${fam.list.length > 1 ? ` (version ${c.version || 1})` : ""} will be removed. Other versions stay. This cannot be undone.`, confirm: "Delete clip", danger: true });
    if (!ok) return;
    try { await api(`/api/clips/${encodeURIComponent(pid)}/${encodeURIComponent(c.file)}`, { method: "DELETE" }); toast("Clip deleted"); onChange && onChange(); } catch (e) { toast(e.message, "error"); }
  } }, icon("trash"));

  const about = c.reason && c.reason !== "interval" && !c.reason.startsWith("edited") ? h("p", { class: "about" }, c.reason) : null;
  const why = c.score_reason && c.score_reason !== c.reason && s > 0 ? h("p", { class: "why" }, h("b", null, `Why ${s}: `), c.score_reason) : null;

  const dup = c.dup_check && c.dup_check.verdict === "duplicate"
    ? h("div", { class: "row wrap" }, h("span", { class: "chip neg", title: "Other channels already posted this moment in the last 48 hours, so auto-post skipped it." }, `Already posted by ${c.dup_check.hits} channels`)) : null;

  const weak = c.weak_open
    ? h("div", { class: "row wrap" }, h("span", { class: "chip", title: "The first frame is dark or empty and no better start was found within 2 seconds. Score lowered by 10." }, "Weak opening")) : null;

  return h("article", { class: "clip" }, media, h("div", { class: "body" }, h("h3", { title: c.title }, c.title || "Clip"), dup, weak, about, why, bars,
    h("div", { class: "faint num", style: { fontSize: "12px" } }, `${fmtTime(c.start)} to ${fmtTime(c.end)} in source`),
    h("div", { class: "acts" }, h("a", { class: "btn sm", href: `#/clip/${encodeURIComponent(pid)}/${encodeURIComponent(c.file)}` }, icon("pencil"), "Edit"), dl, cp, sch, del)));
}

const STEPS = ["Download", "Transcribe", "Find moments", "Render"];
const stepOf = (pct) => (pct < 12 ? 0 : pct < 45 ? 1 : pct < 60 ? 2 : 3);

export async function render(page, pid) {
  let es = null, poll = null, destroyed = false;
  const head = h("div"), prog = h("div"), body = h("div");
  page.append(h("a", { class: "back", href: "#/projects" }, icon("left"), "Projects"), head, prog, body);

  async function getProject() {
    for (let i = 0; i < 6; i++) {
      try { return await api(`/api/projects/${encodeURIComponent(pid)}`); }
      catch (e) { if (i === 5 || !/not found/i.test(e.message)) throw e; await new Promise((r) => setTimeout(r, 500)); }
    }
  }

  async function load() {
    clear(body).append(h("div", { class: "cgrid" }, skeletons(6, "skel", { aspectRatio: "9/16", borderRadius: "12px" })));
    let p;
    try { p = await getProject(); } catch (e) { clear(head); clear(body).append(errorState(e.message, load)); return; }
    drawHead(p);
    if (p.status === "running" && p.mode === "live") {
      // a live session has no single job to wait for: new clips appear on reload
      clear(prog).append(h("div", { class: "card progress-card", role: "status" },
        h("div", { class: "row" }, h("span", { class: "status-dot run" }), h("strong", { style: { fontWeight: 500 } }, "Live: recording"),
          h("span", { class: "faint" }, `${p.clips.length} clips so far. New ones appear when you reopen this page.`))));
    } else if (p.status === "running") { watch(); }
    else { clear(prog); }
    drawClips(p);
  }

  const countLabel = (p) => {
      const n = clipFamilies(p.clips || []).length, v = (p.clips || []).length;
      return v > n ? `${n} ${n === 1 ? "clip" : "clips"}, ${v} versions` : `${n} ${n === 1 ? "clip" : "clips"}`;
    };
  function drawHead(p) {
    const src = (p.source || "").replace(/^https?:\/\//, "").slice(0, 60);
    const rename = h("button", { class: "btn icon-btn sm ghost", "aria-label": "Rename project", title: "Rename", onclick: async () => {
      const t = await promptDialog({ title: "Rename project", label: "Name", value: p.title }); if (!t) return;
      try { await api(`/api/projects/${encodeURIComponent(pid)}`, { method: "PUT", body: { title: t } }); toast("Project renamed"); load(); } catch (e) { toast(e.message, "error"); }
    } }, icon("pencil"));
    const [dot, label] = ({ done: ["pos", "Done"], running: ["run", "Processing"], failed: ["neg", "Failed"], stopped: ["neg", "Stopped"] })[p.status] || ["", p.status];
    clear(head).append(h("div", { class: "proj-head" }, thumbEl(p.thumbnail, "film", p.duration),
      h("div", null, h("div", { class: "row" }, h("h1", null, p.title), rename),
        h("div", { class: "proj-meta" }, h("span", { class: "chip" }, h("i", { class: `status-dot ${dot}` }), label),
          h("span", { class: "chip num" }, countLabel(p)), h("span", { class: "chip" }, fmtDate(p.created)),
          src ? h("span", { class: "chip", title: p.source }, src) : null)),
      h("div", { class: "row wrap" },
        p.clip_count ? h("a", { class: "btn", href: `/api/projects/${encodeURIComponent(pid)}/export.zip`, download: "" }, icon("archive"), "Export zip") : null,
        h("button", { class: "btn danger", onclick: async () => { if (await deleteProject(p)) location.hash = "#/projects"; } }, icon("trash"), "Delete"))));
  }

  // "Find every moment where ...": the server asks the local LLM, renders matches as new clips, progress shows in the usual card
  function findBox(p) {
    if (p.mode === "live" || p.status === "running") return "";  // live sessions have no single source to cut from; "" because append(null) prints "null"
    const q = h("input", { class: "input", maxlength: 300, placeholder: "Find moments, e.g. every time he roasts a spending habit", "aria-label": "Find moments by description" });
    const go = h("button", { class: "btn", type: "submit" }, icon("search"), "Find");
    return h("form", { class: "row", style: { margin: "0 0 16px" }, onsubmit: async (e) => {
      e.preventDefault();
      if (q.value.trim().length < 3) return;
      go.disabled = true;
      try { await api(`/api/projects/${encodeURIComponent(pid)}/find`, { method: "POST", body: { query: q.value } }); load(); }
      catch (err) { toast(err.message, "error"); go.disabled = false; }
    } }, q, go);
  }

  function drawClips(p) {
    clear(body);
    // a live session stays "running" for the whole stream: show its clips as they land
    if (p.status === "running" && !p.clips.length) { body.append(h("div", { class: "cgrid" }, skeletons(5, "skel", { aspectRatio: "9/16", borderRadius: "12px" }))); return; }
    if (!p.clips.length) {
      body.append(emptyState({ ic: "film", title: p.status === "failed" ? "No clips were made" : "No clips in this project",
        text: p.status === "failed" ? "The run ended without clips. Check that the link works and try a lower minimum score." : "Every moment scored below the minimum, or the clips were deleted.",
        action: h("a", { class: "btn primary", href: "#/" }, icon("plus"), "Start a new project") }));
      return;
    }
    const fams = clipFamilies(p.clips);
    body.append(findBox(p), h("div", { class: "section-title" }, h("span", null, "Clips"), h("span", { class: "faint", style: { fontSize: "13px" } }, `Best score first`)),
      h("div", { class: "cgrid" }, fams.map((f) => clipCard(pid, f, load))));
  }

  function card(stage, pct, eta, state) {
    const step = stepOf(pct);
    clear(prog).append(h("div", { class: "card progress-card", role: "status", "aria-live": "polite" },
      h("div", { class: "row between wrap" }, h("div", { class: "row" }, state === "failed" ? icon("alert") : h("span", { class: `status-dot ${state === "done" ? "pos" : "run"}` }), h("strong", { style: { fontWeight: 500 } }, stage || "Starting")),
        h("div", { class: "row mono muted" }, h("span", { class: "num" }, `${pct}%`), eta ? h("span", { class: "faint" }, fmtEta(eta)) : null)),
      h("div", { class: `bar ${state === "failed" ? "fail" : state === "done" ? "done" : ""}` }, h("i", { style: { width: `${pct}%` } })),
      h("div", { class: "steps" }, STEPS.map((s, i) => h("div", { class: `step ${i < step || state === "done" ? "done" : i === step && state !== "failed" ? "on" : ""}` }, h("i"), s)))));
  }

  function watch() {
    card("Starting", 2, 0, "run");
    let finished = false;
    const done = async (status) => {
      if (destroyed || finished) return;
      finished = true;
      es && es.close(); clearInterval(poll);
      if (status === "failed") { card("The run failed", 100, 0, "failed"); toast("The run failed", "error"); }
      else { clear(prog); toast("Clips are ready"); }
      try { const p = await getProject(); drawHead(p); drawClips(p); } catch (e) { clear(body).append(errorState(e.message, load)); }
    };
    es = new EventSource(`/api/events/${encodeURIComponent(pid)}`);
    es.onmessage = (ev) => {
      const d = JSON.parse(ev.data);
      if (d.status === "done" || d.status === "failed") { done(d.status); return; }
      card(d.stage, d.pct, d.eta, "run");
    };
    es.onerror = () => {};
    // the stream can drop or end early; the job record is the source of truth
    poll = setInterval(async () => {
      try {
        const j = await api(`/api/jobs/${encodeURIComponent(pid)}`);
        if (j.status === "running") card(j.stage, j.pct, j.eta, "run"); else done(j.status);
      } catch { /* retry on next tick */ }
    }, 3000);
  }

  await load();
  return { destroy() { destroyed = true; es && es.close(); clearInterval(poll); } };
}
