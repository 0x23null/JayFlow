"""Actual Windows model-transport/action pipeline with a local scripted model.

A synthetic WinForms textbox is the sole document, a loopback server supplies
exactly two harmless text calls following a natural-language test prompt. This
is a model STUB, not AI quality/real-provider acceptance. No keys, external
services, arbitrary actions, raw screenshots, review overrides or user PC.
"""
import ctypes
from ctypes import wintypes
import http.server
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from desktop_smoke import local_env, terminate


def active_title(title):
    api=ctypes.WinDLL("user32",use_last_error=True)
    api.GetForegroundWindow.restype=wintypes.HWND
    api.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    hwnd=api.GetForegroundWindow()
    buf=ctypes.create_unicode_buffer(256)
    if hwnd: api.GetWindowTextW(hwnd,buf,len(buf))
    return buf.value==title


def read_text(path):
    try: return path.read_text(encoding="utf-8-sig")
    except (OSError,UnicodeError): return None


def daemon_status(exe,root,env):
    result=subprocess.run([str(exe),"daemon","status","--json"],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,encoding="utf-8",errors="replace")
    return json.loads(result.stdout).get("status",{}) if result.returncode==0 else {}


def run(exe,root):
    env=local_env(root)
    nonce=secrets.token_hex(8)
    title=f"JayFlow Pipeline Fixture {nonce}"
    field=root/"field.txt"; focus=root/"focus.txt"; fixture=root/"fixture.ps1"
    path=lambda p:str(p).replace("'","''")
    fixture.write_text(f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form=New-Object Windows.Forms.Form
$form.Text='{title}'
$form.Size=New-Object Drawing.Size(650,280)
$form.TopMost=$true
$form.StartPosition='CenterScreen'
$box=New-Object Windows.Forms.TextBox
$box.AccessibleName='JayFlow Pipeline Plain Text Field'
$box.Location=New-Object Drawing.Point(30,76)
$box.Width=500
$form.Controls.Add($box)
$utf8=[System.Text.UTF8Encoding]::new($false)
$focusPath='{path(focus)}';$fieldPath='{path(field)}'
$box.Add_GotFocus({{[IO.File]::WriteAllText($focusPath,'focused',$utf8)}})
$box.Add_LostFocus({{[IO.File]::WriteAllText($focusPath,'lost',$utf8)}})
$box.Add_TextChanged({{[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8)}})
$form.Add_Shown({{$form.Activate();$box.Focus();[IO.File]::WriteAllText($fieldPath,$box.Text,$utf8)}})
[void]$form.ShowDialog()
""",encoding="utf-8")
    report={"scope":"scripted_loopback_model_to_native_editor","real_model_test":"NOT_RUN","fixture_ready":False,"owner_verified":False,"prompt_reached_provider":False,"first_tool_report_verified":False,"second_tool_report_verified":False,"first_field_exact":False,"final_field_exact":False,"prompt_completed":False,"owner_stopped":False}
    lock=threading.Lock()
    stage=0
    form=None; owner=None; server=None
    greeting="Xin chào"; final=greeting+" 42"

    def accepted(messages,ident):
        for msg in messages:
            if msg.get("role")=="tool" and msg.get("tool_call_id")==ident:
                content=msg.get("content","")
                try:
                    value=json.loads(content) if isinstance(content,str) else content
                except ValueError:
                    return False
                return isinstance(value,dict) and value.get("status")=="verified"
        return False

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_): pass
        def do_POST(self):
            nonlocal stage
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1/chat/completions" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size))
                messages=body.get("messages",[])
                tools=[x.get("function",{}).get("name") for x in body.get("tools",[])]
                with lock:
                    # Check the unique synthetic prompt and expected offered capability.
                    # Never log the request body (which contains fixture screenshots).
                    if not nonce in json.dumps(messages) or "text" not in tools:
                        self.send_error(400);return
                    report["prompt_reached_provider"]=True
                    if stage==0 and active_title(title) and read_text(focus)=="focused" and read_text(field)=="":
                        delta={"tool_calls":[{"index":0,"id":"fixture-text-one","type":"function","function":{"name":"text","arguments":json.dumps({"text":greeting})}}]}
                        reason="tool_calls";stage=1
                    elif stage==1 and accepted(messages,"fixture-text-one"):
                        report["first_tool_report_verified"]=True
                        report["first_field_exact"]=read_text(field)==greeting
                        if not report["first_field_exact"] or not active_title(title) or read_text(focus)!="focused":
                            self.send_error(409);return
                        delta={"tool_calls":[{"index":0,"id":"fixture-text-two","type":"function","function":{"name":"text","arguments":json.dumps({"text":" 42"})}}]}
                        reason="tool_calls";stage=2
                    elif stage==2 and accepted(messages,"fixture-text-two"):
                        report["second_tool_report_verified"]=True
                        report["final_field_exact"]=read_text(field)==final
                        delta={"content":"Synthetic fixture complete."};reason="stop";stage=3
                    else:
                        # No retry of failed or unexpected actions, no extra input.
                        delta={"content":"Synthetic fixture stopped without verified progress."};reason="stop"
                    chunks=[{"choices":[{"index":0,"delta":delta,"finish_reason":None}]},{"choices":[{"index":0,"delta":{},"finish_reason":reason}]}]
                    wire=("".join("data: "+json.dumps(c)+"\n\n" for c in chunks)+"data: [DONE]\n\n").encode()
                self.send_response(200);self.send_header("Content-Type","text/event-stream");self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
            except (ValueError,OSError,TypeError,KeyError):
                self.send_error(400)

    try:
        form=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(fixture)],cwd=root,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(30):
            if active_title(title) and read_text(focus)=="focused" and read_text(field)=="":
                report["fixture_ready"]=True;break
            time.sleep(.5)
        report["fixture_process_alive"]=form.poll() is None
        report["fixture_foreground"]=active_title(title)
        report["fixture_focus_marker"]=read_text(focus)=="focused"
        report["fixture_initial_empty"]=read_text(field)==""
        if not report["fixture_ready"]: raise RuntimeError("fixture unavailable")
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        port=server.server_address[1]
        cfg=root/"stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "openai-compat"\nendpoint = "http://127.0.0.1:{port}/v1"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None: break
            try:
                status=daemon_status(exe,root,env)
                if (status.get("instance") or {}).get("pid")==owner.pid:
                    supervision=(status.get("session") or {}).get("supervision") or {}
                    report["owner_verified"]=supervision.get("hud_visible") is True and (supervision.get("review") or {}).get("review_policy")=="standard"
                    if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired): pass
            time.sleep(.5)
        if not report["owner_verified"] or not active_title(title) or read_text(focus)!="focused":raise RuntimeError("owner or target unavailable")
        prompt=f"Write a short Vietnamese greeting and append the number 42 in the active synthetic editor. Fixture {nonce}."
        completion=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",prompt],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=60,encoding="utf-8",errors="replace")
        report["prompt_completed"]=completion.returncode==0 and stage==3
        report["final_field_exact"]=report["final_field_exact"] and read_text(field)==final
        if (daemon_status(exe,root,env).get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0: report["owner_stopped"]=owner.wait(timeout=10)==0
    except (RuntimeError,OSError,ValueError,subprocess.TimeoutExpired) as e:
        report["blocked_reason"]=type(e).__name__
    finally:
        terminate(owner);terminate(form)
        if server:server.shutdown();server.server_close()
    required=("fixture_ready","owner_verified","prompt_reached_provider","first_tool_report_verified","second_tool_report_verified","first_field_exact","final_field_exact","prompt_completed","owner_stopped")
    ok=all(report[k] for k in required)
    report["model_pipeline"]="VERIFIED_WITH_SCRIPTED_STUB" if ok else "BLOCKED_OR_FAIL"
    print(json.dumps(report,sort_keys=True));return ok

if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1": raise SystemExit("Disposable Windows CI only.")
    exe=pathlib.Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="jayflow-model-stub-",ignore_cleanup_errors=True) as d:
        if not run(exe,pathlib.Path(d)):raise SystemExit(2)
