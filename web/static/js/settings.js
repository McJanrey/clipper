import { updatePanel } from "./update.js";
import { h, api, icon, clear, toast, seg, switchEl, aspectIcon, capBlock, LLMS, store, errorState, skeletons } from "./core.js";

const FONTS = ["Arial Black", "Impact", "Segoe UI", "Arial", "Verdana", "Tahoma", "Trebuchet MS", "Georgia", "Bahnschrift", "Franklin Gothic Heavy"];
const CORNERS = [["top-left", "Top left"], ["top-right", "Top right"], ["bottom-left", "Bottom left"], ["bottom-right", "Bottom right"]];

export async function render(page) {
  page.append(h("div", { class: "page-head" }, h("div", null, h("h1", null, "Settings"))), h("div", { class: "stack-lg" }, ...skeletons(3, "skel", { height: "180px", borderRadius: "16px" })));
  let s, o, lv, ver = { current: "", update: false };
  try { [s, o, lv] = await Promise.all([api("/api/settings"), api("/api/options"), api("/api/live")]); ver = await api("/api/version").catch(() => ver); }
  catch (e) { clear(page).append(h("div", { class: "page-head" }, h("h1", null, "Settings")), errorState(e.message, () => render(clear(page)))); return; }
  const brand = { ...s.brand }, def = { ...s.defaults }, live = { ...lv.settings };
  let llm = store.get("llm", LLMS[0].id), logoPath = "", logoVer = Date.now();
  const timers = [];
  let drv = { enabled: true, can_drive: false, folder_id: "", queued: 0, uploaded_count: 0, last_cleanup: null, last_error: null };
  try { drv = await api("/api/drive/status"); } catch { /* panel shows defaults */ }

  const f = (label, el, hint) => h("label", { class: "field" }, h("span", null, label), el, hint ? h("small", null, hint) : null);
  const panel = (title, sub, ...kids) => h("section", { class: "panel stack" }, h("div", null, h("h2", null, title), sub ? h("p", { class: "sub" }, sub) : null), ...kids);

  // ---- brand kit ----
  const colour = (key, label) => {
    const hex = h("input", { class: "input", maxlength: 7, placeholder: "Template default", value: brand[key] || "", "aria-label": `${label} hex`, style: { width: "140px" } });
    const pick = h("input", { type: "color", value: /^#[0-9a-f]{6}$/i.test(brand[key]) ? brand[key] : "#ffffff", "aria-label": label });
    pick.addEventListener("input", () => { hex.value = pick.value.toUpperCase(); brand[key] = hex.value; });
    hex.addEventListener("input", () => { brand[key] = hex.value.trim(); if (/^#[0-9a-f]{6}$/i.test(brand[key])) pick.value = brand[key]; });
    return f(label, h("div", { class: "row" }, pick, hex, h("button", { class: "btn ghost sm", type: "button", onclick: () => { hex.value = ""; brand[key] = ""; } }, "Reset")));
  };
  const stage = h("div", { class: "logo-stage", "aria-label": "Logo preview" });
  const logoImg = h("img", { alt: "" });
  const drawLogo = () => {
    stage.replaceChildren();
    if (!brand.logo) { stage.append(h("p", { class: "hint", style: { padding: "12px", textAlign: "center", marginTop: "40%" } }, "No logo")); return; }
    logoImg.src = `/api/brand/logo?v=${logoVer}`;
    logoImg.onerror = () => { logoImg.remove(); };
    const [v, hz] = brand.logo_pos.split("-");
    Object.assign(logoImg.style, { width: `${brand.logo_scale * 100}%`, opacity: brand.logo_opacity, top: v === "top" ? "5%" : "auto", bottom: v === "bottom" ? "5%" : "auto", left: hz === "left" ? "6%" : "auto", right: hz === "right" ? "6%" : "auto" });
    stage.append(logoImg);
  };
  const pathIn = h("input", { class: "input", placeholder: "Full path to a png, jpg or webp (up to 5 MB)", "aria-label": "Logo file path", oninput: (e) => { logoPath = e.target.value.trim(); } });
  const pickBtn = h("button", { class: "btn hidden", type: "button", onclick: async () => { try { const p = await window.pywebview.api.pick_file("image"); if (p) { pathIn.value = p; logoPath = p; } } catch { toast("Could not open the file dialog", "error"); } } }, icon("upload"), "Choose file");
  const pickReady = () => { if (window.pywebview && window.pywebview.api && window.pywebview.api.pick_file) pickBtn.classList.remove("hidden"); };
  pickReady(); window.addEventListener("pywebviewready", pickReady);
  const corner = h("div", { class: "pos4", role: "group", "aria-label": "Logo position" });
  const drawCorner = () => { corner.replaceChildren(...CORNERS.map(([v, l]) => h("button", { type: "button", style: { width: "88px" }, "aria-pressed": String(brand.logo_pos === v), onclick: () => { brand.logo_pos = v; drawCorner(); drawLogo(); } }, l))); };
  drawCorner(); drawLogo();
  const range = (key, min, max, step, label, fmt) => {
    const val = h("span", { class: "mono muted" }, fmt(brand[key]));
    const inp = h("input", { type: "range", min, max, step, value: brand[key], "aria-label": label, oninput: (e) => { brand[key] = +e.target.value; val.textContent = fmt(brand[key]); drawLogo(); } });
    return h("div", { class: "stack", style: { gap: "4px" } }, h("div", { class: "row between" }, h("span", { class: "label" }, label), val), inp);
  };
  const fontIn = h("input", { class: "input", list: "fonts", value: brand.font || "", placeholder: "Template default", maxlength: 60, oninput: (e) => { brand.font = e.target.value.trim(); } });

  // ---- defaults ----
  const cb = capBlock({ options: o.caption_templates, id: def.caption_style, position: def.position, onId: (v) => (def.caption_style = v), onPos: (v) => (def.position = v) });
  timers.push(cb.stop);
  const aspectEls = ["9:16", "1:1", "16:9"].map((a) => {
    const i = h("input", { type: "checkbox", checked: def.aspects.includes(a), onchange: () => {
      const on = ["9:16", "1:1", "16:9"].filter((x, k) => aspectEls[k].querySelector("input").checked);
      if (!on.length) { i.checked = true; return; }
      def.aspects = on;
    } });
    return h("label", { class: "check-pill" }, i, h("span", null, aspectIcon(a), a));
  });
  const silVal = h("span", { class: "mono muted" }, def.silence_ms ? `${def.silence_ms} ms` : "Off");
  const sil = h("input", { type: "range", min: 0, max: 2000, step: 100, value: def.silence_ms, "aria-label": "Cut pauses longer than", oninput: (e) => { def.silence_ms = +e.target.value; silVal.textContent = def.silence_ms ? `${def.silence_ms} ms` : "Off"; } });

  // ---- models + storage ----
  const models = h("div", { class: "stack", style: { gap: "8px" }, role: "radiogroup", "aria-label": "Language model" }, LLMS.map((m) => {
    const r = h("input", { type: "radio", name: "llm", value: m.id, checked: m.id === llm, onchange: () => { llm = m.id; } });
    return h("label", { class: "model-card" }, r, h("div", null, h("div", null, m.name, h("span", { class: "mono faint", style: { marginLeft: "8px", fontSize: "12px" } }, m.id)), h("p", { class: "muted", style: { marginTop: "2px" } }, m.note)));
  }));
  const num = (key, min, max, step = 1) => h("input", { class: "input", type: "number", min, max, step, value: live[key], oninput: (e) => { live[key] = +e.target.value; } });

  // ---- phone review (Google Drive) ----
  const drvLine = h("p", { class: "hint", role: "status" }), drvList = h("div", { class: "stack", style: { gap: "4px" } });
  const drvFolder = h("input", { class: "input", value: drv.folder_id, maxlength: 100, "aria-label": "Drive folder id", oninput: (e) => { drv.folder_id = e.target.value.trim(); } });
  const drvText = () => (drv.last_error ? drv.last_error
    : !drv.can_drive ? "Reconnect YouTube to allow Drive backup (Sources page, same Connect button)."
    : `${drv.uploaded_count} on Drive, ${drv.queued} waiting. Last Sunday cleanup: ${drv.last_cleanup || "never"}.`);
  const drvDraw = () => { drvLine.textContent = drvText(); drvLine.style.color = drv.last_error ? "#ff8a8e" : ""; };
  drvDraw();
  const drvBtn = (label, fn) => h("button", { class: "btn", type: "button", onclick: async (e) => {
    const b = e.currentTarget; b.setAttribute("aria-busy", "true");
    try { await fn(); } catch (er) { toast(er.message, "error"); } finally { b.removeAttribute("aria-busy"); try { drv = { ...drv, ...(await api("/api/drive/status")) }; } catch { /* keep */ } drvDraw(); }
  } }, label);
  const drvUpload = drvBtn("Upload all clips now", async () => {
    await api("/api/drive/settings", { method: "PUT", body: { enabled: drv.enabled, folder_id: drv.folder_id } });
    const r = await api("/api/drive/sync", { method: "POST" }); toast(`${r.queued} clip${r.queued === 1 ? "" : "s"} queued for Drive`);
  });
  const drvPreview = drvBtn("Preview Sunday cleanup", async () => {
    const r = await api("/api/drive/cleanup?dry_run=true", { method: "POST" });
    drvList.replaceChildren(h("p", { class: "hint" }, r.files.length ? `Would permanently delete ${r.files.length} file${r.files.length === 1 ? "" : "s"} older than 7 days (${r.kept_scheduled} kept because they are scheduled):` : `Nothing to delete. ${r.kept_recent} recent, ${r.kept_scheduled} scheduled.`),
      ...r.files.map((x) => h("div", { class: "mono muted", style: { overflowWrap: "anywhere", fontSize: "12px" } }, x.name)));
  });
  const saveBtn = h("button", { class: "btn primary lg", onclick: save }, icon("check"), "Save changes");
  async function save() {
    saveBtn.setAttribute("aria-busy", "true");
    try {
      const body = { brand: { ...brand }, defaults: { ...def } };
      if (logoPath) body.brand.logo = logoPath;
      const saved = await api("/api/settings", { method: "PUT", body });
      Object.assign(brand, saved.brand); Object.assign(def, saved.defaults);
      logoPath = ""; pathIn.value = ""; logoVer = Date.now(); drawLogo();
      await api("/api/live/settings", { method: "PUT", body: live });
      await api("/api/drive/settings", { method: "PUT", body: { enabled: drv.enabled, folder_id: drv.folder_id } });
      store.set("llm", llm);
      toast("Settings saved");
    } catch (e) { toast(e.message, "error"); } finally { saveBtn.removeAttribute("aria-busy"); }
  }

  clear(page).append(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Settings"), h("p", null, "Stored on this computer. Brand kit and defaults apply to new clips and to every render from the editor."))),
    h("datalist", { id: "fonts" }, FONTS.map((x) => h("option", { value: x }))),
    h("div", { class: "stack-lg", style: { maxWidth: "960px" } },
      panel("Brand kit", "Fonts and colours override the caption template. The logo is burned into every clip.",
        h("div", { class: "grid brand-grid" },
          h("div", { class: "stack" }, f("Caption font", fontIn, "Must be installed on this computer"),
            h("div", { class: "grid cols-2" }, colour("primary", "Highlight colour"), colour("secondary", "Text colour")),
            h("div", { class: "field" }, h("span", null, "Logo"), h("div", { class: "row wrap" }, h("div", { style: { flex: "1 1 240px" } }, pathIn), pickBtn,
              brand.logo ? h("button", { class: "btn danger", type: "button", onclick: () => { brand.logo = ""; logoPath = ""; pathIn.value = ""; drawLogo(); toast("Logo removed. Save to apply."); } }, "Remove") : null),
              h("small", null, brand.logo ? `Saved logo: ${brand.logo}. Pick another file to replace it.` : "A copy is stored in the settings folder, your original is never touched.")),
            h("div", { class: "field" }, h("span", null, "Logo position"), corner),
            h("div", { class: "grid cols-2" }, range("logo_opacity", 0.05, 1, 0.05, "Logo opacity", (v) => `${Math.round(v * 100)}%`), range("logo_scale", 0.05, 0.4, 0.01, "Logo size", (v) => `${Math.round(v * 100)}% of width`))),
          stage)),
      panel("Defaults for new projects", "Home starts from these values. You can change them per project.",
        cb.el,
        h("div", { class: "grid cols-2" },
          h("div", { class: "field" }, h("span", null, "Output sizes"), h("div", { class: "checks" }, aspectEls)),
          h("div", { class: "field" }, h("span", null, "Reframe"), seg([["auto", "Face track"], ["center", "Center"], ["split", "Split"]], def.reframe, (v) => { def.reframe = v; }, "Reframe"))),
        h("div", { class: "grid cols-2" },
          h("div", { class: "stack", style: { gap: "4px" } }, h("div", { class: "row between" }, h("span", { class: "label" }, "Cut pauses longer than"), silVal), sil)),
        switchEl("Remove filler words (um, uh)", def.remove_fillers, (v) => { def.remove_fillers = v; }).el),
      panel("Language model", "Runs locally through Ollama and picks the moments and writes hooks. Only models that fit in 8 GB of video memory are offered.", models),
      panel("Disk and live recording", "Recording pauses when free space drops below the limit.",
        h("div", { class: "grid cols-3" }, f("Pause below (GB free)", num("min_free_gb", 0, 10000, 1)), f("Check channels every (s)", num("poll_s", 15, 3600)), f("Recordings at once", num("max_concurrent_recordings", 1, 4))),
        switchEl("Keep the raw recording after clipping", live.keep_raw, (v) => { live.keep_raw = v; }).el,
        h("p", { class: "hint" }, "Raw recordings are large. Leave this off unless you want to re-clip a stream later.")),
      panel("Phone review (Google Drive)", "Every finished clip (9:16 only) is copied to a Drive folder so you can watch it on your phone. On Sundays (US Eastern) copies older than 7 days are deleted for good, except clips scheduled in the future.",
        switchEl("Back up clips to Drive", drv.enabled, (v) => { drv.enabled = v; }).el,
        f("Drive folder id", drvFolder, "The last part of the folder link. Save changes to apply."),
        drvLine,
        h("div", { class: "row wrap" }, drvUpload, drvPreview),
        drvList),
      panel("Updates", "Clipper updates itself from its GitHub releases. Your clips, settings and YouTube sign-in stay.", updatePanel(ver)),
      h("div", { class: "savebar" }, saveBtn)));
  return { destroy() { timers.forEach((f) => f()); window.removeEventListener("pywebviewready", pickReady); } };
}
