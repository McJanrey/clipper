import { h, api, icon, clear, toast, seg, switchEl, aspectIcon, capPicker, capPreview, LLMS, store, errorState, skeletons } from "./core.js";

const FONTS = ["Arial Black", "Impact", "Segoe UI", "Arial", "Verdana", "Tahoma", "Trebuchet MS", "Georgia", "Bahnschrift", "Franklin Gothic Heavy"];
const CORNERS = [["top-left", "Top left"], ["top-right", "Top right"], ["bottom-left", "Bottom left"], ["bottom-right", "Bottom right"]];

export async function render(page) {
  page.append(h("div", { class: "page-head" }, h("div", null, h("h1", null, "Settings"))), h("div", { class: "stack-lg" }, ...skeletons(3, "skel", { height: "180px", borderRadius: "16px" })));
  let s, o, lv;
  try { [s, o, lv] = await Promise.all([api("/api/settings"), api("/api/options"), api("/api/live")]); }
  catch (e) { clear(page).append(h("div", { class: "page-head" }, h("h1", null, "Settings")), errorState(e.message, () => render(clear(page)))); return; }
  const brand = { ...s.brand }, def = { ...s.defaults }, live = { ...lv.settings };
  let llm = store.get("llm", LLMS[0].id), logoPath = "", logoVer = Date.now();
  const timers = [];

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
  const cp = capPreview(() => ({ id: def.caption_style, position: def.position }));
  timers.push(cp.stop);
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
      store.set("llm", llm);
      toast("Settings saved");
    } catch (e) { toast(e.message, "error"); } finally { saveBtn.removeAttribute("aria-busy"); }
  }

  clear(page).append(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Settings"), h("p", null, "Stored on this computer. Brand kit and defaults apply to new clips and to every render from the editor."))),
    h("datalist", { id: "fonts" }, FONTS.map((x) => h("option", { value: x }))),
    h("div", { class: "stack-lg", style: { maxWidth: "960px" } },
      panel("Brand kit", "Fonts and colours override the caption template. The logo is burned into every clip.",
        h("div", { class: "grid", style: { gridTemplateColumns: "minmax(0, 1fr) 180px", alignItems: "start" } },
          h("div", { class: "stack" }, f("Caption font", fontIn, "Must be installed on this computer"),
            h("div", { class: "grid cols-2" }, colour("primary", "Highlight colour"), colour("secondary", "Text colour")),
            h("div", { class: "field" }, h("span", null, "Logo"), h("div", { class: "row wrap" }, h("div", { style: { flex: "1 1 240px" } }, pathIn), pickBtn,
              brand.logo ? h("button", { class: "btn danger", type: "button", onclick: () => { brand.logo = ""; logoPath = ""; pathIn.value = ""; drawLogo(); toast("Logo removed. Save to apply."); } }, "Remove") : null),
              h("small", null, brand.logo ? `Saved logo: ${brand.logo}. Pick another file to replace it.` : "A copy is stored in the settings folder, your original is never touched.")),
            h("div", { class: "field" }, h("span", null, "Logo position"), corner),
            h("div", { class: "grid cols-2" }, range("logo_opacity", 0.05, 1, 0.05, "Logo opacity", (v) => `${Math.round(v * 100)}%`), range("logo_scale", 0.05, 0.4, 0.01, "Logo size", (v) => `${Math.round(v * 100)}% of width`))),
          stage)),
      panel("Defaults for new projects", "Home starts from these values. You can change them per project.",
        h("div", { class: "grid", style: { gridTemplateColumns: "minmax(0, 1fr) 168px", alignItems: "start" } },
          capPicker(o.caption_templates, def.caption_style, (v) => { def.caption_style = v; cp.redraw(); }), cp.el),
        h("div", { class: "grid cols-2" },
          h("div", { class: "field" }, h("span", null, "Output sizes"), h("div", { class: "checks" }, aspectEls)),
          h("div", { class: "field" }, h("span", null, "Reframe"), seg([["auto", "Face track"], ["center", "Center"], ["split", "Split"]], def.reframe, (v) => { def.reframe = v; }, "Reframe"))),
        h("div", { class: "grid cols-2" },
          h("div", { class: "field" }, h("span", null, "Caption position"), seg([["top", "Top"], ["middle", "Middle"], ["bottom", "Bottom"]], def.position, (v) => { def.position = v; cp.redraw(); }, "Caption position")),
          h("div", { class: "stack", style: { gap: "4px" } }, h("div", { class: "row between" }, h("span", { class: "label" }, "Cut pauses longer than"), silVal), sil)),
        switchEl("Remove filler words (um, uh)", def.remove_fillers, (v) => { def.remove_fillers = v; }).el),
      panel("Language model", "Runs locally through Ollama and picks the moments and writes hooks. Only models that fit in 8 GB of video memory are offered.", models),
      panel("Disk and live recording", "Recording pauses when free space drops below the limit.",
        h("div", { class: "grid cols-3" }, f("Pause below (GB free)", num("min_free_gb", 0, 10000, 1)), f("Check channels every (s)", num("poll_s", 15, 3600)), f("Recordings at once", num("max_concurrent_recordings", 1, 4))),
        switchEl("Keep the raw recording after clipping", live.keep_raw, (v) => { live.keep_raw = v; }).el,
        h("p", { class: "hint" }, "Raw recordings are large. Leave this off unless you want to re-clip a stream later.")),
      h("div", { class: "savebar" }, saveBtn)));
  return { destroy() { timers.forEach((f) => f()); window.removeEventListener("pywebviewready", pickReady); } };
}
