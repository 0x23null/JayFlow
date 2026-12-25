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

This is the first implementation step for #31. It is not Skydive parity,
not an AIO release, not yet an independently tested local-brain response or
provider configuration. The native renderer's reply projection currently
covers the upstream AgentShell reply path. The actual LocalBrain response
projection, native control tests, complete response scrolling, settings
simplification, accessibility, Windows screenshots and real-model QA still
need implementation/evidence. The same UI must work with interchangeable
providers, not a second active engine. Keep visible Stop and fail-closed review.

Apply in a separate checkout at the exact upstream commit and run
`cargo test --locked --lib jayflow_reply` followed by a Windows executable
build. CI tests the patch in a disposable runner, no model keys or user
personal desktop. No public binary or automatic release.
