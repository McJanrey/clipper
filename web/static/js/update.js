import { h, api, toast } from "./core.js";

const mb = (n) => (n / 1048576).toFixed(0);

// Settings > Updates body. `v` is /api/version; it redraws itself while an update runs.
export function updatePanel(v, reload) {
  const box = h("div", { class: "stack" });
  const draw = (p) => {
    box.replaceChildren();
    const rows = [["Installed", `v${v.current}`], ["Latest", v.latest ? `v${v.latest}` : "unknown"]];
    box.append(h("div", { class: "grid cols-2" }, ...rows.map(([k, val]) => h("div", { class: "stack", style: { gap: "2px" } }, h("span", { class: "label" }, k), h("span", { class: "mono" }, val)))));
    if (v.error) box.append(h("p", { class: "hint" }, v.error));
    else if (!v.update) box.append(h("p", { class: "hint" }, "Clipper is up to date."));
    if (v.update && v.notes) box.append(h("pre", { class: "mono", style: { whiteSpace: "pre-wrap", margin: 0, maxHeight: "200px", overflow: "auto", fontSize: "12px", color: "var(--t2)" } }, v.notes));
    if (v.update && !v.installed) box.append(h("p", { class: "hint" }, v.source_msg));
    else if (v.update && v.busy) box.append(h("p", { class: "hint" }, v.busy));
    const working = p && (p.state === "downloading" || p.state === "installing");
    if (p && p.state === "error") box.append(h("p", { class: "hint", role: "alert" }, p.error));
    if (working) {
      const pct = p.total ? Math.round((p.done / p.total) * 100) : 0;
      box.append(h("div", { class: "stack", style: { gap: "6px" } },
        h("div", { class: "bar", role: "progressbar", "aria-valuenow": pct, "aria-valuemin": 0, "aria-valuemax": 100 }, h("i", { style: { width: `${p.state === "installing" ? 100 : pct}%` } })),
        h("span", { class: "hint" }, p.state === "installing" ? "Installing. Clipper will close and reopen." : `Downloading ${mb(p.done)} of ${mb(p.total)} MB`)));
    }
    const go = h("button", { class: "btn primary", type: "button", disabled: !v.update || !v.installed || !!v.busy || working, onclick: start }, "Update now");
    const re = h("button", { class: "btn", type: "button", disabled: working, onclick: async () => { try { Object.assign(v, await api("/api/version?force=true")); draw(p); } catch (e) { toast(e.message, "error"); } } }, "Check again");
    box.append(h("div", { class: "row" }, go, re));
  };
  const poll = async () => {
    try {
      const p = await api("/api/update/progress");
      draw(p);
      if (p.state === "downloading" || p.state === "installing") setTimeout(poll, 700);
    } catch { /* the app is closing for the installer */ }
  };
  const start = async () => {
    try { await api("/api/update/install", { method: "POST" }); poll(); }
    catch (e) { toast(e.message, "error"); await reload?.(); }
  };
  draw(null);
  return box;
}
