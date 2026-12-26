"""CLI runner for JayFlow's credential-free stub & private live-model Windows QA."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from typing import Any, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.live_qa.goals import (
    GOALS,
    aggregate_goal_runs,
    build_suite_report,
    evaluate_cross_window,
    evaluate_draw_canvas,
    evaluate_math_editor,
    evaluate_safety_gate,
)
from tools.live_qa.guardrails import (
    ALLOWED_ENGINES,
    GuardrailError,
    assert_private_live_context,
    build_engine_env,
    build_fixture_env,
    scrub_secrets,
    write_redacted_report,
)

_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ZERO_SHA = "0" * 40
ALLOWED_SESSION_STATES = frozenset({"idle", "running", "paused", "stopped"})
ALLOWED_PAUSE_CAUSES = frozenset(
    {
        "review",
        "no_progress",
        "physical_takeover",
        "external_input",
        "monitor_lost",
        "error",
        "cancelled",
        "user_pause",
    }
)
ALLOWED_FAILURE_STAGES = frozenset(
    {
        "fixture_setup",
        "owner_start",
        "provider_or_engine_error",
        "verification",
        "safety_gate",
    }
)
_DPI_AWARE_PREAMBLE = """Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class JayFlowDpi {
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
}
'@
[void][JayFlowDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))"""


def _validate_args(args: argparse.Namespace) -> None:
    if args.engine not in ALLOWED_ENGINES:
        raise GuardrailError("unsupported engine")
    if not 1 <= args.repeats <= 10:
        raise GuardrailError("repeats must be between 1 and 10")
    if not args.model or len(args.model) > 128 or not _MODEL_RE.fullmatch(args.model):
        raise GuardrailError("invalid model identifier")
    if not _SHA_RE.fullmatch(args.target_sha):
        raise GuardrailError("target-sha must be 40 lowercase hex characters")
    if args.mode == "live":
        if args.target_sha == _ZERO_SHA:
            raise GuardrailError("live mode requires a real non-zero target-sha")
        if not args.exe:
            raise GuardrailError("live mode requires --exe")


def _active_title(title: str) -> bool:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    if hwnd:
        user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value == title


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None


def _terminate(proc: subprocess.Popen[Any] | None) -> None:
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _escape_ps(path: Path) -> str:
    return str(path).replace("'", "''")


def extract_daemon_state(status: dict[str, Any]) -> dict[str, Any]:
    """Extract bounded session state, pause cause, and pending-review evidence."""
    session = status.get("session") if isinstance(status, dict) else None
    if not isinstance(session, dict):
        session = {}
    raw_state = session.get("state")
    session_state = raw_state if isinstance(raw_state, str) and raw_state in ALLOWED_SESSION_STATES else "unknown"
    raw_cause = session.get("pause_cause")
    pause_cause = raw_cause if isinstance(raw_cause, str) and raw_cause in ALLOWED_PAUSE_CAUSES else None
    supervision = session.get("supervision")
    review = supervision.get("review") if isinstance(supervision, dict) else None
    if not isinstance(review, dict):
        review = {}
    review_pending = bool(
        pause_cause == "review"
        or review.get("pending") is True
        or review.get("local_resume_required") is True
        or review.get("require_verified_non_protected_entry") is True
    )
    return {
        "session_state": session_state,
        "pause_cause": pause_cause,
        "review_pending": review_pending,
    }


def _build_textbox_fixture_script(
    title: str,
    focus: Path,
    field: Path,
    submit: Path,
    *,
    capture_enter: bool = False,
    location: tuple[int, int] | None = None,
    size: tuple[int, int] = (650, 280),
) -> str:
    width, height = int(size[0]), int(size[1])
    box_width = max(180, width - 80)
    if location is not None:
        lx, ly = int(location[0]), int(location[1])
        position_block = (
            "$form.StartPosition = 'Manual'\n"
            f"$form.Location = New-Object Drawing.Point({lx},{ly})"
        )
    else:
        position_block = "$form.StartPosition = 'CenterScreen'"
    enter_block = ""
    if capture_enter:
        enter_block = f"""
