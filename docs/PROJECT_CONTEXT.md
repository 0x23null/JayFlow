# Project context for AI agents

**Current baseline:** JayFlow AIO v0.2.3, Windows x64. This document is the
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
- Provider: OpenAI, Anthropic, Gemini, OpenRouter, Ollama, LM Studio,
  local OpenAI-compatible endpoint. Gemini Flash-Lite is a default, not
  a dependency of planner architecture. A fast-decision model is optional.
  Do not assume any service/model is free or available without checking.
- Execution: guide/read-only, private-app background, explicit GUI Drive
  on primary monitor. Foreground input is guarded by the upstream input
  arbiter, process ownership checks, safety gate and cancellation.
  GUI verifies actual recipients every real session. User can explicitly
  allow once or remember permission for the same provider/model/credential/
  scope; recipients still must match. Settings can clear permission files.
  High-risk confirmations are denied. Common explicit allowlisted launch requests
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

## Current next task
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

## Experimental rebuild lane: drag-path advisory (26 Dec 2026)

Stacked on PR #49, native drag receipts distinguish sampled path changes
from general region changes. The ordinary verifier verdict and input
admission remain unchanged. Scoped Windows tests and native scripted-wire
fixtures passed, including Stop and abort on unconfirmed input. This does
not prove live model planning or goal completion. See
[rebuild evidence](../rebuild/deskdive/README.md#native-drag-path-feedback).
Next: strengthen generic UI grounding and verify an actual live-model
natural drawing including an independently matched saved file; do not send
another beta merely because CI is green.

## Experimental rebuild lane: concise stroke path (26 Dec 2026)

Stacked on PR #50. The new opt-in model tool `stroke_path` converts two
to four direct-coordinate points to the existing bounded ActionBlock; it
does not maintain a continuous mouse hold or change any review or Stop
behavior. Scoped actual Windows scripted-wire regression passed: five
connected strokes independently verified in two paths and three provider
requests, first unconfirmed stroke stopped the tail, and Stop at review
dispatched zero input. Three focused schema/opt-in/grid tests passed.
The earlier positive fixture was blocked before any input; the corrected
bounded startup probe verified all three cases. No real model call or
saved creative output has been demonstrated. The public workflow now
covers both original block fixtures and the new path format.

## Experimental rebuild lane: local provider error status (26 Dec 2026)

The fixed local HUD message maps only closed Brain failure categories
and numerical HTTP status. No provider message or credential is exposed;
no existing gate, Stop, resume or retry behavior changes. Narrow surface
and higher-priority safety cause remain tested. The isolated Windows
regression passed category/layout/localization, native build and actual
owner pause with a local scripted 503 (two identical requests, zero
dispatch, untouched canvas and clean Stop). This is not a live AI
acceptance or an assertion of physical screen text pixels.

## Experimental rebuild lane: explicit lossless screen encoding (26 Dec 2026)

The existing optional provider setting `vision_detail = "original"`
now selects bounded RGB PNG on native Gemini HTTP. Default JPEG and
other model routes are unchanged; the same authorized frame, edge limit
and coordinate mapping are preserved, with no alpha or additional screen
region. Scoped Windows checks passed the explicit one-PNG wire, default
JPEG signed replay, RGB equality/no upscale/reduced geometry and native
build, then five independently verified actual synthetic strokes with
scripted PNG Gemini-wire requests and clean Stop. These results do not
establish live model accuracy, a saved natural-language creative goal,
or improved latency. No user default has changed.
