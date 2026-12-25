# Project context for AI agents

**Current baseline:** JayFlow AIO v0.2.1, Windows x64. This document is the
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
  GUI asks actual screen recipients every real session, and high-risk
  confirmations are denied. Common explicit allowlisted launch requests
  use Windows system executables; no arbitrary command shell.
- Credentials: Windows DPAPI for saved keys, environment for brain child,
  never public credential artifacts or CI secrets. Personal bootstrap
  functionality is optional at compile time and MUST be unset for public
  builds. User data and audio are not checked into Git.
- UI: Noto Sans covers Vietnamese. eframe/egui small pill, expanded text
  view, isolated settings panel, activity detail and copyable diagnostics.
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
| Native action | User then reported “Không thực hiện được” (task failed). Exact failure stage is not yet confirmed. Do not claim real desktop action success. |
| v0.2.1 | Idle capture exclusion now disabled, copy-error button, stage logs for first frame/request/last actual brain error. Built Windows x64; needs user confirmation on real Windows. |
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
Drive refreshes after acknowledged actions or a short interval. The
GUI controls capture exclusion only for active sessions.

## Current next task
Reproduce the reported Windows action failure using v0.2.1 and a harmless
Notepad test. Copy diagnostics and establish whether first-frame capture,
request transport, Gemini inference or Windows action failed. Redact
credentials and private text before posting. Fix the specific root cause
and add a regression test. Only then extend native annotation/cursor and
measure real Windows latency. Consult ROADMAP for priorities.
