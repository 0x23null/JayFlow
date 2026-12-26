"""Native Unicode typing + Enter verification against a disposable WinForms field.

Never targets user apps. Action scope is the unique synthetic fixture and normal
attended policy. Each step requires fresh engine observation and exact native
foreground + fixture-focus evidence, then independently read native field state.
No model, no credentials, no approval bypass or raw screen logging.
"""
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import time

from action_windows import deskdive_status, native_title_seen
from focus_windows import active_title_matches, contains_marker
from probe_windows import FORM, TITLE, LABEL, Rpc, fetch, isolated_env


def read_file(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None


def fixture_script(title, label, focus, text, submit):
    def escaped(path):
        return str(path).replace("'", "''")
    return (FORM.replace(TITLE,title).replace(LABEL,label)
            .replace("$box.Text = 'synthetic fixture only'", "$box.Text = ''")
            .replace("$form.Add_Shown({$form.Activate(); $box.Focus()})", f"""
$focusPath = '{escaped(focus)}'
$textPath = '{escaped(text)}'
$submitPath = '{escaped(submit)}'
$utf8 = [System.Text.UTF8Encoding]::new($false)
$box.Multiline = $true
$box.AcceptsReturn = $true
$box.Add_GotFocus({{[IO.File]::WriteAllText($focusPath,'focused',$utf8)}})
$box.Add_LostFocus({{[IO.File]::WriteAllText($focusPath,'lost',$utf8)}})
$box.Add_TextChanged({{[IO.File]::WriteAllText($textPath,$box.Text,$utf8)}})
$box.Add_KeyDown({{param($sender,$eventArgs)
    if ($eventArgs.KeyCode -eq [Windows.Forms.Keys]::Enter) {{
        [IO.File]::WriteAllText($submitPath,$box.Text,$utf8)
        $eventArgs.SuppressKeyPress = $true
    }}
}})
$form.Add_Shown({{$form.Activate(); $box.Focus(); [IO.File]::WriteAllText($textPath,$box.Text,$utf8)}})
"""))


def test(candidate, root):
    nonce = secrets.token_hex(6)
    title = f"JayFlow Native Input {nonce}"
    label = f"JayFlow Plain Text Field {nonce}"
    focus, content, submit = (root / name for name in ("focus.txt","content.txt","submit.txt"))
    script = root / "input-fixture.ps1"
    script.write_text(fixture_script(title,label,focus,content,submit),encoding="utf-8")
    report = {"candidate":candidate,"scope":"synthetic_native_text_and_enter","real_model_test":"NOT_RUN","steps":[]}
    exe = fetch(candidate, root)
    env = isolated_env(root)
    config = root / "probe.toml"
    config.write_text('version = 1\n[control]\nexecution_mode = "standard"\n[routing]\nbrain = "disabled"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n',encoding="utf-8")
    args = [str(exe),"--config",str(config),"mcp","--headless","--review-policy","standard"]
    rpc = None
    form = None
    try:
        form = subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(16):
            if native_title_seen(title) and active_title_matches(title) and read_file(focus)=="focused" and read_file(content)=="":
                break
            time.sleep(.5)
        else:
            raise RuntimeError("fixture focus unavailable")
        rpc = Rpc(args,env,root)
        rpc.call("initialize",{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"jayflow-eval","version":"1"}})
        rpc.notify("notifications/initialized")

        def scoped_observation():
            if not active_title_matches(title) or read_file(focus)!="focused":
                return False
            semantics = rpc.call("tools/call",{"name":"desktop_observe","arguments":{"include_image":False}},timeout=20)
            if not contains_marker(semantics,label):
                return False
            full = rpc.call("tools/call",{"name":"desktop_observe","arguments":{"include_image":True}},timeout=20)
            if not contains_marker(full,title):
                return False
            return active_title_matches(title) and read_file(focus)=="focused"

        value = f"Xin chào {nonce}"
        expected = value + " - 42"
        actions = [({"text":value},content,value),
                   ({"text":" - 42"},content,expected),
                   ({"key":{"chord":["Return"]}},submit,expected)]
        for n,(action,marker,want) in enumerate(actions,1):
            entry={"step":n,"scope_verified":False,"request_ack":False,"field_readback":False,"focus_after":False}
            report["steps"].append(entry)
            entry["scope_verified"] = scoped_observation()
            if not entry["scope_verified"]:
                entry["blocked"]="fixture scope not verified"
                break
            res=rpc.call("tools/call",{"name":"desktop_act","arguments":{"request_id":str(n),"action":action}},timeout=25)
            status=deskdive_status(res)
            entry["engine_status"]=status
            entry["request_ack"]=not res.get("isError",False) and status in {"executed","verified","applied_unverified"}
            metadata=res.get("structuredContent",{})
            if isinstance(metadata,dict):
                code=metadata.get("code")
                # Report only known protocol tokens, not arbitrary engine/app text.
                allowed={"confirmation_unavailable","input_unavailable","policy_denied","policy_unavailable","stale_target","entry_evidence_required","protected_entry","preflight_unavailable","observation_expired","stale_context"}
                entry["engine_code"]=code if code in allowed else "not_reported"
                entry["review_required"]=metadata.get("review_required") is True or status=="reviewing"
                if isinstance(metadata.get("executed"),bool): entry["engine_declared_executed"]=metadata["executed"]
            if not entry["request_ack"]:
                # Observe final fixture state, but never retry/continue on refusal.
                entry["field_readback"]=read_file(marker)==want
                entry["focus_after"]=active_title_matches(title) and read_file(focus)=="focused"
                entry["blocked"]="action refused or needs review"
                break
            for _ in range(12):
                entry["field_readback"]=read_file(marker)==want
                entry["focus_after"]=active_title_matches(title) and read_file(focus)=="focused"
                if not entry["focus_after"] or entry["field_readback"]:
                    break
                time.sleep(.25)
            if not (entry["field_readback"] and entry["focus_after"]):
                entry["blocked"]="field state or target not verified"
                break
        report["stop_ack"]=not rpc.call("tools/call",{"name":"session_stop","arguments":{}}).get("isError",False)
    except (RuntimeError,OSError,TimeoutError,ValueError,KeyError,TypeError) as exc:
        report["blocked_reason"]=type(exc).__name__
    finally:
        if rpc: rpc.close()
        try:
            subprocess.run([str(exe),"--config",str(config),"daemon","stop"],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
        except (OSError,subprocess.TimeoutExpired):
            pass
        if form and form.poll() is None:
            form.terminate()
            form.wait(timeout=10)
    ok=len(report["steps"])==3 and all(s["scope_verified"] and s["request_ack"] and s["field_readback"] and s["focus_after"] for s in report["steps"])
    report["native_input"]="VERIFIED_THREE_STEPS" if ok else "BLOCKED_OR_FAIL"
    print(json.dumps(report,sort_keys=True))
    return ok


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_ENGINE_EVAL")!="1":
        raise SystemExit("Refusing outside explicitly designated Windows CI fixture.")
    candidate=sys.argv[1]
    if candidate != "deskdive": raise SystemExit("Only DeskDive exposes the scoped text action in this MCP comparison.")
    with tempfile.TemporaryDirectory(prefix="jayflow-input-eval-",ignore_cleanup_errors=True) as d:
        if not test(candidate,pathlib.Path(d)): raise SystemExit(2)
