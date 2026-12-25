# JayFlow — Windows desktop agent MVP v0.1.1

JayFlow is a prototype desktop companion for Windows, with a Rust/egui GUI and the upstream Freefall client and protocol. It starts in an explicitly labelled **offline scripted demo**. It is not a replacement for Skydive yet: native voice capture, realtime conversation, global hotkey, click-through annotation/cursor, cross-app Drive mode, and long-running workflows are planned, not shipped.

## Quick start (Windows x64) — portable
1. Extract **the entire** JayFlow 0.1.1 portable ZIP to one folder. Keep the
   `brain` directory beside `JayFlow.exe`. Run JayFlow.exe. The portable
   package includes the Freefall-compatible Python brain and its Python 3.13
   runtime; no separate Freefall, Python or Rust installation is needed.
2. Start with Offline demo, then open **Model & settings → Windows agent**.
   Google Gemini and `gemini-3.5-flash-lite` are the defaults; enter your own
   eligible API key from https://aistudio.google.com/api-keys. Alternatively
   select another provider and an available vision model ID. The app discovers
   its bundled runtime relative to the executable.
3. For local models use Ollama, LM Studio or an OpenAI-compatible loopback
   HTTP(S) server with an explicit port. A fast decision model is optional
   (same provider; blank = local safety checker).
4. Open a harmless target e.g. Notepad, select `notepad`, begin in Preview or
   Guide (no input). Approve the actual named data recipients if recognized.
   Only then choose Act in app. Stop or double Esc stops the run.
   Upstream high-risk confirmation requests are denied; don't use elevated
   Windows windows or sensitive text. Free tier data treatment varies by provider.

The portable executable is unsigned. The runtime was extracted as data from
the official Freefall v0.3.1 MSI after verifying its published SHA-256,
without running the installer. It ships as an adjacent runtime, not a separate
installation. Keep the folder intact. See PORTABLE-PROVENANCE.txt in the ZIP.

To build from source on Windows with Rust + MSVC Build Tools, use
`cargo build --locked --release`. Place the verified extracted `brain` directory
beside the resulting executable (or use the supplied portable runtime).

Real screen interaction is Windows-only. The Linux build is a scripted UI demo and never captures the screen or sends mouse/keyboard input. The demo ignores the prompt semantically: it has no model and shows a fixed fixture; it is marked as such.

## Architecture
- Rust UI (egui/eframe) runs a worker thread so model/brain startup and network do not block redraw. Provider choice is separate from the OS executor.
- Owned Python brain (bundled portable runtime) launched on an ephemeral loopback port; upstream HMAC proof authenticates it, not an arbitrary existing server.
- The upstream Rust Windows client owns Windows.Graphics.Capture, UI Automation, background execution, scoped process identity and input handling. All sessions bind to one app; the client does not offer Drive.
- The original Freefall consent gate asks in the GUI about actual upstream-reported recipients before each session; no `--yes`. The UI's Stop asks the original arbiter to cancel and release input. Upstream risky-action confirmations are denied.
- A small upstream integration patch exposes planner labels and command acknowledgment/refusal as progress; safety and capture logic stay unchanged.
- API keys are passed only to the owned brain in its environment and are never saved by JayFlow; the masked field retains the key for the current app session. The brain may keep its own local task/diagnostic data in the user's JayFlow data folder; hosted provider data handling is subject to that provider. Screen contents may be sensitive—only approve a trusted recipient and harmless target app.
- No GitHub publishing; no hidden background recording; no remote brain connection.

## Verification
```sh
cargo test --locked
cargo check --locked --target x86_64-pc-windows-msvc
cargo run --locked -- --smoke-ui
```
The cross-target check tests Rust type correctness, not native Windows runtime behavior. Only the scripted demo and platform-neutral tests are verified on the Linux cloud computer. Native Windows capture, UIA, background input, hooks, provider APIs and actual Windows responsiveness need a Windows test machine and the user's chosen provider credential. Don't treat simulated timing as AI latency.

## What comes next
1. Validate Windows end-to-end in Notepad and browser with harmless test data; establish first-feedback, first-action and completion p50/p95 with real vision providers; verify Stop closes the session and no off-target input.
2. Improve the visual overlay, global shortcut and hotkey-owned push-to-talk (with user-visible microphone state); stream partial STT separately from the planner and add local speech model options.
3. Add continuous observation, target highlighting, correction and app state verification; compare real model routes by action accuracy, latency and cost, not the model name. Only after explicit consent UI and Windows safety tests, consider foreground/Drive and cross-app workflows.

## Attribution
Vendored Freefall source from https://github.com/walidboulanouar/freefall at a85dec96ac00fbbd59b36a1f308a3b57c9a1c16a, MIT license preserved in `vendor/freefall/LICENSE`. The upstream code is included to make this project reproducible without a GitHub login. The integration progress patch is documented above. JayFlow is a private working prototype; no separate license selected for new project code.

The cloud environment prevented a native X11 virtual-display session. The included
PNG is an offscreen software rasterization of the actual egui UI after the
asynchronous offline demo completed. This validates layout/fixture status without
claiming a running Windows desktop. Use `cargo run --locked -- --render-preview out.ppm`
on Linux to regenerate it.
