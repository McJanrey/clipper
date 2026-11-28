# Clipper design direction

Written before the UI redesign, following the unslop direction format.

- **Product.** A private desktop app that turns a long video into scored, captioned vertical clips on the user's own GPU, with no uploads.
- **Character.** Calm, exact, dense without noise. A tool you leave open for hours, not a landing page.
- **World.** An edit bay at night: near-black graphite surfaces, reference monitors, timecode and cut markers. Reference products are Opus Clip and Linear.
- **Moments.** The clips carry the colour: 9:16 thumbnails that play on hover, and the score badge with its four hook/flow/value/trend bars. Chrome stays neutral; everything else is hairlines and surface steps.
- **Signature.** The score chip: a tabular mono number with four hairline bars, used on every clip card and in the editor. Cut-marker amber is the single accent (selection, trim handles, top scores, progress).

## Tokens

- Neutrals: graphite ramp `#08090a` page, `#0b0c0e` sidebar, `#111214` card, `#18191c` raised, hairline `rgba(237,238,240,.08)`. Text `#ededee` / `#a3a4a9` / `#7f8087`.
- Accent `#f0a847` with dark text `#1a1204`. Semantic: green `#4cc38a` (done), red `#e5484d` (error, recording).
- Type: Geist (UI) and Geist Mono (numbers, timecodes), self-hosted in `web/static/fonts` (SIL OFL). Weights 400 and 500. Scale 12 / 13 / 14 / 16 / 20 / 24. `tabular-nums` on scores and durations.
- Spacing on a 4px grid. Radius: control 8, card 12, panel 16, tag 6.
- Motion: one curve `cubic-bezier(.22,1,.36,1)`, 120 to 200ms for feedback, one fade-and-rise on view change. All of it off under `prefers-reduced-motion`.
- Icons: lucide paths inlined in `js/icons.js`, 16px, stroke 1.5, no emoji.

## Rules

- Copy is plain sentence case, no exclamation marks, no hype, no trailing periods on labels.
- Untrusted text (titles, yt-dlp output, LLM text) only goes through `textContent`. The `h()` helper has no HTML-string path.
- Every list has loading (skeleton), empty and error states. Async results show a toast.
- Desktop first (window minimum 1100 x 700). Below 900px the sidebar becomes a rail, below 640px a bottom tab bar.
