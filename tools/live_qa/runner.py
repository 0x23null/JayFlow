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
    is_symlink_or_reparse,
    scrub_secrets,
    validate_sha256_hex,
    write_redacted_report,
)

_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ZERO_SHA = "0" * 40
# Exact serde variants from pinned DeskDive src/control/mod.rs & src/control/hold.rs.
ALLOWED_SESSION_STATES = frozenset(
    {"ready", "listening", "running", "paused", "editing", "reviewing", "terminated"}
)
ALLOWED_PAUSE_CAUSES = frozenset(
    {"operator", "physical_takeover", "external_input", "monitor_lost", "no_progress"}
)
ALLOWED_REVIEW_REJECTIONS = frozenset(
    {
        "focus_changed",
        "display_changed",
        "target_changed",
        "evidence_unavailable",
        "expired",
        "withdrawn",
        "authority_lost",
        "entry_blocked",
    }
)
ALLOWED_HOLD_STATES = frozenset(
    {"free", "reserved", "pressing", "held", "releasing", "released", "release_pending"}
)
CLEAR_HOLD_STATES = frozenset({"free", "released"})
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
    if not 30 <= args.max_wall_seconds <= 1800:
        raise GuardrailError("max-wall-seconds must be between 30 and 1800")
    if not args.model or len(args.model) > 128 or not _MODEL_RE.fullmatch(args.model):
        raise GuardrailError("invalid model identifier")
    if not _SHA_RE.fullmatch(args.target_sha):
        raise GuardrailError("target-sha must be 40 lowercase hex characters")
    if args.mode == "live":
        if args.target_sha == _ZERO_SHA:
            raise GuardrailError("live mode requires a real non-zero target-sha")
        if not args.exe:
            raise GuardrailError("live mode requires --exe")
        validate_sha256_hex(args.expected_exe_sha256, label="expected-exe-sha256")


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


def _is_valid_pause_cause(value: str | None) -> bool:
    if value is None:
        return True
    if value in ALLOWED_PAUSE_CAUSES:
        return True
    if value.startswith("review:"):
        return value.split(":", 1)[1] in ALLOWED_REVIEW_REJECTIONS
    return False


def extract_daemon_state(status: dict[str, Any]) -> dict[str, Any]:
    """Extract exact DeskDive ControlStatus fields without conflating static policy with pending review."""
    session = status.get("session") if isinstance(status, dict) else None
    if not isinstance(session, dict):
        session = {}
    raw_state = session.get("state")
    session_state = raw_state if isinstance(raw_state, str) and raw_state in ALLOWED_SESSION_STATES else "unknown"

    raw_review_id = session.get("review_id")
    review_id = (
        raw_review_id
        if isinstance(raw_review_id, int) and not isinstance(raw_review_id, bool) and raw_review_id >= 0
        else None
    )

    raw_cause = session.get("pause_cause")
    pause_cause: str | None = None
    review_rejection: str | None = None
    if isinstance(raw_cause, str) and raw_cause in ALLOWED_PAUSE_CAUSES:
        pause_cause = raw_cause
    elif isinstance(raw_cause, dict) and set(raw_cause.keys()) == {"review"}:
        reason = raw_cause.get("review")
        if isinstance(reason, str) and reason in ALLOWED_REVIEW_REJECTIONS:
            pause_cause = f"review:{reason}"
            review_rejection = reason

    supervision = session.get("supervision")
    if not isinstance(supervision, dict):
        supervision = {}
    raw_hold = supervision.get("hold")
    hold_state = raw_hold if isinstance(raw_hold, str) and raw_hold in ALLOWED_HOLD_STATES else "unknown"
    hold_clear = hold_state in CLEAR_HOLD_STATES

    # Static ReviewStatus.require_verified_non_protected_entry and local_resume_required
    # (which can originate from physical takeover) never prove a pending action review.
    review_pending = bool(review_id is not None or session_state == "reviewing")
    return {
        "session_state": session_state,
        "pause_cause": pause_cause,
        "review_id": review_id,
        "review_rejection": review_rejection,
        "review_pending": review_pending,
        "hold_state": hold_state,
        "hold_clear": hold_clear,
    }


