import { h, api, icon, clear, toast, modal, confirmDialog, skeletons, emptyState, errorState, store, fmtNum, switchEl } from "./core.js";
import { projectCard } from "./projects.js";

const BLANK = { name: "", channel_url: "", links: [], credit_template: "Clip from {name}, full video: {link}", hashtags: [], description_template: "{title}\n\n{credit}\n\n{hashtags}", min_s: 15, max_s: 59, min_score: 72, caption_style: "karaoke", prompt: "", notes: "", policy: "", watch: false, permission: false, reframe: "auto", cam_box: null };

export async function render(page) {
  let poll = null, destroyed = false;
  const list = h("div", { class: "pgrid w300" }, skeletons(3, "skel", { height: "160px", borderRadius: "12px" }));
  const queue = h("div"), projects = h("div"), tracker = h("div");
  let capIds = ["karaoke"];
  try { capIds = (await api("/api/options")).caption_templates; } catch { /* the form falls back to karaoke */ }

  page.append(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Sources"), h("p", null, "Profiles for the channels you clip. Running a source processes its links one at a time and packages each clip for YouTube Shorts. You upload by hand.")),
      h("div", { class: "actions" }, h("button", { class: "btn primary", onclick: () => form(null) }, icon("plus"), "New source"))),
    h("div", { class: "stack-lg" }, list, queue, projects, tracker));

  async function loadList() {
    let items;
    try { items = await api("/api/sources"); } catch (e) { clear(list).append(errorState(e.message, loadList)); return; }
    clear(list);
    if (!items.length) { list.replaceWith(h("div", { id: "empty-src" }, emptyState({ ic: "tv", title: "No sources yet", text: "A source holds the links you want to clip, the credit line, hashtags and the permission note for one channel.", action: h("button", { class: "btn primary", onclick: () => form(null) }, icon("plus"), "New source") }))); return; }
    const watches = {};
    await Promise.all(items.filter((p) => p.watch).map(async (p) => { try { watches[p.slug] = await api(`/api/sources/${p.slug}/watch`); } catch { /* chip just won't show */ } }));
    items.forEach((p) => list.append(h("article", { class: "card scard" },
      h("div", null, h("h3", null, p.name), h("p", { class: "muted num", style: { marginTop: "2px" } }, `${p.links.length} ${p.links.length === 1 ? "link" : "links"}, ${p.min_s} to ${p.max_s} s, score ${p.min_score}+`)),
      watches[p.slug] ? watchChip(watches[p.slug]) : null,
      p.permission ? h("span", { class: "chip" }, icon("check"), "Clipping allowed")
        : h("span", { class: "chip" }, icon("info"), "Permission not ticked: uploads won't schedule"),
      p.policy ? h("p", { class: "muted", style: { display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden" } }, p.policy) : null,
      h("div", { class: "row wrap" },
        h("button", { class: "btn primary sm", onclick: () => run(p) }, icon("play"), "Run"),
        h("button", { class: "btn sm", onclick: () => showProjects(p) }, icon("folder"), "Clips"),
        h("button", { class: "btn sm", onclick: () => form(p) }, icon("pencil"), "Edit"),
        h("button", { class: "btn sm danger icon-btn", style: { marginLeft: "auto" }, "aria-label": `Delete ${p.name}`, title: "Delete source", onclick: async () => {
          if (!(await confirmDialog({ title: `Delete "${p.name}"?`, body: "The profile is removed. Clips already made and tracker rows are kept.", confirm: "Delete source", danger: true }))) return;
          try { await api(`/api/sources/${p.slug}`, { method: "DELETE" }); toast("Source deleted"); render(clear(page)); } catch (e) { toast(e.message, "error"); }
        } }, icon("trash"))))));
  }

  function watchChip(w) {
    if (w.last_error) return h("span", { class: "chip", style: { color: "#ff8a8e" }, title: w.last_error }, icon("alert"), `Watch error: ${w.last_error}`);
    if (!w.last_check) return h("span", { class: "chip" }, icon("info"), "Watching uploads, first check pending");
    const m = Math.max(0, Math.round((Date.now() / 1000 - w.last_check) / 60));
    return h("span", { class: "chip" }, icon("check"), `Watching uploads, checked ${m} min ago`);
  }

  // ---- run queue ----
  async function run(p) {
    try {
      const d = await api(`/api/sources/${p.slug}/run`, { method: "POST" });
      store.set("batch", { id: d.id, name: p.name }); toast(`Running ${p.name}`);
      watchBatch();
    } catch (e) { toast(e.message, "error"); }
  }
  async function watchBatch() {
    clearInterval(poll);
    const saved = store.get("batch", null);
    if (!saved) { clear(queue); return; }
    const tick = async () => {
      if (destroyed) return;
      let b;
      try { b = await api(`/api/batches/${saved.id}`); } catch { store.set("batch", null); clear(queue); clearInterval(poll); return; }
      const failed = b.items.filter((x) => x.status === "failed").length, done = b.items.filter((x) => x.status === "done").length;
      const fin = b.status === "done";
      clear(queue).append(h("section", { class: "panel stack", "aria-live": "polite" },
        h("div", { class: "row between wrap" }, h("div", null, h("h2", null, fin ? `Finished ${saved.name}` : `Running ${saved.name}`), h("p", { class: "sub num" }, `${done} done, ${failed} failed, ${b.items.length - done - failed} waiting`)),
          fin ? h("button", { class: "btn sm", onclick: () => { store.set("batch", null); clear(queue); } }, "Dismiss") : null),
        h("div", { class: "stack", style: { gap: "8px" } }, b.items.map((it, i) => h("div", { class: "qitem" },
          h("div", { class: "row" }, h("i", { class: `status-dot ${it.status === "done" ? "pos" : it.status === "failed" ? "neg" : it.status === "running" ? "run" : ""}` }),
            h("span", { class: "u", title: it.url }, `${i + 1}. ${it.url}`), h("span", { class: "muted num" }, it.status === "done" ? `${it.clips} clips` : it.status)),
          h("div", { class: `bar ${it.status === "failed" ? "fail" : it.status === "done" ? "done" : ""}` }, h("i", { style: { width: `${+it.pct || 0}%` } })),
          h("p", { class: "hint" }, it.error || it.stage || ""),
          it.job_id && it.status !== "queued" ? h("a", { class: "btn sm", style: { justifySelf: "start" }, href: `#/project/${it.job_id}` }, "Open project") : null)))));
      if (fin) { clearInterval(poll); loadTracker(); }
    };
    poll = setInterval(tick, 2000); tick();
  }

  async function showProjects(p) {
    clear(projects).append(h("div", { class: "section-title" }, h("span", null, `${p.name}: projects`), h("button", { class: "btn ghost sm", onclick: () => clear(projects) }, icon("x"), "Close")), h("div", { class: "pgrid" }, skeletons(3, "skel", { height: "200px", borderRadius: "12px" })));
    projects.scrollIntoView({ behavior: "smooth", block: "start" });
    try {
      const all = (await api("/api/projects")).filter((x) => x.source_slug === p.slug);
      const grid = projects.querySelector(".pgrid"); clear(grid);
      if (!all.length) projects.replaceChild(emptyState({ ic: "folder", title: "No projects for this source", text: "Run the source to make some." }), grid);
      else all.forEach((x) => grid.append(projectCard(x, { onChange: () => showProjects(p) })));
    } catch (e) { clear(projects).append(errorState(e.message, () => showProjects(p))); }
  }

  // ---- form ----
  function form(p) {
    const v = p ? { ...p } : { ...BLANK };
    const f = (label, el, hint) => h("label", { class: "field" }, h("span", null, label), el, hint ? h("small", null, hint) : null);
    const inp = (val, o = {}) => h("input", { class: "input", value: val ?? "", ...o });
    const name = inp(v.name, { maxlength: 80 }), channel = inp(v.channel_url, { maxlength: 300, placeholder: "https://" });
    const links = h("textarea", { class: "textarea", rows: 4, value: v.links.join("\n"), placeholder: "One link per line" });
    const credit = inp(v.credit_template, { maxlength: 300 }), tags = inp(v.hashtags.map((t) => "#" + t).join(" "));
    const desc = h("textarea", { class: "textarea", rows: 3, maxlength: 2000, value: v.description_template });
    const mn = inp(v.min_s, { type: "number", min: 3, max: 179 }), mx = inp(v.max_s, { type: "number", min: 3, max: 179 }), sc = inp(v.min_score, { type: "number", min: 0, max: 100 });
    const cap = h("select", { class: "select" }, capIds.map((c) => h("option", { value: c }, c))); cap.value = v.caption_style;
    const prompt = inp(v.prompt, { maxlength: 500 });
    const policy = h("textarea", { class: "textarea", rows: 3, maxlength: 1000, value: v.policy, placeholder: "Who said yes, the terms, a link to proof" });
    const perm = h("input", { type: "checkbox", checked: !!v.permission });
    const watch = h("input", { type: "checkbox", checked: !!v.watch });
    const voiceWas = v.voice !== false, voice = h("input", { type: "checkbox", checked: voiceWas });
    const reframeSel = h("select", { class: "select" }, ["auto", "center", "split"].map((r) => h("option", { value: r }, r === "auto" ? "auto (faces, split when the facecam shows)" : r === "split" ? "split (facecam on top)" : "centre crop")));
    reframeSel.value = v.reframe || "auto";
    const notes = h("textarea", { class: "textarea", rows: 3, maxlength: 2000, value: v.notes });
    const err = h("p", { class: "hint", style: { color: "#ff8a8e", whiteSpace: "pre-line" }, role: "alert" });
    const { close } = modal(h("div", { class: "dlg" }, h("h2", null, p ? `Edit ${p.name}` : "New source"),
      h("div", { class: "grid cols-2" }, f("Name", name), f("Channel or stream URL", channel)),
      h("label", { class: "row", style: { alignItems: "flex-start", gap: "10px" } }, watch, h("span", { class: "muted", style: { fontSize: "13px" } }, "Auto-clip new uploads from this channel. Needs the Channel URL. Checks every 15 minutes, skips Shorts and live streams, and ignores videos already on the channel.")),
      f("Source video links", links, "One per line, http or https"),
      h("div", { class: "grid cols-2" }, f("Credit line", credit, "Placeholders: {name} {link} {channel}"), f("Hashtags", tags, "Space or comma separated, up to 15")),
      f("Description template", desc, "Placeholders: {title} {hashtags} {credit}"),
      h("div", { class: "grid cols-4" }, f("Min length (s)", mn), f("Max length (s)", mx, "Capped at 179"), f("Min score", sc), f("Caption template", cap)),
      f("Steering prompt", prompt),
      h("label", { class: "row", style: { alignItems: "flex-start", gap: "10px" } }, perm, h("span", { class: "muted", style: { fontSize: "13px" } }, "Clipping is allowed. Uploads are not scheduled until this is ticked. This does not block rendering.")),
      h("div", { class: "grid cols-2" }, f("Permission notes", policy, "Who said yes, link to proof"), f("Notes", notes)),
      h("label", { class: "row", style: { alignItems: "flex-start", gap: "10px" } }, voice, h("span", { class: "muted", style: { fontSize: "13px", minWidth: 0 } }, "Our voice: spoken intro hook and verdict on clips from this source.")),
      f("Layout", reframeSel, "Auto follows the face. Split puts a facecam on top and the gameplay below, when the facecam box is set."),
      err,
      h("div", { class: "foot" }, h("button", { class: "btn", onclick: () => close() }, "Cancel"), h("button", { class: "btn primary", onclick: async (e) => {
        const btn = e.currentTarget; btn.setAttribute("aria-busy", "true");
        const body = { name: name.value, channel_url: channel.value.trim(), links: links.value.split("\n"), credit_template: credit.value, hashtags: tags.value, description_template: desc.value,
          min_s: mn.value, max_s: mx.value, min_score: sc.value, caption_style: cap.value, prompt: prompt.value, policy: policy.value, notes: notes.value, time_spent_min: p ? p.time_spent_min : 0,
          watch: watch.checked, permission: perm.checked, reframe: reframeSel.value, cam_box: p ? p.cam_box : null,
          voice: voice.checked === voiceWas ? (p ? p.voice ?? null : null) : voice.checked };
        try { await api(p ? `/api/sources/${p.slug}` : "/api/sources", { method: p ? "PUT" : "POST", body }); close(); toast("Source saved"); render(clear(page)); }
        catch (er) { err.textContent = er.message.split(", ").join("\n"); btn.removeAttribute("aria-busy"); }
      } }, "Save source"))), { wide: true, label: "Source profile" });
    name.focus();
  }

  // ---- YouTube stats ----
  let yt = { connected: false, channel: null, error: null }, ytPoll = null, ytBusy = false, drv = { enabled: false, can_drive: false };
  async function ytStatus() {
    try { yt = await api("/api/youtube/status"); } catch { /* keep last */ }
    try { drv = await api("/api/drive/status"); } catch { /* keep last */ }
    if (yt.connected || yt.error || !yt.connecting) { clearInterval(ytPoll); ytPoll = null; }
    if (!destroyed && tracker.querySelector(".ytrow")) tracker.querySelector(".ytrow").replaceWith(ytRow());
  }
  async function ytConnect(kind = "youtube") {
    try {
      const d = await api(`/api/youtube/connect?kind=${kind}`, { method: "POST" });
      window.open(d.auth_url, "_blank", "noopener");
      toast("Finish signing in to Google in your browser");
      clearInterval(ytPoll);
      const until = Date.now() + 300000;
      ytPoll = setInterval(() => { if (Date.now() > until || destroyed) { clearInterval(ytPoll); ytPoll = null; } else ytStatus(); }, 3000);
    } catch (e) { toast(e.message, "error"); }
  }
  async function ytSync() {
    ytBusy = true; tracker.querySelector(".ytrow").replaceWith(ytRow());
    try {
      const r = await api("/api/youtube/sync", { method: "POST" });
      const n = r.matched.length, un = r.unmatched.map((u) => u.title);
      toast(`Updated ${n} ${n === 1 ? "Short" : "Shorts"}` + (un.length ? `. No clip match: ${un.slice(0, 3).join("; ")}${un.length > 3 ? ` and ${un.length - 3} more` : ""}` : "") +
        (r.conflicts.length ? `. ${r.conflicts.length} skipped (different link already set)` : "") + (r.analytics_error ? `. Subs not updated: ${r.analytics_error}` : ""), r.analytics_error ? "error" : undefined);
      ytBusy = false; ytStatus(); loadTracker();
    } catch (e) { ytBusy = false; toast(e.message, "error"); ytStatus(); }
  }
  function ytRow() {
    return h("div", { class: "row wrap ytrow", style: { gap: "8px" } },
      h("span", { class: "chip" }, h("i", { class: `status-dot ${yt.connected ? "pos" : ""}` }), yt.connected ? `${yt.channel || "YouTube"} connected` : "Not connected"),
      yt.connected && drv.enabled ? (drv.can_drive ? h("span", { class: "chip" }, "Drive backup on") : h("button", { class: "btn sm", onclick: () => ytConnect("drive") }, "Connect Google Drive")) : null,
      yt.error ? h("span", { class: "hint", style: { color: "#ff8a8e" }, role: "alert" }, yt.error) : null,
      h("button", { class: "btn sm", onclick: () => ytConnect() }, yt.connected ? "Reconnect YouTube" : "Connect YouTube"),
      yt.connected ? h("button", { class: "btn sm primary", "aria-busy": ytBusy ? "true" : null, disabled: ytBusy, onclick: ytSync }, "Sync stats") : null);
  }

  // ---- tracker ----
  let sched = [], ap = null;
  let trData = { rows: [], stats: { per_source: {} } }, sort = "clip", cal = null;
  async function loadTracker() {
    clear(tracker).append(h("div", { class: "skel", style: { height: "160px", borderRadius: "12px" } }));
    try { trData = await api("/api/tracker"); } catch (e) { clear(tracker).append(errorState(e.message, loadTracker)); return; }
    try { sched = await api("/api/youtube/scheduled"); } catch { sched = []; }
    try { ap = await api("/api/autopost"); } catch { ap = null; }
    try { cal = await api("/api/calibration"); } catch { cal = null; /* report is optional */ }
    drawTracker();
  }
  function calibrationPanel() {
    if (!cal) return null;
    const v = (x) => (x == null ? "n/a" : fmtNum(Math.round(x)));
    const td = (t, num) => h("td", { class: num ? "num" : "", style: { padding: "6px 8px", textAlign: num ? "right" : "left" } }, t);
    const th = (t, num) => h("th", { style: { padding: "8px", whiteSpace: "normal", textAlign: num ? "right" : "left" } }, t);
    return h("section", { class: "panel stack", style: { gap: "8px" } },
      h("div", null, h("h2", null, "Do scores predict views?"), h("p", { class: "sub" }, cal.verdict)),
      h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, th("Predicted score"), th("Shorts", true), th("Median views", true), th("Mean views", true))),
        h("tbody", null, cal.bands.map((b) => h("tr", null, td(b.band), td(b.count, true), td(v(b.median_views), true), td(v(b.mean_views), true)))))),
      h("p", { class: "hint" }, `Posted Shorts with a score and a view count: ${cal.posted}.`),
      cal.post_times ? h("div", { class: "stack", style: { gap: "6px", marginTop: "8px" } },
        h("h3", null, "Best time to post"), h("p", { class: "sub" }, cal.post_times.best),
        cal.post_times.slots.length ? h("div", { class: "table-wrap" }, h("table", null,
          h("thead", null, h("tr", null, th("Slot"), th("Shorts", true), th("Median views", true))),
          h("tbody", null, cal.post_times.slots.map((s) => h("tr", null, td(s.slot), td(s.posts, true), td(v(s.median_views), true)))))) : null) : null);
  }
  function autopostPanel() {
    if (!ap) return null;
    const save = async (body) => {
      try { ap = await api("/api/autopost", { method: "PUT", body }); toast("Saved"); drawTracker(); } catch (e) { toast(e.message, "error"); }
    };
    const sw = switchEl("Auto-post", ap.enabled, (on) => save({ enabled: on }));
    const ago = ap.last_run ? `Last run ${new Date(ap.last_run * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : "Not run yet";
    return h("section", { class: "panel stack", style: { gap: "10px" } },
      h("div", { class: "row wrap", style: { gap: "12px", justifyContent: "space-between" } },
        h("div", null, h("h2", null, "Auto-post"), h("p", { class: "sub" }, "Schedules your best unposted clips on rotating times so the tracker learns which hours win. Checks every hour.")),
        sw.el),
      h("div", { class: "row wrap", style: { gap: "12px" } },
        h("label", { class: "field" }, h("span", null, "Shorts per day"),
          h("select", { class: "select sm", style: { width: "90px" }, onchange: (e) => save({ per_day: e.target.value }) },
            [1, 2, 3].map((n) => h("option", { value: n, selected: ap.per_day === n }, n)))),
        h("label", { class: "field" }, h("span", null, "Minimum score"),
          h("input", { class: "input sm", type: "number", min: 0, max: 100, value: ap.min_score, style: { width: "90px" }, onchange: (e) => save({ min_score: e.target.value }) })),
        h("button", { class: "btn sm", disabled: ap.running, "aria-busy": ap.running ? "true" : null, onclick: async () => {
          try { await api("/api/autopost/run", { method: "POST" }); toast("Auto-post running"); setTimeout(loadTracker, 4000); } catch (e) { toast(e.message, "error"); }
        } }, "Run now")),
      h("p", { class: "hint" }, `${ago}. Uploads today: ${ap.uploads_today} of ${ap.daily_cap} (YouTube's daily limit resets at midnight Pacific).`),
      ap.last_error ? h("p", { class: "hint", role: "alert", style: { color: "#ff8a8e" } }, ap.last_error) : null,
      ap.next.length ? h("div", { class: "stack", style: { gap: "6px" } }, h("h3", null, ap.enabled ? "Next up" : "Would post next"),
        ap.next.map((n) => h("div", { class: "row wrap", style: { gap: "8px" } },
          h("span", { class: "chip" }, n.label), h("span", { style: { overflowWrap: "anywhere" } }, n.title)))) :
        h("p", { class: "hint" }, `No unposted clips scoring ${ap.min_score}+ right now.`));
  }
  function scheduledList() {
    if (!sched.length) return null;
    return h("div", { class: "stack", style: { gap: "6px" } }, h("h3", null, "Scheduled"),
      sched.map((i) => h("div", { class: "row wrap", style: { gap: "8px" } },
        h("a", { href: i.url, target: "_blank", rel: "noopener", style: { overflowWrap: "anywhere" } }, i.title || i.video_id),
        h("span", { class: "chip" }, i.label),
        i.publish_at_kept === false ? h("span", { class: "chip neg", title: "YouTube kept this video private; publish it from YouTube Studio." }, "Not scheduled by YouTube") : null)));
  }
  function drawTracker() {
    const per = trData.stats.per_source, rows = trData.rows.slice();
    if (sort === "views") rows.sort((a, b) => (+b.views || 0) - (+a.views || 0));
    const stat = (slug, s) => h("div", { class: "card stat" }, h("div", null, h("div", { class: "lab" }, s.name), h("div", { class: "big" }, fmtNum(s.avg_views)), h("div", { class: "faint", style: { fontSize: "12px" } }, "average views per Short")),
      h("div", { class: "kv" }, h("span", null, h("b", null, s.clips), " clips"), h("span", null, h("b", null, s.posted), " posted"), h("span", null, h("b", null, fmtNum(s.views)), " views"), h("span", null, h("b", null, fmtNum(s.likes)), " likes"), h("span", null, h("b", null, `+${fmtNum(s.subs)}`), " subs"), h("span", null, h("b", null, s.views_per_hour ?? "n/a"), " views per hour")),
      h("label", { class: "field" }, h("span", null, "Time spent (minutes)"), h("input", { class: "input sm", type: "number", min: 0, value: +s.time_spent_min || 0, onchange: async (e) => {
        try { await api(`/api/sources/${slug}/time`, { method: "PUT", body: { minutes: e.target.value } }); toast("Saved"); loadTracker(); } catch (er) { toast(er.message, "error"); }
      } })));
    const cell = (r, f, type = "text", w = "") => h("td", null, h("input", { class: "input", type, value: r[f] ?? "", "data-f": f, "aria-label": f.replace("_", " "), style: w ? { width: w } : {} }));
    const body = h("tbody", null, rows.map((r) => {
      const tr = h("tr", null, h("td", { style: { maxWidth: "200px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, title: r.clip_file }, r.clip_file),
        h("td", null, (per[r.source] || {}).name || r.source), cell(r, "posted_url", "text", "170px"), cell(r, "posted_date", "date", "136px"), cell(r, "views", "number", "90px"), cell(r, "likes", "number", "80px"), cell(r, "subs_gained", "number", "80px"),
        h("td", null, h("button", { class: "btn sm", onclick: async () => {
          const b = { clip_file: r.clip_file, source: r.source };
          tr.querySelectorAll("input").forEach((i) => (b[i.dataset.f] = i.value));
          try { await api("/api/tracker/row", { method: "PUT", body: b }); toast("Saved"); loadTracker(); } catch (er) { toast(er.message, "error"); }
        } }, "Save")));
      return tr;
    }));
    clear(tracker).append(h("section", { class: "stack" },
      h("div", { class: "section-title" }, h("span", null, "Growth tracker"),
        h("label", { class: "row muted" }, "Sort", h("select", { class: "select sm", style: { width: "160px" }, onchange: (e) => { sort = e.target.value; drawTracker(); } }, h("option", { value: "clip" }, "By clip"), h("option", { value: "views", selected: sort === "views" }, "Best performers")))),
      ytRow(),
      autopostPanel(),
      scheduledList(),
      h("p", { class: "muted" }, "Log each Short you post. Rows are stored in clips/sources/tracker.csv."),
      Object.keys(per).length ? h("div", { class: "stat-grid" }, Object.entries(per).map(([k, s]) => stat(k, s))) : null,
      calibrationPanel(),
      rows.length ? h("div", { class: "table-wrap" }, h("table", null, h("thead", null, h("tr", null, ["Clip", "Source", "Posted URL", "Date", "Views", "Likes", "Subs gained", ""].map((t) => h("th", null, t)))), body))
        : emptyState({ ic: "chart", title: "No tracked clips yet", text: "Clips from a run show up here once a source has produced them." })));
  }

  await ytStatus(); await loadList(); watchBatch(); loadTracker();
  return { destroy() { destroyed = true; clearInterval(poll); clearInterval(ytPoll); } };
}
