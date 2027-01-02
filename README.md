# JayFlow AIO v0.2.6 — Windows proof of concept

**New contributor or AI agent?** Start with [AGENTS.md](AGENTS.md), [project context](docs/PROJECT_CONTEXT.md), [roadmap](docs/ROADMAP.md) and [contributing](CONTRIBUTING.md).

A model-agnostic Windows desktop agent inspired by the interaction model of
Skydive and built on Freefall's Windows Rust client and Python brain.
This unsigned development build continues the recovered 0.2.4 work. It
allows exact local commands on a fresh installation, limits copied
diagnostics to stage and timing data, and keeps double Esc active during
AI startup and consent. A task ending does not prove the desktop outcome.

## Use
- Run the Windows AIO EXE alone. The verified Python brain is compressed in
  the executable and extracted into a versioned per-user JayFlow folder on
  the first run. No separate Freefall / Python / Rust installation or ZIP
  extraction is required. No administrator privilege is needed.
- Click the small top-of-screen pill, or Ctrl+Shift+Space (if registration
  succeeds). Try “mở Notepad” without a key. For AI, open Settings and
  configure your provider. New installations select MeoAI, which uses
  the DeepSeek adapter with a separate credential at meoai.top. Check
  the actual endpoint before sharing screen content.
- Hướng dẫn reads the primary screen without input. Thao tác can use
  the real cursor or route a single-app task to a bound window. Check
  the recipients and scope on the consent prompt before proceeding. Choose “Chỉ lần này” (once) or “Cho phép & ghi nhớ”
  (remember for the same model, recipients and scope). Settings can clear
  saved permissions. Common exact commands such as “mở Notepad” launch the named
  system application directly without AI (not a shell). A compound
  Paint drawing request opens or reuses Paint first and uses detailed
  captures for the AI drawing steps. “mở YouTube” asks the default
  HTTPS browser to navigate directly to https://www.youtube.com/.
  The browser contacts the site. JayFlow sends no screenshot for that
  exact command. A Notepad-open-and-type request launches Notepad locally, then AI handles
  the actual typing after the focused editor is verified.
- After submitting text, the small pill displays a separate scrollable
  response bubble with model text and live status. Open it for chat details
  or dismiss the result after completion.
- Press Stop, Esc twice within a second, or Esc once with JayFlow focused.
  Mouse and keyboard takeover uses the Freefall monitor. Review each
  confirmation. Timeout and Stop deny the request. Save credentials using
  Windows DPAPI. The app excludes its own overlay from capture where
  Windows permits and refuses its own window's input.
- Microphone capture requires separate consent. Voice and device-specific
  behavior remain unverified in this release.
- The owned loopback brain stays warm between requests with the same
  model settings; changed settings restart it. Streaming statuses and
  answers are shown locally. After actions, desktop capture refreshes
  after a short settling interval. Drive also refreshes about every 350 ms.
- Private app mode and model settings are in the expanded settings panel.
  Full-screen mode currently targets the primary monitor only.
- DeepSeek via a reseller: Settings → provider "DeepSeek (custom
  endpoint)" presets model `deepseek-v4.1-flash-1214` and base URL
  `https://xai247.xyz/v1`; paste the reseller API key and Save. For an
  official DeepSeek key, change the base URL to
  `https://api.deepseek.com`. Generic OpenAI-compatible endpoints also
  accept remote `https://` base URLs; `http://` is loopback-only.

## Build and verify

Follow the [portable build instructions](tools/README-portable.md) for
pinned inputs, PowerShell commands and native verification. Public builds
must omit `JAYFLOW_PERSONAL_GEMINI_KEY`. Use only the EXE and its checksum.
The plain `cargo build --locked --release` target requires a sibling brain
runtime. The AIO feature embeds the verified ZIP. See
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
verifies focus again before and during typing. The maintainer reported one successful 0.2.3 Notepad task.

The Windows CI fixtures and build checks are described in the portable instructions.
Unsigned development EXEs may trigger Windows SmartScreen or Smart App
Control. Verify the SHA-256 from the artifact delivery with
`Get-FileHash .\JayFlow-AIO-0.2.6.exe -Algorithm SHA256`.
Live AI latency and real task accuracy remain unverified.
Multiple monitor selection and continuous voice interaction remain future work.
Corrections stop the previous worker before starting another task. Never
rely on a retry to undo existing changes.

Upstream attribution: https://github.com/walidboulanouar/freefall,
source at a85dec96ac00fbbd59b36a1f308a3b57c9a1c16a (MIT). The bundled brain is the
official 0.3.1 release. The modified Rust runner exposes progress/streamed
answers and adds explicit GUI Drive consent; native Windows input refuses
the JayFlow overlay itself.