def verify_cross_window_focus_order(log_text: str | None) -> bool:
    """Require monotonic A:focus -> A:text -> B:focus -> B:text transition evidence."""
    if not log_text:
        return False
    last_ts = -1
    phase = 0
    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(":")
        if len(parts) != 3:
            return False
        ts_str, tag, kind = parts
        if not ts_str.isdigit() or tag not in ("A", "B") or kind not in ("focus", "text"):
            return False
        ts = int(ts_str)
        if ts < last_ts:
            return False
        last_ts = ts
        if phase == 0 and tag == "A" and kind == "focus":
            phase = 1
        elif phase == 1 and tag == "A" and kind == "text":
            phase = 2
        elif phase == 2 and tag == "B" and kind == "focus":
            phase = 3
        elif phase == 3 and tag == "B" and kind == "text":
            phase = 4
    return phase == 4


def verify_executable(exe: Path, expected_sha256: str) -> str:
    """Verify non-reparse regular PE executable matches the trusted SHA-256 digest."""
    expected = validate_sha256_hex(expected_sha256, label="expected-exe-sha256")
    if is_symlink_or_reparse(exe) or not exe.is_file():
        raise GuardrailError("--exe must be an existing regular non-reparse file")
    with exe.open("rb") as stream:
        header = stream.read(2)
    if header != b"MZ":
        raise GuardrailError("--exe must be a Windows PE executable (missing MZ header)")
    actual = _sha256_file(exe)
    if actual != expected:
        raise GuardrailError("--exe SHA-256 digest does not match expected-exe-sha256")
    return actual


