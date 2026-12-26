# JayFlow native rebuild experiment (not a release)

This is the experimental replacement for the Windows desktop controller,
not an automatic migration of the current JayFlow/Freefall main branch.
DeskDive v0.5.1 is pinned at upstream commit
`9a5fb9011aed3fc96e622193b4cd1970949c69d7` (MIT OR Apache-2.0; included MIT
notice). The project carries a reviewable patch, not a second running
desktop-control engine. No new JayFlow license is assigned here.

## Product direction

- Native Rust desktop HUD: text-first small overlay, local multiline reply
  view, visible Stop and local action reviews. The native Owner still
  mediates every action and protected foreground entry. No raw responses
  or model-executed commands are silently persisted.
- Provider-independent routing: Gemini HTTP, OpenAI-compatible,
  OpenAI Responses, and Anthropic Messages have independently exercised
  native scripted transports. The provisional native Windows settings
  support editable provider/model selection and a session-only API key.
  The stacked settings draft [#38](https://github.com/0x23null/JayFlow/pull/38)
  removes mandatory startup Setup, adds an explicit Settings gear,
  keeps separate nonsecret model drafts, and clears the masked key and
  consent on each provider change.
- The default is text-first with speech, voice output, remote watch and
  sharing disabled. Voice setup and real speech input/output are **not**
  a verified feature of this draft. They need explicit consent, a chosen
  speech route, and real testing. Do not treat a decorative mic as proof.
- No mandatory Freefall install, no forced external model provider, no
  raw API keys in config, argv, environment or source. The chosen provider
  receives the desktop-related data only after explicit local consent.

## Experimental opt-in drawing blocks

The native direct-coordinate planner can propose one to three homogeneous
released drag strokes per action block, only with the existing explicit
`[control] action_block_enabled = true` setting. Default remains false.
Each stroke uses the ordinary admission, review and verification path;
a review, paused state, unconfirmed receipt or Stop cancels the tail.
No external/legacy workflow drag blocks, mixed key or click blocks,
grounded drag blocks, or silent change to review settings.

The isolated native technical probe verified five actual synthetic-canvas
strokes in two completed blocks and three scripted Gemini wire requests, with
no extra dispatched stroke after an unconfirmed first stroke and an exact
StepConfirm review cancelled with resident Stop. The provider was scripted:
this is not evidence that Gemini understands a drawing goal or is faster
over the live service.

### Concise connected stroke paths

The same native direct-coordinate opt-in offers `stroke_path`, taking two
to four points. Adjacent points become one to three **separately released**
drag steps in the existing ActionBlock. This is an easier proposal format,
not a held freehand gesture, new action permission, or goal-verification
signal. It is not available outside the existing block opt-in or in Guide,
grounded, external workflow or legacy input. Each step retains ordinary
review, verification, Stop and unconfirmed tail abort.

The scripted native fixture supports both existing disconnected block cases
and the connected path alias with the same independent endpoints and ink
checks. The cold-start wait is bounded before any provider or input; a wrong
foreground, PID, geometry or blank-state marker still fails. No screenshots
or provider keys are needed. Natural model use and saved creative output
remain separate acceptance criteria.

## Native drag-path feedback

A confirmed native drag now distinguishes sampled visual changes along the
requested segment from a changed region alone. It asks the planner to inspect
the result when the aligned path is not established. This is advisory only:
it is not semantic goal verification or permission to act. The existing
thin-mark exception, verdict, review gate, Stop and block-tail abort remain
unchanged. A sampled path can also represent item movement rather than ink.

A scoped disposable Windows regression using a scripted Gemini-wire provider
verified the two focused pixel-evidence tests, native build, five exact grouped
strokes, block-tail abort, resident Stop, and five exact ungrouped strokes.
All five ungrouped receipts stated sampled path evidence without claiming
goal completion. No live-provider call or saved drawing acceptance was
demonstrated. The next milestone remains a natural model-generated drawing
and independently verified saved file, without a scripted action sequence.

## Local provider error clarity

The native pause status shows a short local notice for the configured
model's access denial, rate limit, service unavailability or time-out.
The notice comes only from a closed failure category or numeric status.
No provider text, credential, action permission, or automatic model switch
is added. Existing higher-priority safety causes override this notice,
and narrow layout falls back rather than losing Stop or Resume. Checking
the app before resuming matters because earlier actions may have landed.

Scoped Windows tests on the isolated patch passed closed category and
offscreen layout checks, all 480 localization keys with ASCII fallback,
native compilation, and an actual owner pause on a loopback 503: two
identical requests, zero native dispatches, untouched synthetic canvas,
terminal failed and clean Stop. The layout check uses a synthetic surface;
the actual Windows test verifies pause/Stop and HUD visibility, not
rendered text pixels. No live provider, saved creative result or release.

## Optional lossless screen encoding for Gemini HTTP

The existing provider setting `vision_detail = "original"` explicitly
selects bounded lossless PNG for the Gemini HTTP route in this experimental
Windows build. This preserves visible RGB before compression and the
same screen dimensions and normalized coordinate mapping; it neither
upscales nor includes a new screen region or alpha data. The default
remains JPEG and other provider routes keep their prior behavior. The
existing `vision_max_edge` still applies; a lossless screen exceeding the
6 MiB safety cap is refused, not silently mislabelled or sent by a
different provider. No new dependency or permission is required.

This may improve small UI label and icon readability; it can increase
encoded bytes or CPU time on photo-heavy desktops. The exact wire and
native scripted test are not proof that a live model chooses better
actions or that end-to-end latency improves. The setting is optional,
not a new default or paid built-in Computer Use service.

### Short-lived visual cycle advisory

On the native Windows HUD's owner-bound HTTP planner path, JayFlow can
recognize a coarse resemblance to an earlier screen state after a distinct
intermediate screen. It compares a bounded history of up to four locally
hashed, quantized RGB samples. Unknown foreground/bounds, a changed
window/response/viewport, no fresh frame, a fresh instruction or a finished
exchange reset the history. Guide and external surfaces are excluded.

The notice accompanies only the current authorized frame; it carries no
window IDs, screenshot hashes, pixel samples or additional image, and is not
retained in provider replay. It is advice, not an outcome verdict, proof of a
loop, permission change, dispatch, retry or extra request. Small visual
differences may be missed; a repeated screen can be a legitimate action.

A disposable Windows no-key regression passed four cycle scope/wire tests
(including a distinct intermediate state and one transient notice only),
three existing media/replay tests, native build, and a real synthetic canvas
with 5/5 exact strokes and independently verified endpoints/ink, no stray ink,
and clean owner Stop. The model wire was scripted. Actual live-model goal
completion or improved planning is not verified by this regression.

### Targeted document editing and bounded navigation

Planner guidance now favors the exact user-requested selection or fields
rather than rewriting an unrelated document. It must preserve other content,
check its target before typing, and never split a multiline replacement to
evade review. When the existing optional action-block tool is enabled, the
planner can group up to three deterministic navigation keys in a known
focused editor, inspect the selection, then type separately. The tool
schema, its opt-in default, admission, review, per-step verification, Stop,
and dispatch logic are unchanged.

In independent disposable Windows tests of a synthetic six-line Notepad
note, an adversarial mixed block attempting an entire multiline replacement
under Standard dispatched two actions and withheld the replacement at
review; the original editor and disk were intact. The targeted correction
used three navigation blocks of sizes 3, 2, and 3, two independently
observed exact selections, separate field text, and save. It required 8
scripted provider exchanges rather than 13 in the ungrouped reference
test, with 12/12 individually dispatched and confirmed actions, exact
saved text, a separately qualified reopen, no event gap, and clean Stop.
Three planner/tool-mode Rust checks and three independent Python file
oracle checks also passed. These are real native actions with scripted
local wire, not evidence that the live model itself selects the tools
or completes the goal. No review is automatically approved.

## Evidence and limits

Current base evidence is in [PR #33](https://github.com/0x23null/JayFlow/pull/33);
the combined consumer settings draft is [PR #38](https://github.com/0x23null/JayFlow/pull/38).
Both remain drafts. The following are actual disposable Windows applications
or native test fixtures driven by a **scripted loopback provider**. They
verify the native transport, execution, independent outcome, and Stop;
they do **not** verify a live model's planning or Skydive parity.

| Actual route | Latest independently observed evidence |
|---|---|
| Native synthetic drawing | Four provider dialects; 5/5 bitmap strokes, held input release and exact signed/numeric replay. Shifted short-stroke canvas 3/3 trials, 15/15 strokes including 8 px, hover negative. |
| Native Microsoft Paint | Four-stroke baseline and 21-segment simple dog outline. [9e96272](https://github.com/0x23null/JayFlow/actions/runs/51901982776/job/160467336128) completed all 3 independent outline trials (63/63 segments, no unexpected dark pixels, CLI 0 and owned Stop). This is not a freely planned live-model dog drawing. |
| Native Notepad and Calculator | Exact Unicode text/append and independent Calculator six displays ending 42 using native keyboard. Legacy Calculator button oracle remains unavailable before input. |
| Actual cross-app goal | Calculator → exact owned Notepad, six independently read arithmetic states and two verified focus/write actions; exact Vietnamese result **Kết quả: 42**, no file saved. [7768a9e](https://github.com/0x23null/JayFlow/actions/runs/51896759821/job/160450624949). |
| Existing browser local link | Isolated Chrome test profile: native click opens exact local target in the same foreground browser; repeated proof via DOM nonce and OS window identity. |
| New tab, preserve original | [1cb8a66](https://github.com/0x23null/JayFlow/actions/runs/51909273125/job/160490552256): actual isolated Chrome clicked a local new-tab link, requested target in 219 ms, exact active target tab plus original hidden live-document roundtrip and a fresh final roundtrip; same foreground HWND/PID, CLI 0 and clean Stop. [0267569](https://github.com/0x23null/JayFlow/actions/runs/51911371362/job/160497198137) repeats the same proof at 250 ms, CLI0 and clean Stop. One intervening run was blocked before input; this is not yet 5/5 repeatability. This is a local scripted link, not arbitrary URL navigation or live Gemini. |
| Launch app from elsewhere | Same run: friendly name Calculator could not resolve, before any arithmetic key. Existing pre-opened keyboard route still passes. Candidate fallback is limited to the exact Calculator names and OS system calc.exe after normal resolution finds no match; registered/ambiguous identity handling remains first. [95e6470](https://github.com/0x23null/JayFlow/actions/runs/51910386049/job/160494071427) passes exact-alias and registration-precedence tests and opens a new independently qualified Calculator with zero display; engine receipt is applied_unverified and the first subsequent key is NACK, so launch-and-calculate still fails. [0267569](https://github.com/0x23null/JayFlow/actions/runs/51911371362/job/160497198137) verifies the new Calculator, a single fresh inspect after independently observed launch, all six exact displays through 42, CLI0/ready and clean Stop. No relaunch or key replay. |
| Default browser | Cold Edge has one verified foreground focus recovery at [80872c0](https://github.com/0x23null/JayFlow/actions/runs/51895852167/job/160447726678), but multiple later failures to prove visible page. Warm Edge remains unreliable. Chrome address-bar Ctrl+L/text succeeds; generic Return requires local confirmation under Standard and is not automatically approved. |
| Stop | Actual resident Stop during a delayed scripted response: terminal `stopped`, no late input, unchanged independently read field, held inputs clear and owned shutdown. Physical Esc/takeover remains unverified. |
| HUD / settings | Native HWND and synthetic renderer evidence; exact process lineage, disconnected no-forced-modal setup/Cancel and provider-switch isolation on #38. Actual live-model reply and voice experience remain unverified. |

See [#3](https://github.com/0x23null/JayFlow/issues/3) for goal acceptance,
[#21](https://github.com/0x23null/JayFlow/issues/21) for Stop,
[#31](https://github.com/0x23null/JayFlow/issues/31) for HUD,
and [#35](https://github.com/0x23null/JayFlow/issues/35) for Paint evidence.
[#24](https://github.com/0x23null/JayFlow/issues/24) tracks authentic editable Blender and Roblox Studio creative tasks, animation playback, and practical document save/recovery; none of these creative goals have passed live-model QA yet. The disposable runner checks only whether approved apps are already present, never installs, signs in or publishes.
Do not close live/model issues based on these scripted checks.

## How the experimental checks run

Apply the patch to a separate checkout at the pinned upstream commit using
`apply_pinned_patch.py`. The actual Windows job compiles and tests
`cargo build --locked --features jayflow-desktop --bin deskdive` and
uses a disposable hosted runner. All live native fixtures below require
Windows, `GITHUB_ACTIONS=true`, and `JAYFLOW_DESKTOP_SMOKE=1`; do not test
against a personal desktop or real provider key.

- `desktop_smoke.py`: native setup and owned disconnected HUD, no key/model call.
- `model_pipeline_smoke.py`: native Unicode type/append and real session Stop
  with late scripted response.
- `cross_window_pipeline_smoke.py`: native isolated cross-window fixture.
- `draw_pipeline_smoke.py`: exact native pixel and held-input outcomes.
  `--gemini-grid`, `--responses`, `--anthropic` exercise specific wire dialects;
  `--anthropic --held-out` checks shifted short strokes and hover-only negative.
- `paint_pipeline_smoke.py --dog-outline`: exact owned Paint window, original
  generated blank BMP, 21 intended line segments and no unexpected new ink.
  A tiny stable pre-input baseline is allowed only outside the planned path;
  pointer parking is setup-only, never after a model prompt.
- `notepad_pipeline_smoke.py`, `calculator_pipeline_smoke.py --keys`,
  `calculator_pipeline_smoke.py --keys --launch-first`,
  `calc_notepad_pipeline_smoke.py`: actual owned apps with independent numeric
  and native edit readback. No personal documents, saving or clipboard.
- `browser_pipeline_smoke.py --cold`, `--warm`, `--warm-gui`, `--warm-link`,
  `--warm-new-tab-link`:
  distinct default handler, existing isolated browser keyboard, and native
  local hyperlink routes, with exact foreground outcome evidence.
- `portable_smoke.py`: optimized standalone filename, metadata, size,
  digest, and credential-free launch smoke, **not published**.

The experimental `click_named_button` tool requires a single visible enabled
same-process native Button with an exact label. Case-insensitive comparison
covers ASCII letters only; other scripts must match exactly. Multi-process
hosts (including some modern Calculator versions) may refuse because an
embedded control has a different process identity. Unknown protection,
ambiguity, unavailable semantics or inconsistent bounds/runtime identity
must refuse, without a coordinate fallback or raw accessibility tree upload.
The isolated named-button branch (6b8c667, Windows job 160578565558)
passed eight owned scripted Windows cases, including a confirmed unique
click, four invalid-label refusals, DryRun, Guide and destructive-review
Stop. The integrated HUD must repeat those gates. Calculator's legacy
named-control fixture remained BLOCKED; this is not a live-model result.

A `BLOCKED` preflight means the necessary test environment or control
could not be qualified; it is not a pass. A qualified task failure remains
a CI failure. A model or tool completion message is never sufficient
without independent outcome evidence, and a landed but unverified action
must not be blindly replayed.

## Release and next verification

The provisional unsigned PE is `JayFlow 0.2.4-dev`, not a public release.
Native CI and optimized standalone verification are distinct jobs. Typical
recent full runs took about 12 minutes; use the actual run state, not an
ETA guessed from the cache. The exact build, review, user approval and
publication conditions in [#13](https://github.com/0x23null/JayFlow/issues/13)
remain required.

Outstanding: genuine private isolated Windows end-to-end provider tests of
natural tasks (including opening a requested real website and drawing a dog),
repeatable warm/default browser behavior, physical takeover/Stop, optional
speech with consent, and complex creative applications. Never put a real
provider key in public CI or publish a binary without the maintainer's
specific approval.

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
