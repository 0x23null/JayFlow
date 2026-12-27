# MiniSkydive vs JayFlow — same model, why one feels smarter

Both run DeepSeek-V4.1-Flash. The gap is system design, not the model.
MiniSkydive (MiG-NJU, Apache-2.0, HEAD ea82529) OSWorld-Verified 47.5%
avg / 16.8 steps vs Freefall 19.4% / 26.4 steps on the same backbone
(their README table). Ranked differences, evidence both sides:

## 1. Completion verification (biggest)
- MiniSkydive: `agent/reflector.py:PostActionReflector` gates every burst
  end incl. `done`, strict JSON {task_completed, should_continue,
  next_action_plan}, "NEVER rubber-stamp task_completed=true if requested
  change has NOT visually happened".
- JayFlow before: guidance sentence only; brain `done` accepted as-is,
  "chưa xác minh" endings, saved-then-keeps-saving (28 Dec Paint log).
- Now: reflector-gate guidance (strict verdict, visible evidence) +
  client cycle/loop breakers. Extra reflector model call deferred:
  hosted-API turn latency; guidance+client gates first, measure.

## 2. Cycle detection
- MiniSkydive `_detect_cycle` (runtime.py): signature cycle length 1–3 →
  reflect/switch strategy.
- JayFlow before: only identical-command streak ≥4.
- Now: `detect_cycle` in session.rs, ABAB spinning refused as feedback.

## 3. Action space / chunking
- MiniSkydive: exactly ONE GUI action per step, "Do NOT chain blind UI
  clicks"; speed from streaming line-parse + execute-while-generating
  (`actions/parser.py:LineActionParser.feed`, executor_worker).
- JayFlow before: chunk 3–5 actions/turn guidance → blind chains through
  unseen dialogs, Enter-on-unknown-focus deaths.
- Now: hybrid chunking — deterministic sequences only, one action for
  uncertain GUI steps. Streaming execution blocked: Freefall brain is an
  external runtime; client receives whole WireCommands, no token deltas
  exposed (protocol v1). Documented blocker, not faked.

## 4. Frames: size / quality / settle / gating
- MiniSkydive: 1280px JPEG60 (config.toml:104-105), settle 180ms
  (config.toml:93), capture 0.24s, 64×36 grayscale diff ≥3% emit, frame
  reuse diff<1.5% & <2s, masked bar/taskbar.
- JayFlow: 1280px JPEG74 balanced, text settle 700ms, refresh 350ms
  Drive regardless of change, full re-upload every frame.
- Now: diff-gated reuse (unchanged + no fresh action + <2s skip upload),
  stale-frame note on results >2s after last frame ("do NOT blindly
  repeat toggle/save, wait and re-check").

## 5. Prompt structure / memory
- MiniSkydive: byte-identical system prompt fast/planning (prefix cache),
  thinking off vs low, immutable prefix, hysteresis compaction 90%→65%,
  background prefill, do-not-resume memory notice on stop, lossless
  interrupt commit.
- JayFlow: one giant guidance paragraph appended per task, brain-owned
  context, steering = stop+restart queue.
- Now: soft-pause at command boundary (≤6s, session/cache preserved).
  Prompt restructure is brain-side; guidance trimmed toward verdicts.

## 6. Barge-in / steering
- MiniSkydive `set_soft_pause` + `stop_current` supersede with memory.
- JayFlow: queue applied at task boundary, or stop+restart.
- Now: session soft-pause API; full supersede-with-memory needs brain
  session reuse, deferred.

## 7. Overlay ink + cursor
- MiniSkydive: pen/marker/circle/ellipse/label/caption verbs, TTL 2–20s,
  capture-excluded, reflector told absent ink never retry; cursor ease
  0.45, indigo move/green click, AI badge, 3.2s expiry
  (windows/miniskydive_win.py:1607+).
- JayFlow: annotation ring only, black arrow, 1.6s expiry.
- Now: ink verbs ellipse/circle/label/caption/clear in session, overlay
  rendering, AI badge, 3.2s expiry, ease 0.45 (already).
- Isolation honesty: MiniSkydive real input is SendInput — user pointer
  IS moved. JayFlow Background lane is genuinely stronger; kept.

## 8. Guidance quality
- MiniSkydive prompts teach verbs, escalate, wait-and-recheck, ink rules.
- JayFlow guidance accumulated incident patches (save flow, focus rules,
  human-UI) — necessary but long; every token is latency + dilution.
- Direction: verdicts and deterministic flows stay, prose shrinks as
  client gates take over enforcement.

## Deferred with reason
- Streaming execute-while-generating: brain protocol exposes no deltas.
- Reflector extra model call: latency cost on hosted API; measure first.
- Supersede-with-memory steering, escalate verb, instant open-app path
  (partially exists: quick_action + focus-existing preflight).
- Proactive screen watching: cost/privacy, opt-in later.
