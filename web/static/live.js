// Live (Twitch auto-clipping) tab. Uses $, esc, toast, showPanel from app.js.
let liveTimer = null, lastEventId = 0, liveSeeded = false;

async function loadLive() {
  clearTimeout(liveTimer);
  if ($("#view-live").classList.contains("hidden")) return;
  let d;
  try { d = await (await fetch("/api/live")).json(); } catch { liveTimer = setTimeout(loadLive, 5000); return; }
  const warn = $("#live-warn");
  warn.classList.toggle("hidden", !d.disk.paused);
  warn.textContent = d.disk.paused ? `Recording paused: only ${d.disk.free_gb} GB free (minimum ${d.disk.min_free_gb} GB).` : "";
  const sel = $("#lv-src");
  if (sel.options.length === 1) {
    try { (await (await fetch("/api/sources")).json()).forEach((p) => sel.add(new Option(p.name, p.slug))); } catch {}
  }
  const qpos = {};
  d.queue.forEach((q, i) => { qpos[q.chunk + "|" + q.session] = i + 1; });
  const list = $("#lv-list");
  list.innerHTML = d.channels.length ? "" : `<p class="text-gray-500">No channels yet. Add one above.</p>`;
  d.channels.forEach((c) => {
    const s = c.session;
    const state = !c.enabled ? "disabled" : s && s.recording ? "recording" : s ? s.state : c.live ? "live, waiting for a slot" : "offline";
    const chunks = s ? s.chunks.map((k) => `${k.status}${qpos[k.name + "|" + s.id] ? " (queue #" + qpos[k.name + "|" + s.id] + ")" : ""}`).join(", ") : "";
    const el = document.createElement("div");
    el.className = "bg-ink-850 border border-ink-800 rounded-xl p-4 text-sm";
    el.innerHTML = `
      <div class="flex items-center justify-between">
        <p class="font-semibold">${c.live ? "🔴" : "⚫"} ${esc(c.login)} <span class="text-gray-500 text-xs">${esc(state)}</span></p>
        <span class="text-xs text-gray-500">${c.live ? c.viewers + " viewers" : ""}</span>
      </div>
      <p class="text-gray-500 text-xs mt-1 truncate">${esc(c.title)} ${c.game ? "· " + esc(c.game) : ""}</p>
      <p class="text-xs mt-2 text-gray-400">${c.chunk_s / 60} min chunks · score ${c.min_score}+ · max ${c.max_clips} clips${c.source_slug ? " · profile " + esc(c.source_slug) : ""}</p>
      ${s ? `<p class="text-xs mt-1">Clips found: <b>${s.clip_count}</b> · chat msgs: ${s.chat_messages} · chunks: ${esc(chunks) || "none yet"}</p>
             ${s.warn ? `<p class="text-xs text-amber-300">${esc(s.warn)}</p>` : ""}` : ""}
      ${c.poll_error ? `<p class="text-xs text-red-400">Status check failed: ${esc(c.poll_error)}</p>` : ""}
      <label class="flex items-start gap-2 text-xs mt-2 text-gray-400"><input type="checkbox" class="perm mt-0.5" ${c.permission ? "checked" : ""} />
        <span>Clipping allowed? Clipping someone's stream without permission can lead to copyright strikes. Does not block recording.</span></label>
      <input class="notes w-full mt-1 px-2 py-1 rounded bg-ink-800 border border-ink-700 text-xs" maxlength="1000" placeholder="Permission notes (who said yes, link)" value="${esc(c.notes)}" />
      <div class="mt-3 flex gap-1.5 flex-wrap text-xs">
        <button class="en px-3 py-1.5 rounded-md bg-ink-800 hover:bg-ink-700">${c.enabled ? "Disable" : "Enable"}</button>
        ${s && s.state === "live" ? `<button class="stop px-3 py-1.5 rounded-md bg-ink-800 hover:bg-red-600">Stop</button>` : ""}
        ${s ? `<button class="open px-3 py-1.5 rounded-md bg-ink-800 hover:bg-ink-700">Clips</button>` : ""}
        <button class="del px-3 py-1.5 rounded-md bg-ink-800 hover:bg-red-600">Remove</button>
      </div>`;
    const put = (b) => fetch(`/api/live/channels/${c.login}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) });
    el.querySelector(".perm").onchange = (e) => put({ permission: e.target.checked });
    el.querySelector(".notes").onchange = (e) => put({ notes: e.target.value });
    el.querySelector(".en").onclick = async () => { await put({ enabled: !c.enabled }); loadLive(); };
    const stop = el.querySelector(".stop");
    if (stop) stop.onclick = async () => { await fetch(`/api/live/channels/${c.login}/stop`, { method: "POST" }); loadLive(); };
    const open = el.querySelector(".open");
    if (open) open.onclick = () => showLiveClips(s.id);
    el.querySelector(".del").onclick = async () => {
      if (!confirm(`Remove ${c.login} from the watch list? Clips already made are kept.`)) return;
      const r = await fetch(`/api/live/channels/${c.login}`, { method: "DELETE" });
      if (!r.ok) toast((await r.json()).errors.join(", "));
      loadLive();
    };
    list.appendChild(el);
  });
  $("#lv-events").innerHTML = d.events.slice().reverse()
    .map((e) => `<div>${new Date(e.t * 1000).toLocaleTimeString()} · ${esc(e.msg)}</div>`).join("") || "Nothing yet.";
  d.events.forEach((e) => {
    if (e.id > lastEventId) { if (liveSeeded && e.kind === "clips") toast(e.msg); lastEventId = e.id; }
  });
  liveSeeded = true;
  loadLiveSessions();
  liveTimer = setTimeout(loadLive, 5000);
}

async function loadLiveSessions() {
  let items = [];
  try { items = await (await fetch("/api/live/sessions")).json(); } catch {}
  const g = $("#lv-sessions");
  g.innerHTML = items.length ? "" : `<p class="text-gray-500 text-sm">No sessions yet.</p>`;
  items.slice(0, 12).forEach((s) => {
    const el = document.createElement("div");
    el.className = "bg-ink-850 border border-ink-800 rounded-xl p-3 text-sm";
    el.innerHTML = `<p class="font-semibold">${esc(s.title)}</p>
      <p class="text-xs text-gray-500">${esc(s.state)} · ${s.clip_count} clips · ${s.chunks.length} chunks · ${s.chat_messages} chat msgs</p>
      <button class="mt-2 px-3 py-1.5 rounded-md bg-ink-800 hover:bg-ink-700 text-xs">Clips</button>`;
    el.querySelector("button").onclick = () => showLiveClips(s.id);
    g.appendChild(el);
  });
}

async function showLiveClips(sid) {
  const d = await (await fetch(`/api/live/sessions/${encodeURIComponent(sid)}`)).json();
  const body = (d.clips || []).map((c) => `<div class="mb-3"><p class="text-sm font-semibold">${esc(c.title)} <span class="text-gray-500">score ${c.score}</span></p>
    <video controls preload="metadata" class="w-48 rounded" src="/clips/${encodeURIComponent(d.project_id)}/${encodeURIComponent(c.file)}"></video></div>`).join("");
  showPanel(d.title, body || "No clips yet.");
}

$("#lv-add").onclick = async () => {
  const body = { login: $("#lv-login").value.trim(), chunk_s: Math.round((+$("#lv-chunk").value || 10) * 60),
                 min_score: +$("#lv-score").value, max_clips: +$("#lv-max").value, source_slug: $("#lv-src").value };
  const r = await fetch("/api/live/channels", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const d = await r.json();
  $("#lv-err").textContent = r.ok ? "" : (d.errors || ["failed"]).join(", ");
  if (r.ok) { $("#lv-login").value = ""; loadLive(); }
};