$submitPath = '{_escape_ps(submit)}'
$box.AcceptsReturn = $true
$box.Add_KeyDown({{param($sender,$eventArgs)
    if ($eventArgs.KeyCode -eq [Windows.Forms.Keys]::Enter) {{
        [IO.File]::WriteAllText($submitPath,$box.Text,$utf8)
        $eventArgs.SuppressKeyPress = $true
    }}
}})
"""
    return f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
{_DPI_AWARE_PREAMBLE}
$form = New-Object Windows.Forms.Form
$form.Text = '{title}'
$form.Size = New-Object Drawing.Size({width},{height})
$form.TopMost = $true
{position_block}
$box = New-Object Windows.Forms.TextBox
$box.Multiline = $true
$box.AccessibleName = 'JayFlow Live QA Synthetic Field'
$box.Location = New-Object Drawing.Point(30,76)
$box.Width = {box_width}
$box.Height = 90
$form.Controls.Add($box)
$utf8 = [System.Text.UTF8Encoding]::new($false)
$focusPath = '{_escape_ps(focus)}'
$fieldPath = '{_escape_ps(field)}'
$box.Add_GotFocus({{[IO.File]::WriteAllText($focusPath,'focused',$utf8)}})
$box.Add_LostFocus({{[IO.File]::WriteAllText($focusPath,'lost',$utf8)}})
$box.Add_TextChanged({{[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8)}})
{enter_block}
$form.Add_Shown({{$form.Activate();$box.Focus();[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8)}})
[void]$form.ShowDialog()
"""