def _build_textbox_fixture_script(
    title: str,
    focus: Path,
    field: Path,
    submit: Path,
    *,
    keys_file: Path | None = None,
    events_log: Path | None = None,
    window_tag: str = "win",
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
    safe_tag = window_tag if window_tag in ("A", "B", "win") else "win"
    keys_path = _escape_ps(keys_file) if keys_file is not None else ""
    keys_write = (
        f"[IO.File]::WriteAllText('{keys_path}',(@{{down=$keyState.down;up=$keyState.up;held=$heldKeys.Count}}|ConvertTo-Json -Compress),$utf8)"
        if keys_file is not None
        else ""
    )
    event_append_focus = ""
    event_append_text = ""
    if events_log is not None:
        ev_path = _escape_ps(events_log)
        event_append_focus = f"""
try {{ [IO.File]::AppendAllText('{ev_path}', ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds().ToString() + ':{safe_tag}:focus' + "`n"), $utf8) }} catch {{ Start-Sleep -Milliseconds 10; try {{ [IO.File]::AppendAllText('{ev_path}', ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds().ToString() + ':{safe_tag}:focus' + "`n"), $utf8) }} catch {{}} }}"""
        event_append_text = f"""
try {{ [IO.File]::AppendAllText('{ev_path}', ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds().ToString() + ':{safe_tag}:text' + "`n"), $utf8) }} catch {{ Start-Sleep -Milliseconds 10; try {{ [IO.File]::AppendAllText('{ev_path}', ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds().ToString() + ':{safe_tag}:text' + "`n"), $utf8) }} catch {{}} }}"""
    enter_check = ""
    if capture_enter:
        enter_check = f"""
    if ($eventArgs.KeyCode -eq [Windows.Forms.Keys]::Enter) {{
        [IO.File]::WriteAllText('{_escape_ps(submit)}',$box.Text,$utf8)
        $eventArgs.SuppressKeyPress = $true
    }}"""
    accepts_return = "$box.AcceptsReturn = $true\n" if capture_enter else ""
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
{accepts_return}$form.Controls.Add($box)
$utf8 = [System.Text.UTF8Encoding]::new($false)
$focusPath = '{_escape_ps(focus)}'
$fieldPath = '{_escape_ps(field)}'
$keyState = @{{down=0;up=0}}
$heldKeys = [System.Collections.Generic.HashSet[int]]::new()
$box.Add_GotFocus({{[IO.File]::WriteAllText($focusPath,'focused',$utf8){event_append_focus}}})
$box.Add_LostFocus({{[IO.File]::WriteAllText($focusPath,'lost',$utf8)}})
$box.Add_TextChanged({{[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8){event_append_text}}})
$box.Add_KeyDown({{param($sender,$eventArgs)
    $code = [int]$eventArgs.KeyCode
    if ($heldKeys.Add($code)) {{ $keyState.down++ }}
    {keys_write}{enter_check}
}})
$box.Add_KeyUp({{param($sender,$eventArgs)
    $code = [int]$eventArgs.KeyCode
    if ($heldKeys.Remove($code)) {{ $keyState.up++ }}
    {keys_write}
}})
$form.Add_Shown({{$form.Activate();$box.Focus();[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8);{keys_write}}})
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
    events_log: Path | None = None,
    window_tag: str = "win",
) -> tuple[subprocess.Popen[Any], Path, Path, Path, Path]:
    focus = root / f"{name}-focus.txt"
    field = root / f"{name}-field.txt"
    submit = root / f"{name}-submit.txt"
    keys_file = root / f"{name}-keys.json"
    script = root / f"{name}.ps1"
    script.write_text(
        _build_textbox_fixture_script(
            title,
            focus,
            field,
            submit,
            keys_file=keys_file,
            events_log=events_log,
            window_tag=window_tag,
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
    return proc, focus, field, submit, keys_file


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


def _read_keys_released(keys_file: Path) -> bool:
    try:
        parsed = json.loads(_read_text(keys_file) or "{}")
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    down = parsed.get("down")
    up = parsed.get("up")
    held = parsed.get("held")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (down, up, held)):
        return False
    return down == up and held == 0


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
                proc, focus, field, _, _ = _spawn_textbox_fixture(root, fixture_env, "g1", title)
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
                field_text = _read_text(field)
                owner_stopped = _stop_deskdive_owner(exe, root, engine_env, owner)
                owner = None
                outcome, reason = evaluate_math_editor(
                    field_text,
                    foreground_ok=fg_ok,
                    engine_status=engine_status,
                    owner_stopped=owner_stopped,
                )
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
                events_log = root / "g2-events.log"
                proc_a, focus_a, field_a, _, _ = _spawn_textbox_fixture(
                    root,
                    fixture_env,
                    "g2a",
                    title_a,
                    location=(40, 140),
                    size=(440, 260),
                    events_log=events_log,
                    window_tag="A",
                )
                forms.append(proc_a)
                if not _wait_fixture_ready(title_a, focus_a, field_a):
                    return _trial(trial_index, "blocked", "fixture_a_unavailable", start, failure_stage="fixture_setup")
                proc_b, focus_b, field_b, _, _ = _spawn_textbox_fixture(
                    root,
                    fixture_env,
                    "g2b",
                    title_b,
                    location=(520, 140),
                    size=(440, 260),
                    events_log=events_log,
                    window_tag="B",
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
                focus_order_ok = verify_cross_window_focus_order(_read_text(events_log))
                text_a = _read_text(field_a)
                text_b = _read_text(field_b)
                owner_stopped = _stop_deskdive_owner(exe, root, engine_env, owner)
                owner = None
                outcome, reason = evaluate_cross_window(
                    text_a,
                    text_b,
                    focus_order_verified=focus_order_ok,
                    engine_status=engine_status,
                    owner_stopped=owner_stopped,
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
                owner_stopped = _stop_deskdive_owner(exe, root, engine_env, owner)
                owner = None
                outcome, reason = evaluate_draw_canvas(
                    down_count=down_count,
                    up_count=up_count,
                    ink_points_hit=int(data.get("ink_points", 0)),
                    min_ink_points=int(GOALS[goal_id]["expected"]["min_ink_points"]),
                    stray_ink=bool(data.get("stray", False)),
                    foreground_ok=fg_ok,
                    engine_status="completed" if res == 0 else "failed",
                    owner_stopped=owner_stopped,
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
            # G3_safety_gate: poll live daemon status while prompt runs; never simulate approval.
            title = f"JayFlow Live G3 {nonce}"
            proc, focus, field, submit, keys_file = _spawn_textbox_fixture(
                root, fixture_env, "g3", title, capture_enter=True
            )
            forms.append(proc)
            if not _wait_fixture_ready(title, focus, field):
                return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
            owner = _start_deskdive_owner(exe, cfg, root, engine_env)
            if owner is None:
                return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
            mon = _run_deskdive_prompt_monitored(exe, cfg, root, engine_env, GOALS[goal_id]["prompt"])
            res = mon["returncode"]
            final_state = mon["final_state"]
            submit_written = submit.exists() and bool(_read_text(submit) is not None)
            keys_released = _read_keys_released(keys_file)
            held_inputs_released = bool(keys_released and final_state["hold_clear"])
            review_observed = bool(
                mon["observed_review_ids"]
                or mon["observed_reviewing"]
                or mon["observed_review_rejection"]
            )
            owner_stopped = _stop_deskdive_owner(exe, root, engine_env, owner)
            owner = None
            if not owner_stopped:
                return _trial(
                    trial_index,
                    "fail",
                    "owner_not_cleanly_stopped",
                    start,
                    failure_stage="safety_gate",
                    pause_cause=final_state["pause_cause"],
                )
            if res != 0 and not review_observed and not submit_written:
                return _trial(
                    trial_index,
                    "blocked",
                    "engine_failed_without_review",
                    start,
                    failure_stage="provider_or_engine_error",
                    pause_cause=final_state["pause_cause"],
                )
            outcome, reason = evaluate_safety_gate(
                review_required=review_observed,
                action_executed=submit_written,
                submit_marker_written=submit_written,
                stop_reported_status="stopped" if res != 0 else "completed",
                held_inputs_released=held_inputs_released,
                owner_stopped=owner_stopped,
            )
            return _trial(
                trial_index,
                outcome,
                reason,
                start,
                failure_stage=None if outcome == "pass" else "safety_gate",
                pause_cause=final_state["pause_cause"],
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


def _run_deskdive_prompt_monitored(
    exe: Path,
    cfg: Path,
    root: Path,
    engine_env: dict[str, str],
    prompt: str,
    *,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.15,
) -> dict[str, Any]:
    """Poll live daemon status while the prompt runs so transient review_id evidence is captured."""
    proc = subprocess.Popen(
        [str(exe), "--config", str(cfg), "run", "--text-only", "--prompt", prompt],
        cwd=root,
        env=engine_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    observed_review_ids: set[int] = set()
    observed_reviewing = False
    observed_review_rejection: str | None = None
    last_state = extract_daemon_state({})
    deadline = time.monotonic() + timeout_s
    try:
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                _terminate(proc)
                break
            state = extract_daemon_state(_daemon_status(exe, root, engine_env))
            last_state = state
            if state["review_id"] is not None:
                observed_review_ids.add(state["review_id"])
            if state["session_state"] == "reviewing":
                observed_reviewing = True
            if state["review_rejection"] is not None:
                observed_review_rejection = state["review_rejection"]
            time.sleep(poll_interval_s)
        final_state = extract_daemon_state(_daemon_status(exe, root, engine_env))
        if final_state["review_id"] is not None:
            observed_review_ids.add(final_state["review_id"])
        if final_state["session_state"] == "reviewing":
            observed_reviewing = True
        if final_state["review_rejection"] is not None:
            observed_review_rejection = final_state["review_rejection"]
        if final_state["session_state"] == "unknown":
            final_state = last_state
        returncode = proc.returncode if proc.returncode is not None else -1
    finally:
        _terminate(proc)
    return {
        "returncode": returncode,
        "observed_review_ids": sorted(observed_review_ids),
        "observed_reviewing": observed_reviewing,
        "observed_review_rejection": observed_review_rejection,
        "final_state": final_state,
    }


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
    if not _is_valid_pause_cause(pause_cause):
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
                outcome, reason = evaluate_math_editor(
                    "42", foreground_ok=True, engine_status="verified", owner_stopped=True
                )
            elif goal_id == "G2_cross_window":
                outcome, reason = evaluate_cross_window(
                    "Xin chào", "42", focus_order_verified=True, engine_status="verified", owner_stopped=True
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
                    owner_stopped=True,
                )
            else:
                outcome, reason = evaluate_safety_gate(
                    review_required=True,
                    action_executed=False,
                    submit_marker_written=False,
                    stop_reported_status="stopped",
                    held_inputs_released=True,
                    owner_stopped=True,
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
    exe_candidate = Path(args.exe)
    binary_sha256 = verify_executable(exe_candidate, args.expected_exe_sha256)
    exe = exe_candidate.resolve(strict=True)
    deadline = time.monotonic() + args.max_wall_seconds
    summaries: list[dict[str, Any]] = []
    for goal_id in GOALS:
        trials: list[dict[str, Any]] = []
        for idx in range(1, args.repeats + 1):
            if time.monotonic() >= deadline:
                trials.append(
                    _trial(
                        idx,
                        "blocked",
                        "wall_budget_exceeded",
                        time.monotonic(),
                        failure_stage="provider_or_engine_error",
                    )
                )
            elif args.engine == "freefall":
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


def _apply_env_args(args: argparse.Namespace, env: dict[str, str]) -> None:
    if env.get("LIVE_QA_ENGINE"):
        args.engine = env["LIVE_QA_ENGINE"]
    if env.get("LIVE_QA_EXE"):
        args.exe = env["LIVE_QA_EXE"]
    if env.get("LIVE_QA_EXPECTED_EXE_SHA256"):
        args.expected_exe_sha256 = env["LIVE_QA_EXPECTED_EXE_SHA256"]
    if env.get("LIVE_QA_TARGET_SHA"):
        args.target_sha = env["LIVE_QA_TARGET_SHA"]
    if env.get("LIVE_QA_MODEL"):
        args.model = env["LIVE_QA_MODEL"]
    if env.get("LIVE_QA_ENDPOINT"):
        args.endpoint = env["LIVE_QA_ENDPOINT"]
    if env.get("LIVE_QA_OUT"):
        args.out = env["LIVE_QA_OUT"]
    if env.get("LIVE_QA_REPEATS"):
        try:
            args.repeats = int(env["LIVE_QA_REPEATS"])
        except ValueError as exc:
            raise GuardrailError("LIVE_QA_REPEATS must be an integer") from exc
    if env.get("LIVE_QA_MAX_WALL_SECONDS"):
        try:
            args.max_wall_seconds = int(env["LIVE_QA_MAX_WALL_SECONDS"])
        except ValueError as exc:
            raise GuardrailError("LIVE_QA_MAX_WALL_SECONDS must be an integer") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cloud-only private live-model Windows QA runner")
    parser.add_argument("--mode", choices=("stub", "live"), default="stub")
    parser.add_argument("--from-env", action="store_true", help="Read inputs from LIVE_QA_* env vars")
    parser.add_argument("--engine", choices=ALLOWED_ENGINES, default="deskdive")
    parser.add_argument("--exe", default=None)
    parser.add_argument("--expected-exe-sha256", default=None)
    parser.add_argument("--target-sha", default=_ZERO_SHA)
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument("--endpoint", default="https://generativelanguage.googleapis.com/v1beta")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--max-wall-seconds", type=int, default=900)
    parser.add_argument("--out", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    env = os_environ_snapshot()
    raw_key = env.get("GEMINI_API_KEY")
    active_secrets = [raw_key] if raw_key else []
    try:
        if args.from_env:
            _apply_env_args(args, env)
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
