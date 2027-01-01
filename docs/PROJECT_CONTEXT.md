# Project context for AI agents

**Current baseline:** JayFlow AIO v0.2.5, Windows x64. This document is the
handoff context for humans and agents working in the same repository.
Maintain it as facts change. Do not include the user's private conversations,
credentials, account records or private paths.

## Mission and UX
Build a real, lightweight Windows desktop agent with the feel of Skydive:
a top-center floating pill; click or global shortcut to expand; natural
text prompt; optional speech; observe the screen, navigate and execute
the user's task, display readable status, and stop immediately when asked.
Settings should be separate. One portable executable should run without
installing Freefall, Python or Rust. Model choice is pluggable and owned
by the user, not locked to one provider.

Skydive is an interaction reference only. We are not reproducing its
proprietary implementation, brand, model or claimed latency. Freefall is
MIT-licensed and the starting point for the shared Rust client and Python
brain. See the upstream attribution in README.

## Current architecture

```text
Compact egui GUI / global hotkey / optional microphone
                 |
             Rust job worker
      model config + safe local quick actions
                 |
      owned Python Freefall brain (loopback WS)
      planner + decision backend + upstream safety
                 |
         authenticated Rust client
      capture / mapping / UIA / Win32 SendInput
                 |
      user-approved Windows desktop scope
```

- AIO resource: verified release brain ZIP embedded into EXE; atomic
  extraction into a versioned per-user folder. Current source requires
  an archive and SHA-256 as build-time inputs rather than committing a
  binary runtime. Original Freefall MIT and runtime/font licenses retained.
- Brain: Freefall v0.3.1 official Windows release runtime (Python 3.13).
  Upstream core source at a85dec96ac00fbbd59b36a1f308a3b57c9a1c16a, same
  protocol version. See vendor and the patch notes. The authenticated owned
  brain starts on an ephemeral loopback port and is reused across
  compatible requests; configuration changes restart it.
- Provider: OpenAI, Anthropic, Gemini, OpenRouter, DeepSeek (custom
  endpoint), Ollama, LM Studio, OpenAI-compatible (custom endpoint).
  New installs default to MeoAI with a separate DPAPI credential and the DeepSeek adapter.
  A fast-decision model is optional. Do not assume any service/model is
  free or available without checking.
- Custom endpoints (maintainer-assigned, 27 Dec 2026): DeepSeek and generic
  OpenAI-compatible endpoints may be remote https (http only for loopback,
  no credentials/query/fragment in the URL; a pasted `/chat/completions`
  suffix is stripped). Ollama/LM Studio remain loopback-only. The DeepSeek
  preset is model `deepseek-v4.1-flash-1214` at `https://xai247.xyz/v1`
  (editable to the official `https://api.deepseek.com`); it routes through
  the brain's `deepseek` vendor, which disables thinking and points on the
  0-1000 grid — the generic compatible route does neither, so DeepSeek
  models should use the DeepSeek provider, not the generic one. The consent
  question names the custom endpoint host, and remembered permission is
  scoped to the endpoint. Root cause of "cannot request the API": the
  compatible provider was classified local-only, so every remote endpoint
  was rejected before any request was sent. Verified by unit tests and a
  mock-endpoint brain run; live reseller + real-Windows task still need
  maintainer confirmation with their own key entered in Settings (DPAPI).
- Execution: guide/read-only, private-app background, explicit GUI Drive
  on primary monitor. Foreground input is guarded by the upstream input
  arbiter, process ownership checks, safety gate and cancellation.
  GUI verifies actual recipients every real session. User can explicitly
  allow once or remember permission for the same provider/model/credential/
  scope; recipients still must match. Settings can clear permission files.
  Confirmation requests require user review and default to denial on timeout. Common explicit allowlisted launch requests
  use Windows system executables; no arbitrary command shell.
- Credentials: Windows DPAPI for saved keys, environment for brain child,
  never public credential artifacts or CI secrets. Personal bootstrap
  functionality is optional at compile time and MUST be unset for public
  builds. User data and audio are not checked into Git.
- UI: Noto Sans covers Vietnamese. eframe/egui small pill, expanded text
  view, isolated settings panel, activity detail and copyable diagnostics.
  0.2.2 adds a floating response bubble under the pill during and after
  requests, showing real model message events and live translated status;
  the Stop button remains visible.
  Windows WinMM optional recorded WAV; current STT uses Gemini on explicit
  approval; transcript is reviewed before submit. No ambient listening.
- Performance: UI worker thread avoids blocking redraw. Warm brain,
  streamed statuses/replies, ~350 ms Drive refresh and fresh capture after
  acknowledged actions reduce delay; not continuous realtime inference.

