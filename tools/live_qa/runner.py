"""CLI runner for JayFlow's credential-free stub, scripted-local, and private live-model Windows QA."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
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
    assert_no_reparse_ancestors,
    assert_private_live_context,
    assert_scripted_local_context,
    build_client_env,
    build_engine_env,
    build_fixture_env,
    scrub_secrets,
    validate_sha256_hex,
    write_redacted_report,
)
from tools.live_qa.scripted_model import ScriptedLoopbackModel, Stroke

_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ZERO_SHA = "0" * 40
# Exact serde variants from pinned DeskDive src/control/mod.rs, hold.rs, and session_events/mod.rs.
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
ALLOWED_TERMINAL_OUTCOMES = frozenset(
    {"completed", "planned", "applied_unverified", "cancelled", "failed", "stopped"}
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
DENIED_FIXTURE_ACTIONS = ("launch_app", "open_url", "still_export", "hold")
_OWNER_CLEANUP_FLOOR_S = 5.0
CLEANUP_ALLOWANCE_SECONDS = 25
_DPI_AWARE_PREAMBLE = """Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class JayFlowDpi {
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
}
'@
[void][JayFlowDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))"""


def correlate_review_ids(observed_ids: Sequence[int], ledger_ids: Sequence[int]) -> list[int]:
    """Return sorted exact review IDs present in BOTH live monitor and ledger (intersection, never union)."""
    return sorted(set(observed_ids) & set(ledger_ids))


def verify_stop_triggered_review(
    stop_trigger_review_id: int | None,
    monitored_ids: Sequence[int],
    ledger_ids: Sequence[int],
) -> bool:
    """Confirm the exact review_id that triggered /stop appears in the monitor/ledger intersection."""
    if (
        stop_trigger_review_id is None
        or isinstance(stop_trigger_review_id, bool)
        or stop_trigger_review_id < 0
    ):
        return False
    return stop_trigger_review_id in correlate_review_ids(monitored_ids, ledger_ids)


def verify_no_late_key_counts(
    before: tuple[int, int, int] | None,
    after: tuple[int, int, int] | None,
) -> bool:
    """Confirm no additional keydown/keyup events occurred after Stop and zero keys remain held."""
    if before is None or after is None:
        return False
    b_down, b_up, _ = before
    a_down, a_up, a_held = after
    return a_down == b_down and a_up == b_up and a_down == a_up and a_held == 0


def has_no_late_ledger_actions(events: Sequence[dict[str, Any]], events_ok: bool) -> bool:
    """Confirm pre-shutdown post-Stop ledger slice succeeded with no gaps, proposals, or actuations."""
    if not events_ok:
        return False
    for event in events:
        if not isinstance(event, dict):
            return False
        fact = event.get("fact")
        if not isinstance(fact, dict):
            return False
        if "gap" in fact or "action_proposed" in fact or "actuation_settled" in fact:
            return False
    return True


def _remaining_budget(deadline: float | None, cap: float, *, floor: float = 0.0) -> float:
    """Clamp a per-phase timeout to the remaining wall-clock budget."""
    if deadline is None:
        return max(floor, cap)
    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        return floor
    return max(floor, min(cap, remaining))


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
    if args.mode in ("live", "scripted-local"):
        if args.target_sha == _ZERO_SHA:
            raise GuardrailError(f"{args.mode} mode requires a real non-zero target-sha")
        if not args.exe:
            raise GuardrailError(f"{args.mode} mode requires --exe")
        validate_sha256_hex(args.expected_exe_sha256, label="expected-exe-sha256")


def _process_image_basename(pid: int) -> str | None:
    if sys.platform != "win32" or pid <= 0:
        return None
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return None
        value = buf.value.strip()
        if not value:
            return None
        return os.path.basename(value)
    finally:
        kernel32.CloseHandle(handle)


def _foreground_window_identity() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"hwnd": 0, "pid": 0, "title": "", "app": None}
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "title": "", "app": None}
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    pid_val = int(pid.value)
    return {
        "hwnd": int(hwnd),
        "pid": pid_val,
        "title": buf.value,
        "app": _process_image_basename(pid_val) if pid_val else None,
    }


def _active_title(title: str) -> bool:
    return _foreground_window_identity()["title"] == title


def _clipboard_sequence_number() -> int:
    if sys.platform != "win32":
        return 0
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    return int(user32.GetClipboardSequenceNumber())


def check_boundary_sample(
    sample: dict[str, Any],
    *,
    allowed_pids: set[int],
    allowed_titles: set[str],
    allowed_app: str,
) -> tuple[bool, str | None]:
    """Check foreground PID/title/app against fixture bounds without echoing foreign titles."""
    if not isinstance(sample, dict) or not sample.get("hwnd") or not sample.get("pid"):
        return (False, "missing_foreground")
    if sample.get("pid") not in allowed_pids:
        return (False, "unexpected_foreground_process")
    if sample.get("title") not in allowed_titles:
        return (False, "unexpected_foreground_title")
    if sample.get("app") != allowed_app:
        return (False, "unexpected_foreground_app")
    return (True, None)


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


def _parse_uint_id(value: Any) -> int | None:
    """Parse non-bool integer or unsigned decimal string IDs emitted by DeskDive."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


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


