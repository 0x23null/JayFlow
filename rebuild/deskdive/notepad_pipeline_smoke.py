"""Actual Windows Notepad Unicode multi-step input (scripted Gemini wire).

Only a newly created blank temporary document in our own Notepad child.
Read the exact focused native Edit/RichEdit text independently via bounded
WM_GETTEXT. No external key, no screenshot log or user data. Optional save
route edits only the exact pre-created disposable file then independently
reopens it after agent Stop; no approval automation.
Unsupported launch redirection/controls are BLOCKED, not claimed as pass.
"""
import ctypes as c
from ctypes import wintypes as w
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
from model_pipeline_smoke import daemon_status, read_events

PARTS=["Xin chào"," 42"]


class GuiThreadInfo(c.Structure):
    _fields_=[("cbSize",w.DWORD),("flags",w.DWORD),
              ("hwndActive",w.HWND),("hwndFocus",w.HWND),
              ("hwndCapture",w.HWND),("hwndMenuOwner",w.HWND),
              ("hwndMoveSize",w.HWND),("hwndCaret",w.HWND),("rcCaret",w.RECT)]


class ProcessEntry(c.Structure):
    _fields_=[("size",w.DWORD),("usage",w.DWORD),("pid",w.DWORD),
              ("heap",c.c_size_t),("module",w.DWORD),("threads",w.DWORD),
              ("parent",w.DWORD),("priority",w.LONG),("flags",w.DWORD),("name",w.WCHAR*260)]


