"""Credential-free Windows desktop entry-point smoke for the rebuilt executable.

No model/HTTP call, no personal desktop, no user approval automation. A native
setup HWND and password-style field must exist; dismiss it without submitting.
Then start an independent disabled-model Owner and verify its own IPC identity,
visible HUD and Standard review. Stop only an Owner whose PID matches our child.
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


def local_env(root):
    allowed={"SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","SYSTEMDRIVE","NUMBER_OF_PROCESSORS","PROCESSOR_ARCHITECTURE","USERNAME","USERDOMAIN","SESSIONNAME","OS"}
    env={k:v for k,v in os.environ.items() if k.upper() in allowed}
    for name in ("HOME","USERPROFILE","APPDATA","LOCALAPPDATA","TEMP","TMP"):
        folder=root/name.lower()
        folder.mkdir(exist_ok=True)
        env[name]=str(folder)
    return env


def visible_setup(pid):
    api=ctypes.WinDLL("user32",use_last_error=True)
    callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    api.EnumWindows.argtypes=[callback,wintypes.LPARAM]
    api.EnumChildWindows.argtypes=[wintypes.HWND,callback,wintypes.LPARAM]
    api.IsWindowVisible.argtypes=[wintypes.HWND]
    api.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    api.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    api.GetClassNameW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    api.GetWindowLongW.argtypes=[wintypes.HWND,ctypes.c_int]
    api.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
    target=None
    @callback
    def collect(hwnd,_):
        nonlocal target
        owner=wintypes.DWORD()
        api.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
        if owner.value==pid and api.IsWindowVisible(hwnd):
            title=ctypes.create_unicode_buffer(256)
            api.GetWindowTextW(hwnd,title,len(title))
            if title.value=="JayFlow - Settings": target=hwnd
        return True
    api.EnumWindows(collect,0)
    if target is None: return None,None,None
    seen={"combo":0,"edit":0,"password_edit":0,"buttons":0}
    @callback
    def child(hwnd,_):
        name=ctypes.create_unicode_buffer(128)
        api.GetClassNameW(hwnd,name,len(name))
        n=name.value.lower()
        if n=="combobox": seen["combo"]+=1
        if n=="edit":
            seen["edit"]+=1
            if api.GetWindowLongW(hwnd,-16)&0x20: seen["password_edit"]+=1
        if n=="button": seen["buttons"]+=1
        return True
    api.EnumChildWindows(target,child,0)
    return api,target,seen



def verify_provider_switch(pid,hwnd):
    """Exercise owned native Settings controls only. The dummy key is never
    read back, sent to a provider, or used to click Start/consent."""
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.GetDlgItem.argtypes=[wintypes.HWND,ctypes.c_int]
    u.GetDlgItem.restype=wintypes.HWND
    u.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    u.IsChild.argtypes=[wintypes.HWND,wintypes.HWND]
    u.IsWindowEnabled.argtypes=[wintypes.HWND]
    u.IsWindowEnabled.restype=wintypes.BOOL
    u.SendMessageTimeoutW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t)]
    u.SendMessageTimeoutW.restype=ctypes.c_ssize_t
    def owned(control):
        actual=wintypes.DWORD()
        return bool(control and (control==hwnd or u.IsChild(hwnd,control)) and
                    u.GetWindowThreadProcessId(control,ctypes.byref(actual)) and actual.value==pid)
    def send(control,msg,wp=0,lp=0):
        if not owned(control):raise RuntimeError("settings control ownership lost")
        out=ctypes.c_size_t()
        if not u.SendMessageTimeoutW(control,msg,wp,lp,0x0002,1000,ctypes.byref(out)):
            raise RuntimeError("settings control timeout")
        return out.value
    combo,model,key,consent,reasoning=[u.GetDlgItem(hwnd,i) for i in (103,104,105,106,107)]
    def wait_reasoning(enabled,checked):
        deadline=time.monotonic()+1
        while time.monotonic()<deadline:
            if not owned(reasoning):return False
            if bool(u.IsWindowEnabled(reasoning))==enabled and bool(send(reasoning,0x00F0))==checked:return True
            time.sleep(.05)
        return False
    def set_text(control,value):
        buf=ctypes.create_unicode_buffer(value)
        send(control,0x000C,0,ctypes.addressof(buf))
    def model_text():
        buf=ctypes.create_unicode_buffer(257)
        send(model,0x000D,len(buf),ctypes.addressof(buf))
        return buf.value
    def select(index):
        send(combo,0x014E,index,0)  # CB_SETCURSEL
        send(hwnd,0x0111,103|(1<<16),combo) # WM_COMMAND/CBN_SELCHANGE
    try:
        if send(combo,0x0146)!=5 or send(combo,0x0147)!=0:return False
        if model_text()!="gemini-3.5-flash-lite" or not wait_reasoning(True,False):return False
        send(reasoning,0x00F1,1,0) # BM_SETCHECK; not consent
        if not wait_reasoning(True,True):return False
        set_text(model,"fixture-gemini-model")
        if not wait_reasoning(False,False):return False
        set_text(key,"fixture-not-a-real-secret")
        select(2) # Anthropic selection, no consent or Start
        if send(key,0x000E)!=0 or model_text()!="" or send(consent,0x00F0)!=0 or not wait_reasoning(False,False):return False
        set_text(model,"fixture-claude-model")
        set_text(key,"fixture-not-a-real-secret")
        select(0)
        if send(key,0x000E)!=0 or model_text()!="fixture-gemini-model" or send(consent,0x00F0)!=0 or not wait_reasoning(False,False):return False
        set_text(model,"gemini-3.5-flash-lite")
        if not wait_reasoning(True,False):return False
        send(reasoning,0x00F1,1,0)
        if not wait_reasoning(True,True):return False
        select(2)
        return send(key,0x000E)==0 and model_text()=="fixture-claude-model" and send(consent,0x00F0)==0 and wait_reasoning(False,False)
    except (OSError,RuntimeError,ValueError):
        return False

def terminate(process):
    if process and process.poll() is None:
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.kill();process.wait(timeout=5)



def owned_settings_child(parent_pid,child_pid,exe):
    """Verify the child came directly from our Settings process and is the
    exact executable, before waiting on or stopping it. Never borrow another
    daemon's PID or use process-name-only matching."""
    class Entry(ctypes.Structure):
        _fields_=[("size",wintypes.DWORD),("usage",wintypes.DWORD),
                  ("pid",wintypes.DWORD),("heap",ctypes.c_size_t),
                  ("module",wintypes.DWORD),("threads",wintypes.DWORD),
                  ("parent",wintypes.DWORD),("priority",wintypes.LONG),
                  ("flags",wintypes.DWORD),("name",wintypes.WCHAR*260)]
    api=ctypes.WinDLL("kernel32",use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
    api.Process32FirstW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
    api.Process32FirstW.restype=wintypes.BOOL
    api.Process32NextW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
    api.Process32NextW.restype=wintypes.BOOL
    api.CloseHandle.argtypes=[wintypes.HANDLE]
    api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    api.OpenProcess.restype=wintypes.HANDLE
    api.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    api.QueryFullProcessImageNameW.restype=wintypes.BOOL
    api.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    api.WaitForSingleObject.restype=wintypes.DWORD
    api.TerminateProcess.argtypes=[wintypes.HANDLE,wintypes.UINT]
    api.TerminateProcess.restype=wintypes.BOOL
    if not isinstance(child_pid,int) or child_pid<=0 or child_pid==parent_pid:return None,None
    snap=api.CreateToolhelp32Snapshot(2,0)
    if not snap or snap==ctypes.c_void_p(-1).value:return None,None
    matched=False
    try:
        entry=Entry();entry.size=ctypes.sizeof(Entry)
        ok=api.Process32FirstW(snap,ctypes.byref(entry))
        while ok:
            if entry.pid==child_pid:
                matched=entry.parent==parent_pid;break
            ok=api.Process32NextW(snap,ctypes.byref(entry))
    finally:
        api.CloseHandle(snap)
    if not matched:return None,None
    handle=api.OpenProcess(0x101001,False,child_pid) # query, synchronize, terminate owned fixture
    if not handle:return None,None
    buffer=ctypes.create_unicode_buffer(32768);length=wintypes.DWORD(len(buffer))
    if not api.QueryFullProcessImageNameW(handle,0,buffer,ctypes.byref(length)) or os.path.normcase(os.path.abspath(buffer.value))!=os.path.normcase(os.path.abspath(str(exe))):
        api.CloseHandle(handle);return None,None
    return api,handle


def settings_cancel_roundtrip(exe,root,env):
    report={"settings_cancel_reopens":False,"settings_child_owned":False,
            "settings_child_disconnected":False,"settings_child_stopped":False}
    parent=None;api=handle=None;child_pid=None
    def status():
        result=subprocess.run([str(exe),"daemon","status","--json"],cwd=root,env=env,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,encoding="utf-8",errors="replace")
        return json.loads(result.stdout).get("status",{}) if result.returncode==0 else {}
    try:
        parent=subprocess.Popen([str(exe),"--jayflow-settings"],cwd=root,env=env,
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(30):
            if parent.poll() is not None:break
            win,hwnd,seen=visible_setup(parent.pid)
            if hwnd and seen["password_edit"]==1:
                win.PostMessageW(hwnd,0x10,0,0)
                report["settings_cancel_reopens"]=parent.wait(timeout=10)==0
                break
            time.sleep(.5)
        if not report["settings_cancel_reopens"]:return report
        for _ in range(40):
            data=status()
            pid=(data.get("instance") or {}).get("pid")
            if pid:
                if child_pid is None:
                    api,handle=owned_settings_child(parent.pid,pid,exe)
                    if not handle:break
                    child_pid=pid
                    report["settings_child_owned"]=True
                elif pid!=child_pid:
                    break
                sup=(data.get("session") or {}).get("supervision") or {}
                _,modal,_=visible_setup(pid)
                report["settings_child_disconnected"]=data.get("active_route") is None and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")=="standard" and modal is None
                if report["settings_child_disconnected"]:break
            time.sleep(.5)
        if handle and report["settings_child_disconnected"] and (status().get("instance") or {}).get("pid")==child_pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            report["settings_child_stopped"]=stop.returncode==0 and api.WaitForSingleObject(handle,10000)==0
    except (OSError,ValueError,subprocess.TimeoutExpired):
        pass
    finally:
        terminate(parent)
        if handle:
            if api.WaitForSingleObject(handle,0)!=0:api.TerminateProcess(handle,1)
            api.CloseHandle(handle)
    return report

def run(exe, root):
    env=local_env(root)
    report={"setup_window":False,"setup_controls":False,"cancel_exit":False,"owner_identity_verified":False,"native_hud_visible":False,"standard_review":False,"confirmation_available":False,"owner_stopped":False,"provider_test":"NOT_RUN","noarg_disconnected":False,"noarg_no_modal":False}
    process=None
    fixture=None
    owner_stderr=root/"owner-stderr.txt"
    try:
        process=subprocess.Popen([str(exe),"--jayflow-setup"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(30):
            if process.poll() is not None: break
            api,hwnd,seen=visible_setup(process.pid)
            if hwnd:
                report["setup_window"]=True
                report["setup_controls"]=seen["combo"]==1 and seen["edit"]>=2 and seen["password_edit"]==1 and seen["buttons"]>=3
                report["provider_switch_safe"]=verify_provider_switch(process.pid,hwnd)
                # Cancel our own fixture, never click Start or submit consent.
                api.PostMessageW(hwnd,0x10,0,0)
                try: report["cancel_exit"]=process.wait(timeout=10)==0
                except subprocess.TimeoutExpired: pass
                break
            time.sleep(.5)
        terminate(process)
        process=None
        if not (report["setup_window"] and report["setup_controls"] and report.get("provider_switch_safe") and report["cancel_exit"]):
            raise RuntimeError("setup check failed")
        # A newly provisioned runner may have no foreground window after
        # Cancel. Establish an independent disposable real editor first.
        title="JayFlow Startup Fixture "+secrets.token_hex(6)
        fixture_path=root/"startup-fixture.ps1"
        fixture_path.write_text(f"""
Add-Type -AssemblyName System.Windows.Forms
$form=New-Object Windows.Forms.Form
$form.Text='{title}'
$form.TopMost=$true
$form.Add_Shown({{$form.Activate()}})
[void]$form.ShowDialog()
""", encoding="utf-8")
        fixture=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(fixture_path)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        user32=ctypes.WinDLL("user32",use_last_error=True)
        user32.GetForegroundWindow.restype=wintypes.HWND
        user32.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
        report["fixture_foreground"]=False
        for _ in range(30):
            hwnd=user32.GetForegroundWindow()
            buf=ctypes.create_unicode_buffer(256)
            if hwnd:user32.GetWindowTextW(hwnd,buf,len(buf))
            if buf.value==title:
                report["fixture_foreground"]=True
                break
            if fixture.poll() is not None: break
            time.sleep(.5)
        if not report["fixture_foreground"]: raise RuntimeError("No verified disposable foreground")
        # No arguments must launch a disconnected HUD, not a modal dialog.
        with owner_stderr.open("wb") as err:
            process=subprocess.Popen([str(exe)],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=err)
        for _ in range(30):
            if process.poll() is not None: break
            try:
                status=subprocess.run([str(exe),"daemon","status","--json"],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,encoding="utf-8",errors="replace")
                if status.returncode==0:
                    data=json.loads(status.stdout).get("status",{})
                    instance=data.get("instance") or {}
                    if instance.get("pid")==process.pid:
                        report["owner_identity_verified"]=True
                        supervision=(data.get("session") or {}).get("supervision") or {}
                        report["native_hud_visible"]=supervision.get("hud_visible") is True
                        report["standard_review"]=(supervision.get("review") or {}).get("review_policy")=="standard"
                        report["confirmation_available"]=supervision.get("confirmation_available") is True
                        report["noarg_disconnected"]=data.get("active_route") is None
                        _,settings_hwnd,_=visible_setup(process.pid)
                        report["noarg_no_modal"]=settings_hwnd is None
                        if report["native_hud_visible"] and report["standard_review"] and report["confirmation_available"] and report["noarg_disconnected"] and report["noarg_no_modal"]: break
            except (OSError,ValueError,subprocess.TimeoutExpired): pass
            time.sleep(.5)
        if report["owner_identity_verified"]:
            # Recheck owner immediately before requesting stop, never affect another process.
            st=subprocess.run([str(exe),"daemon","status","--json"],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,encoding="utf-8",errors="replace")
            if st.returncode==0 and (json.loads(st.stdout).get("status",{}).get("instance") or {}).get("pid")==process.pid:
                stopped=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
                if stopped.returncode==0: report["owner_stopped"]=process.wait(timeout=10)==0
        if report["owner_stopped"]:
            report.update(settings_cancel_roundtrip(exe,root,env))
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__
    finally:
        report["owner_exit_code"]=process.poll() if process else None
        # This fixture has no secrets/provider or personal data. Record only
        # bounded diagnostic presence and known categories, not raw content.
        if owner_stderr.exists():
            diagnostic=owner_stderr.read_text(encoding="utf-8",errors="replace").lower()
            report["owner_diagnostic_categories"]=[name for name in ("foreground","overlay","capture","mutex","access denied","already running","unavailable","permission","panic","error") if name in diagnostic]
        terminate(process)
        terminate(fixture)
    required=("setup_window","setup_controls","provider_switch_safe","cancel_exit","owner_identity_verified","native_hud_visible","standard_review","confirmation_available","owner_stopped","noarg_disconnected","noarg_no_modal","settings_cancel_reopens","settings_child_owned","settings_child_disconnected","settings_child_stopped")
    report["desktop_entry"]="VERIFIED" if all(report.get(k) for k in required) else "BLOCKED_OR_FAIL"
    print(json.dumps(report,sort_keys=True))
    return report["desktop_entry"]=="VERIFIED"

if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    exe=pathlib.Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="jayflow-desktop-smoke-",ignore_cleanup_errors=True) as d:
        if not run(exe,pathlib.Path(d)): raise SystemExit(2)