## Observed evidence (not claims beyond the tests)

| Milestone | Observed |
|---|---|
| v0.1 / v0.1.1 | Cross-built Windows executable; portable brain detected in actual user screenshot. Initial scoped mode required an already open app. |
| v0.2 | User's actual Windows session showed local brain verification, model selection and consent accepted for Google. EXE embeds runtime and runs without separate extraction/install. |
| Native action | User then reported “Không thực hiện được” (task failed). The v0.2.1 trace subsequently confirmed capture/request and first action; typing failed with secure_field. Do not claim real desktop action success. |
| v0.2.1 | Idle capture exclusion now disabled, copy-error button, stage logs for first frame/request/last actual brain error. Built Windows x64; needs user confirmation on real Windows. |
| v0.2.2 | Root cause: unbound desktop Drive always treated typing as secure. New native UIA focus proof requires a verified non-password Edit/Document control owned by the foreground process, repeats proof before and during injection, and fails closed for unknown focus. Explicit scoped consent may be remembered. Real Windows retest then failed before typing: the brain asked because focused element was unknown. |
| v0.2.3 | Existing protocol v1 focus report sent before each frame in consented desktop Drive (verified actual UIA role/name only, no value, with last command identity); stale/password/unknown cleared. UI remembers and attempts to restore actual previous foreground app after consent without force. Tests and cross-build. User reported actual Windows Notepad launch and text entry succeeded in v0.2.3 (26 Dec 2026 ICT); other native scenarios remain unverified. |
| Test evidence | 10 app unit tests with AIO (including full embedded runtime extraction/reuse) and 84 upstream-core tests passed on Linux. Windows cross target type-check/link succeeded. |
| GUI preview | Software rasterization from real egui layout, not a Windows screen recording. |
| Unverified | Actual Windows foreground execution, Windows capture edge cases, microphone, shortcut, credential storage behavior, latency and model task accuracy not tested end-to-end on a native test host. |

## Known limitations / non-goals
- Primary monitor only in foreground mode. Native annotation/drawing
  overlays, click-position marker, continuous multimodal conversation,
  full-duplex speech, concurrent steering within the same task, and
  high-risk user-confirmation UI are not complete.
- Freefall upstream is not a proven hardened Windows agent; do not disable
  safeguards or advertise all actions as reliable. Windows elevated apps
  can bypass ordinary low-level hook delivery; remain unelevated.
- Exact local quick actions are not AI. Offline demo is a scripted fixture,
  not an inference test and never a performance benchmark.
- The initial personal EXE could contain a bootstrap key by user request;
  that binary is not included in this repo or public release flow. Never
  build public artifacts with that variable or expose a real credential.

## Upstream integration patch notes
The vendor tree remains attributed to Freefall under MIT. The local core
runner exposes live labels, replies, command acknowledgments, stage errors,
and a GUI-specific consent path for Drive while refusing headless Drive.
It preserves actual-recipient gate/owner proof and default deny for risky
confirmations. Native full-screen input rejects JayFlow's own window.
Drive refreshes after acknowledged actions or a short interval.
The 0.2.2 patch adds desktop-focus attestation and a once/remember consent
choice without weakening secure-field protection. The
GUI controls capture exclusion only for active sessions.

## Historical next task after 0.2.3
The maintainer confirmed v0.2.3 opened Notepad and typed successfully on native Windows. Next,
repeat after choosing remember and run Guide/Notepad private-app tiers per issue #3; verify no
new consent prompt appears for unchanged scope. Confirm password/unknown
focus still fails closed and Stop works. Redact credentials and private
text before posting diagnostics. Only then extend native annotation/cursor
and measure real Windows latency. Stay on 0.2.x until maintainer approval.

## Native test harness (issue #3)

The `Native Windows smoke` workflow runs on a fresh GitHub-hosted Windows
runner with `FREEFALL_WINDOWS_E2E=1`. It exercises actual capture, real
foreground UIA focus reports, Unicode typing into a disposable Win32 editor,
rejection of an owned synthetic password field, Background-mode fixture
typing, and keyboard-hook Esc twice. It uses no model credentials or provider
calls and uploads no captured images. A missing interactive environment is
a failure, not a skipped pass. The new fixture test checks actual text observed
by the fixture and verifies only a boolean for the unchanged password.
This is not a proof of modern Notepad, JayFlow overlay UX, DPAPI, or model
planning; their integration tests are still required.

