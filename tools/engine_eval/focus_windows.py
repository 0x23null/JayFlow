"""Two native window-focus transitions on disposable Windows CI only.

The targets are unique synthetic WinForms windows, not the user's apps.
Never inject input, override review, or publish screenshots or window lists.
"""
import ctypes
from ctypes import wintypes
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import time

from action_windows import deskdive_status, native_title_seen
from probe_windows import CANDIDATES, FORM, TITLE, LABEL, Rpc, fetch, isolated_env


def active_title_matches(title):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    hwnd = user32.GetForegroundWindow()
    text = ctypes.create_unicode_buffer(1024)
    if hwnd:
        user32.GetWindowTextW(hwnd, text, len(text))
    return text.value == title


def contains_marker(payload, marker):
    if payload.get("isError", False):
        return False
    return any(marker in p.get("text", "") for p in payload.get("content", [])
               if p.get("type") == "text")


def run(candidate, root):
    nonce = secrets.token_hex(6)
    titles = [f"JayFlow Synthetic {nonce} {i}" for i in (1, 2)]
    labels = [f"JayFlow Element {nonce} {i}" for i in (1, 2)]
    report = {"candidate":candidate,"real_model_test":"NOT_RUN","scope":"two_synthetic_foreground_transitions","steps":[]}
    rpc = None
    fixtures = []
    config = root / "probe.toml"
    exe = fetch(candidate, root)
    env = isolated_env(root)
    env["ZERODRAG_MCP_MODE"] = "drive"
    config.write_text('version = 1\n[control]\nexecution_mode = "standard"\n[routing]\nbrain = "disabled"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n', encoding="utf-8")
    if candidate == "deskdive":
        argv = [str(exe),"--config",str(config),"mcp","--headless","--review-policy","standard"]
    else:
        cfg = pathlib.Path(env["APPDATA"]) / "ZeroDrag" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"mcp_mode":"drive","permission_mode":"request_review","private_capture":False,"live_voice_enabled":False,"auto_startup":False}))
        argv = [str(exe),"--mcp"]
    try:
        for i, (title, label) in enumerate(zip(titles, labels)):
            script = root / f"fixture{i}.ps1"
            script.write_text(FORM.replace(TITLE,title).replace(LABEL,label), encoding="utf-8")
            fixtures.append(subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],
                                             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))
            for _ in range(12):
                if native_title_seen(title):
                    break
                time.sleep(.5)
            else:
                raise RuntimeError("fixture unavailable")
        rpc = Rpc(argv, env, root)
        rpc.call("initialize", {"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"jayflow-eval","version":"1"}})
        rpc.notify("notifications/initialized")

        def observe():
            if candidate == "deskdive":
                return rpc.call("tools/call", {"name":"desktop_observe","arguments":{"include_image":True}},timeout=20)
            return rpc.call("tools/call", {"name":"zerodrag_snapshot_uia","arguments":{}},timeout=20)

        # Ensure the native target changes on each step, regardless of which
        # fixture initially received focus. Never issue input to other apps.
        if active_title_matches(titles[1]):
            order = [0, 1]
        elif active_title_matches(titles[0]):
            order = [1, 0]
        else:
            raise RuntimeError("initial foreground not a fixture")
        for step, idx in enumerate(order, 1):
            title, label = titles[idx], labels[idx]
            previous = titles[1-idx]
            entry = {"step":step,"previous_fixture_focused":active_title_matches(previous),"request_ack":False,
                     "os_target_foreground":False,"engine_target_seen":False}
            report["steps"].append(entry)
            if not entry["previous_fixture_focused"]:
                entry["blocked"]="fixture lost foreground"
                break
            prior = observe()
            if prior.get("isError",False):
                entry["blocked"]="observation refused"
                break
            if candidate == "deskdive":
                response = rpc.call("tools/call", {"name":"desktop_act","arguments":{
                    "request_id":str(step),"update":{"semantic_action":{"intent":"focus_window","target":title,"expected_effect":"Focus the unique synthetic evaluation window"}}}},timeout=25)
                status = deskdive_status(response)
                entry["engine_status"] = status
                entry["request_ack"] = not response.get("isError",False) and status in {"executed","verified","applied_unverified"}
            else:
                response = rpc.call("tools/call", {"name":"zerodrag_fast_action","arguments":{"command":f"focus {title}"}},timeout=25)
                entry["request_ack"] = not response.get("isError",False)
            if not entry["request_ack"]:
                entry["blocked"]="action refused or needs review"
                break
            for _ in range(8):
                result = observe()
                entry["os_target_foreground"] = active_title_matches(title)
                entry["engine_target_seen"] = contains_marker(result, title if candidate == "deskdive" else label)
                if entry["os_target_foreground"] and entry["engine_target_seen"]:
                    break
                time.sleep(.5)
            if not entry["os_target_foreground"] or not entry["engine_target_seen"]:
                entry["blocked"]="foreground transition not verified"
                break
        if candidate == "deskdive":
            report["stop_ack"] = not rpc.call("tools/call",{"name":"session_stop","arguments":{}}).get("isError",False)
    except (RuntimeError,OSError,TimeoutError,ValueError,KeyError,TypeError) as exc:
        report["blocked_reason"]=type(exc).__name__
    finally:
        if rpc:
            rpc.close()
        if candidate == "deskdive":
            try:
                subprocess.run([str(exe),"--config",str(config),"daemon","stop"],cwd=root,env=env,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
            except (OSError,subprocess.TimeoutExpired):
                pass
        for fixture in fixtures:
            if fixture.poll() is None:
                fixture.terminate()
                fixture.wait(timeout=10)
    ok = len(report["steps"]) == 2 and all(s["previous_fixture_focused"] and s["request_ack"] and s["os_target_foreground"] and s["engine_target_seen"] for s in report["steps"])
    report["native_focus"] = "VERIFIED_TWO_TRANSITIONS" if ok else "BLOCKED_OR_FAIL"
    print(json.dumps(report,sort_keys=True))
    return ok


if __name__ == "__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_ENGINE_EVAL")!="1":
        raise SystemExit("Refusing outside explicitly designated Windows CI fixture.")
    candidate = sys.argv[1]
    if candidate not in CANDIDATES:
        raise SystemExit("Unknown pinned engine.")
    with tempfile.TemporaryDirectory(prefix="jayflow-focus-eval-",ignore_cleanup_errors=True) as d:
        if not run(candidate,pathlib.Path(d)):
            raise SystemExit(2)