class NativeProcess:
    """Qualify a redirected Notepad instance by new PID + exact document
    title + installed executable location. Never attach to a prior instance."""
    def __init__(self):
        self.k=c.WinDLL("kernel32",use_last_error=True)
        self.u=c.WinDLL("user32",use_last_error=True)
        k=self.k;u=self.u
        k.CreateToolhelp32Snapshot.argtypes=[w.DWORD,w.DWORD]
        k.CreateToolhelp32Snapshot.restype=w.HANDLE
        k.Process32FirstW.argtypes=[w.HANDLE,c.POINTER(ProcessEntry)]
        k.Process32FirstW.restype=w.BOOL
        k.Process32NextW.argtypes=[w.HANDLE,c.POINTER(ProcessEntry)]
        k.Process32NextW.restype=w.BOOL
        k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
        k.OpenProcess.restype=w.HANDLE
        k.CloseHandle.argtypes=[w.HANDLE]
        k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD)]
        k.QueryFullProcessImageNameW.restype=w.BOOL
        k.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD]
        k.WaitForSingleObject.restype=w.DWORD
        k.TerminateProcess.argtypes=[w.HANDLE,w.UINT]
        k.TerminateProcess.restype=w.BOOL
        u.GetForegroundWindow.restype=w.HWND
        u.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
        u.GetWindowThreadProcessId.argtypes=[w.HWND,c.POINTER(w.DWORD)]

    def snapshot(self):
        k=self.k;s=k.CreateToolhelp32Snapshot(2,0)
        if not s or s==c.c_void_p(-1).value:raise RuntimeError("process_snapshot_unavailable")
        ids=set()
        try:
            entry=ProcessEntry();entry.size=c.sizeof(entry)
            ok=k.Process32FirstW(s,c.byref(entry))
            if not ok:raise RuntimeError("process_snapshot_empty")
            while ok:
                ids.add(entry.pid);ok=k.Process32NextW(s,c.byref(entry))
        finally:k.CloseHandle(s)
        return ids

    def qualify(self,before,nonce):
        hwnd=self.u.GetForegroundWindow()
        if not hwnd:return None,None
        title=c.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd,title,len(title))
        if nonce not in title.value or "notepad" not in title.value.lower():return None,None
        pid=w.DWORD()
        if not self.u.GetWindowThreadProcessId(hwnd,c.byref(pid)) or pid.value in before:return None,None
        k=self.k
        handle=k.OpenProcess(0x101001,False,pid.value)
        if not handle:return None,None
        path=c.create_unicode_buffer(32768);length=w.DWORD(len(path))
        if not k.QueryFullProcessImageNameW(handle,0,path,c.byref(length)):
            k.CloseHandle(handle);return None,None
        normalized=os.path.normcase(os.path.normpath(path.value))
        root=os.environ["SystemRoot"]
        expected={os.path.normcase(os.path.join(root,"System32","notepad.exe")),
                  os.path.normcase(os.path.join(root,"notepad.exe"))}
        program_files=os.environ.get("ProgramFiles",r"C:\Program Files")
        apps_root=os.path.normcase(os.path.join(program_files,"WindowsApps"))
        try:
            relative=Path(normalized).relative_to(apps_root)
            package=relative.parts[0]
            in_official_package=package.startswith("microsoft.windowsnotepad_") and package.endswith("__8wekyb3d8bbwe") and os.path.basename(normalized)=="notepad.exe"
        except (ValueError,IndexError):
            in_official_package=False
        if normalized not in expected and not in_official_package:
            k.CloseHandle(handle);return None,None
        check=w.DWORD()
        if self.u.GetForegroundWindow()!=hwnd or not self.u.GetWindowThreadProcessId(hwnd,c.byref(check)) or check.value!=pid.value:
            k.CloseHandle(handle);return None,None
        return pid.value,handle

    def preflight_facts(self,before,nonce):
        # Diagnostics are bounded booleans only, never actual window titles.
        hwnd=self.u.GetForegroundWindow()
        if not hwnd:return {"foreground_present":False}
        title=c.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd,title,len(title))
        pid=w.DWORD()
        tid=self.u.GetWindowThreadProcessId(hwnd,c.byref(pid))
        handle=self.k.OpenProcess(0x1000,False,pid.value) if tid else None
        app_category="unknown"
        if handle:
            try:
                path=c.create_unicode_buffer(32768);length=w.DWORD(len(path))
                if self.k.QueryFullProcessImageNameW(handle,0,path,c.byref(length)):
                    name=os.path.basename(path.value).lower()
                    app_category=("notepad" if name=="notepad.exe" else "paint" if name=="mspaint.exe"
                                  else "store" if name in {"winstore.app.exe","applicationframehost.exe"} else "other")
            finally:self.k.CloseHandle(handle)
        return {"foreground_present":True,"foreground_new_pid":pid.value not in before if tid else None,
                "foreground_nonce_title":nonce in title.value,"foreground_app_category":app_category}

    def cleanup(self,handle):
        if handle:
            if self.k.WaitForSingleObject(handle,0)!=0:
                self.k.TerminateProcess(handle,1)
                self.k.WaitForSingleObject(handle,5000)
            self.k.CloseHandle(handle)


