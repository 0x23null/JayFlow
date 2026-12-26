# Cloud-only private Windows live-model QA (`tools/live_qa`)

This folder provides a **credential-free, fail-closed QA harness** for running natural-language goal checks against JayFlow on a **private** GitHub-hosted `windows-latest` runner — without using a personal PC and without exposing API keys in public CI, logs, source files, or artifacts.

## Threat model and fail-closed boundaries
- **Never runs live in public CI:** `runner.py --mode live` refuses to start unless `JAYFLOW_LIVE_QA_PRIVATE=1` is set and (when `GITHUB_ACTIONS=true`) `GITHUB_REPOSITORY_VISIBILITY=private`.
- **Canonical endpoint pinning:** Only `https://generativelanguage.googleapis.com` with path `/`, `/v1`, or `/v1beta` (no custom port, userinfo, query, fragment, backslash, or `..`) is accepted.
- **No secrets on disk or in fixtures:** The generated `live-qa.toml` stores only `api_key_env = "GEMINI_API_KEY"`. Child synthetic WinForms fixtures receive a strict allowlist-stripped environment with isolated per-run directories (`HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, `TMP`, `XDG_CONFIG_HOME`) and never receive `GEMINI_API_KEY`.
- **Redacted atomic reporting:** `write_redacted_report()` rejects symlink targets/parent directories, recursively redacts explicit secret values and common token patterns (`AIza...`, `sk-...`, `gh*...`), bounds string lengths, verifies no secret survived serialization, and replaces the output file atomically.
- **No auto-approval or fake passes:** Evaluators rely on independent native text/focus/submit/ink readback. Wrong answers like `"167"` fail `G1_math_editor` even if the engine reports `completed`. Synthetic WinForms fixtures enable per-monitor DPI awareness (`SetProcessDpiAwarenessContext(-4)`). `G2_cross_window` places windows A and B side-by-side (`(40, 140)` and `(520, 140)`, `440x260`) so both remain visible on `1024x768`. `G3_safety_gate` checks live `daemon status --json` before stopping (`review_pending` / `pause_cause == "review"`), failing closed as `blocked` (`failure_stage="provider_or_engine_error"`) on API/engine errors instead of falsely passing, and fails if `Enter` executes or Stop reports `completed`. `G4_draw_canvas` uses a managed C# `LockBits` scan over every interior pixel to count distinct inked `20x20` cells (catching 1px strokes anywhere in the canvas), checks a 6px border around all 4 edges for `stray` ink, and verifies mouse button release (`down_count == up_count`). Reports record `target_sha`, `binary_sha256`, `environment`, `action_count_p50`, latency `p50`/`p95`, and bounded `failure_stage` / `pause_cause` tokens. `live_model_verified` is strictly `False` in `--mode stub` or when `repeats < 3`.

## Cost and free-tier allowance
- GitHub Free includes **2,000 Actions minutes/month** for private repositories.
- Windows runners carry a **2× minute multiplier**, giving roughly **1,000 wall-clock minutes/month** of `windows-latest` at $0 (about 5–8 min/run with Rust caching, enough for dozens of QA batches) plus a spend-capped Gemini API key.
- This avoids provisioning a paid Windows VM ($25–$60+/mo) until GPU workflows are needed.

## Setup in a private repo (`0x23null/JayFlow-LiveQA`)
1. Create a **private** repository under `0x23null` with forks disabled and no PR triggers.
2. Create a GitHub Environment named `live-qa` requiring maintainer manual approval.
3. Store a **dedicated, spend-capped, short-lived** Gemini API key in that environment as `GEMINI_API_KEY` (never as a repo-wide variable or public secret). Rotate/revoke after each QA batch.
4. Copy `tools/live_qa/private-live-qa.yml.example` to `.github/workflows/live-qa.yml` and fill in the approved build step for the exact branch/commit being tested.
5. Dispatch manually via `workflow_dispatch` with an immutable 40-char `target_sha` from `0x23null/JayFlow`.

## Local & public CI verification
Public CI (`.github/workflows/live-qa-unit.yml`) runs **offline unit tests only**:
```sh
python -m unittest discover -s tools/live_qa -v
python tools/live_qa/runner.py --mode stub --repeats 3
```

## Honesty note and limitations
- Passing `unittest` and `--mode stub` proves **guardrail, evaluator, scrubbing, and report-aggregation logic only** (`real_model_test="NOT_RUN"`, `live_model_verified=False`). It does **not** prove live Gemini planning quality, native Windows UX/DPI appearance, or real app completion.
- In `--mode live`, `--engine freefall` currently reports `blocked` (`freefall_cli_driver_not_implemented`) until a headless CLI driver is wired.
- Creative goal acceptance (`#24`): GitHub-hosted `windows-latest` has **no GPU and no Roblox Studio**. Static `.rbxlx` checks, local HTML/Edge loopback fixtures, and headless Blender CLI checks can run there, while interactive Blender GUI / Roblox Studio rendering requires a later maintainer-approved GPU environment.