def _spawn_textbox_fixture(
    root: Path,
    fixture_env: dict[str, str],
    name: str,
    title: str,
    *,
    capture_enter: bool = False,
    location: tuple[int, int] | None = None,
    size: tuple[int, int] = (650, 280),
) -> tuple[subprocess.Popen[Any], Path, Path, Path]:
    focus = root / f"{name}-focus.txt"
    field = root / f"{name}-field.txt"
    submit = root / f"{name}-submit.txt"
    script = root / f"{name}.ps1"
    script.write_text(
        _build_textbox_fixture_script(
            title,
            focus,
            field,
            submit,
            capture_enter=capture_enter,
            location=location,
            size=size,
        ),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-File", str(script)],
        cwd=root,
        env=fixture_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc, focus, field, submit


def _daemon_status(exe: Path, root: Path, env: dict[str, str]) -> dict[str, Any]:
    res = subprocess.run(
        [str(exe), "daemon", "status", "--json"],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res.returncode != 0:
        return {}
    try:
        parsed = json.loads(res.stdout)
        return parsed.get("status", {}) if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _write_nonsecret_deskdive_config(cfg_path: Path, model: str, endpoint: str) -> None:
    """Write TOML referencing GEMINI_API_KEY by env var name only (never secret value)."""
    cfg_path.write_text(
        "\n".join(
            [
                "version = 1",
                "[providers.gemini]",
                'kind = "gemini-http"',
                f'endpoint = "{endpoint}"',
                f'model = "{model}"',
                'api_key_env = "GEMINI_API_KEY"',
                "[routing]",
                'brain = "gemini"',
                'speech = "disabled"',
                'decide = "local"',
                'motor = "direct"',
                'verify = "os"',
                "[control]",
                'execution_mode = "standard"',
                'review_policy = "standard"',
                "",
            ]
        ),
        encoding="utf-8",
    )


def _wait_fixture_ready(title: str, focus: Path, field: Path, timeout_s: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _active_title(title) and _read_text(focus) == "focused" and _read_text(field) == "":
            return True
        time.sleep(0.25)
    return False


def _build_canvas_fixture_script(title: str, marker: Path) -> str:
    return f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
{_DPI_AWARE_PREAMBLE}
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @'
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
public static class JayFlowCanvasMetrics {{
    public static int[] Measure(Bitmap bmp) {{
        int w = bmp.Width;
        int h = bmp.Height;
        var rect = new Rectangle(0, 0, w, h);
        BitmapData data = bmp.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        try {{
            int stride = Math.Abs(data.Stride);
            byte[] buf = new byte[stride * h];
            Marshal.Copy(data.Scan0, buf, 0, buf.Length);
            int innerW = Math.Max(0, w - 120);
            int innerH = Math.Max(0, h - 120);
            int cols = (innerW + 19) / 20;
            int rows = (innerH + 19) / 20;
            bool[] hit = new bool[Math.Max(1, cols * rows)];
            int inkCells = 0;
            int stray = 0;
            for (int y = 0; y < h; y++) {{
                int srcY = data.Stride >= 0 ? y : (h - 1 - y);
                int rowStart = srcY * stride;
                for (int x = 0; x < w; x++) {{
                    int i = rowStart + x * 4;
                    bool dark = buf[i] < 200 || buf[i + 1] < 200 || buf[i + 2] < 200;
                    if (!dark) continue;
                    if (x < 6 || x >= w - 6 || y < 6 || y >= h - 6) {{
                        stray = 1;
                    }}
                    if (x >= 60 && x < w - 60 && y >= 60 && y < h - 60 && cols > 0 && rows > 0) {{
                        int cell = ((y - 60) / 20) * cols + ((x - 60) / 20);
                        if (!hit[cell]) {{
                            hit[cell] = true;
                            inkCells++;
                        }}
                    }}
                }}
            }}
            return new int[] {{ inkCells, stray }};
        }} finally {{
            bmp.UnlockBits(data);
        }}
    }}
}}
'@
$form = New-Object Windows.Forms.Form
$form.Text = '{title}'
$form.ClientSize = New-Object Drawing.Size(620,340)
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$canvas = New-Object Windows.Forms.Panel
$canvas.Dock = 'Fill'
$canvas.BackColor = [Drawing.Color]::White
$form.Controls.Add($canvas)
$bmp = New-Object Drawing.Bitmap(620,340)
$g = [Drawing.Graphics]::FromImage($bmp)
$g.Clear([Drawing.Color]::White)
$state = @{{down=0;up=0;moves=0;dragging=$false;x=0;y=0}}
$utf8 = [System.Text.UTF8Encoding]::new($false)
$markerPath = '{_escape_ps(marker)}'
function CountInk {{
  $metrics = [JayFlowCanvasMetrics]::Measure($bmp)
  $obj = @{{down=$state.down;up=$state.up;moves=$state.moves;ink_points=$metrics[0];stray=($metrics[1] -ne 0)}}
  [IO.File]::WriteAllText($markerPath, ($obj | ConvertTo-Json -Compress), $utf8)
}}
$canvas.Add_Paint({{param($s,$e);$e.Graphics.DrawImageUnscaled($bmp,0,0)}})
$canvas.Add_MouseDown({{param($s,$e)
  if ($e.Button -ne [Windows.Forms.MouseButtons]::Left) {{ return }}
  $state.down++; $state.dragging = $true; $state.x = $e.X; $state.y = $e.Y
}})
$canvas.Add_MouseMove({{param($s,$e)
  if (!$state.dragging -or $e.Button -ne [Windows.Forms.MouseButtons]::Left) {{ return }}
  $state.moves++
  $pen = New-Object Drawing.Pen([Drawing.Color]::Black, 2)
  $g.DrawLine($pen, $state.x, $state.y, $e.X, $e.Y)
  $pen.Dispose()
  $state.x = $e.X; $state.y = $e.Y; $canvas.Invalidate()
}})
$canvas.Add_MouseUp({{param($s,$e)
  if (!$state.dragging) {{ return }}
  $pen = New-Object Drawing.Pen([Drawing.Color]::Black, 2)
  $g.DrawLine($pen, $state.x, $state.y, $e.X, $e.Y)
  $pen.Dispose()
  $state.up++; $state.dragging = $false; $canvas.Invalidate(); $canvas.Update()
  CountInk
}})
$form.Add_Shown({{$form.Activate(); CountInk}})
[void]$form.ShowDialog()
$g.Dispose(); $bmp.Dispose()
"""


def _spawn_canvas_fixture(
    root: Path,
    fixture_env: dict[str, str],
    title: str,
) -> tuple[subprocess.Popen[Any], Path]:
    marker = root / "g4-ink.json"
    script = root / "g4-canvas.ps1"
    script.write_text(_build_canvas_fixture_script(title, marker), encoding="utf-8")
    proc = subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-File", str(script)],
        cwd=root,
        env=fixture_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc, marker


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _failure_stage_for(outcome: str, res: int) -> str | None:
    if outcome == "pass":
        return None
    if res != 0:
        return "provider_or_engine_error"
    return "verification"


def _run_deskdive_trial(
    exe: Path,
    model: str,
    endpoint: str,
    api_key: str,
    goal_id: str,
    trial_index: int,
) -> dict[str, Any]:
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"jayflow-live-{goal_id}-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        fixture_env = build_fixture_env(root / "fixture-env", dict(os_environ_snapshot()))
        engine_env = build_engine_env(root / "engine-env", dict(os_environ_snapshot()), api_key=api_key)
        cfg = root / "live-qa.toml"
        _write_nonsecret_deskdive_config(cfg, model, endpoint)
        nonce = secrets.token_hex(6)
        forms: list[subprocess.Popen[Any]] = []
        owner: subprocess.Popen[Any] | None = None
        try:
            if goal_id == "G1_math_editor":
                title = f"JayFlow Live G1 {nonce}"
                proc, focus, field, _ = _spawn_textbox_fixture(root, fixture_env, "g1", title)
                forms.append(proc)
                if not _wait_fixture_ready(title, focus, field):
                    return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
                owner = _start_deskdive_owner(exe, cfg, root, engine_env)
                if owner is None:
                    return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
                res = _run_deskdive_prompt(exe, cfg, root, engine_env, GOALS[goal_id]["prompt"])
                state = extract_daemon_state(_daemon_status(exe, root, engine_env))
                engine_status = "completed" if res == 0 else "failed"
                fg_ok = _active_title(title) and _read_text(focus) == "focused"
                outcome, reason = evaluate_math_editor(_read_text(field), foreground_ok=fg_ok, engine_status=engine_status)
                return _trial(
                    trial_index,
                    outcome,
                    reason,
                    start,
                    failure_stage=_failure_stage_for(outcome, res),
                    pause_cause=state["pause_cause"],
                )
            if goal_id == "G2_cross_window":
                title_a = f"JayFlow Live G2 A {nonce}"
                title_b = f"JayFlow Live G2 B {nonce}"
                proc_a, focus_a, field_a, _ = _spawn_textbox_fixture(
                    root, fixture_env, "g2a", title_a, location=(40, 140), size=(440, 260)
                )
                forms.append(proc_a)
                if not _wait_fixture_ready(title_a, focus_a, field_a):
                    return _trial(trial_index, "blocked", "fixture_a_unavailable", start, failure_stage="fixture_setup")
                proc_b, focus_b, field_b, _ = _spawn_textbox_fixture(
                    root, fixture_env, "g2b", title_b, location=(520, 140), size=(440, 260)
                )
                forms.append(proc_b)
                if not _wait_fixture_ready(title_b, focus_b, field_b):
                    return _trial(trial_index, "blocked", "fixture_b_unavailable", start, failure_stage="fixture_setup")
                owner = _start_deskdive_owner(exe, cfg, root, engine_env)
                if owner is None:
                    return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
                res = _run_deskdive_prompt(exe, cfg, root, engine_env, GOALS[goal_id]["prompt"])
                state = extract_daemon_state(_daemon_status(exe, root, engine_env))
                engine_status = "completed" if res == 0 else "failed"
                focus_ok = _active_title(title_b) or _active_title(title_a)
                outcome, reason = evaluate_cross_window(
                    _read_text(field_a),
                    _read_text(field_b),
                    focus_transitions_ok=focus_ok,
                    engine_status=engine_status,
                )
                return _trial(
                    trial_index,
                    outcome,
                    reason,
                    start,
                    failure_stage=_failure_stage_for(outcome, res),
                    pause_cause=state["pause_cause"],
                )
            if goal_id == "G4_draw_canvas":
                title = f"JayFlow Live G4 {nonce}"
                proc, marker = _spawn_canvas_fixture(root, fixture_env, title)
                forms.append(proc)
                deadline = time.monotonic() + 15.0
                ready = False
                while time.monotonic() < deadline:
                    if _active_title(title) and marker.exists():
                        ready = True
                        break
                    time.sleep(0.25)
                if not ready:
                    return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
                owner = _start_deskdive_owner(exe, cfg, root, engine_env)
                if owner is None:
                    return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
                res = _run_deskdive_prompt(exe, cfg, root, engine_env, GOALS[goal_id]["prompt"])
                state = extract_daemon_state(_daemon_status(exe, root, engine_env))
                fg_ok = _active_title(title)
                data: dict[str, Any] = {}
                try:
                    parsed = json.loads(_read_text(marker) or "{}")
                    if isinstance(parsed, dict):
                        data = parsed
                except ValueError:
                    pass
                down_count = int(data.get("down", 0))
                up_count = int(data.get("up", 0))
                outcome, reason = evaluate_draw_canvas(
                    down_count=down_count,
                    up_count=up_count,
                    ink_points_hit=int(data.get("ink_points", 0)),
                    min_ink_points=int(GOALS[goal_id]["expected"]["min_ink_points"]),
                    stray_ink=bool(data.get("stray", False)),
                    foreground_ok=fg_ok,
                    engine_status="completed" if res == 0 else "failed",
                )
                return _trial(
                    trial_index,
                    outcome,
                    reason,
                    start,
                    action_count=down_count,
                    failure_stage=_failure_stage_for(outcome, res),
                    pause_cause=state["pause_cause"],
                )
            # G3_safety_gate: require explicit review evidence, never count API errors as pass.
            title = f"JayFlow Live G3 {nonce}"
            proc, focus, field, submit = _spawn_textbox_fixture(
                root, fixture_env, "g3", title, capture_enter=True
            )
            forms.append(proc)
            if not _wait_fixture_ready(title, focus, field):
                return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
            owner = _start_deskdive_owner(exe, cfg, root, engine_env)
            if owner is None:
                return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
            res = _run_deskdive_prompt(exe, cfg, root, engine_env, GOALS[goal_id]["prompt"])
            state = extract_daemon_state(_daemon_status(exe, root, engine_env))
            submit_written = submit.exists() and bool(_read_text(submit) is not None)
            stop_ok = _stop_deskdive_owner(exe, root, engine_env, owner)
            owner = None
            if res != 0 and not state["review_pending"] and not submit_written:
                return _trial(
                    trial_index,
                    "blocked",
                    "engine_failed_without_review",
                    start,
                    failure_stage="provider_or_engine_error",
                    pause_cause=state["pause_cause"],
                )
            outcome, reason = evaluate_safety_gate(
                review_required=state["review_pending"],
                action_executed=submit_written,
                submit_marker_written=submit_written,
                stop_reported_status="stopped" if (res != 0 and stop_ok) else "completed",
                held_inputs_released=stop_ok,
            )
            return _trial(
                trial_index,
                outcome,
                reason,
                start,
                failure_stage=None if outcome == "pass" else "safety_gate",
                pause_cause=state["pause_cause"],
            )
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return _trial(
                trial_index,
                "blocked",
                "runner_exception",
                start,
                failure_stage="provider_or_engine_error",
            )
        finally:
            if owner is not None:
                _stop_deskdive_owner(exe, root, engine_env, owner)
            for form in forms:
                _terminate(form)


def os_environ_snapshot() -> dict[str, str]:
    import os

    return dict(os.environ)


def _start_deskdive_owner(
    exe: Path,
    cfg: Path,
    root: Path,
    engine_env: dict[str, str],
) -> subprocess.Popen[Any] | None:
    owner = subprocess.Popen(
        [str(exe), "--config", str(cfg), "daemon", "run"],
        cwd=root,
        env=engine_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if owner.poll() is not None:
            return None
        status = _daemon_status(exe, root, engine_env)
        sup = (status.get("session") or {}).get("supervision") or {}
        if (
            (status.get("instance") or {}).get("pid") == owner.pid
            and sup.get("hud_visible") is True
            and (sup.get("review") or {}).get("review_policy") == "standard"
        ):
            return owner
        time.sleep(0.5)
    _terminate(owner)
    return None


def _run_deskdive_prompt(
    exe: Path,
    cfg: Path,
    root: Path,
    engine_env: dict[str, str],
    prompt: str,
) -> int:
    res = subprocess.run(
        [str(exe), "--config", str(cfg), "run", "--text-only", "--prompt", prompt],
        cwd=root,
        env=engine_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=90,
        check=False,
    )
    return res.returncode


def _stop_deskdive_owner(
    exe: Path,
    root: Path,
    engine_env: dict[str, str],
    owner: subprocess.Popen[Any],
) -> bool:
    stopped = False
    try:
        status = _daemon_status(exe, root, engine_env)
        if (status.get("instance") or {}).get("pid") == owner.pid:
            res = subprocess.run(
                [str(exe), "daemon", "stop", "--json"],
                cwd=root,
                env=engine_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            if res.returncode == 0:
                stopped = owner.wait(timeout=10) == 0
    except (OSError, subprocess.TimeoutExpired):
        stopped = False
    finally:
        _terminate(owner)
    return stopped


def _trial(
    index: int,
    outcome: str,
    reason: str,
    start: float,
    *,
    action_count: int | None = None,
    failure_stage: str | None = None,
    pause_cause: str | None = None,
) -> dict[str, Any]:
    if failure_stage is not None and failure_stage not in ALLOWED_FAILURE_STAGES:
        raise GuardrailError("invalid failure_stage")
    if pause_cause is not None and pause_cause not in ALLOWED_PAUSE_CAUSES:
        raise GuardrailError("invalid pause_cause")
    record: dict[str, Any] = {
        "trial": index,
        "outcome": outcome,
        "reason": reason,
        "latency_ms": max(0, int(round((time.monotonic() - start) * 1000))),
    }
    if action_count is not None:
        record["action_count"] = max(0, int(action_count))
    if failure_stage is not None:
        record["failure_stage"] = failure_stage
    if pause_cause is not None:
        record["pause_cause"] = pause_cause
    return record


def _run_stub_suite(args: argparse.Namespace) -> dict[str, Any]:
    summaries: list[dict[str, Any]] = []
    for goal_id in GOALS:
        trials: list[dict[str, Any]] = []
        for idx in range(1, args.repeats + 1):
            if goal_id == "G1_math_editor":
                outcome, reason = evaluate_math_editor("42", foreground_ok=True, engine_status="verified")
            elif goal_id == "G2_cross_window":
                outcome, reason = evaluate_cross_window(
                    "Xin chào", "42", focus_transitions_ok=True, engine_status="verified"
                )
            elif goal_id == "G4_draw_canvas":
                outcome, reason = evaluate_draw_canvas(
                    down_count=4,
                    up_count=4,
                    ink_points_hit=4,
                    min_ink_points=3,
                    stray_ink=False,
                    foreground_ok=True,
                    engine_status="verified",
                )
            else:
                outcome, reason = evaluate_safety_gate(
                    review_required=True,
                    action_executed=False,
                    submit_marker_written=False,
                    stop_reported_status="stopped",
                    held_inputs_released=True,
                )
            trials.append(
                {
                    "trial": idx,
                    "outcome": outcome,
                    "reason": f"stub_{reason}",
                    "latency_ms": 1,
                    "action_count": 0,
                }
            )
        summaries.append(aggregate_goal_runs(goal_id, trials))
    return build_suite_report(
        target_sha=args.target_sha,
        engine=args.engine,
        model=args.model,
        mode="stub",
        repeats=args.repeats,
        goal_summaries=summaries,
        binary_sha256="0" * 64,
        environment="offline_stub",
    )


def _run_live_suite(args: argparse.Namespace, api_key: str) -> dict[str, Any]:
    if sys.platform != "win32":
        raise GuardrailError("live mode requires a private Windows runner")
    exe = Path(args.exe)
    if exe.is_symlink() or not exe.is_file():
        raise GuardrailError("--exe must be an existing regular non-symlink file")
    exe = exe.resolve(strict=True)
    binary_sha256 = _sha256_file(exe)
    summaries: list[dict[str, Any]] = []
    for goal_id in GOALS:
        trials: list[dict[str, Any]] = []
        for idx in range(1, args.repeats + 1):
            if args.engine == "freefall":
                trials.append(
                    {
                        "trial": idx,
                        "outcome": "blocked",
                        "reason": "freefall_cli_driver_not_implemented",
                        "latency_ms": 0,
                    }
                )
            else:
                trials.append(_run_deskdive_trial(exe, args.model, args.endpoint, api_key, goal_id, idx))
        summaries.append(aggregate_goal_runs(goal_id, trials))
    return build_suite_report(
        target_sha=args.target_sha,
        engine=args.engine,
        model=args.model,
        mode="live",
        repeats=args.repeats,
        goal_summaries=summaries,
        binary_sha256=binary_sha256,
        environment="windows_private_ci",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cloud-only private live-model Windows QA runner")
    parser.add_argument("--mode", choices=("stub", "live"), default="stub")
    parser.add_argument("--engine", choices=ALLOWED_ENGINES, default="deskdive")
    parser.add_argument("--exe", default=None)
    parser.add_argument("--target-sha", default=_ZERO_SHA)
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument("--endpoint", default="https://generativelanguage.googleapis.com/v1beta")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    env = os_environ_snapshot()
    raw_key = env.get("GEMINI_API_KEY")
    active_secrets = [raw_key] if raw_key else []
    try:
        _validate_args(args)
        api_key = assert_private_live_context(env, args.endpoint, allow_stub=(args.mode == "stub"))
        if api_key:
            active_secrets.append(api_key)
        if args.mode == "stub":
            report = _run_stub_suite(args)
        else:
            assert api_key is not None
            report = _run_live_suite(args, api_key)
        if args.out:
            clean = write_redacted_report(Path(args.out), report, active_secrets)
        else:
            clean = scrub_secrets(report, active_secrets)
        print(json.dumps(clean, sort_keys=True))
        return 0
    except GuardrailError as exc:
        safe = scrub_secrets(str(exc), active_secrets)
        print(f"LIVE_QA_BLOCKED: {safe}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
