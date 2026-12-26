# JayFlow native rebuild experiment (not a release)

Provisional engine: DeskDive v0.5.1, upstream commit
`9a5fb9011aed3fc96e622193b4cd1970949c69d7` (MIT OR Apache-2.0, see upstream
and included MIT notice). This branch preserves current JayFlow/Freefall
main and tracks a small reviewable patch rather than vendoring another
engine wholesale. No new JayFlow license is assigned here.

The patch works on DeskDive's native Rust HUD rather than a second desktop
controller: retain the existing capture-excluded layered window, Stop,
local review, typed command editor and settings infrastructure. Add a bounded
multi-line local answer panel to the existing foreground reply projection,
not a fake chat transcript. Planned/unverified results have their own amber
header. The full reply remains available in the existing assistant panel.
The preview is only eligible when idle, with no active trusted review,
sharing or recording; no raw response logging or persistent history.

This prototype also wires the actual LocalBrain's scoped native text-turn
terminal answer into the foreground projection. It checks the same generation,
local text origin, native surface, outcome, and protected-entry state; clears
on new turns, generation retirement, protected handoff and destination changes.
It does not expose the answer through general status/events or store it on disk.
The response card and primary text-prompt hit region are display-only/local
interaction changes; no new action or approval authority.

This remains an experimental branch, not Skydive parity or AIO release.
Actual provider/model task, native input, full response scroll experience,
settings simplification, accessibility and real Windows screenshot acceptance
still need evidence. The CI previews are PNGs from the production renderer
with synthetic text, not screenshots of a live user/model task. The same UI must work with interchangeable
providers, not a second active engine. Keep visible Stop and fail-closed review.

Apply in a separate checkout at the exact upstream commit and run
`cargo test --locked --lib jayflow_reply` followed by a Windows executable
build. CI tests the patch in a disposable runner, no model keys or user
personal desktop. No public binary or automatic release.

The Windows CI now also exercises a real native overlay HWND: display idle,
apply a synthetic terminal answer, assert same visible native window grows
without stealing foreground focus, verify the existing capture strategy
(native exclusion or hidden fallback), restore, and remove reply. This is
actual window presentation evidence, not a claim that a model ran or that
the captured desktop was shown; screenshots are deliberately not taken.

The experimental `jayflow-desktop` feature adds a text-first Windows setup
window and GUI-subsystem executable. With no arguments (or explicit
`--jayflow-setup`) the operator selects a fixed provider (Gemini/OpenAI/
OpenRouter/Ollama loopback), exact model, masked session-only API key, and
explicit desktop/provider consent before starting the existing resident
Owner in the same process. The key is scoped to the canonical chosen
provider/endpoint/model, not serialized or exported in the environment/argv;
only non-secret generated config is saved to a separate JayFlow profile.
Speech is disabled and Standard local review remains on. Regular CLI
commands and upstream ownership lock remain unchanged. This is not yet a
remembered-key implementation, live-provider test, installer or release.

`desktop_smoke.py` checks the built GUI-subsystem executable's actual native
setup HWND and masked input control, cancels it without consent, then launches
a wholly credential-free disabled-model Owner on the disposable Windows
runner and checks exact child IPC PID, visible HUD, Standard review and a
clean owned shutdown. Never enters a key, approves an action, or calls a model.

`model_pipeline_smoke.py` uses an explicit scripted loopback OpenAI-compatible
model stub and a real native WinForms text field. It submits a high-level text
prompt through the actual resident Owner, waits for both tool-result receipts,
checks Unicode text plus append against independent native field readback, and
verifies owned shutdown. No real provider/model inference or credentials; a pass
proves the transport/control loop only, not natural-language planning quality.

The setup pre-fills the last saved non-secret provider/model only; the API
key remains session-only. The dedicated draft PE identifies itself as
JayFlow 0.2.4-dev (development version, not a tag/release), retaining upstream
copyright attribution and a single executable. The optimized CI build checks
an unsigned native EXE's exact version metadata and upstream 21 MiB size
ceiling; it reports the digest but does **not** upload or publish the binary.

### Direct-launch HUD / disconnected settings experiment

No-argument launch opens a disconnected native HUD using a separate generated
idle profile (no providers, no speech, no hosted capture or credential route).
Click the idle HUD's AI settings affordance or the local panel/tray AI settings
entry. The resident must first acknowledge Stop and release input; only after
normal shutdown does it open the explicit native provider settings dialog in
a new process. On Cancel, return to a fresh disconnected HUD; on Start, the
existing session-only key and explicit provider consent stay in that new owner
process. No credentials passed through arguments, saved in config, or forwarded
between processes. Existing explicit CLI and --jayflow-setup remain available.

The implementation is an experimental intermediate design: the settings dialog
is no longer forced on launch; it is not seamless live provider switching or
persistent credentials. CI checks explicit Settings HWND/masked input/Cancel
and actual no-argument disconnected HUD, exact owner PID, no modal and clean stop.
Actual physical HUD-to-settings-to-resident handoff and real model consent
remain separately required. Never fake approval or claim live-model pass.
