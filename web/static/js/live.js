import { h, api, icon, clear, toast, confirmDialog, skeletons, emptyState, errorState } from "./core.js";

export async function render(page) {
  let timer = null, destroyed = false, seenEvent = 0, seeded = false;
  const warn = h("div"), chans = h("div", { class: "pgrid w340" }, skeletons(2, "skel", { height: "220px", borderRadius: "12px" }));
  const events = h("div", { class: "events", role: "log", "aria-label": "Recent activity" }), sessions = h("div", { class: "pgrid w280" });
  const err = h("p", { class: "hint", style: { color: "#ff8a8e" }, role: "alert" });

  // add form
  const platform = h("select", { class: "select", "aria-label": "Platform", onchange: () => { login.placeholder = platform.value === "youtube" ? "@handle or channel URL" : "Twitch channel name"; login.maxLength = platform.value === "youtube" ? 200 : 25; } },
    h("option", { value: "twitch" }, "Twitch"), h("option", { value: "youtube" }, "YouTube"));
  const login = h("input", { class: "input", maxlength: 25, placeholder: "Twitch channel name", "aria-label": "Channel login" });
  const num = (v, o) => h("input", { class: "input", type: "number", value: v, ...o });
  const chunk = num(10, { min: 1, max: 60 }), score = num(72, { min: 0, max: 100 }), max = num(20, { min: 1, max: 200 });
  const src = h("select", { class: "select" }, h("option", { value: "" }, "No profile (default credit)"));
  api("/api/sources").then((l) => l.forEach((p) => src.append(h("option", { value: p.slug }, p.name)))).catch(() => {});
  const f = (label, el) => h("label", { class: "field" }, h("span", null, label), el);
  const add = h("button", { class: "btn primary", onclick: async () => {
    add.setAttribute("aria-busy", "true"); err.textContent = "";
    try {
      const who = platform.value === "youtube" ? { platform: "youtube", url: login.value.trim() } : { login: login.value.trim() };
      await api("/api/live/channels", { method: "POST", body: { ...who, chunk_s: Math.round((+chunk.value || 10) * 60), min_score: +score.value, max_clips: +max.value, source_slug: src.value } });
      login.value = ""; toast("Channel added"); load();
    } catch (e) { err.textContent = e.message; } finally { add.removeAttribute("aria-busy"); }
  } }, icon("plus"), "Add channel");

  page.append(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Live"), h("p", null, "Watches public Twitch or YouTube channels without a login, records while they are live and clips each finished chunk. Nothing is uploaded anywhere."))),
    h("div", { class: "stack-lg" }, warn,
      h("section", { class: "panel stack" }, h("h2", null, "Watch a channel"),
        h("div", { class: "grid", style: { gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", alignItems: "end" } }, f("Platform", platform), f("Channel", login), f("Chunk (minutes)", chunk), f("Minimum score", score), f("Max clips per stream", max), f("Source profile", src), add), err),
      h("section", null, h("div", { class: "section-title" }, h("span", null, "Channels")), chans),
      h("section", null, h("div", { class: "section-title" }, h("span", null, "Sessions")), sessions),
      h("section", null, h("div", { class: "section-title" }, h("span", null, "Recent activity")), h("div", { class: "card", style: { padding: "12px" } }, events))));

  const busy = () => chans.contains(document.activeElement) && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);

  async function load() {
    clearTimeout(timer);
    if (destroyed) return;
    let d;
    try { d = await api("/api/live"); }
    catch (e) { clear(chans).append(errorState(e.message, load)); timer = setTimeout(load, 8000); return; }
    clear(warn);
    if (d.disk.paused) warn.append(h("div", { class: "notice", role: "alert" }, icon("alert"), h("p", null, `Recording is paused: ${d.disk.free_gb} GB free, the minimum is ${d.disk.min_free_gb} GB. Free some space or lower the limit in Settings.`)));
    if (!busy()) drawChannels(d);
    clear(events).append(...(d.events.length ? d.events.slice().reverse().map((e) => h("div", null, h("span", null, new Date(e.t * 1000).toLocaleTimeString() + "  "), e.msg)) : [h("span", null, "Nothing yet")]));
    d.events.forEach((e) => { if (e.id > seenEvent) { if (seeded && e.kind === "clips") toast(e.msg); seenEvent = e.id; } });
    seeded = true;
    loadSessions();
    timer = setTimeout(load, 5000);
  }

  function drawChannels(d) {
    const qpos = {};
    d.queue.forEach((q, i) => { qpos[`${q.chunk}|${q.session}`] = i + 1; });
    clear(chans);
    if (!d.channels.length) { chans.append(h("div", { style: { gridColumn: "1 / -1" } }, emptyState({ ic: "radio", title: "No channels yet", text: "Add a channel above. Clipper checks it every minute and starts recording when it goes live." }))); return; }
    d.channels.forEach((c) => {
      const s = c.session, yt = c.platform === "youtube";
      const rec = !!(s && s.recording);
      const state = !c.enabled ? "Disabled" : rec ? "Recording" : s ? s.state : c.live ? "Live, waiting for a slot" : "Offline";
      const put = (b) => api(`/api/live/channels/${encodeURIComponent(c.login)}`, { method: "PUT", body: b });
      const notes = h("input", { class: "input sm", maxlength: 1000, placeholder: "Permission notes: who said yes, link", value: c.notes || "", "aria-label": `Permission notes for ${c.login}`, onchange: async (e) => { try { await put({ notes: e.target.value }); toast("Notes saved"); } catch (er) { toast(er.message, "error"); } } });
      const perm = h("input", { type: "checkbox", checked: !!c.permission, onchange: async (e) => { try { await put({ permission: e.target.checked }); toast("Saved"); } catch (er) { toast(er.message, "error"); e.target.checked = !e.target.checked; } } });
      const voice = h("input", { type: "checkbox", checked: c.voice !== false, onchange: async (e) => { try { await put({ voice: e.target.checked }); toast("Saved"); } catch (er) { toast(er.message, "error"); e.target.checked = !e.target.checked; } } });
      chans.append(h("article", { class: "card ch" },
        h("div", { class: "row between" }, h("h3", null, h("i", { class: `status-dot ${rec ? "neg" : c.live ? "run" : ""}` }), yt ? c.url.replace(/^https:\/\/www\.youtube\.com\//, "") : c.login),
          h("span", { class: "row", style: { gap: "6px" } }, h("span", { class: "chip" }, yt ? "YouTube" : "Twitch"), h("span", { class: `chip ${rec ? "neg" : ""}` }, state))),
        c.live ? h("p", { class: "muted" }, `${c.viewers.toLocaleString()} viewers${c.game ? ", " + c.game : ""}`) : null,
        c.title ? h("p", { class: "faint", style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, title: c.title }, c.title) : null,
        chSettings(c, put, s),
        s ? h("div", { class: "stack", style: { gap: "8px" } },
          h("div", { class: "kv" }, h("span", null, h("b", null, s.clip_count), " clips found"), h("span", null, h("b", null, s.chat_messages), " chat messages")),
          s.warn ? h("p", { class: "hint", style: { color: "var(--accent)" } }, s.warn) : null,
          s.chunks.length ? h("div", { class: "stack", style: { gap: "4px" } }, s.chunks.map((k) => h("div", { class: "row between mono", style: { fontSize: "12px", color: "var(--t2)" } }, h("span", null, k.name), h("span", null, `${k.status}${qpos[`${k.name}|${s.id}`] ? `, queue ${qpos[`${k.name}|${s.id}`]}` : ""}`)))) : h("p", { class: "hint" }, "No chunks yet")) : null,
        c.poll_error ? h("p", { class: "hint", style: { color: "#ff8a8e" } }, `Status check failed: ${c.poll_error}`) : null,
        h("label", { class: "row", style: { alignItems: "flex-start", gap: "10px" } }, perm, h("span", { class: "muted", style: { fontSize: "13px" } }, "Clipping is allowed. Clipping a stream without permission can lead to copyright strikes. This does not block recording.")),
        h("label", { class: "row", style: { alignItems: "flex-start", gap: "10px" } }, voice, h("span", { class: "muted", style: { fontSize: "13px", minWidth: 0 } }, "Our voice: spoken intro hook and verdict on this channel's clips.")),
        notes,
        h("div", { class: "row wrap" },
          h("button", { class: "btn sm", onclick: async () => { try { await put({ enabled: !c.enabled }); load(); } catch (e) { toast(e.message, "error"); } } }, c.enabled ? "Disable" : "Enable"),
          s && s.state === "live" ? h("button", { class: "btn sm danger", onclick: async () => {
            if (!(await confirmDialog({ title: `Stop recording ${c.login}?`, body: "The current chunk is finished and clipped. Recording starts again only if the stream restarts.", confirm: "Stop recording", danger: true }))) return;
            try { await api(`/api/live/channels/${encodeURIComponent(c.login)}/stop`, { method: "POST" }); toast("Recording stopped"); load(); } catch (e) { toast(e.message, "error"); }
          } }, icon("stop"), "Stop") : null,
          s ? h("a", { class: "btn sm", href: `#/project/${encodeURIComponent(s.project_id)}` }, icon("folder"), "Clips") : null,
          h("button", { class: "btn sm danger", style: { marginLeft: "auto" }, onclick: async () => {
            if (!(await confirmDialog({ title: `Remove ${c.login}?`, body: "The channel leaves the watch list. Clips already made are kept.", confirm: "Remove channel", danger: true }))) return;
            try { await api(`/api/live/channels/${encodeURIComponent(c.login)}`, { method: "DELETE" }); toast("Channel removed"); load(); } catch (e) { toast(e.message, "error"); }
          } }, icon("trash"), "Remove"))));
    });
  }

  // Editable per-channel limits. Clip limit + minimum score apply from the next finished chunk
  // (the chunk processor reads them fresh); chunk length applies from the next recording.
  function chSettings(c, put, s) {
    const field = (label, value, o, key, toBody, hint) => {
      const i = h("input", { class: "input sm num", type: "number", value, "aria-label": `${label} for ${c.login}`, ...o, onchange: async (e) => {
        const v = +e.target.value;
        if (!Number.isFinite(v) || v < o.min || v > o.max) { toast(`${label}: use ${o.min} to ${o.max}`, "error"); e.target.value = value; return; }
        try { await put(toBody(v)); toast(`${label} saved${hint ? ". " + hint : ""}`); } catch (er) { toast(er.message, "error"); e.target.value = value; }
      } });
      return h("label", { class: "field" }, h("span", null, label), i);
    };
    const full = s && s.clip_count >= c.max_clips;
    return h("div", { class: "stack", style: { gap: "6px" } },
      h("div", { class: "grid", style: { gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: "8px" } },
        field("Max clips", c.max_clips, { min: 1, max: 200, step: 1 }, "max_clips", (v) => ({ max_clips: Math.round(v) }), "Applies from the next chunk"),
        field("Min score", c.min_score, { min: 0, max: 100, step: 1 }, "min_score", (v) => ({ min_score: Math.round(v) }), "Applies from the next chunk"),
        field("Chunk (min)", c.chunk_s / 60, { min: 1, max: 60, step: 1 }, "chunk_s", (v) => ({ chunk_s: Math.round(v) * 60 }), "Applies from the next recording")),
      full ? h("p", { class: "hint", style: { color: "var(--accent)" } }, `Clip limit reached (${s.clip_count} of ${c.max_clips}). New clips only replace weaker ones. Raise Max clips to keep collecting.`) : null);
  }

  async function loadSessions() {
    let items = [];
    try { items = await api("/api/live/sessions"); } catch { return; }
    clear(sessions);
    if (!items.length) { sessions.append(h("p", { class: "muted", style: { gridColumn: "1 / -1" } }, "No sessions yet. A session starts when a watched channel goes live.")); return; }
    items.slice(0, 12).forEach((s) => sessions.append(h("article", { class: "card scard" },
      h("div", null, h("h3", null, s.title || s.login), h("p", { class: "muted", style: { marginTop: "2px" } }, s.login)),
      h("div", { class: "row wrap" }, h("span", { class: "chip" }, s.state), h("span", { class: "chip num" }, `${s.clip_count} clips`), h("span", { class: "chip num" }, `${s.chunks.length} chunks`)),
      h("a", { class: "btn sm", style: { justifySelf: "start" }, href: `#/project/${encodeURIComponent(s.project_id)}` }, icon("folder"), "Open clips"))));
  }

  load();
  return { destroy() { destroyed = true; clearTimeout(timer); } };
}
