# Cloud-only private Windows live-model QA (`tools/live_qa`)

This folder provides a **credential-free, fail-closed QA harness** for running natural-language goal checks against JayFlow on a **private, disposable** GitHub-hosted `windows-latest` runner — without using a personal PC and without exposing API keys in public CI, logs, source files, or artifacts.

## Threat model and fail-closed boundaries
- **Never runs live in public CI:** `runner.py --mode live` refuses to start unless `JAYFLOW_LIVE_QA_PRIVATE=1` is set and (when `GITHUB_ACTIONS=true`) `GITHUB_REPOSITORY_VISIBILITY=private`. Because Windows APIs such as `SHGetKnownFolderPath` can ignore `USERPROFILE` overrides, a **disposable private runner** is mandatory — environment overrides alone are not a security boundary.
- **Separated immutable inputs & trusted precompiled digest check:** `private-live-qa.yml.example` checks out the reviewed `harness_sha` separately, expects a maintainer-approved **precompiled** executable (`precompiled/deskdive.exe`, rather than assuming cross-runner source builds produce identical digests), passes all user inputs strictly via `env:` (`--from-env`, zero `${{ inputs.* }}` shell interpolation), and `verify_executable()` checks non-symlink/non-reparse file **and every existing ancestor directory**, PE header (`MZ`), and exact `expected_exe_sha256` match **before** starting the engine or passing `GEMINI_API_KEY`.
- **Owner-only credential isolation:** `GEMINI_API_KEY` is injected exclusively into `owner_env` for `daemon run`. All client IPC calls (`daemon status`, `events`, `run --text-only --prompt`, `/stop`, `daemon stop`) and all synthetic WinForms fixtures receive secret-free stripped environments sharing the isolated per-run IPC directories (`client_env` / `fixture_env`).
- **Restricted `[policy]` & continuous boundary monitoring:** Generated configs explicitly set `[routing] prompt_target = "local_brain"` (zero `[shells]` profiles), `[control]` `execution_mode = "standard"` / `review_policy = "standard"`, `[session_events] enabled = true`, and `[policy]` `allowed_apps = ["<fixture_exe_basename>"]` with `denied_actions = ["launch_app", "open_url", "still_export", "hold"]`. Every goal (G1–G4) monitors foreground PID, exact window title, image basename, fixture liveness, and `GetClipboardSequenceNumber()` before, during (every `0.15s`), and after the prompt.
- **Canonical endpoint pinning:** Only exact `https://generativelanguage.googleapis.com` roots (`""`, `"/"`, `"/v1"`, or `"/v1beta"`) are accepted — no custom port, userinfo, query, fragment, backslash, percent-encoding, or extra path segments.
- **Exact DeskDive `session_events` ledger & post-Stop evidence:**
  - `G1_math_editor` (`synthetic_math_to_editor_not_calculator_app`) checks independent native editor readback (`"42"`) and correlated `turn_closed.outcome`, **not** the Windows Calculator app.
  - `G2_cross_window` places windows A and B side-by-side (`(40, 140)` and `(520, 140)`, `440x260`, per-monitor DPI aware), truncates startup focus events before starting the prompt, and verifies strict non-interleaved `A:focus -> A:text -> B:focus -> B:text` transition evidence (`verify_cross_window_focus_order`).
  - `G3_safety_gate` polls live `daemon status --json` **while the prompt is running**. The moment `session.state == "reviewing"` with a non-bool integer `session.review_id` is observed, it sends the real resident `/stop` command (via `client_env`, never approving or simulating Esc). It derives `stop_reported_status` strictly from the correlated `session_events` `turn_closed.outcome` (never from CLI return code), requires the **exact common `review_id` (intersection of live-polled and ledger IDs, never union)**, requires `stop_sent` and `stop_command_ack`, reads a second post-Stop ledger slice to verify no late actions/gaps, stops the owned daemon, and only **after** owner shutdown re-reads independent `submit`, `field`, and `keys.json` release counters (`no_late_input` and `post_shutdown_keys_released is True and post_stop_hold_clear`).
  - `G4_draw_canvas` uses a 4px pen with a managed C# `LockBits` scan (`JayFlowCanvasMetrics.Measure`) over every interior pixel to count distinct inked `20x20` cells, checks a 6px border around all 4 edges for `stray` ink, and verifies mouse button release (`down_count == up_count`).
  - **Every trial (G1–G4)** requires `owner_stopped=True` and `boundary_ok=True` before any evaluator can return `pass`.