**Native milestone, 26 Dec 2026 ICT:** Maintainer reported opening Notepad and entering text successfully using v0.2.3, with no issue noticed. This is a user-reported end-to-end success for a single task, not an automated CI result or proof of every acceptance criterion. Preserve issue #3 until scoped mode, Guide, Stop, consent reuse and broader multi-step scenarios are verified.

## Computer-use core slice, 28 Dec 2026
Maintainer handed main-dev to Muse (direct PR/merge authority) and named the
core problem: computer use quality, concretely drawing in Paint. Audit found
three starvation points, fixed in this slice: (1) a `drag` line planned as a
teleport — move, down, one jump, up in a single input batch — which canvas
apps can sample as no stroke at all; drags now interpolate into paced steps
(<=18 global points, 8 ms apart, dwell at both ends) and clicks hold 35 ms
(double-click gap 90 ms), in the vendored core planner, with background-mode
click detection ignoring the pacing sleeps. (2) Task budget was the brain
default 10 Drive turns / 120 s / 600 output tokens; JayFlow sessions now set
25 turns / 300 s / 1200 tokens. (3) Frames were 1280px JPEG 70; sessions now
request 1600px JPEG 82 so small toolbars stay readable. Stop/takeover and the
safety gate are unchanged. Verified offline by planner regression tests
(interpolated path, step bound, exact endpoints, short drag stays short);
real-Windows Paint drawing with a live model remains the deciding test.

## Click-through overlay, 28 Dec 2026
First maintainer run of the core-slice EXE (DeepSeek 1214 via XAI247): 10
commands acknowledged ok, the 11th refused `off_target_window: JayFlow
controls are protected`, and the brain stopped the task. Cause: the pill is
capture-excluded (invisible to the model) but physically occludes the
top-center of the screen, so a click/stroke aimed under it hits JayFlow
itself. Fix: while a task runs with the pill collapsed, the overlay window
is click-through (`WS_EX_LAYERED | WS_EX_TRANSPARENT`), so input lands on
the target app; expanding via Ctrl+Shift+Space, a consent question, or
Settings turns it off so Stop/answers stay clickable, and Esc twice remains
the native stop. Pill label while busy now says "Esc×2 để dừng". Needs
real-Windows confirmation that the layered style does not disturb egui
rendering or the hotkey-expand path.

## Dual-cursor direction, 28 Dec 2026

Skydive's own cursor is not a virtual desktop/video stream. It is a
click-through transparent overlay (synthetic cursor + glass annotations)
plus window-targeted background input on the real desktop, with
human-yielding when the user touches the physical mouse. JayFlow already
has two of the three pieces: click-through pill (#59) and Background-mode
posted input. Missing pieces, in order: (1) a separate full-screen
overlay window (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST |
WS_EX_NOACTIVATE`, capture-excluded) that animates a synthetic cursor to
each action's coordinates; (2) Background lane as default for
single-app tasks, Drive (real cursor) only for canvas/games that ignore
posted input; (3) UIA patterns (Invoke/Value) alongside PostMessage;
(4) `WH_MOUSE_LL` human-yielding pause in the background lane.
FlashCUA steal list (research 28 Dec): local tile-diff settle detection,
unchanged-screen turn skip, screenshot-history compaction, changed-region
crop-zoom. Its tile-diff upload/RIL do not transfer to a hosted API;
JayFlow's bottleneck is API turn latency, not transport.

## Perf/verify/recovery bundle, 28 Dec 2026
Maintainer evidence: slow per-request processing, unverified endings,
cursor glitch/stall, one refused command kills the task. Changes:
recoverable refusals (off_target_window, no_frame_mapping, bad_command
syntax) become feedback with a fresh frame instead of ok=false, bounded
at 6 per session; safety refusals still hard-stop. Frames 1440px/JPEG78
-> 1280px/JPEG74 (-21% pixels/frame), output cap 800->700 tokens,
text-field settle wait 1500->700ms. Virtual cursor invalidates only
old+new cursor rects instead of the full screen every 16ms. Guidance:
verify end state before done, never repeat an identical refused action.
Live latency/verification still need maintainer Windows runs; offline
numbers only.


## Stabilization on 2 January 2027 ICT

The 0.2.4 recovery commit 6ba5bf4 supersedes the December tuning notes.
Keep its short guidance, speed profiles and honest command failures.
The 0.2.5 changes add keyless local entry, stage-only diagnostic copying,
a Windows graphics fallback and interruptible startup. The small Windows
monitor patch mirrors the core kill decision to the cancellation flag while
the worker is blocked. Original events still go to the session for takeover
and held-input release. See WORKLOG.md for current evidence and
tools/README-portable.md for the pinned release inputs.