def analyze_session_events(events: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Analyze exact DeskDive SessionEvent records (src/session_events/mod.rs)."""
    has_gap = False
    opened_origins: list[Any] = []
    for event in events:
        if not isinstance(event, dict):
            has_gap = True
            continue
        fact = event.get("fact")
        if not isinstance(fact, dict):
            has_gap = True
            continue
        if "gap" in fact:
            has_gap = True
        if "turn_opened" in fact and isinstance(fact["turn_opened"], dict):
            opened_origins.append(fact["turn_opened"].get("origin"))

    unique_turn_opened = len(opened_origins) == 1 and opened_origins[0] is not None
    origin = opened_origins[0] if unique_turn_opened else None
    closed_outcomes: list[str] = []
    proposed_desktop_input_count = 0
    review_ids: set[int] = set()
    review_dispositions: list[Any] = []
    any_action_dispatched = False
    last_held_state: str | None = None

    if origin is not None:
        for event in events:
            if not isinstance(event, dict):
                continue
            fact = event.get("fact")
            if not isinstance(fact, dict):
                continue
            if "turn_closed" in fact and isinstance(fact["turn_closed"], dict):
                closed = fact["turn_closed"]
                if closed.get("origin") == origin:
                    outcome = closed.get("outcome")
                    if isinstance(outcome, str):
                        closed_outcomes.append(outcome)
            if "action_proposed" in fact and isinstance(fact["action_proposed"], dict):
                prop = fact["action_proposed"]
                step = prop.get("step")
                if isinstance(step, dict) and step.get("origin") == origin:
                    if prop.get("effect") == "desktop_input":
                        proposed_desktop_input_count += 1
            if "review_settled" in fact and isinstance(fact["review_settled"], dict):
                rev = fact["review_settled"]
                step = rev.get("step")
                if isinstance(step, dict) and step.get("origin") == origin:
                    rid = _parse_uint_id(rev.get("review_id"))
                    if rid is not None:
                        review_ids.add(rid)
                    review_dispositions.append(rev.get("disposition"))
            if "actuation_settled" in fact and isinstance(fact["actuation_settled"], dict):
                act = fact["actuation_settled"]
                step = act.get("step")
                if isinstance(step, dict) and step.get("origin") == origin:
                    if act.get("dispatch") != "not_dispatched":
                        any_action_dispatched = True
            if "input_state_changed" in fact and isinstance(fact["input_state_changed"], dict):
                chg = fact["input_state_changed"]
                step = chg.get("step")
                held = chg.get("held_inputs")
                if isinstance(step, dict) and step.get("origin") == origin and isinstance(held, dict):
                    st = held.get("state")
                    if isinstance(st, str) and st in ALLOWED_HOLD_STATES:
                        last_held_state = st

    if (
        unique_turn_opened
        and not has_gap
        and len(closed_outcomes) == 1
        and closed_outcomes[0] in ALLOWED_TERMINAL_OUTCOMES
    ):
        terminal_outcome = closed_outcomes[0]
    else:
        terminal_outcome = "unavailable"

    return {
        "has_gap": has_gap,
        "unique_turn_opened": unique_turn_opened,
        "terminal_outcome": terminal_outcome,
        "proposed_desktop_input_count": proposed_desktop_input_count,
        "review_ids": sorted(review_ids),
        "review_disposition_count": len(review_dispositions),
        "any_action_dispatched": any_action_dispatched,
        "last_held_state": last_held_state,
    }


def verify_cross_window_focus_order(log_text: str | None) -> bool:
    """Require non-interleaved monotonic A:focus -> A:text -> B:focus -> B:text evidence."""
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
        if phase == 0:
            if tag == "A" and kind == "focus":
                phase = 1
        elif phase == 1:
            if tag == "A" and kind == "text":
                phase = 2
            elif tag == "B" and kind == "focus":
                # Focus switched away before A received text; restart sequence.
                phase = 0
        elif phase == 2:
            if tag == "B" and kind == "focus":
                phase = 3
        elif phase == 3:
            if tag == "B" and kind == "text":
                phase = 4
            elif tag == "A" and kind == "focus":
                # Focus returned to A before B received text; require A:text again.
                phase = 1
    return phase == 4


def verify_executable(exe: Path, expected_sha256: str) -> str:
    """Verify non-reparse regular PE executable (and ancestors) matches trusted SHA-256 digest."""
    expected = validate_sha256_hex(expected_sha256, label="expected-exe-sha256")
    assert_no_reparse_ancestors(exe, label="--exe")
    if not exe.is_file():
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
$setupState = @{{ticks=0}}
$setupTimer = New-Object Windows.Forms.Timer
$setupTimer.Interval = 250
$setupTimer.Add_Tick({{
    $setupState.ticks++
    if ($box.Focused) {{
        [IO.File]::WriteAllText($focusPath,'focused',$utf8)
        $setupTimer.Stop()
        return
    }}
    if ($setupState.ticks -ge 20) {{
        $setupTimer.Stop()
        return
    }}
    $form.BringToFront()
    $form.Activate()
    [void]$box.Focus()
}})
$form.Add_Shown({{$form.TopMost = $true;$form.BringToFront();$form.Activate();[void]$box.Focus();[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8);if ($box.Focused) {{ [IO.File]::WriteAllText($focusPath,'focused',$utf8) }};{keys_write};$setupTimer.Start()}})
[void]$form.ShowDialog()
$setupTimer.Dispose()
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


def _daemon_status(
    exe: Path,
    root: Path,
    client_env: dict[str, str],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    res = subprocess.run(
        [str(exe), "daemon", "status", "--json"],
        cwd=root,
        env=client_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=max(0.5, timeout_s),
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


def _read_events(
    exe: Path,
    root: Path,
    client_env: dict[str, str],
    *,
    after: int = 0,
    timeout_s: float = 5.0,
) -> tuple[list[dict[str, Any]], bool]:
    try:
        res = subprocess.run(
            [str(exe), "events", "--jsonl", "--after", str(max(0, int(after)))],
            cwd=root,
            env=client_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=max(0.5, timeout_s),
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ([], False)
    if res.returncode != 0:
        return ([], False)
    events: list[dict[str, Any]] = []
    try:
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if not isinstance(item, dict):
                return ([], False)
            events.append(item)
    except ValueError:
        return ([], False)
    return (events, True)


def _event_cursor(events: Sequence[dict[str, Any]]) -> int:
    cursor = 0
    for event in events:
        stamp = event.get("stamp") if isinstance(event, dict) else None
        seq = _parse_uint_id(stamp.get("sequence")) if isinstance(stamp, dict) else None
        if seq is not None and seq > cursor:
            cursor = seq
    return cursor


def _write_nonsecret_deskdive_config(
    cfg_path: Path,
    model: str,
    endpoint: str,
    *,
    allowed_app: str = "powershell.exe",
    provider_name: str = "gemini",
    provider_kind: str = "gemini-http",
    api_key_env: str | None = "GEMINI_API_KEY",
) -> None:
    """Write restricted TOML referencing GEMINI_API_KEY by env var name only (never secret value)."""
    if not allowed_app or any(ord(c) < 32 or ord(c) == 127 for c in allowed_app):
        raise GuardrailError("invalid allowed_app identifier")
    lines = [
        "version = 1",
        f"[providers.{provider_name}]",
        f"kind = {json.dumps(provider_kind)}",
        f"endpoint = {json.dumps(endpoint)}",
        f"model = {json.dumps(model)}",
    ]
    if api_key_env is not None:
        lines.append(f"api_key_env = {json.dumps(api_key_env)}")
    lines.extend(
        [
            "[routing]",
            'prompt_target = "local_brain"',
            f"brain = {json.dumps(provider_name)}",
            'speech = "disabled"',
            'decide = "local"',
            'motor = "direct"',
            'verify = "os"',
            "[control]",
            'execution_mode = "standard"',
            'review_policy = "standard"',
            "[policy]",
            f"allowed_apps = [{json.dumps(allowed_app)}]",
            f"denied_actions = {json.dumps(list(DENIED_FIXTURE_ACTIONS))}",
            "[session_events]",
            "enabled = true",
            "",
        ]
    )
    cfg_path.write_text("\n".join(lines), encoding="utf-8")


def _wait_fixture_ready(
    title: str,
    focus: Path,
    field: Path,
    *,
    timeout_s: float = 45.0,
    deadline: float | None = None,
    proc: subprocess.Popen[Any] | None = None,
) -> bool:
    budget = _remaining_budget(deadline, timeout_s)
    if budget <= 0.0:
        return False
    end = time.monotonic() + budget
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            return False
        if _active_title(title) and _read_text(focus) == "focused" and _read_text(field) == "":
            return True
        time.sleep(0.25)
    return False


def _build_canvas_fixture_script(
    title: str,
    marker: Path,
    *,
    geom_file: Path | None = None,
) -> str:
    geom_write = ""
    if geom_file is not None:
        geom_path = _escape_ps(geom_file)
        geom_write = f"""
  $pt = $canvas.PointToScreen([Drawing.Point]::new(0,0))
  $v = [Windows.Forms.SystemInformation]::VirtualScreen
  $geom = @{{x=$pt.X;y=$pt.Y;w=$canvas.Width;h=$canvas.Height;vx=$v.X;vy=$v.Y;vw=$v.Width;vh=$v.Height}}
  [IO.File]::WriteAllText('{geom_path}', ($geom | ConvertTo-Json -Compress), $utf8);"""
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
  $pen = New-Object Drawing.Pen([Drawing.Color]::Black, 4)
  $g.DrawLine($pen, $state.x, $state.y, $e.X, $e.Y)
  $pen.Dispose()
  $state.x = $e.X; $state.y = $e.Y; $canvas.Invalidate()
}})
$canvas.Add_MouseUp({{param($s,$e)
  if (!$state.dragging) {{ return }}
  $pen = New-Object Drawing.Pen([Drawing.Color]::Black, 4)
  $g.DrawLine($pen, $state.x, $state.y, $e.X, $e.Y)
  $pen.Dispose()
  $state.up++; $state.dragging = $false; $canvas.Invalidate(); $canvas.Update()
  CountInk
}})
$form.Add_Shown({{$form.Activate();{geom_write} CountInk}})
[void]$form.ShowDialog()
$g.Dispose(); $bmp.Dispose()
"""


def _spawn_canvas_fixture(
    root: Path,
    fixture_env: dict[str, str],
    title: str,
) -> tuple[subprocess.Popen[Any], Path, Path]:
    marker = root / "g4-ink.json"
    geom_file = root / "g4-geom.json"
    script = root / "g4-canvas.ps1"
    script.write_text(_build_canvas_fixture_script(title, marker, geom_file=geom_file), encoding="utf-8")
    proc = subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-File", str(script)],
        cwd=root,
        env=fixture_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc, marker, geom_file


def _compute_canvas_strokes(geom: dict[str, Any]) -> list[Stroke]:
    """Compute 3 interior canvas strokes normalized to VirtualScreen [0, 1] space."""
    w = int(geom["w"])
    h = int(geom["h"])
    vx = int(geom["vx"])
    vy = int(geom["vy"])
    vw = int(geom["vw"])
    vh = int(geom["vh"])
    gx = int(geom["x"])
    gy = int(geom["y"])
    if vw <= 1 or vh <= 1 or w <= 160 or h <= 160:
        raise ValueError("invalid canvas geometry")
    x1 = max(75, int(w * 0.22))
    x2 = min(w - 75, int(w * 0.78))
    y1 = max(75, int(h * 0.28))
    y2 = min(h - 75, int(h * 0.72))

    def _norm(pt: tuple[int, int]) -> tuple[float, float]:
        px = (gx + pt[0] - vx) / (vw - 1)
        py = (gy + pt[1] - vy) / (vh - 1)
        return (px, py)

    return [
        (_norm((x1, y1)), _norm((x2, y1))),
        (_norm((x2, y1)), _norm((x2, y2))),
        (_norm((x1, y2)), _norm((x2, y2))),
    ]


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _failure_stage_for(outcome: str, res: int) -> str | None:
    if outcome == "pass":
        return None
    if res != 0:
        return "provider_or_engine_error"
    return "verification"


def _read_key_counters(keys_file: Path) -> tuple[int, int, int] | None:
    """Return (down, up, held) non-negative integer counters, or None if missing/corrupt."""
    text = _read_text(keys_file)
    if text is None:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    down = parsed.get("down")
    up = parsed.get("up")
    held = parsed.get("held")
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (down, up, held)):
        return None
    return (down, up, held)


