import { h, api, icon, clear, toast, fmtDate, fmtDur, thumbEl, skeletons, emptyState, errorState, confirmDialog, promptDialog, menu } from "./core.js";

const STATUS = { done: ["pos", "Done"], running: ["run", "Processing"], failed: ["neg", "Failed"], stopped: ["neg", "Stopped"] };

export function projectCard(p, { onChange } = {}) {
  const [dot, label] = STATUS[p.status] || ["", p.status || "Unknown"];
  const card = h("article", { class: "pcard" });
  const link = h("a", { class: "hit", href: `#/project/${encodeURIComponent(p.id)}`, "aria-label": `Open ${p.title}` });
  const more = h("button", { class: "btn icon-btn sm", "aria-label": `Actions for ${p.title}`, "aria-haspopup": "menu", onclick: (e) => {
    e.stopPropagation();
    menu(more, [
      { label: "Rename", icon: "pencil", onClick: async () => {
        const t = await promptDialog({ title: "Rename project", label: "Name", value: p.title });
        if (!t) return;
        try { await api(`/api/projects/${encodeURIComponent(p.id)}`, { method: "PUT", body: { title: t } }); toast("Project renamed"); onChange && onChange(); } catch (er) { toast(er.message, "error"); }
      } },
      p.clip_count ? { label: "Export zip", icon: "archive", href: `/api/projects/${encodeURIComponent(p.id)}/export.zip`, download: true } : null,
      { sep: true },
      { label: "Delete", icon: "trash", onClick: () => deleteProject(p, onChange) },
    ].filter(Boolean));
  } }, icon("more"));
  card.append(link, thumbEl(p.thumbnail, "film", p.duration), h("span", { class: "stat" }, h("span", { class: "chip" }, h("i", { class: `status-dot ${dot}` }), label)),
    h("div", { class: "tools" }, more),
    h("div", { class: "body" }, h("h3", null, p.title),
      h("div", { class: "meta" }, h("span", { class: "num" }, `${p.clip_count} ${p.clip_count === 1 ? "clip" : "clips"}`),
        p.deletes_in_days != null ? h("span", { class: "num", title: "Done projects are deleted after 30 days. Clips scheduled on YouTube stay until they go public." }, p.deletes_in_days ? `deletes in ${p.deletes_in_days}d` : "deletes today") : null,
        h("span", null, fmtDate(p.created)))));
  return card;
}

export async function deleteProject(p, done) {
  const ok = await confirmDialog({ title: "Delete this project?", body: `"${p.title}" and its ${p.clip_count} clips will be removed from this computer. The original video is not touched. This cannot be undone.`, confirm: "Delete project", danger: true });
  if (!ok) return false;
  try { await api(`/api/projects/${encodeURIComponent(p.id)}?confirm=true`, { method: "DELETE" }); toast("Project deleted"); done && done(); return true; }
  catch (e) { toast(e.message, "error"); return false; }
}

export async function render(page) {
  const grid = h("div", { class: "pgrid" });
  let items = [], q = "";
  const search = h("input", { class: "input", type: "search", placeholder: "Search projects", "aria-label": "Search projects", oninput: (e) => { q = e.target.value.trim().toLowerCase(); draw(); } });
  const count = h("span", { class: "muted num" });
  function draw() {
    clear(grid);
    const list = items.filter((p) => !q || p.title.toLowerCase().includes(q) || (p.source || "").toLowerCase().includes(q));
    count.textContent = items.length ? `${list.length} of ${items.length}` : "";
    if (!items.length) { grid.replaceWith(emptyBlock); return; }
    if (!list.length) { grid.append(h("p", { class: "muted", style: { gridColumn: "1 / -1" } }, `No projects match "${q}"`)); return; }
    list.forEach((p) => grid.append(projectCard(p, { onChange: load })));
  }
  const emptyBlock = emptyState({ ic: "folder", title: "No projects yet", text: "Start from Home with a link or a file. Each run becomes a project here.", action: h("a", { class: "btn primary", href: "#/" }, icon("plus"), "New project") });
  async function load() {
    if (!grid.isConnected && emptyBlock.isConnected) emptyBlock.replaceWith(grid);
    clear(grid).append(...skeletons(8, "skel", { height: "220px", borderRadius: "12px" }));
    try { items = await api("/api/projects"); draw(); }
    catch (e) { grid.replaceWith(errorState(e.message, () => { render(clear(page)); })); }
  }
  page.append(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Projects"), h("p", null, "Every video you have processed, newest first.")),
      h("div", { class: "actions" }, h("a", { class: "btn primary", href: "#/" }, icon("plus"), "New project"))),
    h("div", { class: "toolbar" }, h("div", { class: "search" }, icon("search"), search), count), grid);
  await load();
}
