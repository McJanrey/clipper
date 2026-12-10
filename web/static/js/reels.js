import { h, api, icon, clear, toast, copyText, emptyState, errorState } from "./core.js";

const wrap = { overflowWrap: "anywhere", minWidth: "0" };

export async function render(page) {
  let timer = null, destroyed = false;
  const box = h("textarea", { class: "textarea", rows: 5, placeholder: "https://www.tiktok.com/@name/video/...\nhttps://www.instagram.com/reel/...\nhttps://youtube.com/shorts/...", "aria-label": "Paste reel links (TikTok, Instagram, YouTube Shorts)" });
  const progress = h("p", { class: "muted", role: "status", style: wrap });
  const list = h("div", { class: "stack", style: { gap: "12px" } });
  const watch = h("button", { class: "btn primary", onclick: async () => {
    if (!box.value.trim()) return;
    watch.setAttribute("aria-busy", "true");
    try {
      const r = await api("/api/reels", { method: "POST", body: { urls: box.value.split(/\s+/) } });
      toast(r.queued ? `Watching ${r.queued} new link${r.queued === 1 ? "" : "s"}` : "No new links (not a supported link, or already saved)", r.queued ? "ok" : "error");
      if (r.queued) box.value = "";
      load();
    } catch (e) { toast(e.message, "error"); } finally { watch.removeAttribute("aria-busy"); }
  } }, icon("link"), "Watch them");

  const copy = (only) => async () => {
    try {
      const text = await api(`/api/reels/export${only ? "?only=new" : ""}`);
      const n = +(/^Reel notes: (\d+) notes/.exec(text) || [0, 0])[1];
      if (!n) { toast(only ? "No new notes to copy" : "No notes yet", "error"); return; }
      await copyText(text, "Notes", `Copied ${n} note${n === 1 ? "" : "s"}`);
    } catch (e) { toast(e.message, "error"); }
  };

  page.append(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Reels"), h("p", null, "Paste TikTok, Instagram or YouTube Shorts links. Clipper watches each one here, keeps a short note, and gives you one compact block to paste to Claude. Public posts only, no login."))),
    h("div", { class: "stack-lg" },
      h("section", { class: "panel stack" }, h("h2", null, "Paste reel links (TikTok, Instagram, YouTube Shorts)"), box, h("div", { class: "row wrap" }, watch), progress),
      h("section", null,
        h("div", { class: "section-title", style: { flexWrap: "wrap" } }, h("span", null, "Notes"),
          h("span", { class: "row wrap", style: { justifyContent: "flex-end" } }, h("button", { class: "btn sm primary", onclick: copy(true) }, "Copy for Claude"), h("button", { class: "btn sm", onclick: copy(false) }, "Copy all"))),
        list)));

  async function load() {
    clearTimeout(timer);
    if (destroyed) return;
    let d;
    try { d = await api("/api/reels"); }
    catch (e) { clear(list).append(errorState(e.message, load)); timer = setTimeout(load, 8000); return; }
    const c = { queued: 0, working: 0, done: 0, failed: 0 };
    d.items.forEach((r) => { c[r.status] = (c[r.status] || 0) + 1; });
    const eta = d.eta_s == null ? "" : d.eta_s < 90 ? ", about 1 min left" : d.eta_s < 5400 ? `, about ${Math.round(d.eta_s / 60)} min left` : `, about ${(d.eta_s / 3600).toFixed(1)} h left`;
    progress.textContent = d.items.length ? `${c.queued} queued, ${c.working} working, ${c.done} done, ${c.failed} failed${eta}` : "";
    clear(list);
    if (!d.items.length) list.append(emptyState({ ic: "link", title: "No reels yet", text: "Paste some links above and press Watch them." }));
    d.items.slice().reverse().forEach((r) => list.append(card(r)));
    timer = setTimeout(load, c.queued + c.working ? 3000 : 15000);
  }

  function card(r) {
    const ok = r.status === "done";
    const title = r.tool || r.uploader || "Unknown";
    return h("article", { class: "card", style: { padding: "12px", display: "grid", gap: "6px", ...wrap } },
      h("div", { class: "row wrap" },
        h("b", { style: wrap }, ok ? title : r.status === "failed" ? "Failed" : r.status === "working" ? "Watching now" : "Queued"),
        ok ? h("span", { class: "chip" }, r.kind) : null,
        ok && r.teaser ? h("span", { class: "chip accent" }, "teaser") : null,
        ok && r.same_tool ? h("span", { class: "chip" }, `+${r.same_tool} same tool`) : null,
        r.exported ? h("span", { class: "chip pos" }, "copied") : null,
        h("button", { class: "btn sm ghost", style: { marginLeft: "auto" }, "aria-label": "Remove note", onclick: async () => {
          try { await api(`/api/reels/${encodeURIComponent(r.id)}`, { method: "DELETE" }); load(); } catch (e) { toast(e.message, "error"); }
        } }, icon("trash"))),
      ok && r.what ? h("p", { style: wrap }, r.what) : null,
      ok && r.claim ? h("p", { class: "muted", style: wrap }, `Claim: ${r.claim}`) : null,
      ok && r.how ? h("p", { class: "muted", style: wrap }, `How: ${r.how}`) : null,
      r.status === "failed" ? h("p", { class: "hint", style: { color: "#ff8a8e", ...wrap }, role: "alert" }, r.error || "Could not read this link") : null,
      h("a", { class: "hint", href: r.url, target: "_blank", rel: "noopener noreferrer", style: wrap }, r.url));
  }

  load();
  return { destroy() { destroyed = true; clearTimeout(timer); } };
}