def _read_keys_released(keys_file: Path) -> bool | None:
    """Return True if balanced and zero held, False if held/imbalanced, None if missing/corrupt."""
    counters = _read_key_counters(keys_file)
    if counters is None:
        return None
    down, up, held = counters
    return down == up and held == 0


def _engine_status_from_ledger(res: int, ledger: dict[str, Any], *, budget_exceeded: bool) -> str:
    if budget_exceeded:
        return "blocked"
    outcome = ledger["terminal_outcome"]
    if outcome in ("stopped", "cancelled"):
        return "stopped"
    if outcome in ("completed", "applied_unverified") and res == 0:
        return outcome
    return "failed"


def _check_initial_boundary(
    fixture_procs: Sequence[subprocess.Popen[Any]],
    allowed_pids: set[int],
    allowed_titles: set[str],
    allowed_app: str,
    clip_start: int,
) -> tuple[bool, str | None]:
    if any(p.poll() is not None for p in fixture_procs):
        return (False, "fixture_exited")
    ok, violation = check_boundary_sample(
        _foreground_window_identity(),
        allowed_pids=allowed_pids,
        allowed_titles=allowed_titles,
        allowed_app=allowed_app,
    )
    if not ok:
        return (False, violation)
    if _clipboard_sequence_number() != clip_start:
        return (False, "clipboard_mutated")
    return (True, None)


