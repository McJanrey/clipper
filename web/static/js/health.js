import { h, api, icon, clear, copyText, errorState, skeletons } from "./core.js";

const wrap = { overflowWrap: "anywhere", minWidth: "0" };

export async function render(page) {
  const list = h("div", { class: "stack", style: { gap: "12px" } }, ...skeletons(4, "skel", { height: "44px" }));
  const report = h("pre", { class: "report", tabindex: "0", "aria-label": "Daily report" }, "Loading…");
  let reportText = "";

  const row = (c) => h("div", { class: "health-row" },
    h("span", { class: `status-dot ${c.ok ? "pos" : "neg"}`, role: "img", "aria-label": c.ok ? "OK" : "Problem" }),
    h("div", { style: wrap }, h("b", null, c.name), h("span", { class: "muted" }, ` ${c.detail}`),
      c.fix ? h("p", { class: "muted", style: { ...wrap, marginTop: "2px" } }, `Fix: ${c.fix}`) : null));

  const results = h("div", { class: "stack", style: { gap: "10px" } });
  const result = (r) => h("div", { class: "row wrap", style: { gap: "8px", alignItems: "flex-start" } },
    h("span", { class: `chip ${r.verdict === "worked" ? "pos" : "neg"}` }, r.verdict),
    h("div", { style: wrap }, h("b", null, r.title),
      h("span", { class: "muted" }, ` ${r.creator || "unknown"}: ${r.views} views, ${r.avg_view_pct ?? "?"}% watched, ${r.subs ?? "?"} subs`
        + (r.score != null ? `, score ${r.score}` : "") + (r.storyline ? ", storyline" : "") + (r.voice ? ", voice" : "") + (r.has_verdict ? ", verdict card" : ""))));

  async function load() {
    try {
      const rows = await api("/api/reviews");
      clear(results).append(...(rows.length ? rows.map(result) : [h("p", { class: "muted" }, "Nothing yet. Each Short gets a row once it has been public for 48 hours.")]));
    } catch (e) { clear(results).append(errorState(e.message, load)); }
    try {
      const d = await api("/api/health");
      clear(list).append(...d.checks.map(row));
    } catch (e) { clear(list).append(errorState(e.message, load)); }
    try {
      const r = await api("/api/report/daily");
      reportText = r.markdown;
      report.textContent = reportText;
    } catch (e) { report.textContent = e.message; }
  }

  page.append(
    h("div", { class: "page-head" },
      h("div", null, h("h1", null, "Health"), h("p", null, "Everything Clipper needs to run on its own. A red dot says what to fix.")),
      h("div", { class: "actions" }, h("button", { class: "btn", onclick: load }, icon("refresh"), "Check again"))),
    h("div", { class: "stack-lg" },
      h("section", { class: "panel stack" }, h("h2", null, "Checks"), list),
      h("section", { class: "panel stack" }, h("h2", null, "Results after 48 hours"), results),
      h("section", { class: "panel stack" },
        h("div", { class: "row between wrap" }, h("h2", null, "Daily report"),
          h("button", { class: "btn sm", onclick: () => reportText && copyText(reportText, "Report", "Copied the report") }, icon("copy"), "Copy")),
        report)));
  load();
}
