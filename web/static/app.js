// Clipper web app — drives the AI Clipping flow against the FastAPI backend.
const $ = (s) => document.querySelector(s);

const TOOLS = [
  { icon: "✂️", label: "AI Clipping", active: true },
  { icon: "🔍", label: "Find Moments" },
  { icon: "🎬", label: "AI Video" },
  { icon: "🎞️", label: "Video Editor" },
  { icon: "📝", label: "Video Summary" },
  { icon: "📄", label: "Transcripts" },
  { icon: "💬", label: "AI Subtitles" },
  { icon: "🎚️", label: "Speech Enhancer" },
  { icon: "🖼️", label: "AI Reframe" },
  { icon: "🌅", label: "AI Thumbnail" },
  { icon: "🎥", label: "B-roll" },
  { icon: "🪝", label: "AI Hook" },
];

// build tool grid
const tools = $("#tools");
const tpl = $("#tool-tpl");
TOOLS.forEach((t) => {
  const node = tpl.content.cloneNode(true);
  const btn = node.querySelector(".tool");
  node.querySelector("span").textContent = t.icon;
  node.querySelector(".label").textContent = t.label;
  if (t.active) {
    btn.classList.add("border-brand");
    btn.querySelector(".label").classList.add("text-brand");
  }
  btn.onclick = () => {
    if (t.active) { $("#source").focus(); $("#source").scrollIntoView({ behavior: "smooth", block: "center" }); }
    else toast(`${t.label} — coming soon`);
  };
  tools.appendChild(node);
});

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(t._t);
  t._t = setTimeout(() => t.classList.add("hidden"), 2200);
}

// options toggle + source hint buttons
$("#opts-toggle").onclick = () => $("#opts").classList.toggle("hidden");
document.querySelectorAll(".src-btn").forEach((b) => {
  b.onclick = () => { $("#source").focus(); toast("Paste the video link above, then hit →"); };
});

// nav (home/library)
document.querySelectorAll(".nav-item").forEach((n) => {
  n.onclick = () => {
    const v = n.dataset.view;
    $("#view-home").classList.toggle("hidden", v !== "home");
    $("#view-library").classList.toggle("hidden", v !== "library");
  };
});

// submit
$("#go").onclick = startClip;
$("#source").addEventListener("keydown", (e) => { if (e.key === "Enter") startClip(); });

async function startClip() {
  const source = $("#source").value.trim();
  if (!source) { toast("Paste a video link first"); return; }

  $("#go").disabled = true;
  $("#results").classList.add("hidden");
  $("#gallery").innerHTML = "";
  showProgress("Starting…", 2);

  const body = {
    source,
    clips: +$("#o-clips").value || 6,
    model: $("#o-model").value,
    llm_model: $("#o-llm").value.trim() || "llama3.1:8b",
    nvenc: $("#o-nvenc").checked,
    title: $("#o-title").checked,
  };

  let id;
  try {
    const r = await fetch("/api/clip", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    id = (await r.json()).id;
  } catch (e) {
    showProgress("Failed to start — is the server running?", 0, true);
    $("#go").disabled = false;
    return;
  }

  const es = new EventSource(`/api/events/${id}`);
  es.onmessage = (ev) => {
    const d = JSON.parse(ev.data);
    showProgress(d.stage, d.pct, d.status === "failed");
    if (d.status === "done" || d.status === "failed") {
      es.close();
      finish(id, d.status);
    }
  };
  es.onerror = () => { es.close(); finish(id, "done"); };
}

function showProgress(stage, pct, failed = false) {
  $("#progress").classList.remove("hidden");
  $("#stage").textContent = stage;
  $("#pct").textContent = `${pct}%`;
  $("#bar").style.width = `${pct}%`;
  $("#bar").classList.toggle("bg-red-500", failed);
  $("#bar").classList.toggle("bg-brand", !failed);
}

async function finish(id, status) {
  $("#go").disabled = false;
  const r = await fetch(`/api/jobs/${id}`);
  const job = await r.json();
  if (status === "failed" || !job.clips || !job.clips.length) {
    showProgress("No clips produced — check the server log", 100, true);
    return;
  }
  setTimeout(() => $("#progress").classList.add("hidden"), 600);
  renderGallery(id, job.clips);
}

function renderGallery(id, clips) {
  const g = $("#gallery");
  g.innerHTML = "";
  clips.forEach((c) => {
    const poster = `/clips/${id}/${encodeURIComponent(c.poster)}`;
    const video = `/clips/${id}/${encodeURIComponent(c.file)}`;
    const score = c.score ?? 0;
    const hue = score >= 85 ? "bg-brand text-ink-950" : score >= 70 ? "bg-yellow-400 text-ink-950" : "bg-ink-700 text-gray-200";
    const el = document.createElement("div");
    el.className = "card-hover bg-ink-850 border border-ink-800 rounded-xl overflow-hidden cursor-pointer";
    el.innerHTML = `
      <div class="relative aspect-[9/16] bg-black">
        <img src="${poster}" class="w-full h-full object-cover" onerror="this.style.opacity=.2" />
        <span class="absolute top-2 left-2 ${hue} text-xs font-bold px-2 py-0.5 rounded-full">★ ${score}</span>
        <div class="absolute inset-0 grid place-items-center opacity-0 hover:opacity-100 bg-black/30 text-3xl">▶</div>
      </div>
      <div class="p-2.5">
        <p class="text-xs font-semibold leading-snug line-clamp-2">${c.title || "Clip"}</p>
        <a href="${video}" download class="mt-2 block text-center text-xs bg-ink-800 hover:bg-brand hover:text-ink-950 rounded-md py-1.5" onclick="event.stopPropagation()">Download</a>
      </div>`;
    el.querySelector(".relative").onclick = () => openModal(video, c.title || "Clip");
    g.appendChild(el);
  });
  $("#results").classList.remove("hidden");
  $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
}

function openModal(video, title) {
  $("#player").src = video;
  $("#m-title").textContent = title;
  $("#m-dl").href = video;
  $("#modal").classList.remove("hidden");
  $("#player").play().catch(() => {});
}
