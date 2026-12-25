# Issue triage — 0.2.3 stabilization

Reviewed the 11 open issues (#2 through #12) against main plus the pending
0.2.2/0.2.3 PR. Do not close issues just because a patch compiles. Native
acceptance tests must actually pass; no API keys or full private logs.

| Issue | Evidence and next step |
|---|---|
| #2 P0, own-window focus | Confirmed missing focus restore. 0.2.3 records real external HWND/process identity and attempts restoring it on Drive start/approval. Own-window guards remain; same-batch and overlay obstruction still need native tests. Separate observed blocker: 0.2.2 brain refused unknown focus before issuing typing command. Actual embedded runtime accepts `client.state.ax_focus`; previous client omitted it. Added genuine UIA report, after_cmd, clearing, and fresh-turn planner guidance. |
| #3 P0, E2E | Valid and blocking release readiness. Windows user evidence: 0.2.2 typing denied; 0.2.3 maintainer reported Notepad opened and typed successfully on real Windows. Still verify Guide, private Notepad, Stop, consent reuse and broader tasks. Native fixture CI PR #14 pending. |
| #4 P1, runtime repairs | Confirmed. Reuse healthy repair directories with matching marker/required files, validate digest format at compile time, regression test; stale cleanup deferred until single-instance guard (#5), no data deletion. |
| #5 P1, instances/capture | Valid: title lookup checks PID but shared title may find other instance. Single-instance guard, reliable HWND, bounded capture status next. |
| #6 P1, lifecycle | Valid lock spans task; binding then dropping listener creates race; config lifetime needs testing. Separate scoped design to narrow lock and manage owned child. |
| #7 P1, build reproducibility | Valid split source/runtime. Document actual archive and upstream provenance; protocol tests expanded. Deterministic runtime packaging/CI artifact and vendor trimming pending. |
| #8 P2, consent semantics | Some report predates PR: scoped remember/reset exists per maintainer request. The chosen Drive UI is intent, not a bypass of actual recipient consent. Single Esc in focused UI, twice globally; docs clarify. Actual per-action risks remain denied unless a future explicit confirmation flow is tested. Default mode/model and intent enum review pending. |
| #9 P2, voice | Valid Gemini-only provider and Python subprocess; UI discloses Google. Fixed actual 250 ms PCM byte threshold + test. Provider-specific STT and native HTTP future work. |
| #10 P2, settings | Valid direct writes and no per-provider draft; atomic persistence, mode/target migration, corruption handling next. Do not store secrets in plaintext. |
| #11 P2, UI | Valid string-based transitions and missing marker; 0.2.2 has response bubble but DPI/per-monitor behavior unverified. Native UI placement/annotation and typed event refactoring pending. |
| #12 P2, docs/CI | Publicness claim removed in 0.2.2; unsigned EXE/checksum docs and CI protocol + session tests in 0.2.3. License remains maintainer decision. Pinned compiler/actions, clippy and AIO artifacts pending. |

Prioritize #2/#3 native validation before new visual/voice features. Do not
work on unrelated issues in the same files without coordinating via PRs.
