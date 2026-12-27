# MiniSkydive notes (studied 2026-12-28)

Source: MiG-NJU/MiniSkydive (Apache-2.0, arXiv:2612.35593), Windows preview
`windows/miniskydive_win.py`. Skydive-Neo (arXiv:2612.36607) is a trained 27B
VLM + macOS HUD; less applicable to JayFlow's hosted-API Windows client.

## What their Windows virtual cursor actually is
- Cosmetic overlay only: full-screen `WS_EX_LAYERED|TRANSPARENT|TOPMOST|
  NOACTIVATE|TOOLWINDOW`, color-key, `WDA_EXCLUDEFROMCAPTURE`.
- Real input is Win32 `SendInput` — the system pointer still moves. It is
  NOT cursor isolation. JayFlow's Background lane (posted input) is the
  stronger isolation mechanism; keep it.
- Cursor glide: lerp 0.45/step toward target, 3.2s expiry, verb-colored
  chevron + "AI" badge. JayFlow overlay already lerps 0.45 with 1.6s expiry.
- Ink overlay: pen/marker/label/caption with smooth expiry, capture-excluded.

## Taken
- Target annotation ring around the virtual cursor (where agent will act).
- Expiry + glide model (already present, validated against theirs).

## Not taken
- Local HTTP API on 127.0.0.1:8790 — pre-v0.2.1 any web page could drive the
  agent (CSRF-style). JayFlow keeps owner-token brain + no local control API.
- Voice barge-in / streaming ASR: JayFlow steering is text queue + abort.
- Change-gated screen streaming + fresh-frame-on-demand: brain protocol
  change, deferred.