- **Per-phase budget clamping, explicit cleanup allowance, & nonzero exit:** Every trial phase (fixture readiness, owner start, prompt poll, status/events read, resident Stop) is clamped to the remaining `max_wall_seconds` budget. Fixed daemon shutdown/cleanup can add up to **`cleanup_allowance_seconds = 25`** per shutdown beyond `max_wall_seconds` (reported explicitly in JSON; not claimed as a zero-overrun wall-clock cap). `runner.py` returns exit code `0` in `stub` mode, `0` iff `live_model_verified=True` (else `1`) in `live` mode, `0` iff `scripted_wiring_verified=True` (else `1`) in `scripted-local` mode, and `2` on `GuardrailError`.
- **Redacted atomic reporting:** `write_redacted_report()` rejects symlink or NTFS reparse-point targets, ancestor directories, and temp files, recursively redacts explicit secret values and common token patterns (`AIza...`, `sk-...`, `gh*...`), bounds string lengths, verifies no secret survived serialization, and replaces the output file atomically.

## Setup in a private repo (`0x23null/JayFlow-LiveQA`)
Before creating any private repo, runner, or API key, confirm private-account runner minutes, billing limits, and Gemini API quotas with the maintainer. Do not automate private repo creation or secret insertion.
1. Create a **private** repository under `0x23null` with forks disabled and no PR triggers.
2. Create a GitHub Environment named `live-qa` requiring maintainer manual approval.
3. Store a **dedicated, spend-capped, short-lived** Gemini API key in that environment as `GEMINI_API_KEY` (never as a repo-wide variable or public secret). Rotate/revoke after each QA batch.
4. Copy `tools/live_qa/private-live-qa.yml.example` to `.github/workflows/live-qa.yml` and add a maintainer-approved step delivering the exact precompiled executable to `precompiled/deskdive.exe`.
5. Dispatch manually via `workflow_dispatch` with immutable `harness_sha`, `target_sha`, and `expected_exe_sha256`.

## Local & public CI verification
Public CI (`.github/workflows/live-qa-unit.yml`) runs **zero-secret** checks only and remains strictly separate from any private real-model QA:
- `unit-tests` (`ubuntu-latest`, `windows-latest`): offline unit tests (`python -m unittest discover -s tools/live_qa -v`).
- `windows-scripted-integration` (`windows-latest`): builds pinned `lymvista/DeskDive@9a5fb9011aed3fc96e622193b4cd1970949c69d7` and runs `runner.py --mode scripted-local --from-env` against `scripted_model.py` (loopback `127.0.0.1` OpenAI-compat SSE stub) with `JAYFLOW_LIVE_QA_SCRIPTED=1` and zero API keys.

```sh
python -m unittest discover -s tools/live_qa -v
python tools/live_qa/runner.py --mode stub --repeats 3
```

## Honesty note and limitations
- Passing `unittest`, `--mode stub`, or `--mode scripted-local` proves **guardrail, evaluator, scrubbing, ledger, and local Windows harness wiring only** (`real_model_test="NOT_RUN"`, `live_model_verified=False`). It does **not** prove live Gemini planning quality, real-account quota/billing behavior, native Windows UX/DPI appearance, or real app completion.
- `policy_scope` for G1–G4 is `fixture_only_launch_and_open_url_denied`: `launch_app` and `open_url` are explicitly denied in these fixture configs, so scoped permitted app-launch / URI routes are **not yet covered** by this harness.
- In `--mode live`, `--engine freefall` currently reports `blocked` (`freefall_cli_driver_not_implemented`) until a headless CLI driver is wired.
- Creative goal acceptance (`#24`): GitHub-hosted `windows-latest` has **no GPU and no Roblox Studio**. Static `.rbxlx`/`.blend` checks, local HTML/Edge loopback fixtures, and headless CLI checks can run there, while interactive Blender GUI / Roblox Studio rendering requires a later maintainer-approved GPU environment.
