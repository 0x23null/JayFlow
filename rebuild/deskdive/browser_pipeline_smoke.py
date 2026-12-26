"""Real Windows browser navigation via a scripted Gemini native intent.

Only a loopback URL with a generated nonce, no external website or real key.
Success needs the actual HTTP request AND visible browser title containing the
nonce on an independently verified browser process, plus clean owned Stop.
A registered browser but failed navigation is a failure, not a stub success.
"""
import ctypes
from ctypes import wintypes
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
import winreg

from desktop_smoke import local_env, terminate
from model_pipeline_smoke import active_title, daemon_status


def browser_registered():
    for hive,path in (
        (winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"),
        (winreg.HKEY_CLASSES_ROOT,r"http\shell\open\command"),
    ):
        try:
            with winreg.OpenKey(hive,path) as k:
                value=winreg.QueryValueEx(k,"ProgId" if hive==winreg.HKEY_CURRENT_USER else "")[0]
                if isinstance(value,str) and value.strip():return True
        except OSError:pass
    return False


def visible_browser(nonce):
    u=ctypes.WinDLL("user32",use_last_error=True)
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    u.GetForegroundWindow.restype=wintypes.HWND
    u.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    k.OpenProcess.restype=wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    k.QueryFullProcessImageNameW.restype=wintypes.BOOL
    k.CloseHandle.argtypes=[wintypes.HANDLE]
    hwnd=u.GetForegroundWindow()
    title=ctypes.create_unicode_buffer(512)
    if not hwnd:return False
    u.GetWindowTextW(hwnd,title,len(title))
    if not title.value.startswith("JayFlow Local Page "+nonce):return False
    pid=wintypes.DWORD()
    if not u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid)):return False
    proc=k.OpenProcess(0x1000,False,pid)
    if not proc:return False
    try:
        path=ctypes.create_unicode_buffer(32768);length=wintypes.DWORD(len(path))
        if not k.QueryFullProcessImageNameW(proc,0,path,ctypes.byref(length)):return False
        return Path(path.value).name.lower() in {"msedge.exe","chrome.exe","firefox.exe","iexplore.exe","brave.exe","opera.exe","vivaldi.exe"}
    finally:
        k.CloseHandle(proc)


