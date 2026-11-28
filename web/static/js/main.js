import { h, $, api, icon, clear, toast, errorState } from "./core.js";

const NAV = [
  ["home", "Home", "home", "#/"],
  ["projects", "Projects", "folder", "#/projects"],
  ["sources", "Sources", "tv", "#/sources"],
  ["live", "Live", "radio", "#/live"],
  ["settings", "Settings", "settings", "#/settings"],
];
const ROUTES = [
  [/^#?\/?$/, "home", () => import("./home.js")],
  [/^#\/projects$/, "projects", () => import("./projects.js")],
  [/^#\/project\/([^/]+)$/, "projects", () => import("./project.js")],
  [/^#\/clip\/([^/]+)\/([^/]+)$/, "projects", () => import("./editor.js")],
  [/^#\/sources$/, "sources", () => import("./sources.js")],
  [/^#\/live$/, "live", () => import("./live.js")],
  [/^#\/settings$/, "settings", () => import("./settings.js")],
];

const nav = $("#nav"), main = $("#main");
NAV.forEach(([id, label, ic, href]) => nav.append(h("a", { href, "data-id": id }, icon(ic), h("span", null, label))));

let current = null, token = 0;
async function route() {
  const hash = location.hash || "#/";
  const t = ++token;
  if (current && current.destroy) { try { current.destroy(); } catch { /* view cleanup must not block navigation */ } }
  current = null;
  const hit = ROUTES.map(([re, nav, load]) => [re.exec(hash), nav, load]).find(([m]) => m);
  const [m, active, load] = hit || [null, "home", ROUTES[0][2]];
  nav.querySelectorAll("a").forEach((a) => (a.dataset.id === active ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  const page = h("div", { class: "page" });
  clear(main).append(page);
  main.scrollTop = 0;
  try {
    const mod = await load();
    if (t !== token) return;
    const args = (m || []).slice(1).map(decodeURIComponent);
    current = (await mod.render(page, ...args)) || null;
  } catch (e) {
    if (t === token) page.append(errorState(e.message, route));
  }
}
window.addEventListener("hashchange", route);
// anything a handler forgot to catch still shows up for the user
window.addEventListener("unhandledrejection", (e) => { toast((e.reason && e.reason.message) || "Something went wrong", "error"); });

// side footer: version, update link
const foot = $("#side-foot");
(async () => {
  try {
    const v = await api("/api/version");
    foot.append(h("div", { class: "row mono" }, `v${v.current}`), h("div", { class: "row" }, h("span", { class: "status-dot pos" }), "Local, no uploads"));
    if (v.update) foot.append(h("button", { class: "update-link", onclick: () => { api("/api/open-release"); toast("Opening the download page"); } }, `Update to v${v.latest}`));
  } catch { foot.append(h("div", { class: "row" }, "Local, no uploads")); }
})();

// live dot: show when any channel is live and being recorded
async function pollLive() {
  try {
    const d = await api("/api/live");
    const on = d.channels.some((c) => c.session && c.session.recording);
    const a = nav.querySelector('[data-id="live"]');
    a.querySelector(".dot")?.remove();
    if (on) a.append(h("i", { class: "dot", title: "Recording" }));
  } catch { /* the live view reports its own errors */ }
}
pollLive(); setInterval(pollLive, 30000);

route();