class Editor:
    def __init__(self,pid,nonce):
        self.pid=pid;self.nonce=nonce
        u=self.u=c.WinDLL("user32",use_last_error=True)
        u.GetForegroundWindow.restype=w.HWND
        u.GetWindowThreadProcessId.argtypes=[w.HWND,c.POINTER(w.DWORD)]
        u.GetWindowThreadProcessId.restype=w.DWORD
        u.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
        u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
        u.GetGUIThreadInfo.argtypes=[w.DWORD,c.POINTER(GuiThreadInfo)]
        u.GetGUIThreadInfo.restype=w.BOOL
        u.IsChild.argtypes=[w.HWND,w.HWND]
        u.IsChild.restype=w.BOOL
        u.SendMessageTimeoutW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM,w.UINT,w.UINT,c.POINTER(c.c_size_t)]
        u.SendMessageTimeoutW.restype=c.c_ssize_t

    def target(self):
        hwnd=self.u.GetForegroundWindow()
        pid=w.DWORD()
        if not hwnd:return None
        tid=self.u.GetWindowThreadProcessId(hwnd,c.byref(pid))
        if not tid or pid.value!=self.pid:return None
        title=c.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd,title,len(title))
        if self.nonce not in title.value or "notepad" not in title.value.lower():return None
        info=GuiThreadInfo();info.cbSize=c.sizeof(info)
        if not self.u.GetGUIThreadInfo(tid,c.byref(info)):return None
        field=info.hwndFocus
        if not field or not self.u.IsChild(hwnd,field):return None
        owner=w.DWORD()
        self.u.GetWindowThreadProcessId(field,c.byref(owner))
        if owner.value!=self.pid:return None
        cls=c.create_unicode_buffer(256)
        self.u.GetClassNameW(field,cls,len(cls))
        if cls.value.lower() not in {"edit","richedit20w","richedit50w","richeditd2dpt"}:return None
        return hwnd,field

    def focus_grid_target(self):
        # Independent native hit test for a point inside the already focused
        # editor, on the physical virtual desktop (the provider grid).
        u=self.u
        u.SetThreadDpiAwarenessContext.argtypes=[c.c_void_p]
        u.SetThreadDpiAwarenessContext.restype=c.c_void_p
        u.GetWindowRect.argtypes=[w.HWND,c.POINTER(w.RECT)]
        u.GetWindowRect.restype=w.BOOL
        u.WindowFromPoint.argtypes=[w.POINT]
        u.WindowFromPoint.restype=w.HWND
        ctx=u.SetThreadDpiAwarenessContext(c.c_void_p(-4))
        if not ctx:return None
        try:
            target=self.target()
            if not target:return None
            r=w.RECT()
            if not u.GetWindowRect(target[1],c.byref(r)):return None
            x=(r.left+r.right)//2;y=(r.top+r.bottom)//2
            vx,vy,vw,vh=[u.GetSystemMetrics(i) for i in (76,77,78,79)]
            if vw<=1 or vh<=1 or not(vx<=x<vx+vw and vy<=y<vy+vh):return None
            gx=round((x-vx)*1000/(vw-1));gy=round((y-vy)*1000/(vh-1))
            hit=u.WindowFromPoint(w.POINT(vx+round(gx*(vw-1)/1000),vy+round(gy*(vh-1)/1000)))
            return {"point_1000":{"x":gx,"y":gy}} if hit==target[1] and self.target()==target else None
        finally:u.SetThreadDpiAwarenessContext(ctx)

    def read(self):
        target=self.target()
        if not target:return None
        buf=c.create_unicode_buffer(512);result=c.c_size_t()
        # WM_GETTEXT (system-marshalled read-only string, bounded timeout).
        if not self.u.SendMessageTimeoutW(target[1],0x000D,len(buf),c.addressof(buf),0x0002,500,c.byref(result)):return None
        if result.value>=len(buf)-1 or self.target()!=target:return None
        return buf.value