def run(exe,root):
    report={"scope":"actual_windows_browser_loopback_with_scripted_native_intent",
            "real_model_test":"NOT_RUN","browser_registered":browser_registered(),
            "fixture_ready":False,"owner_verified":False,"owner_stopped":False,
            "page_requested":False,"browser_title_verified":False,"prompt_completed":False}
    env=local_env(root)
    nonce=secrets.token_hex(8);title="JayFlow Browser Fixture "+nonce
    route="/test/"+nonce
    release_topmost=root/"release-topmost"; released=root/"released-topmost"
    got_page=threading.Event()
    owner=fixture=server=None;stage=0;target=None
    lock=threading.Lock()
    fixture_err=root/"fixture-stderr.txt"

    def fixture_active():
        if fixture is None or fixture.poll() is not None or not active_title(title):return False
        u=ctypes.WinDLL("user32",use_last_error=True)
        u.GetForegroundWindow.restype=wintypes.HWND
        u.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
        pid=wintypes.DWORD()
        hwnd=u.GetForegroundWindow()
        return bool(hwnd and u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid)) and pid.value==fixture.pid)

    class Local(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            if self.path!=route:
                self.send_error(404);return
            # Do not mistake a probe or model-client call for a browser page.
            ua=self.headers.get("User-Agent","")
            if not any(s in ua for s in ("Chrome/","Firefox/","Edg/","MSIE","Trident/","Opera/")):
                self.send_error(400);return
            data=("<!doctype html><title>JayFlow Local Page "+nonce+"</title><h1>JayFlow navigation fixture</h1>").encode()
            self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(data)))
            self.end_headers();self.wfile.write(data)
            got_page.set()
        def do_POST(self):
            nonlocal stage
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size));messages=body.get("contents",[])
                tools=[d for t in body.get("tools",[]) for d in t.get("functionDeclarations",[])]
                decl=next((d for d in tools if d.get("name")=="semantic_action"),{})
                intents=decl.get("parameters",{}).get("properties",{}).get("intent",{}).get("enum",[])
                if nonce not in json.dumps(messages) or "open_url" not in intents:
                    self.send_error(400);return
                with lock:
                    if stage==0 and fixture_active():
                        # The dedicated fixture starts topmost to establish
                        # Windows foreground; release topmost before dispatch
                        # (not while the browser is loading). Require its own
                        # acknowledgement and recheck foreground.
                        release_topmost.touch()
                        for _ in range(20):
                            if released.exists():break
                            time.sleep(.1)
                        report["fixture_released_topmost"]=released.exists() and fixture_active()
                        if not report["fixture_released_topmost"]:
                            self.send_error(409);return
                        stage=1
                        part={"functionCall":{"id":"browser-open","name":"semantic_action","args":{
                            "intent":"open_url","target":target,"expected_effect":"Open the requested local test webpage"}}}
                    elif stage==1:
                        status=None
                        for msg in messages:
                            for p in msg.get("parts",[]):
                                fr=p.get("functionResponse",{})
                                if fr.get("id")=="browser-open":
                                    status=fr.get("response",{}).get("result",{}).get("status")
                        report["engine_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                        if status not in {"verified","executed","applied_unverified"}:
                            self.send_error(409);return
                        # A native dispatch receipt alone is not page success.
                        deadline=time.monotonic()+18
                        while time.monotonic()<deadline:
                            report["page_requested"]=got_page.is_set()
                            report["browser_title_verified"]=visible_browser(nonce)
                            if report["page_requested"] and report["browser_title_verified"]:break
                            time.sleep(.25)
                        if not (report["page_requested"] and report["browser_title_verified"]):
                            self.send_error(409);return
                        stage=2;part={"text":"The local test webpage is open."}
                    else:
                        self.send_error(409);return
                    data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            except (OSError,ValueError,TypeError,AttributeError,KeyError):
                self.send_error(400)
    try:
        if not report["browser_registered"]:
            report["blocked_reason"]="no_registered_http_handler";return True
        ps=root/"fixture.ps1"
        escape=lambda p:str(p).replace("'","''")
        ps.write_text(f"""Add-Type -AssemblyName System.Windows.Forms
$form=New-Object Windows.Forms.Form
$form.Text='{title}'
$form.TopMost=$true
$timer=New-Object Windows.Forms.Timer
$timer.Interval=100
$timer.Add_Tick({{
 if(Test-Path -LiteralPath '{escape(release_topmost)}'){{
  $form.TopMost=$false
  $timer.Stop()
  [IO.File]::WriteAllText('{escape(released)}','released')
 }}
}})
$form.Add_Shown({{$form.Activate();$timer.Start()}})
[void]$form.ShowDialog()
$timer.Dispose()
""",encoding="utf-8")
        # Match the already verified synthetic WinForms fixture launch:
        # the disposable public runner has no provider key. PowerShell needs
        # its normal Windows/CLR module paths. Engine gets the isolated env.
        with fixture_err.open("wb") as err:
            fixture=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(ps)],cwd=root,
                                      stdout=subprocess.DEVNULL,stderr=err)
        for _ in range(30):
            if fixture_active():report["fixture_ready"]=True;break
            if fixture.poll() is not None:break
            time.sleep(.5)
        if not report["fixture_ready"]:
            report["blocked_reason"]="fixture_foreground_unavailable"
            report["fixture_process_alive"]=fixture.poll() is None
            report["fixture_exit_code"]=fixture.poll()
            if fixture_err.exists():
                diagnostic=fixture_err.read_text(encoding="utf-8",errors="replace")[:8192].lower()
                report["fixture_error_categories"]=[k for k in ("parsererror","cannot","exception","assembly","access denied","not recognized","type","parameter","method","error") if k in diagnostic]
            return False
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Local)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        endpoint=f"http://127.0.0.1:{server.server_address[1]}"
        target=endpoint+route
        cfg=root/"stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "gemini-http"\nendpoint = "{endpoint}/v1beta"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                status=daemon_status(exe,root,env);sup=(status.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(status.get("instance") or {}).get("pid")==owner.pid and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")=="standard"
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        if not report["owner_verified"] or not fixture_active():
            report["blocked_reason"]="owner_or_foreground_unavailable"
            return False
        result=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only",
                               "--prompt",f"Hãy mở trang kiểm thử tại {target}. Fixture {nonce}."],
                              cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90)
        report["cli_exit_code"]=result.returncode
        report["page_requested"]=got_page.is_set()
        report["browser_title_verified"]=visible_browser(nonce)
        report["prompt_completed"]=result.returncode==0 and stage==2
        status=daemon_status(exe,root,env)
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        return all(report[k] for k in ("page_requested","browser_title_verified","prompt_completed","owner_stopped"))
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__
        return False
    finally:
        terminate(owner);terminate(fixture)
        if server:server.shutdown();server.server_close()
        # The browser may use an existing process; never kill/close it by name.
        # The disposable hosted runner itself is discarded after this last test.
        report["browser_pipeline"]=("BLOCKED" if not report["fixture_ready"] else
            "VERIFIED_WITH_SCRIPTED_STUB" if all(report[k] for k in ("page_requested","browser_title_verified","prompt_completed","owner_stopped")) else "FAIL")
        print(json.dumps(report,sort_keys=True))


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-browser-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder)):raise SystemExit(2)
