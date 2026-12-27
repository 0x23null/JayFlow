# JayFlow AIO v0.2.3 — Windows proof of concept

**New contributor or AI agent?** Start with [AGENTS.md](AGENTS.md), [project context](docs/PROJECT_CONTEXT.md), [roadmap](docs/ROADMAP.md) and [contributing](CONTRIBUTING.md).

A model-agnostic Windows desktop agent inspired by the interaction model of
Skydive and built on Freefall's Windows Rust client and Python brain.
**Not production-ready Skydive parity.** This is a functional test build; 0.2.3 adds the missing foreground-focus protocol report and attempts to restore the previously focused app after consent. 0.2.2 added scoped consent and floating replies; native typing still needs retest.

## Use
- Run the Windows AIO EXE alone. The verified Python brain is compressed in
  the executable and extracted into a versioned per-user JayFlow folder on
  the first run. No separate Freefall / Python / Rust installation or ZIP
  extraction is required. No administrator privilege is needed.
- Click the small top-of-screen pill, or Ctrl+Shift+Space (if registration
  succeeds). Enter text. Hướng dẫn reads the primary screen without input;
  Thao tác is the explicit foreground desktop-control option. The app
  asks for the actual recipients and full desktop permission before frames
  or input. Choose “Chỉ lần này” (once) or “Cho phép & ghi nhớ”
  (remember for the same model, recipients and scope). Settings can clear
  saved permissions. Common exact commands such as “mở Notepad” launch the named
  system application directly without AI (not a shell). A compound
  Notepad-open-and-type request launches Notepad locally, then AI handles
  the actual typing after the focused editor is verified.
- After submitting text, the small pill displays a separate scrollable
  response bubble with model text and live status. Open it for chat details
  or dismiss the result after completion.
- Stop / Esc twice (or one Esc while JayFlow itself is focused) cancels; mouse/keyboard takeover uses the upstream
  Freefall monitor. A risky confirmation is denied rather than silently
  approved. Settings are separate and credentials may be saved using
  Windows DPAPI. The app excludes its own overlay from capture where
  Windows permits and refuses its own window's input.
- Voice is optional: click Nói, allow microphone and Google Gemini
  transcription, speak up to 20 seconds, click Xong, review transcript,
  then submit. No microphone capture in the background.
- The owned loopback brain stays warm between requests with the same
  model settings; changed settings restart it. Streaming statuses and
  answers are shown locally. After actions, desktop capture refreshes
  immediately or at ~350 ms intervals. This is not the same as Skydive's
  continuous realtime multimodal video inference.
- Private app mode and model settings are in the expanded settings panel.
  Full-screen mode currently targets the primary monitor only.
- DeepSeek via a reseller: Settings → provider "DeepSeek (custom
  endpoint)" presets model `deepseek-v4.1-flash-1214` and base URL
  `https://xai247.xyz/v1`; paste the reseller API key and Save. For an
  official DeepSeek key, change the base URL to
  `https://api.deepseek.com`. Generic OpenAI-compatible endpoints also
  accept remote `https://` base URLs; `http://` is loopback-only.

The personal test build may be compiled with `JAYFLOW_PERSONAL_GEMINI_KEY`
as a one-time bootstrap. It is recoverable from the personal binary, so
**do not distribute that binary**. The source repo has no API key, and a
normal build omits this environment variable. The app encrypts stored
credentials with DPAPI; change/delete the key in Settings if needed.
A copied key from chat should be replaced when the test ends.

## Build
```powershell
cargo build --locked --release
```
The non-AIO build requires a sibling brain runtime. For a single executable,
create a ZIP from the verified official Freefall v0.3.1 MSI containing
`brain/python/...`, set `JAYFLOW_RUNTIME_ZIP` to the ZIP's absolute path
and `JAYFLOW_RUNTIME_SHA256` to its SHA-256 hex string, then:
```powershell
cargo build --locked --features aio --release
```
See `tools/README-portable.md` for obtaining the runtime. Verify the MSI
and original SBOM; never execute the MSI when extracting its contents for
a build. The AIO installer refuses unsafe archive paths and checks the
embedded archive digest; it extracts atomically and never deletes unrelated data.
The original Freefall MIT license and runtime licenses are retained. See
`THIRD_PARTY_NOTICES.txt` and `assets/NotoSans-LICENSE.txt`.

## Tests and limitations
Cloud tests cover the portable extraction, provider validation, audio WAV encoding,
offline demo/stop, Freefall protocol and consent gates, and explicit GUI
authorization for Drive. A Windows cross-build verifies the native calls type-check
and link. The first Windows run authenticated the local brain and accepted Google screen consent, but the user reported a failed task. Version 0.2.1 restores normal screenshot behavior when idle and includes a copy-diagnostics button, first-frame/request stage logs, and the last real brain error instead of a generic stopped status.

The v0.2.1 Notepad diagnostic confirmed first-frame capture, AI request and
first action succeeded; the next typing command was denied as secure_field.
0.2.2 verifies live Windows UI Automation focus, process ownership and
non-password text control before typing; password or unknown focus stays
blocked. Scoped consent can be remembered explicitly. Offline regression
tests and Windows cross-compilation do not replace a native retest.

The 0.2.2 real Windows retest confirmed capture and an acknowledged action,
then the brain refused typing before sending the command: “the focused
element is unknown”. 0.2.3 sends authentic UI Automation focus metadata
via protocol v1 client.state.ax_focus (role/name, never a field value), clear
when unknown/password, with the last acknowledged command id. The brain
retains its original risk/confirmation rules; the client independently
verifies focus again before and during typing. No native success claim yet.

The cloud computer runs Linux, so native screen capture, mouse,
keyboard, microphone, hotkey and DPAPI behavior need a real Windows test.
Unsigned development EXEs may trigger Windows SmartScreen or Smart App
Control. Verify the SHA-256 from the artifact delivery with
`Get-FileHash .\JayFlow-AIO-0.2.3.exe -Algorithm SHA256`.
No measured real Windows latency or guaranteed task correctness yet.
Native ink annotations, multimodal continuous conversation, concurrent correction
during a task, multiple monitor selection and UI confirmation of high-risk
actions are still future work. No background audio, no arbitrary shell quick
actions, no default auto-approval.

Upstream attribution: https://github.com/walidboulanouar/freefall,
source at a85dec96ac00fbbd59b36a1f308a3b57c9a1c16a (MIT). The bundled brain is the
official 0.3.1 release. The modified Rust runner exposes progress/streamed
answers and adds explicit GUI Drive consent; native Windows input refuses
the JayFlow overlay itself.
