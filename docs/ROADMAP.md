# Roadmap (agent handoff)

The aim is a useful, low-latency model-agnostic Windows assistant, not just
a demo UI. Coordinate with the maintainer and open issues/PRs before taking
an area. Mark completed work only after validating it. Stay on patch
releases 0.2.x until the maintainer approves a minor/major bump.

## P0 — make the basic Windows flow reliable
- [x] Single-file embedded runtime with integrity check and no external install.
- [x] Text-first collapsible UI, model settings, global hotkey implementation.
- [x] Optional microphone-to-text implementation, no background listening.
- [x] Owned warm brain, per-session recipient consent, GUI Drive opt-in,
  stage/error diagnostics and screenshot restoration when idle.
- [x] Identify reported typing denial from the real 0.2.1 diagnostic;
  unbound Drive marked every text command secure by default. Implement
  verified text focus and fail-closed regression checks in 0.2.2.
- [x] Add explicit once/remember scoped consent and a settings reset.
- [x] Actual 0.2.2 test isolated a second layer: brain refused before typing
  because it never got protocol v1 client.state.ax_focus. 0.2.3 supplies
  real focus report and restores previous foreground after consent.
- [x] Actual v0.2.3 Windows retest: maintainer confirmed Notepad opened and text was entered without obvious errors (one task).
- [ ] Verify remaining real-Windows acceptance: Guide, private app, Stop and consent reuse.
- [ ] Make native Windows CI fixture reliable: capture, foreground focus,
  Unicode input and secure-field denial, Background input, Esc hooks.
  Distinct from real model/Notepad E2E. See native-windows-smoke.yml.
- [ ] Validate harmless tasks end-to-end on Windows 11: open Notepad, type
  test text into a blank document, stop mid-task, switch target, verify no
  off-target input and credentials/own overlay protected. Test guide (no input).
- [ ] Validate app's global shortcut, DPAPI reload, correct UI restoration,
  microphone consent/record/cancel, runtime first-run and update behavior.
- [ ] Record Windows hardware/OS, provider route, success rate, t_first_feedback,
  t_first_acknowledged_action, end-to-end, cancellation latency; p50/p95
  with repetitions. Keep screenshots/logs anonymized. No claim of Skydive
  parity without evidence.

## P1 — interface and control quality
- [x] Reuse verified runtime-repair directories (partial issue #4); no
  destructive cleanup of possibly active runtime folders.
- [x] Floating response bubble under pill with live progress, actual model
  text, Stop and dismiss/open controls; native placement still needs testing.
- [ ] Native click-through annotation layer (cursor target marker, circle,
  arrow, short text) from actual structured protocol events. Exclude
  overlay from recording and never draw over protected credential fields.
- [ ] Robust multimonitor and mixed DPI selection/mapping; verify physical
  and logical coordinate transforms.
- [ ] Handle user interruption/updated text while working; maintain safe
  task context and stop old actions before applying a correction.
- [ ] Explicit confirmation UI for specific high-risk actions if implemented;
  no global allow or bypass. Default remains deny.
- [ ] Reduce capture/encoding cost and ensure bounded memory. Benchmark
  warm/cold startup, runtime unpacking, idle CPU/RAM and active performance.

## P2 — richer conversation
- [x] Fix the 250 ms minimum recording threshold in 16-bit PCM (partial #9).
- [ ] Streaming text/audio provider adapter and realtime model path,
  while keeping text-first and optional mic. Retain provider independence.
- [ ] Optional device selector, local speech-to-text and text-to-speech.
- [ ] Reproducible unsigned development build and signed public release
  strategy (maintainer-controlled, never publish personal EXE).
- [ ] More real-device tests and benchmark harness; contribution docs updated
  as features become verified.
