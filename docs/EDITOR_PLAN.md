# Clipper editor v2: CapCut-style timeline + AI edit

Decided with MJ 2026-11-30.

- Edits in v1: **zoom punch-ins** and **sound effects**. Emoji/text pops and music come later.
- AI mode: an **AI edit button** in the editor. The AI places the edits, MJ moves or deletes them, then renders. Nothing is applied automatically.
- UI: **full multi-track timeline**.
- Audio: a free CC0 pack, downloaded only after MJ approves the file list and sizes.

## Already exists (reuse, do not rebuild)

- `ClipEditReq` (`web/server.py`): start/end, title, word_edits, remove_words/ranges, caption_style, aspects, reframe, crop_path keyframes, style, silence_ms, remove_fillers.
- `clipper/cuts.py`: keep/cut range math on the SOURCE timeline.
- `clipper/render.py`: `video_chain`, `cut_chain`, `logo_chain`, `render_all`.
- `clipper/signals.py` `load_rms`: loudness per moment.
- `clipper/pick.py`: Ollama `llama3.1:8b` JSON calls.
- `web/static/js/editor.js`: live preview, manual reframe keyframes.

## Phase 1: edit model + render (backend)

- The clip entry gains `edits: [{id, type: "zoom"|"sfx", t, dur, params}]`.
  - `t` is in **source seconds**, like word_edits, so cutting words never moves an edit off its moment.
  - Edits that fall inside a removed range are dropped at render.
- Zoom params: `{scale: 1.0-1.6, ease: "punch"|"smooth"}`.
  - Render: after the crop, `scale=iw*Z:ih*Z:eval=frame`, then a centre `crop` back to the output size.
  - Z(t) is one piecewise ffmpeg expression built from all zoom edits, on the output timeline.
- SFX params: `{sound: "<file id>", gain_db}`.
  - Render: one extra input per distinct sound, then `adelay`, then `amix=normalize=0` with the speech.
  - The output peak is limited (`alimiter`).
- `ClipEditReq.edits` is saved on the clip and used by preview and re-render.
- Tests:
  - Source to output time mapping when cuts are present.
  - Zoom expression built from 0, 1 and overlapping edits.
  - The SFX filter graph string.
  - One real ffmpeg render of a 3 s test clip, skipped when there is no ffmpeg (as CI does now).

## Phase 2: sound pack

- Use CC0 only, for example Kenney.nl audio packs. Show MJ the files and sizes before any download.
- Store the files in `assets/sfx/<category>/`. `assets/sfx/index.json` holds id, category (whoosh/impact/ding/pop/riser), length and license.
- Generated fallback if a category is missing: a whoosh made from a noise sweep with ffmpeg `anoisesrc` and filters.

## Phase 3: AI edit

- `POST /api/clips/{job}/{file}/ai-edit` returns proposed `edits`. It does not render.
- Candidate moments come from data, not from the LLM:
  - punchline words (the end of a sentence just before laughter or a loud spike);
  - RMS peaks;
  - the hook line;
  - speaker cuts from `reframe`.
- The LLM (llama3.1:8b) picks from the candidates by index and chooses zoom or which SFX category. It never makes up timestamps.
- Density caps:
  - at most 1 zoom per about 4 s and 1 SFX per about 6 s;
  - nothing in the first 0.5 s;
  - no SFX on top of a word.
- Deterministic fallback when Ollama is down: the loudest candidates, within the caps.

## Phase 4: timeline UI

- Tracks: Video (thumbnails plus greyed cut regions), Captions (word blocks, click to edit), Zoom, SFX.
- Playhead synced to the preview. Click to seek, scroll to zoom the timeline, drag to move, drag the edges to resize zooms, Delete key removes the selected edit. (Not transition shortcuts, so this stays within the house rule.)
- Live preview:
  - zoom = CSS transform on the video;
  - SFX = WebAudio played when the playhead crosses the edit.
- An "AI edit" button fills the tracks. "Render" sends the edits.
- The app window minimum is 1100x700, but the 375/320 px check still applies: the timeline must not break the layout.

## Phase 5: verify + ship

- Run AI edit plus a render on 2 Caleb Hammer clips (job `cda5a215`) and send MJ the renders.
- Push only after MJ says "push it".
