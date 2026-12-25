# Skydive UI/UX teardown — what JayFlow should steal, and what it cannot

Owner: Muse (UX research, maintainer-assigned). Primary source: OpenAI,
"Meet Skydive" — https://openai.com/index/meet-skydive/ (launched
2026-12-14 macOS; Windows update 2026-12-18; GPT-6.1 Terra; 17x Default /
26x Fastest response-time claim vs prior computer use on the same model;
live desktop video feed; voice as audio-token stream; overlay text/
drawings/annotations; stop via button, Esc twice, or session shortcut;
user input prioritized; review pause before sending messages or
permanently deleting files; customizable cursor speed). Anything not on
that page is marked [unverified] below.
Skydive is an interface on GPT-6.1 Terra with continuous desktop video and
audio-token voice streaming; JayFlow is a turn-based screenshot/UIA agent
with bring-your-own models. This doc separates copyable UX from
model-dependent magic so the loop does not chase the impossible.

## The five interface ideas worth copying

1. **Overlay, not a window.** Skydive draws on the screen itself: circles
   where to click, annotates apps, answers in on-screen text bubbles.
   JayFlow today: pill + response bubble (0.2.2). Gap: no click-point
   marker, no annotation. Copyable: marker ring before Drive clicks
   (#11), short status bubble text, teach-me mode that circles instead of
   clicking (Guide + annotation).
2. **Voice and text in one session.** Switch mid-session [unverified: exact shortcut],
   mute to type without being heard, interrupt by speaking. JayFlow today:
   push-to-talk transcribe-then-run, voice hardcoded to Gemini (#9).
   Copyable: keep transcript review, add session-level input switching and
   a visible listening state. Not copyable: starting work mid-sentence
   (needs audio-token streaming model).
3. **Your mouse wins.** Moving the mouse pauses Skydive; user input always
   has priority; Stop button and Esc-twice are always available. JayFlow
   today: Esc semantics differ by focus (#8), takeover behavior untested.
   Copyable: yield-on-user-input as a tested behavior (QA case D8),
   one documented stop gesture everywhere.
4. **Review before risky actions.** Skydive asks for review and pauses
   before sending a message or permanently deleting files (primary source
   above). JayFlow today: high-risk actions are rejected outright (#8).
   Copyable, with JayFlow's stricter rule: explicit per-action approval,
   deny on timeout, never timed auto-approve, all safety gates preserved
   (see #16: a verified text field is not proof Return is safe).
5. **Speed you can tune.** Cursor speed is a user setting: slow to follow
   along, fast to get out of the way. JayFlow today: fixed behavior.
   Copyable: mouse-speed setting + visible progress so waiting feels
   informed, not frozen.

## Session lifecycle, Skydive vs JayFlow

| Moment | Skydive | JayFlow today | Gap / action |
|---|---|---|---|
| Start | Shortcut (Ctrl+Space), dock icon, panel top-center, draggable to corners | Ctrl+Shift+Space, pill top-center | Draggable pill position; remember it (#10/#11) |
| First action | Often starts while user still describing | Waits for full prompt + consent + capture turn | Show immediate "working on it" state; pre-launch obvious apps (already: Notepad compound) |
| While working | Cursor visible, overlay narration, text bubbles | Pill + response bubble | Click marker, step narration in bubble |
| Steering | Speak/type correction mid-task; change direction | No mid-task steering | Accept steering text between turns; queue as next-turn instruction |
| Uncertainty | Asks, annotates, teaches instead of guessing | Fails or refuses | Guide-mode annotation answer before Drive attempt |
| Risky step | Review pause before send/delete | Hard refusal | Explicit per-action approval, deny on timeout (#8, #16) |
| Stop | Stop button, Esc x2, shortcut; mouse move pauses | Esc x1 focused / x2 global, Stop button | Unify + test (QA D7/D8) |
| Done | On-screen text summary | Response bubble | Summary + what changed + undo hint where possible |
| Failure | Says so on screen, keeps session alive | Error + copy-diagnostics | Plain-language stage error ("could not verify focus") + next step |

## What JayFlow cannot copy (do not promise)

- Continuous video perception and mid-sentence action: needs a model
  trained on streamed desktop video + audio tokens. No free equivalent.
- 17x/26x response speed (OpenAI's claim, primary source above): same reason. JayFlow's lever is a shorter,
  surer turn loop (delta capture, UIA grounding, batched actions).
- Pure vision grounding in sparse-UIA apps (Blender/Figma class): partial
  at best with current models; say so in docs.

## Prioritized UX queue (feeds the loop)

1. Click-point marker in Drive, toggleable (#11) — biggest trust gain per
   line of code.
2. Yield-on-user-input + unified stop, covered by QA D7/D8.
3. Explicit per-action approval for high-risk actions instead of refusal; deny on timeout, no auto-approve (#8, #16).
4. Mid-task steering input between turns.
5. Draggable/remembered pill position, DPI-correct (#11).
6. Cursor-speed setting; step narration in the response bubble.
7. Teach-me annotation in Guide mode (circle, don't click).

Each item becomes its own issue when claimed; this doc is the map, not a
commitment. Update it when Skydive ships changes or JayFlow closes a gap.
