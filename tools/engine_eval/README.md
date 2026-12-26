# Rebuild engine evaluation (#30)

This comparison is deliberately limited to **actual read-only Windows native
readiness**: boot a disposable synthetic Windows form and ask the official
pinned engine for a real window/UIA observation. It uses no provider
credentials, screenshots, microphone, personal desktop, external model, input
injection, or third-party install scripts. The separate GitHub Windows runner
has read-only repository permission, does not persist checkout credentials,
and receives exact release hashes. Logs contain only observation markers as
boolean results, not window names, screenshots or full MCP payloads. GitHub
release binaries are unsigned; the pin checks integrity, not a publisher
signature or a security guarantee. The runner is disposable. Do not run this
tool on the maintainer's own PC.

A successful observation is useful: it shows the native API actually
communicated with an engine and saw the synthetic window and element.
A handshake, build or green job alone is not a real goal pass; the probe
exits nonzero if the expected evidence is missing. This does not exercise
actual input, approvals, hosted planning, visual grounding or creative tasks.
If CI has no interactive desktop, report BLOCKED, not "engine failed".

Next-stage acceptance for candidate versions, same isolated desktop and
same real model route: natural-language requests without click/URL hints;
verify actual visible output/artifact, run each five times. Test new tab
website, blank Notepad typing, exact Calculator result, cross-app task,
physical takeover/Stop, proof that unsafe/unknown input remains blocked,
optional creative goal only once core passes. Measure wall time, idle/peak
RAM, disk and success. Do not configure a real API key in public CI; an
authorized private Windows/model test environment is required. No direct
user testing requested until there is a concrete next milestone.

Second gate: `action_windows.py` requests two distinct harmless local HTTP
pages through the engines' documented native URL tools in Standard /
RequestReview. The ephemeral runner alone hosts those pages. A real browser
GET **and** visible page-title observation are required for both steps. No
external website, provider, raw screenshot or logs are sent anywhere; no
arbitrary shell commands or approval bypasses. If the browser is unavailable,
the engine refuses, needs approval or no verified title is seen, report
BLOCKED_OR_FAIL. This is a native execution test, not a substitute for real
high-level planning and complex app work.

Run 51863658859 (`c56adac`) observed DeskDive's first request reach the
loopback server, but no matching visible title; ZeroDrag declined the first
request under RequestReview. Neither passed the two-step gate. A subsequent
probe distinguishes DeskDive's explicit execution status from RPC acceptance
(review/planned responses stop), waits for delayed browser startup, reads
full active-window metadata plus an independent visible Windows HWND title,
and reports each marker separately. Disposable browser-cache cleanup does
not obscure the result. Neither candidate is yet validated for actual AI goals.

Run 51864254146 (`85c8ff8`) confirmed DeskDive reported `verified` and
an HTTP GET was received; neither the engine nor independently enumerated
visible HWND titles showed the page title. ZeroDrag still refused or needed
review. Both cases remain BLOCKED_OR_FAIL. Native focus testing is separate:
`focus_windows.py` switches between two unique already-open synthetic forms.
It requires an actual foreground transition (GetForegroundWindow) and engine
observation evidence at both steps; no typing, arbitrary input, review override,
external websites, provider, or user PC. A lost foreground causes a stop.

Run 51864851061 (`6214c0f`) verified both actual native foreground
transitions for each engine. Native input gate `input_windows.py` tests DeskDive only (ZeroDrag fast-path MCP does not expose standalone arbitrary text input in the pinned source). It uses a
unique empty WinForms textbox: Unicode typing, second append, Enter captured
by the fixture. Each step requires fresh target observation, actual foreground
and focused fixture control, accepted action, independent exact field readback
and retained focus. A review, refusal, wrong content or lost scope stops;
no approvals overridden, real model/task acceptance remains NOT_RUN.

First input run 51867672366 (`0e0a4aa`) proved both text steps, including
Vietnamese Unicode, with independent native readback and engine verified
status. Return failed at step 3. The pinned Standard policy classifies
single Return as requiring local confirmation, and headless review cannot
be approved. Capture the actual bounded protocol code on the follow-up,
plus the final independent fixture state even on refusal. Never retry after
refusal or auto-approve. No full task or provider acceptance yet.
