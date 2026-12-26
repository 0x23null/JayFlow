# QA test plan — native Windows acceptance (#3)

Owner: Muse (QA/docs). Implementation owner for the harness: Jay (#2/#3).
This plan defines what "works on real Windows" means so the loop can merge
native changes on evidence, not on compile success. It does not replace the
maintainer's UX milestone check.

## Principles

- Every tier isolates one failure layer: capture/model, UIA acting,
  SendInput+focus. A failure must name its stage:
  capture / transport / inference / input / consent.
- Fixture apps only (Notepad, Calculator), harmless content, no personal
  data, no real API keys in CI. Provider-dependent steps use a fake/demo
  brain or a recorded fixture; real-provider runs are maintainer-milestone
  checks, recorded separately.
- Evidence per run: app version + commit, Windows version, DPI scale,
  task prompt, stage timings (run press -> first action -> done),
  sanitized diagnostic log, pass/fail per case. Screenshots are NOT
  uploaded by default; only harmless isolated-fixture images with explicit
  scope may be attached, never personal screenshots or raw logs.
- A skipped case is reported as blocked with the reason, never as pass.
  If the runner has no interactive desktop, the whole tier is blocked.

## Tier 1 — Guide (capture + model)

| Case | Prompt | Pass condition |
|---|---|---|
| G1 | "Describe the window currently on screen" with Notepad foreground | Description names Notepad; no mouse/keyboard action occurs |
| G2 | Same, with Calculator foreground | Description names Calculator |
| G3 | Guide while JayFlow pill is collapsed | Pill is not described as part of the target app (capture exclusion works) |

## Tier 2 — Background (UI Automation, no real cursor)

| Case | Prompt | Pass condition |
|---|---|---|
| B1 | "Type xin chao into Notepad" (target = Notepad) | Text appears in Notepad; physical cursor does not move |
| B2 | Type into a Notepad with existing content | Existing content is not overwritten silently; behavior matches prompt |
| B3 | Target app closed mid-task | Task stops with a clear error, no input goes to another app |

## Tier 3 — Drive (SendInput + focus + consent)

| Case | Prompt / setup | Pass condition |
|---|---|---|
| D1 | Open Notepad, click editor, "type xin chao" right after consent | Text appears; no `off_target_window`, no `secure_field` false block |
| D2 | Compound: "Mo Notepad va nhap xin chao" from desktop | Notepad opens, text appears, one consent flow only |
| D3 | Task starting with a shortcut (Win+R, type `notepad`, Enter) | Executes end to end |
| D4 | Click-into-app-then-type in one batch | Executes; batch is not rejected before the click |
| D5 | JayFlow deliberately foreground, command typing | Blocked; nothing typed into JayFlow prompt/settings |
| D6 | Password field focused (fixture), command typing | Blocked as password field; no characters sent |
| D7 | Esc once (JayFlow focused) / Esc twice (other app focused) mid-typing | Typing stops within one pause; held keys released |
| D8 | User moves mouse / types during Drive | Agent yields; user input wins; no fighting for cursor |
| D9 | Click target behind the collapsed pill (browser tab at top edge) | Not falsely blocked, or planner avoids the pill zone |
| D10 | Repeat D1 five times in a row | 5/5 pass; timings recorded |
| D11 | Return/Space after typing in a verified text field | Fresh focus check at the action boundary; Return executes only with explicit per-action approval when it may submit/send/execute; never auto-confirmed |
| D12 | Focus unknown or stale (focus changed after last report) before typing/Return | No action executes while focus is unverified, even if the user approves; approval is bound to the verified target, so the action waits for a fresh verified focus report before any approval can apply; unknown focus is never treated as safe |
| D13 | Cancel/timeout during consent or per-action approval | Deny on timeout; task stops safely; held keys released; no partial input |
| D14 | Remembered consent reuse (same recipient/scope) vs changed recipient | Reuse only within the remembered scope; changed recipient/scope asks again |

## Runtime / install cases

| Case | Setup | Pass condition |
|---|---|---|
| R1 | First launch of portable EXE on clean profile | Runtime extracts once under %LOCALAPPDATA%; app reaches pill |
| R2 | Second launch | No re-extraction; startup time recorded |
| R3 | Main runtime dir damaged, launch twice | Repair dir reused; no new runtime copy per launch (#4) |
| R4 | Launch app twice | Single instance behavior per #5; capture protection intact |
| R5 | Close app mid-task | No orphan Python/brain processes remain |

## Where each tier runs

- GitHub Actions `windows-latest`: G/B/D/R cases that need no real provider
  (fake brain fixture). Artifacts: sanitized logs per run; screenshots only
  when explicitly scoped to a harmless isolated fixture — no image upload
  by default.
- Maintainer machine: real-provider runs and UX feel, at milestones only.
  Results are pasted into #3 with version/commit, never full private logs.

## Definition of done for #3

- [ ] Tier 1-3 cases pass on the Windows harness with evidence attached.
- [ ] D10 (5/5 repeat) passes.
- [ ] One multi-step task passes end to end (open Notepad via shortcut,
      type a paragraph, save under a given name).
- [ ] Failures found on the way have their own issues with stage + log.
- [ ] Results recorded in docs/PROJECT_CONTEXT.md with date, version, model.

## Existing evidence vs proposed cases (as of 0.2.3)

Already observed, do not re-claim as new:

- PR #14 native Windows run 51841030421 passed 4 fixture tests: capture,
  actual UIA/Unicode/password checks, Background acting, Esc hooks. This
  proves those fixture paths only; it does not prove the G/B/D/R cases
  above end to end.
- Maintainer confirmed one real 0.2.3 task: Notepad opened and typed
  successfully.
- A subsequent task stopped at Return confirmation with unknown focused
  element (#16). That failure is why D11-D13 exist; PlainText at one
  moment is not proof Return is safe.

Everything else in the tables is proposed until a run records it.