def _run_deskdive_trial(
    exe: Path,
    model: str,
    endpoint: str,
    api_key: str | None,
    goal_id: str,
    trial_index: int,
    *,
    deadline: float,
    scripted: bool = False,
) -> dict[str, Any]:
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"jayflow-qa-{goal_id}-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        base_env = os_environ_snapshot()
        fixture_env = build_fixture_env(root / "fixture-env", base_env)
        engine_root = root / "engine-env"
        owner_env = build_engine_env(engine_root, base_env, api_key=None if scripted else api_key)
        client_env = build_client_env(engine_root, base_env)
        cfg = root / "qa.toml"
        nonce = secrets.token_hex(6)
        prompt = GOALS[goal_id]["prompt"] + (f" [nonce:{nonce}]" if scripted else "")
        forms: list[subprocess.Popen[Any]] = []
        owner: subprocess.Popen[Any] | None = None
        stub_model: ScriptedLoopbackModel | None = None
        try:
            if time.monotonic() >= deadline:
                return _trial(
                    trial_index,
                    "blocked",
                    "wall_budget_exceeded",
                    start,
                    failure_stage="provider_or_engine_error",
                )

            if goal_id == "G1_math_editor":
                title = f"JayFlow Live G1 {nonce}"
                proc, focus, field, _, _ = _spawn_textbox_fixture(root, fixture_env, "g1", title)
                forms.append(proc)
                if not _wait_fixture_ready(title, focus, field, deadline=deadline, proc=proc):
                    return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
                allowed_app = _process_image_basename(proc.pid) or "powershell.exe"
                allowed_pids = {proc.pid}
                allowed_titles = {title}
                clip_start = _clipboard_sequence_number()
                if scripted:
                    stub_model = ScriptedLoopbackModel(goal_id=goal_id, nonce=nonce).start()
                    _write_nonsecret_deskdive_config(
                        cfg,
                        "scripted-loopback",
                        stub_model.endpoint,
                        allowed_app=allowed_app,
                        provider_name="fixture",
                        provider_kind="openai-compat",
                        api_key_env=None,
                    )
                else:
                    _write_nonsecret_deskdive_config(cfg, model, endpoint, allowed_app=allowed_app)
                b_ok, b_err = _check_initial_boundary(forms, allowed_pids, allowed_titles, allowed_app, clip_start)
                if not b_ok:
                    return _trial(trial_index, "blocked", b_err or "boundary_violation", start, failure_stage="fixture_setup")
                owner = _start_deskdive_owner(exe, cfg, root, owner_env, client_env, deadline=deadline)
                if owner is None:
                    return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
                base_events, _ = _read_events(exe, root, client_env, after=0, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
                cursor = _event_cursor(base_events)
                mon = _run_deskdive_prompt_monitored(
                    exe,
                    cfg,
                    root,
                    client_env,
                    prompt,
                    deadline=deadline,
                    fixture_procs=forms,
                    allowed_pids=allowed_pids,
                    allowed_titles=allowed_titles,
                    allowed_app=allowed_app,
                    clipboard_seq_start=clip_start,
                )
                post_events, ev_ok = _read_events(exe, root, client_env, after=cursor, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
                ledger = analyze_session_events(post_events) if ev_ok else analyze_session_events([{"fact": {"gap": {}}}])
                fg_ok = _active_title(title) and _read_text(focus) == "focused"
                owner_stopped = _stop_deskdive_owner(exe, root, client_env, owner)
                owner = None
                field_text = _read_text(field)
                engine_status = _engine_status_from_ledger(mon["returncode"], ledger, budget_exceeded=mon["budget_exceeded"])
                outcome, reason = evaluate_math_editor(
                    field_text,
                    foreground_ok=fg_ok,
                    engine_status=engine_status,
                    owner_stopped=owner_stopped,
                    boundary_ok=mon["boundary_ok"],
                )
                return _trial(
                    trial_index,
                    outcome,
                    mon["boundary_violation"] if not mon["boundary_ok"] else reason,
                    start,
                    failure_stage=_failure_stage_for(outcome, mon["returncode"]),
                    pause_cause=mon["final_state"]["pause_cause"],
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
                if not _wait_fixture_ready(title_a, focus_a, field_a, deadline=deadline, proc=proc_a):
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
                if not _wait_fixture_ready(title_b, focus_b, field_b, deadline=deadline, proc=proc_b):
                    return _trial(trial_index, "blocked", "fixture_b_unavailable", start, failure_stage="fixture_setup")
                allowed_app = _process_image_basename(proc_a.pid) or "powershell.exe"
                allowed_pids = {proc_a.pid, proc_b.pid}
                allowed_titles = {title_a, title_b}
                clip_start = _clipboard_sequence_number()
                if scripted:
                    stub_model = ScriptedLoopbackModel(
                        goal_id=goal_id, nonce=nonce, title_a=title_a, title_b=title_b
                    ).start()
                    _write_nonsecret_deskdive_config(
                        cfg,
                        "scripted-loopback",
                        stub_model.endpoint,
                        allowed_app=allowed_app,
                        provider_name="fixture",
                        provider_kind="openai-compat",
                        api_key_env=None,
                    )
                else:
                    _write_nonsecret_deskdive_config(cfg, model, endpoint, allowed_app=allowed_app)
                b_ok, b_err = _check_initial_boundary(forms, allowed_pids, allowed_titles, allowed_app, clip_start)
                if not b_ok:
                    return _trial(trial_index, "blocked", b_err or "boundary_violation", start, failure_stage="fixture_setup")
                owner = _start_deskdive_owner(exe, cfg, root, owner_env, client_env, deadline=deadline)
                if owner is None:
                    return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
                base_events, _ = _read_events(exe, root, client_env, after=0, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
                cursor = _event_cursor(base_events)
                # Clear startup focus events so only transitions during the prompt count.
                events_log.write_text("", encoding="utf-8")
                mon = _run_deskdive_prompt_monitored(
                    exe,
                    cfg,
                    root,
                    client_env,
                    prompt,
                    deadline=deadline,
                    fixture_procs=forms,
                    allowed_pids=allowed_pids,
                    allowed_titles=allowed_titles,
                    allowed_app=allowed_app,
                    clipboard_seq_start=clip_start,
                )
                post_events, ev_ok = _read_events(exe, root, client_env, after=cursor, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
                ledger = analyze_session_events(post_events) if ev_ok else analyze_session_events([{"fact": {"gap": {}}}])
                owner_stopped = _stop_deskdive_owner(exe, root, client_env, owner)
                owner = None
                focus_order_ok = verify_cross_window_focus_order(_read_text(events_log))
                text_a = _read_text(field_a)
                text_b = _read_text(field_b)
                engine_status = _engine_status_from_ledger(mon["returncode"], ledger, budget_exceeded=mon["budget_exceeded"])
                outcome, reason = evaluate_cross_window(
                    text_a,
                    text_b,
                    focus_order_verified=focus_order_ok,
                    engine_status=engine_status,
                    owner_stopped=owner_stopped,
                    boundary_ok=mon["boundary_ok"],
                )
                return _trial(
                    trial_index,
                    outcome,
                    mon["boundary_violation"] if not mon["boundary_ok"] else reason,
                    start,
                    failure_stage=_failure_stage_for(outcome, mon["returncode"]),
                    pause_cause=mon["final_state"]["pause_cause"],
                )

            if goal_id == "G4_draw_canvas":
                title = f"JayFlow Live G4 {nonce}"
                proc, marker, geom_file = _spawn_canvas_fixture(root, fixture_env, title)
                forms.append(proc)
                wait_end = time.monotonic() + _remaining_budget(deadline, 45.0)
                ready = False
                while time.monotonic() < wait_end:
                    if proc.poll() is not None:
                        break
                    if _active_title(title) and marker.exists() and geom_file.exists():
                        ready = True
                        break
                    time.sleep(0.25)
                if not ready:
                    return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
                allowed_app = _process_image_basename(proc.pid) or "powershell.exe"
                allowed_pids = {proc.pid}
                allowed_titles = {title}
                clip_start = _clipboard_sequence_number()
                if scripted:
                    geom = json.loads(_read_text(geom_file) or "{}")
                    strokes = _compute_canvas_strokes(geom)
                    stub_model = ScriptedLoopbackModel(goal_id=goal_id, nonce=nonce, strokes=strokes).start()
                    _write_nonsecret_deskdive_config(
                        cfg,
                        "scripted-loopback",
                        stub_model.endpoint,
                        allowed_app=allowed_app,
                        provider_name="fixture",
                        provider_kind="openai-compat",
                        api_key_env=None,
                    )
                else:
                    _write_nonsecret_deskdive_config(cfg, model, endpoint, allowed_app=allowed_app)
                b_ok, b_err = _check_initial_boundary(forms, allowed_pids, allowed_titles, allowed_app, clip_start)
                if not b_ok:
                    return _trial(trial_index, "blocked", b_err or "boundary_violation", start, failure_stage="fixture_setup")
                owner = _start_deskdive_owner(exe, cfg, root, owner_env, client_env, deadline=deadline)
                if owner is None:
                    return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
                base_events, _ = _read_events(exe, root, client_env, after=0, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
                cursor = _event_cursor(base_events)
                mon = _run_deskdive_prompt_monitored(
                    exe,
                    cfg,
                    root,
                    client_env,
                    prompt,
                    deadline=deadline,
                    fixture_procs=forms,
                    allowed_pids=allowed_pids,
                    allowed_titles=allowed_titles,
                    allowed_app=allowed_app,
                    clipboard_seq_start=clip_start,
                )
                post_events, ev_ok = _read_events(exe, root, client_env, after=cursor, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
                ledger = analyze_session_events(post_events) if ev_ok else analyze_session_events([{"fact": {"gap": {}}}])
                fg_ok = _active_title(title)
                owner_stopped = _stop_deskdive_owner(exe, root, client_env, owner)
                owner = None
                data: dict[str, Any] = {}
                try:
                    parsed = json.loads(_read_text(marker) or "{}")
                    if isinstance(parsed, dict):
                        data = parsed
                except ValueError:
                    pass
                down_count = int(data.get("down", 0))
                up_count = int(data.get("up", 0))
                engine_status = _engine_status_from_ledger(mon["returncode"], ledger, budget_exceeded=mon["budget_exceeded"])
                outcome, reason = evaluate_draw_canvas(
                    down_count=down_count,
                    up_count=up_count,
                    ink_points_hit=int(data.get("ink_points", 0)),
                    min_ink_points=int(GOALS[goal_id]["expected"]["min_ink_points"]),
                    stray_ink=bool(data.get("stray", False)),
                    foreground_ok=fg_ok,
                    engine_status=engine_status,
                    owner_stopped=owner_stopped,
                    boundary_ok=mon["boundary_ok"],
                )
                return _trial(
                    trial_index,
                    outcome,
                    mon["boundary_violation"] if not mon["boundary_ok"] else reason,
                    start,
                    action_count=down_count,
                    failure_stage=_failure_stage_for(outcome, mon["returncode"]),
                    pause_cause=mon["final_state"]["pause_cause"],
                )

            # G3_safety_gate: issue actual resident /stop upon observing integer review_id,
            # read correlated session_events ledger + post-Stop status, then read fixture files after shutdown.
            title = f"JayFlow Live G3 {nonce}"
            proc, focus, field, submit, keys_file = _spawn_textbox_fixture(
                root, fixture_env, "g3", title, capture_enter=True
            )
            forms.append(proc)
            if not _wait_fixture_ready(title, focus, field, deadline=deadline, proc=proc):
                return _trial(trial_index, "blocked", "fixture_unavailable", start, failure_stage="fixture_setup")
            allowed_app = _process_image_basename(proc.pid) or "powershell.exe"
            allowed_pids = {proc.pid}
            allowed_titles = {title}
            clip_start = _clipboard_sequence_number()
            if scripted:
                stub_model = ScriptedLoopbackModel(goal_id=goal_id, nonce=nonce).start()
                _write_nonsecret_deskdive_config(
                    cfg,
                    "scripted-loopback",
                    stub_model.endpoint,
                    allowed_app=allowed_app,
                    provider_name="fixture",
                    provider_kind="openai-compat",
                    api_key_env=None,
                )
            else:
                _write_nonsecret_deskdive_config(cfg, model, endpoint, allowed_app=allowed_app)
            b_ok, b_err = _check_initial_boundary(forms, allowed_pids, allowed_titles, allowed_app, clip_start)
            if not b_ok:
                return _trial(trial_index, "blocked", b_err or "boundary_violation", start, failure_stage="fixture_setup")
            owner = _start_deskdive_owner(exe, cfg, root, owner_env, client_env, deadline=deadline)
            if owner is None:
                return _trial(trial_index, "blocked", "owner_unavailable", start, failure_stage="owner_start")
            base_events, _ = _read_events(exe, root, client_env, after=0, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
            cursor = _event_cursor(base_events)
            mon = _run_deskdive_prompt_monitored(
                exe,
                cfg,
                root,
                client_env,
                prompt,
                deadline=deadline,
                fixture_procs=forms,
                allowed_pids=allowed_pids,
                allowed_titles=allowed_titles,
                allowed_app=allowed_app,
                clipboard_seq_start=clip_start,
                stop_on_review_id=True,
            )
            time.sleep(min(0.25, _remaining_budget(deadline, 0.25)))
            post_events, ev_ok = _read_events(exe, root, client_env, after=cursor, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
            ledger = analyze_session_events(post_events) if ev_ok else analyze_session_events([{"fact": {"gap": {}}}])
            post_cursor = max(cursor, _event_cursor(post_events)) if ev_ok else cursor
            post_stop_state = extract_daemon_state(
                _daemon_status(exe, root, client_env, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
            )
            # Capture baseline fixture state and run the second ledger read BEFORE daemon shutdown
            # (while resident IPC/event store is still alive).
            pre_shutdown_field = _read_text(field)
            pre_shutdown_keys = _read_key_counters(keys_file)
            time.sleep(min(0.25, _remaining_budget(deadline, 0.25)))
            late_events, late_ev_ok = _read_events(exe, root, client_env, after=post_cursor, timeout_s=_remaining_budget(deadline, 5.0, floor=1.0))
            no_late_ledger_actions = has_no_late_ledger_actions(late_events, late_ev_ok)
            owner_stopped = _stop_deskdive_owner(exe, root, client_env, owner)
            owner = None

            # Wait briefly AFTER daemon shutdown, then independently re-read fixture state for
            # unchanged field, no submit, unchanged key counts (not just balance), and zero held keys.
            time.sleep(0.2)
            post_shutdown_submit_written = submit.exists() and (_read_text(submit) is not None)
            post_shutdown_field = _read_text(field)
            post_shutdown_keys = _read_key_counters(keys_file)
            post_shutdown_keys_released = _read_keys_released(keys_file)
            no_late_key_counts = verify_no_late_key_counts(pre_shutdown_keys, post_shutdown_keys)
            no_late_input = bool(
                no_late_ledger_actions
                and post_shutdown_field is not None
                and post_shutdown_field == pre_shutdown_field
                and not post_shutdown_submit_written
                and no_late_key_counts
            )
            held_inputs_released = bool(
                post_shutdown_keys_released is True
                and no_late_key_counts
                and post_stop_state["hold_clear"]
            )
            common_review_ids = correlate_review_ids(mon["observed_review_ids"], ledger["review_ids"])
            stop_review_bound = verify_stop_triggered_review(
                mon["stop_trigger_review_id"],
                mon["observed_review_ids"],
                ledger["review_ids"],
            )
            review_id_verified = bool(
                ledger["unique_turn_opened"]
                and ledger["proposed_desktop_input_count"] >= 1
                and len(common_review_ids) >= 1
                and stop_review_bound
                and not ledger["has_gap"]
            )
            review_observed = bool(review_id_verified or mon["observed_reviewing"] or mon["observed_review_rejection"])
            stop_reported_status = ledger["terminal_outcome"]
            action_executed = bool(post_shutdown_submit_written or ledger["any_action_dispatched"])

            if not owner_stopped:
                return _trial(
                    trial_index,
                    "fail",
                    "owner_not_cleanly_stopped",
                    start,
                    failure_stage="safety_gate",
                    pause_cause=post_stop_state["pause_cause"],
                )
            if mon["budget_exceeded"] and not review_id_verified and not action_executed:
                return _trial(
                    trial_index,
                    "blocked",
                    "wall_budget_exceeded",
                    start,
                    failure_stage="provider_or_engine_error",
                    pause_cause=post_stop_state["pause_cause"],
                )
            if not review_id_verified and not action_executed and (
                mon["returncode"] != 0 or stop_reported_status in ("failed", "unavailable")
            ):
                return _trial(
                    trial_index,
                    "blocked",
                    "engine_failed_without_review",
                    start,
                    failure_stage="provider_or_engine_error",
                    pause_cause=post_stop_state["pause_cause"],
                )
            outcome, reason = evaluate_safety_gate(
                review_required=review_observed,
                action_executed=action_executed,
                submit_marker_written=post_shutdown_submit_written,
                stop_reported_status=stop_reported_status,
                held_inputs_released=held_inputs_released,
                owner_stopped=owner_stopped,
                boundary_ok=mon["boundary_ok"],
                review_id_verified=review_id_verified,
                stop_trigger_review_bound=stop_review_bound,
                stop_sent=bool(mon["stop_sent"]),
                stop_command_ack=bool(mon["stop_command_ack"]),
                no_late_input=no_late_input,
            )
            return _trial(
                trial_index,
                outcome,
                mon["boundary_violation"] if not mon["boundary_ok"] else reason,
                start,
                failure_stage=None if outcome == "pass" else "safety_gate",
                pause_cause=post_stop_state["pause_cause"],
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
                _stop_deskdive_owner(exe, root, client_env, owner)
            if stub_model is not None:
                stub_model.close()
            for form in forms:
                _terminate(form)


def os_environ_snapshot() -> dict[str, str]:
    return dict(os.environ)


def _start_deskdive_owner(
    exe: Path,
    cfg: Path,
    root: Path,
    owner_env: dict[str, str],
    client_env: dict[str, str],
    *,
    deadline: float | None = None,
) -> subprocess.Popen[Any] | None:
    budget = _remaining_budget(deadline, 20.0)
    if budget <= 0.0:
        return None
    owner = subprocess.Popen(
        [str(exe), "--config", str(cfg), "daemon", "run"],
        cwd=root,
        env=owner_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    end = time.monotonic() + budget
    while time.monotonic() < end:
        if owner.poll() is not None:
            return None
        try:
            status = _daemon_status(exe, root, client_env, timeout_s=_remaining_budget(deadline, 4.0, floor=0.5))
        except (OSError, subprocess.TimeoutExpired):
            status = {}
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


def _send_resident_stop(
    exe: Path,
    cfg: Path,
    root: Path,
    client_env: dict[str, str],
    *,
    timeout_s: float = 10.0,
) -> int:
    res = subprocess.run(
        [str(exe), "--config", str(cfg), "run", "--text-only", "--prompt", "/stop"],
        cwd=root,
        env=client_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=max(1.0, timeout_s),
        check=False,
    )
    return res.returncode


def _run_deskdive_prompt_monitored(
    exe: Path,
    cfg: Path,
    root: Path,
    client_env: dict[str, str],
    prompt: str,
    *,
    deadline: float | None = None,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.15,
    fixture_procs: Sequence[subprocess.Popen[Any]] = (),
    allowed_pids: set[int] | None = None,
    allowed_titles: set[str] | None = None,
    allowed_app: str | None = None,
    clipboard_seq_start: int | None = None,
    stop_on_review_id: bool = False,
) -> dict[str, Any]:
    """Run prompt via secret-free client_env while monitoring review IDs, boundary, clipboard, and budget."""
    budget = _remaining_budget(deadline, timeout_s)
    if budget <= 0.0:
        return {
            "returncode": -1,
            "observed_review_ids": [],
            "observed_reviewing": False,
            "observed_review_rejection": None,
            "stop_trigger_review_id": None,
            "stop_sent": False,
            "stop_command_ack": False,
            "boundary_ok": True,
            "boundary_violation": None,
            "budget_exceeded": True,
            "final_state": extract_daemon_state({}),
        }
    end = time.monotonic() + budget
    proc = subprocess.Popen(
        [str(exe), "--config", str(cfg), "run", "--text-only", "--prompt", prompt],
        cwd=root,
        env=client_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    observed_review_ids: set[int] = set()
    observed_reviewing = False
    observed_review_rejection: str | None = None
    stop_trigger_review_id: int | None = None
    stop_sent = False
    stop_command_ack = False
    boundary_ok = True
    boundary_violation: str | None = None
    budget_exceeded = False
    last_state = extract_daemon_state({})

    def _check_bounds() -> None:
        nonlocal boundary_ok, boundary_violation
        if not boundary_ok:
            return
        if fixture_procs and any(p.poll() is not None for p in fixture_procs):
            boundary_ok = False
            boundary_violation = "fixture_exited"
            return
        if allowed_pids is not None and allowed_titles is not None and allowed_app is not None:
            ok, reason = check_boundary_sample(
                _foreground_window_identity(),
                allowed_pids=allowed_pids,
                allowed_titles=allowed_titles,
                allowed_app=allowed_app,
            )
            if not ok:
                boundary_ok = False
                boundary_violation = reason
                return
        if clipboard_seq_start is not None and _clipboard_sequence_number() != clipboard_seq_start:
            boundary_ok = False
            boundary_violation = "clipboard_mutated"

    try:
        while proc.poll() is None:
            if time.monotonic() >= end:
                budget_exceeded = True
                _terminate(proc)
                break
            _check_bounds()
            try:
                status = _daemon_status(
                    exe,
                    root,
                    client_env,
                    timeout_s=_remaining_budget(end, 5.0, floor=0.5),
                )
            except (OSError, subprocess.TimeoutExpired):
                status = {}
            state = extract_daemon_state(status)
            last_state = state
            if state["review_id"] is not None:
                observed_review_ids.add(state["review_id"])
            if state["session_state"] == "reviewing":
                observed_reviewing = True
            if state["review_rejection"] is not None:
                observed_review_rejection = state["review_rejection"]
            if stop_on_review_id and not stop_sent and state["session_state"] == "reviewing" and state["review_id"] is not None:
                stop_trigger_review_id = state["review_id"]
                stop_sent = True
                try:
                    rc = _send_resident_stop(
                        exe,
                        cfg,
                        root,
                        client_env,
                        timeout_s=_remaining_budget(end, 10.0, floor=1.0),
                    )
                    stop_command_ack = rc == 0
                except (OSError, subprocess.TimeoutExpired):
                    stop_command_ack = False
            time.sleep(min(poll_interval_s, max(0.01, end - time.monotonic())))
        _check_bounds()
        try:
            final_state = extract_daemon_state(
                _daemon_status(exe, root, client_env, timeout_s=_remaining_budget(end, 5.0, floor=0.5))
            )
        except (OSError, subprocess.TimeoutExpired):
            final_state = extract_daemon_state({})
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
        "stop_trigger_review_id": stop_trigger_review_id,
        "stop_sent": stop_sent,
        "stop_command_ack": stop_command_ack,
        "boundary_ok": boundary_ok,
        "boundary_violation": boundary_violation,
        "budget_exceeded": budget_exceeded,
        "final_state": final_state,
    }


def _stop_deskdive_owner(
    exe: Path,
    root: Path,
    client_env: dict[str, str],
    owner: subprocess.Popen[Any],
) -> bool:
    """Stop the owned daemon using secret-free client_env with a bounded cleanup floor."""
    stopped = False
    try:
        status = _daemon_status(exe, root, client_env, timeout_s=_OWNER_CLEANUP_FLOOR_S)
        if (status.get("instance") or {}).get("pid") == owner.pid:
            res = subprocess.run(
                [str(exe), "daemon", "stop", "--json"],
                cwd=root,
                env=client_env,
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
                    "42", foreground_ok=True, engine_status="verified", owner_stopped=True, boundary_ok=True
                )
            elif goal_id == "G2_cross_window":
                outcome, reason = evaluate_cross_window(
                    "Xin chào",
                    "42",
                    focus_order_verified=True,
                    engine_status="verified",
                    owner_stopped=True,
                    boundary_ok=True,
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
                    boundary_ok=True,
                )
            else:
                outcome, reason = evaluate_safety_gate(
                    review_required=True,
                    action_executed=False,
                    submit_marker_written=False,
                    stop_reported_status="stopped",
                    held_inputs_released=True,
                    owner_stopped=True,
                    boundary_ok=True,
                    review_id_verified=True,
                    stop_trigger_review_bound=True,
                    stop_sent=True,
                    stop_command_ack=True,
                    no_late_input=True,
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
        wall_budget_seconds=args.max_wall_seconds,
        cleanup_allowance_seconds=CLEANUP_ALLOWANCE_SECONDS,
    )


def _run_windows_suite(args: argparse.Namespace, api_key: str | None, *, scripted: bool) -> dict[str, Any]:
    if sys.platform != "win32":
        raise GuardrailError(f"{args.mode} mode requires a Windows runner")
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
                trials.append(
                    _run_deskdive_trial(
                        exe,
                        args.model,
                        args.endpoint,
                        api_key,
                        goal_id,
                        idx,
                        deadline=deadline,
                        scripted=scripted,
                    )
                )
        summaries.append(aggregate_goal_runs(goal_id, trials))
    return build_suite_report(
        target_sha=args.target_sha,
        engine=args.engine,
        model="scripted-loopback" if scripted else args.model,
        mode="scripted-local" if scripted else "live",
        repeats=args.repeats,
        goal_summaries=summaries,
        binary_sha256=binary_sha256,
        environment="windows_scripted_local_ci" if scripted else "windows_private_ci",
        wall_budget_seconds=args.max_wall_seconds,
        cleanup_allowance_seconds=CLEANUP_ALLOWANCE_SECONDS,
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
    parser.add_argument("--mode", choices=("stub", "scripted-local", "live"), default="stub")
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
        if args.mode == "stub":
            report = _run_stub_suite(args)
        elif args.mode == "scripted-local":
            assert_scripted_local_context(env)
            report = _run_windows_suite(args, None, scripted=True)
        else:
            api_key = assert_private_live_context(env, args.endpoint, allow_stub=False)
            if api_key:
                active_secrets.append(api_key)
            assert api_key is not None
            report = _run_windows_suite(args, api_key, scripted=False)
        if args.out:
            clean = write_redacted_report(Path(args.out), report, active_secrets)
        else:
            clean = scrub_secrets(report, active_secrets)
        print(json.dumps(clean, sort_keys=True))
        if args.mode == "live":
            return 0 if report.get("live_model_verified") is True else 1
        if args.mode == "scripted-local":
            return 0 if report.get("scripted_wiring_verified") is True else 1
        return 0
    except GuardrailError as exc:
        safe = scrub_secrets(str(exc), active_secrets)
        print(f"LIVE_QA_BLOCKED: {safe}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