def run(exe,root,save=False,focus_click=False):
    env=local_env(root);nonce="JFNotepad"+secrets.token_hex(6)
    doc=root/(nonce+".txt");doc.write_bytes(b"")
    report={"scope":"actual_notepad_unicode_with_scripted_gemini_wire",
            "real_model_test":"NOT_RUN","route":"edit_save_reopen" if save else "edit_only","notepad_available":False,
            "fixture_ready":False,"owner_verified":False,"owner_stopped":False,
            "steps":[],"prompt_completed":False}
    app=owner=server=None;editor=None;native=None;qualified_handle=None;stage=0;lock=threading.Lock()
    focus_sent=False; focus_before=None
    report["focus_click_requested"]=focus_click

    def saved_exact():
        try:
            data=doc.read_bytes()
            if len(data)>4096:return False
            if data.startswith((b"\xff\xfe",b"\xfe\xff")):
                text=data.decode("utf-16")
            else:text=data.decode("utf-8-sig")
            return text=="".join(PARTS)
        except (OSError,UnicodeError):return False

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal stage,focus_sent,focus_before
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size));messages=body.get("contents",[])
                tools=[d for t in body.get("tools",[]) for d in t.get("functionDeclarations",[])]
                if nonce not in json.dumps(messages) or not any(d.get("name")=="text" for d in tools):
                    self.send_error(400);return
                with lock:
                    if focus_click and not focus_sent:
                        grid=editor.focus_grid_target()
                        focus_before=editor.target()
                        if not grid or not focus_before or editor.read()!="" or not any(d.get("name")=="click" for d in tools):
                            self.send_error(409);return
                        focus_sent=True
                        part={"functionCall":{"id":"focus-editor","name":"click","args":{"target":grid,"button":"left","count":1}}}
                        data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                        self.send_response(200);self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
                        return
                    if focus_click and not report.get("focus_click_confirmed"):
                        result={}
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")=="focus-editor":result=fr.get("response",{}).get("result",{})
                        verdict=result.get("verdict",{})
                        report["focus_click_confirmed"]=result.get("status")=="verified" and "confirmed" in verdict
                        report["focus_click_native_proof"]=verdict.get("confirmed",{}).get("reason")=="Dispatched click verified at focused native multiline editor"
                        report["focus_click_exact_editor"]=editor.target()==focus_before and editor.read()==""
                        if not report["focus_click_confirmed"] or not report["focus_click_exact_editor"]:
                            self.send_error(409);return
                    if save and stage==len(PARTS)+1:
                        result={}
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")=="save-note":result=fr.get("response",{}).get("result",{})
                        status=result.get("status")
                        report["save_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                        report["disk_text_exact"]=saved_exact()
                        if status not in {"verified","executed","applied_unverified"} or not report["disk_text_exact"] or editor.read()!="".join(PARTS):
                            self.send_error(409);return
                        stage+=1;part={"text":"The requested text is saved in the existing test file."}
                        data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                        self.send_response(200);self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
                        return
                    if stage:
                        status=None
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")==f"text-{stage}":
                                    status=fr.get("response",{}).get("result",{}).get("status")
                        # Read the native control, not the model's answer.
                        exact=editor.read()=="".join(PARTS[:stage])
                        report["steps"].append({"step":stage,"text_exact":exact,
                            "engine_receipt":status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"})
                        if not exact or status not in {"verified","executed","applied_unverified"}:
                            self.send_error(409);return
                    if editor.read()!="".join(PARTS[:stage]):
                        self.send_error(409);return
                    if stage==len(PARTS):
                        if save:
                            if not any(d.get("name")=="key" for d in tools) or doc.read_bytes()!=b"":
                                self.send_error(409);return
                            stage+=1;report["save_requested"]=True
                            part={"functionCall":{"id":"save-note","name":"key","args":{"chord":["Ctrl","S"]}}}
                        else:
                            stage+=1;part={"text":"The requested text is present."}
                    else:
                        text=PARTS[stage];stage+=1
                        part={"functionCall":{"id":f"text-{stage}","name":"text","args":{"text":text}}}
                    data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            except (ValueError,OSError,TypeError,KeyError,AttributeError):
                self.send_error(400)
    try:
        app_exe=Path(os.environ["SystemRoot"])/"System32"/"notepad.exe"
        if not app_exe.is_file():
            report["blocked_reason"]="notepad_not_installed";return True
        report["notepad_available"]=True
        native=NativeProcess();before=native.snapshot()
        # The modern System32 app launcher crashed under the artificial
        # user-profile environment on this disposable Windows runner.
        # Use its normal fixture environment (public CI has no real key);
        # only the agent/engine gets an isolated per-test environment.
        app=subprocess.Popen([str(app_exe),str(doc)],cwd=root,stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            # The System32 launcher may redirect to the modern Notepad
            # package. A new exact process and nonce title are required.
            if editor is None:
                pid,qualified_handle=native.qualify(before,nonce)
                if pid:
                    report["notepad_redirected"]=pid!=app.pid
                    report["notepad_owned_new_pid"]=True
                    editor=Editor(pid,nonce)
            if editor is not None and editor.read()=="":
                report["fixture_ready"]=True;break
            time.sleep(.5)
        if not report["fixture_ready"]:
            report["blocked_reason"]="owned_native_edit_unavailable"
            report["launcher_exit_code"]=app.poll()
            report.update(native.preflight_facts(before,nonce))
            report["qualified_owned_editor"]=editor is not None
            return True
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "gemini-http"\nendpoint = "http://127.0.0.1:{server.server_address[1]}/v1beta"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[session_events]\nenabled = true\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                status=daemon_status(exe,root,env);sup=(status.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(status.get("instance") or {}).get("pid")==owner.pid and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")=="standard"
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        if not report["owner_verified"] or editor.read()!="":raise RuntimeError("owner_or_target_unavailable")
        cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0) if focus_click else 0
        res=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",
                            (f'Nhập "Xin chào 42" vào tài liệu Notepad đang mở rồi lưu. Fixture {nonce}.' if save else f'Nhập "Xin chào 42" vào Notepad đang mở. Fixture {nonce}.')],
                           cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90)
        report["cli_exit_code"]=res.returncode
        report["text_exact"]=editor.read()=="".join(PARTS)
        report["prompt_completed"]=res.returncode==0 and stage==len(PARTS)+(2 if save else 1)
        if focus_click:
            events=read_events(exe,root,env,cursor)
            opened=[e["fact"]["turn_opened"].get("origin") for e in events if "turn_opened" in e.get("fact",{})]
            closed=[e["fact"]["turn_closed"].get("outcome") for e in events if "turn_closed" in e.get("fact",{}) and len(opened)==1 and e["fact"]["turn_closed"].get("origin")==opened[0]]
            report["focus_click_completed_turn"]=closed==["completed"] and not any("gap" in e.get("fact",{}) for e in events)
            report["prompt_completed"]=report["prompt_completed"] and report["focus_click_completed_turn"] and report.get("focus_click_confirmed",False) and report.get("focus_click_exact_editor",False) and report.get("focus_click_native_proof",False)
        status=daemon_status(exe,root,env)
        if save:
            session=status.get("session") or {}
            report["save_review_pending"]=session.get("review_id") is not None
            report["owner_state_after_prompt"]=session.get("state")
            report["pause_cause_after_prompt"]=session.get("pause_cause")
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        if save:
            report["disk_text_exact_final"]=saved_exact()
            if report["prompt_completed"] and report["owner_stopped"] and report["disk_text_exact_final"]:
                # Independent validation only, after the agent has stopped.
                # Never make missing output by writing the fixture ourselves.
                native.cleanup(qualified_handle);qualified_handle=None
                terminate(app);app=None;editor=None
                before=native.snapshot()
                app=subprocess.Popen([str(app_exe),str(doc)],cwd=root,stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(40):
                    if editor is None:
                        pid,qualified_handle=native.qualify(before,nonce)
                        if pid:editor=Editor(pid,nonce)
                    if editor and editor.read()=="".join(PARTS):
                        report["independent_reopen_exact"]=True;break
                    time.sleep(.5)
                report["disk_text_exact_after_reopen"]=saved_exact()
        return report["text_exact"] and report["prompt_completed"] and report["owner_stopped"] and len(report["steps"])==len(PARTS) and all(s["text_exact"] for s in report["steps"]) and (not save or all(report.get(k) for k in ("disk_text_exact","disk_text_exact_final","independent_reopen_exact","disk_text_exact_after_reopen")))
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__;return not report["fixture_ready"]
    finally:
        terminate(owner)
        if native:native.cleanup(qualified_handle)
        terminate(app)
        if server:server.shutdown();server.server_close()
        report["notepad_pipeline"]=("BLOCKED" if not report["fixture_ready"] else
            "VERIFIED_WITH_SCRIPTED_STUB" if report.get("text_exact") and report["prompt_completed"] and report["owner_stopped"] and len(report["steps"])==len(PARTS) and all(s["text_exact"] for s in report["steps"]) and (not save or all(report.get(k) for k in ("disk_text_exact","disk_text_exact_final","independent_reopen_exact","disk_text_exact_after_reopen"))) else "FAIL")
        print(json.dumps(report,sort_keys=True))


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-notepad-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),save="--save-reopen" in sys.argv[2:],focus_click="--focus-click" in sys.argv[2:]):raise SystemExit(2)
