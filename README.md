# Clipper — local hosted Opus Clip

Long video in → AI-picked vertical clips with burned-in karaoke captions out.
100% local: whisper on your GPU + Ollama (Qwen) + ffmpeg. No cloud, no per-clip fees.

## Desktop app (Windows)
Download **Clipper-Setup.exe** from the
[Releases](../../releases) page → install → launch.

The installer is tiny (~24 MB). On first launch the app does a one-time setup
(a few minutes, ~1 GB download): it uses a bundled `uv` to provision its own
Python 3.13 runtime and install whisper + the NVIDIA CUDA wheels into
`%LOCALAPPDATA%\Clipper`, and fetches a static ffmpeg if you don't have one.
After that, pick a video, hit **Make Clips**, and the output folder opens when
it's done.

**Requirement:** [Ollama](https://ollama.com/download) installed with a model
pulled (`ollama pull qwen3.6`) — that's the brain that picks the viral moments.

### Web app (WayinVideo-style UI)
The app ships a local web UI. In the desktop app click **🌐 Open Web App**, or run:
```
.venv\Scripts\python web/server.py     # opens http://localhost:8800
```
Paste a link → live progress → a gallery of vertical clips with viral scores,
thumbnails, in-browser preview, and download. Backed by the same local pipeline.

### Build the app yourself
```
powershell -ExecutionPolicy Bypass -File build.ps1
```
Produces `dist\Clipper\Clipper.exe` (portable) and
`installer_out\Clipper-Setup.exe` (installer). Needs `uv` and Python 3.13;
Inno Setup is auto-installed via winget if missing.

## Pipeline
1. **faster-whisper** — word-level transcription (CUDA on your RTX 2080).
2. **Ollama / Qwen** — reads the timestamped transcript, picks the most viral
   self-contained moments with a 0–100 score, title, and reason.
3. **ffmpeg** — cuts each moment, center-crops 16:9 → 9:16 (1080×1920), burns
   animated word-by-word captions, exports a ready-to-post `.mp4`.

## Setup (already done on this machine)
- Python 3.13 venv at `.venv`
- `faster-whisper` + NVIDIA CUDA runtime wheels (cublas / cudnn / cudart)
- ffmpeg 8.x on PATH
- Ollama running with a Qwen model pulled (`qwen3.6`)

Fresh machine:
```
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12
ollama pull qwen3.6
```

## Use
```
.venv\Scripts\python clip.py myvideo.mp4
```
Output → `clips/myvideo/`: numbered mp4s named `NN_scoreXX_title.mp4` plus
`clips.json` (titles, scores, reasons, timestamps).

### Options
| flag | default | what |
|------|---------|------|
| `--clips N` | 6 | max clips to produce |
| `--model` | base | whisper size: tiny / base / small / medium |
| `--llm-model` | qwen3.6 | Ollama model used to pick moments |
| `--min` / `--max` | 18 / 60 | clip length bounds (seconds) |
| `--nvenc` | off | GPU video encode (h264_nvenc) — faster render |
| `--no-cuda` | off | force CPU transcription |

Examples:
```
.venv\Scripts\python clip.py podcast.mp4 --clips 10 --model small --nvenc
.venv\Scripts\python clip.py talk.mp4 --llm-model llama3.1:8b
```

## Tuning notes
- **Better transcription** → `--model small` or `medium` (slower, more accurate words).
- **Better picks** → swap `--llm-model`. **Use a model that fits your VRAM** —
  big models (e.g. qwen3.6, 23GB) spill to CPU and time out on an 8GB card.
  `llama3.1:8b` (default) and `qwen2.5-coder:7b` fit 8GB and are fast. Thinking
  models auto-run with `think:false`; any Ollama model works.
- **Hybrid detection** → clips come from two signals: the LLM reading the
  transcript (spoken hooks) **and** audio-energy spikes (loud action / hype /
  laughs with little speech). Catches both podcast-style and gaming moments.
- **Caption look** lives in `clipper/captions.py` (font, size, colors, position
  via `MarginV`). Highlight color = `PrimaryColour`, idle = `SecondaryColour`.
- **Crop** is static center (`clipper/render.py`). Swap the `crop` filter there
  later for face/speaker tracking if you want auto-reframe.

## Roadmap (not built yet)
- `yt-dlp` URL ingest (paste a YouTube link instead of a file)
- Active-speaker tracking for dynamic reframe
- Hook/title overlay at clip start

## YouTube Shorts sources (Sources tab)
Per-channel profiles in `clips/sources/<slug>.json` (links, credit line, hashtags,
description template, 15-59 s length, min score, caption preset, prompt, permission
policy). **Run source** clips each link one at a time (failed links are skipped and
reported) and packages every clip for Shorts: 1080x1920, length hard-capped (max 179 s),
title <= 100 chars with ` #Shorts`, `<clip>.youtube.txt`, and `clips/sources/<slug>/upload_sheet.csv`.
Gallery cards have Copy title / Copy description. You upload by hand; log each post in the
Growth tracker (`clips/sources/tracker.csv`: views, likes, subs, avg views per Short, views/hour).
Set `CLIPPER_LLM_MODEL` to change the picker model for batch runs (default `llama3.1:8b`).
Tests: `python -m unittest discover -s tests`.

## Opus-class features (opus-upgrade)
- **Score breakdown**: each clip has `score` plus `hook`/`flow`/`value`/`trend` (0-100) and `score_reason`.
- **Auto-reframe**: `--reframe auto|center|split` (OpenCV face tracking, smoothed crop path; `split` = cam on top, gameplay below, optional `--cam-box`).
- **Aspects**: `--aspects 9:16,1:1,16:9`, captions re-laid-out per canvas.
- **Captions**: 11 templates, `--style` JSON overrides (position/size/colours/words/uppercase), brand kit in `clips/settings.json` (`/api/settings`).
- **Cuts**: `--silence-ms 600`, `--remove-fillers`; per-clip editor `POST /api/clips/{job}/{file}/edit` re-renders as a new version.
- **Projects**: `/api/projects` (list/rename/delete with `?confirm=true`), `/api/projects/{id}/export.zip`.

## Twitch live auto-clipping (twitch-live)
Live tab: add public Twitch channels (read-only; no login, chat or follows). While a channel is live the
app records the HLS stream (streamlink -> ffmpeg `-c copy`) into rolling chunks (default 10 min, 30 s overlap),
reads chat anonymously (`justinfan`), and runs each finished chunk through the normal pipeline one at a time
(fair across channels). Chat bursts (message rate plus LUL/KEKW/W/"clip it") a few seconds after a moment boost
and add clip candidates. Clips land in one project per stream, `<channel> live <date>`; nothing is uploaded.
Raw chunks are deleted after successful processing (`keep_raw` to keep); recording pauses under 15 GB free.
State lives in `clips/twitch/` (`watchlist.json`, `sessions/<id>/session.json`, `chat.jsonl`).
API: `/api/live`, `/api/live/channels[/{login}[/stop]]`, `/api/live/settings`, `/api/live/sessions[/{id}[/stop]]`.
Set `CLIPPER_LIVE=0` to disable the watcher. Clipping other streamers without permission can cause copyright strikes.
