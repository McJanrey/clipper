import { h, $, api, icon, clear, toast, errorState } from "./core.js";

// [id, label, icon, href]; a plain string is a section label
const NAV = [
  "Create", ["home", "Home", "home", "#/"],
  "Library", ["projects", "Projects", "folder", "#/projects"], ["sources", "Sources", "tv", "#/sources"], ["reels", "Reels", "link", "#/reels"],
  "Live", ["live", "Live", "radio", "#/live"],
  "More", ["settings", "Settings", "settings", "#/settings"], ["health", "Health", "zap", "#/health"],
];
const ROUTES = [
  [/^#?\/?$/, "home", () => import("./home.js")],
  [/^#\/projects$/, "projects", () => import("./projects.js")],
  [/^#\/project\/([^/]+)$/, "projects", () => import("./project.js"), "Project"],
  [/^#\/clip\/([^/]+)\/([^/]+)$/, "projects", () => import("./editor.js"), "Clip"],
  [/^#\/sources$/, "sources", () => import("./sources.js")],
  [/^#\/reels$/, "reels", () => import("./reels.js")],
  [/^#\/live$/, "live", () => import("./live.js")],
  [/^#\/settings$/, "settings", () => import("./settings.js")],
  [/^#\/health$/, "health", () => import("./health.js")],
];

const nav = $("#nav"), main = $("#main");
const crumb = $("#crumb"), status = $("#status");
const ITEMS = NAV.filter(Array.isArray);
NAV.forEach((n) => nav.append(Array.isArray(n) ? h("a", { href: n[3], "data-id": n[0] }, icon(n[2]), h("span", null, n[1])) : h("div", { class: "nav-label", "aria-hidden": "true" }, n)));

let current = null, token = 0;
async function route() {
  const hash = location.hash || "#/";
  const t = ++token;
  if (current && current.destroy) { try { current.destroy(); } catch { /* view cleanup must not block navigation */ } }
  current = null;
  const hit = ROUTES.map(([re, nav, load, sub]) => [re.exec(hash), nav, load, sub]).find(([m]) => m);
  const [m, active, load, sub] = hit || [null, "home", ROUTES[0][2]];
  const item = ITEMS.find((n) => n[0] === active);
  const sep = () => h("span", { "aria-hidden": "true" }, "/");
  clear(crumb).append(h("span", null, "Clipper"), sep(), sub ? h("a", { href: item[3] }, item[1]) : h("b", null, item[1]), ...(sub ? [sep(), h("b", null, sub)] : []));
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
    if (v.update) {
      foot.append(h("a", { class: "update-link", href: "#/settings" }, `Update to v${v.latest}`));
      status.prepend(h("a", { class: "sc update", href: "#/settings", title: "Open Settings to update" }, h("i"), h("span", null, `Update available: v${v.latest}`)));
    }
  } catch { foot.append(h("div", { class: "row" }, "Local, no uploads")); }
})();

// status chips (top bar)
const liveChip = h("span", { class: "sc" }, h("i"), h("span", null, "No channels live"));
status.append(liveChip, h("span", { class: "sc pos" }, h("i"), h("span", null, "Local, no uploads")));
function setLive(n) { liveChip.classList.toggle("pos", n > 0); liveChip.lastChild.textContent = n > 0 ? `${n} live` : "No channels live"; }

// live dot: show when any channel is live and being recorded
async function pollLive() {
  try {
    const d = await api("/api/live");
    setLive(d.channels.filter((c) => c.live).length);
    const on = d.channels.some((c) => c.session && c.session.recording);
    const a = nav.querySelector('[data-id="live"]');
    a.querySelector(".dot")?.remove();
    if (on) a.append(h("i", { class: "dot", title: "Recording" }));
  } catch { /* the live view reports its own errors */ }
}
pollLive(); setInterval(pollLive, 30000);

// red banner while processing is paused (Ollama down / model missing); the server retries every 60 s
const banner = $("#blocked");
async function pollBlocked() {
  try {
    const b = await api("/api/blocked");
    banner.classList.toggle("hidden", !b.reason);
    if (b.reason) clear(banner).append(h("b", null, b.reason + ". "), "Processing is paused and will resume on its own. ", h("a", { href: "#/health" }, "Open Health"));
  } catch { /* server unreachable: the pages say so */ }
}
pollBlocked(); setInterval(pollBlocked, 15000);

route();
