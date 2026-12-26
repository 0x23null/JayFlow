"""Scripted model -> native focus transitions -> input in two isolated windows.

Tests model transport and fresh native target binding, not planner quality.
Only disposable WinForms fixtures; no real API, physical approval or user data.
"""
import http.server
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time

from desktop_smoke import local_env, terminate
from model_pipeline_smoke import active_title, daemon_status, read_text


def fixture(root, index, title):
    focus = root / f"focus-{index}.txt"
    text = root / f"field-{index}.txt"
    script = root / f"editor-{index}.ps1"
    esc = lambda path: str(path).replace("'", "''")
    script.write_text(f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form=New-Object Windows.Forms.Form
$form.Text='{title}'
$form.Size=New-Object Drawing.Size(650,280)
$form.TopMost=$true
$form.StartPosition='CenterScreen'
$box=New-Object Windows.Forms.TextBox
$box.AccessibleName='Synthetic Editor {index}'
$box.Location=New-Object Drawing.Point(30,76)
$box.Width=500
$form.Controls.Add($box)
$utf8=[System.Text.UTF8Encoding]::new($false)
$focusPath='{esc(focus)}';$fieldPath='{esc(text)}'
$box.Add_GotFocus({{[IO.File]::WriteAllText($focusPath,'focused',$utf8)}})
$box.Add_LostFocus({{[IO.File]::WriteAllText($focusPath,'lost',$utf8)}})
$box.Add_TextChanged({{[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8)}})
$form.Add_Shown({{$form.Activate();$box.Focus();[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8)}})
[void]$form.ShowDialog()
""", encoding="utf-8")
    proc = subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-File", str(script)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return proc, focus, text


def run(exe, root):
    nonce = secrets.token_hex(6)
    titles = [f"JayFlow Cross Window {nonce} A", f"JayFlow Cross Window {nonce} B"]
    expected = ["Xin chào", "42"]
    env = local_env(root)
    report = {"scope": "scripted_model_cross_window_input",
              "real_model_test": "NOT_RUN", "fixture_ready": False,
              "owner_verified": False, "prompt_reached_provider": False,
              "steps": [], "prompt_completed": False, "owner_stopped": False}
    forms = []
    owner = server = None
    lock = threading.Lock()
    stage = 0
    # B starts foreground, so both requested focus actions must change target.
    steps = [("focus", 0), ("type", 0), ("focus", 1), ("type", 1)]

    def focused(i):
        return active_title(titles[i]) and read_text(forms[i][1]) == "focused"

    def accepted(messages, ident):
        for msg in messages:
            if msg.get("role") == "tool" and msg.get("tool_call_id") == ident:
                content = msg.get("content", "")
                data = json.loads(content) if isinstance(content, str) else content
                return isinstance(data, dict) and data.get("status") == "verified"
        return False

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            nonlocal stage
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/v1/chat/completions" or not 0 < size <= 12 * 1024 * 1024:
                    self.send_error(400)
                    return
                body = json.loads(self.rfile.read(size))
                messages = body.get("messages", [])
                names = {x.get("function", {}).get("name") for x in body.get("tools", [])}
                with lock:
                    if nonce not in json.dumps(messages) or not {"text", "semantic_action"} <= names:
                        self.send_error(400)
                        return
                    report["prompt_reached_provider"] = True
                    if stage:
                        kind, i = steps[stage - 1]
                        want = expected[i] if kind == "type" else ""
                        entry = {"step": stage, "kind": kind, "target": "AB"[i],
                                 "receipt_verified": accepted(messages, f"fixture-{stage}"),
                                 "native_foreground": focused(i),
                                 "field_exact": read_text(forms[i][2]) == want}
                        # Verify the other editor is untouched/preserved.
                        other = 1 - i
                        entry["other_field_exact"] = read_text(forms[other][2]) == (expected[0] if i == 1 else "")
                        report["steps"].append(entry)
                        if not all(entry[key] for key in ("receipt_verified", "native_foreground", "field_exact", "other_field_exact")):
                            self.send_error(409)
                            return
                    if stage == len(steps):
                        delta = {"content": "Synthetic cross-window task complete."}
                        reason = "stop"
                        stage += 1
                    else:
                        kind, i = steps[stage]
                        if kind == "focus":
                            if not focused(1-i):
                                self.send_error(409)
                                return
                            name = "semantic_action"
                            args = {"intent": "focus_window", "target": titles[i],
                                    "expected_effect": "Focus only the named synthetic editor"}
                        else:
                            if not focused(i) or read_text(forms[i][2]) != "":
                                self.send_error(409)
                                return
                            name, args = "text", {"text": expected[i]}
                        stage += 1
                        delta = {"tool_calls": [{"index": 0, "id": f"fixture-{stage}",
                                  "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
                        reason = "tool_calls"
                    chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                              {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}]
                    wire = ("".join("data: " + json.dumps(x) + "\n\n" for x in chunks) + "data: [DONE]\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(wire)))
                self.end_headers()
                self.wfile.write(wire)
            except (ValueError, OSError, TypeError, KeyError, IndexError):
                self.send_error(400)

    try:
        for i, title in enumerate(titles):
            forms.append(fixture(root, i, title))
            for _ in range(30):
                if focused(i) and read_text(forms[i][2]) == "":
                    break
                time.sleep(.5)
            else:
                raise RuntimeError("Synthetic editor unavailable")
        report["fixture_ready"] = all(f[0].poll() is None for f in forms) and focused(1)
        if not report["fixture_ready"]:
            raise RuntimeError("Wrong initial target")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cfg = root / "stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "openai-compat"\nendpoint = "http://127.0.0.1:{server.server_address[1]}/v1"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n', encoding="utf-8")
        owner = subprocess.Popen([str(exe), "--config", str(cfg), "daemon", "run"], cwd=root, env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:
                break
            try:
                status = daemon_status(exe, root, env)
                supervision = (status.get("session") or {}).get("supervision") or {}
                report["owner_verified"] = ((status.get("instance") or {}).get("pid") == owner.pid
                                            and supervision.get("hud_visible") is True
                                            and (supervision.get("review") or {}).get("review_policy") == "standard")
                if report["owner_verified"]:
                    break
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
            time.sleep(.5)
        if not report["owner_verified"] or not focused(1):
            raise RuntimeError("Resident or target unavailable")
        prompt = f"Put a Vietnamese greeting in synthetic editor A, and the number 42 in editor B. Fixture {nonce}."
        result = subprocess.run([str(exe), "--config", str(cfg), "run", "--text-only", "--prompt", prompt],
                                cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=90)
        report["prompt_completed"] = result.returncode == 0 and stage == len(steps) + 1
        report["final_fields_exact"] = all(read_text(form[2]) == expected[i] for i, form in enumerate(forms)) and focused(1)
        if (daemon_status(exe, root, env).get("instance") or {}).get("pid") == owner.pid:
            stop = subprocess.run([str(exe), "daemon", "stop", "--json"], cwd=root, env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if stop.returncode == 0:
                report["owner_stopped"] = owner.wait(timeout=10) == 0
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        report["blocked_reason"] = type(exc).__name__
    finally:
        terminate(owner)
        for form, _, _ in forms:
            terminate(form)
        if server:
            server.shutdown()
            server.server_close()
    ok = (all(report.get(key) for key in ("fixture_ready", "owner_verified", "prompt_reached_provider",
                                         "prompt_completed", "final_fields_exact", "owner_stopped"))
          and len(report["steps"]) == len(steps)
          and all(all(entry[key] for key in ("receipt_verified", "native_foreground", "field_exact", "other_field_exact"))
                  for entry in report["steps"]))
    report["cross_window_pipeline"] = "VERIFIED_WITH_SCRIPTED_STUB" if ok else "BLOCKED_OR_FAIL"
    print(json.dumps(report, sort_keys=True))
    return ok


if __name__ == "__main__":
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE") != "1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-cross-window-", ignore_cleanup_errors=True) as d:
        if not run(Path(sys.argv[1]).resolve(strict=True), Path(d)):
            raise SystemExit(2)
