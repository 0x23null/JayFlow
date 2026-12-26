"""Real Windows browser navigation via a scripted Gemini native intent.

Only a loopback URL with a generated nonce, no external website or real key.
Success needs the actual HTTP request AND independent evidence the exact
nonce page is visible in the foreground browser, plus clean owned Stop.
A registered browser but failed navigation is a failure, not a stub success.
"""
import ctypes
from ctypes import wintypes
import hashlib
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
import urllib.parse
import winreg

from desktop_smoke import local_env, terminate
from model_pipeline_smoke import daemon_status, read_events
from paint_pipeline_smoke import bitmap, Surface, locate, ink, project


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


BROWSER_NAMES={"msedge.exe","chrome.exe","firefox.exe","iexplore.exe","brave.exe","opera.exe","vivaldi.exe"}


def browser_window_image(hwnd):
    u=ctypes.WinDLL("user32",use_last_error=True)
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    u.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    k.OpenProcess.restype=wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    k.QueryFullProcessImageNameW.restype=wintypes.BOOL
    k.CloseHandle.argtypes=[wintypes.HANDLE]
    pid=wintypes.DWORD()
    if not u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid)):return None
    proc=k.OpenProcess(0x1000,False,pid)
    if not proc:return None
    try:
        path=ctypes.create_unicode_buffer(32768);length=wintypes.DWORD(len(path))
        if not k.QueryFullProcessImageNameW(proc,0,path,ctypes.byref(length)):return None
        return (pid.value, Path(path.value)) if Path(path.value).name.lower() in BROWSER_NAMES else None
    finally:
        k.CloseHandle(proc)


def browser_window_pid(hwnd):
    image=browser_window_image(hwnd)
    return image[0] if image else None


def isolated_browser_visible_hwnd(pid):
    """Return one visible top-level browser HWND owned strictly by pid, or None."""
    u=ctypes.WinDLL("user32",use_last_error=True)
    cb_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    u.EnumWindows.argtypes=[cb_type,wintypes.LPARAM]
    u.IsWindowVisible.argtypes=[wintypes.HWND]
    found=None
    @cb_type
    def cb(hwnd,_):
        nonlocal found
        if u.IsWindowVisible(hwnd) and browser_window_pid(hwnd)==pid:
            found=hwnd
            return False
        return True
    u.EnumWindows(cb,0)
    return found


def warm_chromium_preflight(url,root,env=None):
    """Only in the disposable CI warm setup, retry the existing registered
    browser if its exact image is a conventional installed Edge/Chrome.
    No profile changes or browser launch after sending the actual prompt."""
    current=foreground_browser_identity()
    if not current:return False
    image=browser_window_image(current[0])
    if not image or image[0]!=current[1]:return False
    names=(("Microsoft","Edge","Application","msedge.exe"),
           ("Google","Chrome","Application","chrome.exe"))
    allowed={os.path.normcase(os.path.normpath(os.path.join(os.environ[k],*parts)))
             for k in ("ProgramFiles","ProgramFiles(x86)") if k in os.environ
             for parts in names}
    path=image[1]
    if os.path.normcase(os.path.normpath(str(path))) not in allowed or not path.is_file():return False
    try:
        subprocess.Popen([str(path),"--no-first-run","--no-default-browser-check","--new-window",url],
                         cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        return True
    except OSError:return False


def isolated_browser_preflight(url,root,profile_dir="owned-browser-profile"):
    """Optional separate GUI test. Start a known installed browser using
    only an empty, test-owned profile. No user or existing browser changes."""
    for parts in (("Google","Chrome","Application","chrome.exe"),("Microsoft","Edge","Application","msedge.exe")):
        for key in ("ProgramFiles","ProgramFiles(x86)"):
            if key not in os.environ:continue
            path=Path(os.environ[key]).joinpath(*parts)
            if not path.is_file():continue
            try:
                return subprocess.Popen([str(path),"--no-first-run","--no-default-browser-check",
                    "--disable-background-networking","--disable-default-apps",
                    "--user-data-dir="+str(root/profile_dir),"--new-window",url],
                    cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except OSError:continue
    return None


def address_bar_exact(identity,url,allow_hidden_scheme=False):
    """Bound read-only focused omnibox oracle. Never read or emit arbitrary
    text: only compare in the subprocess to the test-owned loopback URL."""
    if not identity or foreground_browser_identity()!=identity:return False
    if not url.startswith("http://127.0.0.1:") or not all(c.isalnum() or c in ":/.-" for c in url):return False
    allowed=[url,url.removeprefix("http://")] if allow_hidden_scheme else [url]
    literals=",".join("'"+v+"'" for v in allowed)
    script=f"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$el=[System.Windows.Automation.AutomationElement]::FocusedElement
if($null -eq $el -or $el.Current.ProcessId -ne {identity[1]} -or !$el.Current.HasKeyboardFocus -or $el.Current.IsOffscreen){{exit 2}}
if($el.Current.ControlType -ne [System.Windows.Automation.ControlType]::Edit -or $el.Current.Name -notin @('Address and search bar','Address bar')){{exit 2}}
$pattern=$null
if(!$el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern) -or $pattern.Current.IsReadOnly){{exit 2}}
if($pattern.Current.Value -cnotin @({literals})){{exit 2}}
[Console]::Write('1')
"""
    try:
        result=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,encoding="utf-8",errors="replace")
        return result.returncode==0 and result.stdout.strip()=="1" and foreground_browser_identity()==identity
    except (OSError,subprocess.TimeoutExpired):return False


def uia_visible_marker(hwnd,marker):
    """Read-only exact marker in a foreground browser. No raw UI tree,
    titles, address bar contents or screenshots are returned or logged."""
    if not all(c.isalnum() or c==" " for c in marker):return False
    script=f"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new({int(hwnd)}))
$name=[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty,'{marker}')
$off=[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::IsOffscreenProperty,$false)
foreach($type in @([System.Windows.Automation.ControlType]::Document,[System.Windows.Automation.ControlType]::Text,[System.Windows.Automation.ControlType]::TabItem)){{
 $control=[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,$type)
 $match=[System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@($name,$off,$control))
 $el=$root.FindFirst([System.Windows.Automation.TreeScope]::Descendants,$match)
 if($null -eq $el){{continue}}
 $bounds=$el.Current.BoundingRectangle
 $rootBounds=$root.Current.BoundingRectangle
 if($bounds.IsEmpty -or $bounds.Width -le 0 -or $bounds.Height -le 0 -or $rootBounds.IsEmpty -or -not $bounds.IntersectsWith($rootBounds)){{continue}}
 if($type -eq [System.Windows.Automation.ControlType]::TabItem){{
  $pattern=$null
  if(-not $el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern,[ref]$pattern) -or -not $pattern.Current.IsSelected){{continue}}
 }}
 [Console]::Write('1')
 exit 0
}}
[Console]::Write('0')
"""
    try:
        result=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
                              stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              timeout=3,encoding="utf-8",errors="replace")
        return result.returncode==0 and result.stdout.strip()=="1"
    except (OSError,subprocess.TimeoutExpired):
        return False


def exact_tab_state(identity,nonce,opened,diagnostics=None):
    """Read only exact nonce tabs in the same foreground, test-owned HWND.
    Before: original selected, target absent. After: original unselected,
    target selected. A same-PID window or a page GET alone cannot pass."""
    def note(code):
        if diagnostics is not None:diagnostics["tab_selection_oracle"]=code
        return False
    if not identity or foreground_browser_identity()!=identity:return note("foreground_changed")
    if not nonce or not all(c in "0123456789abcdef" for c in nonce):return note("invalid_nonce")
    script=f"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new({int(identity[0])}))
if($null -eq $root -or $root.Current.ProcessId -ne {identity[1]}){{exit 2}}
$control=[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::TabItem)
function CheckTab([string]$marker,[bool]$present,[bool]$selected){{
 $name=[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty,$marker)
 $condition=[System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@($name,$control))
 $tabs=$root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$condition)
 if(!$present){{if($tabs.Count -eq 0){{return 'ok'}};return 'unexpected_present'}}
 if($tabs.Count -eq 0){{return 'missing'}}
 if($tabs.Count -ne 1){{return 'duplicate'}}
 $el=$tabs.Item(0)
 if($el.Current.ProcessId -ne {identity[1]}){{return 'pid'}}
 if($el.Current.IsOffscreen){{return 'offscreen'}}
 $pattern=$null
 if(-not $el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern,[ref]$pattern)){{return 'no_selection_pattern'}}
 if($pattern.Current.IsSelected -ne $selected){{return 'selection'}}
 return 'ok'
}}
for($i=0;$i -lt 5;$i++){{
 $old=CheckTab 'JayFlow Staging Page {nonce}' $true ${'false' if opened else 'true'}
 $new=CheckTab 'JayFlow Local Page {nonce}' ${'true' if opened else 'false'} $true
 if($old -eq 'ok' -and $new -eq 'ok'){{break}}
 if($i -lt 4){{Start-Sleep -Milliseconds 150}}
}}
[Console]::Write($old+':'+$new)
"""
    try:
        result=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=6,encoding="utf-8",errors="replace")
        if result.returncode!=0:return note("uia_error")
        if foreground_browser_identity()!=identity:return note("foreground_changed")
        code=result.stdout.strip()
        allowed={"ok","unexpected_present","missing","duplicate","pid","offscreen","no_selection_pattern","selection"}
        pieces=code.split(":")
        if len(pieces)!=2 or not all(p in allowed for p in pieces):return note("invalid_oracle_output")
        if diagnostics is not None:diagnostics["tab_selection_oracle"]=code
        return code=="ok:ok"
    except (OSError,subprocess.TimeoutExpired):return note("uia_timeout_or_error")


def foreground_browser_identity():
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.GetForegroundWindow.restype=wintypes.HWND
    hwnd=u.GetForegroundWindow()
    pid=browser_window_pid(hwnd) if hwnd else None
    return (hwnd,pid) if pid else None


def window_geometry_sample(hwnd):
    """Return (outer_rect, dwm_extended_frame_rect) as [l,t,r,b] lists or None."""
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.GetWindowRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRect.restype=wintypes.BOOL
    r=wintypes.RECT()
    outer=[r.left,r.top,r.right,r.bottom] if u.GetWindowRect(hwnd,ctypes.byref(r)) else None
    dwm_rect=None
    try:
        d=ctypes.WinDLL("dwmapi",use_last_error=True)
        d.DwmGetWindowAttribute.argtypes=[wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD]
        d.DwmGetWindowAttribute.restype=ctypes.c_long
        dr=wintypes.RECT()
        if d.DwmGetWindowAttribute(hwnd,9,ctypes.byref(dr),ctypes.sizeof(dr))==0:
            dwm_rect=[dr.left,dr.top,dr.right,dr.bottom]
    except OSError:
        pass
    return (outer,dwm_rect)


def browser_pid(nonce,stage=False):
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.GetForegroundWindow.restype=wintypes.HWND
    u.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    hwnd=u.GetForegroundWindow()
    if not hwnd:return None
    pid=browser_window_pid(hwnd)
    if not pid:return None
    marker=("JayFlow Staging Page " if stage else "JayFlow Local Page ")+nonce
    title=ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd,title,len(title))
    if marker not in title.value and not uia_visible_marker(hwnd,marker):
        return None
    # Recheck foreground after bounded read. A background tab is not proof.
    if u.GetForegroundWindow()!=hwnd or browser_window_pid(hwnd)!=pid:return None
    return pid


def browser_already_visible():
    # Only process identity + window visibility, no unrelated titles or
    # contents. Never close any pre-existing window to manufacture a cold run.
    u=ctypes.WinDLL("user32",use_last_error=True)
    callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    u.EnumWindows.argtypes=[callback,wintypes.LPARAM]
    u.IsWindowVisible.argtypes=[wintypes.HWND]
    found=False
    @callback
    def cb(hwnd,_):
        nonlocal found
        if u.IsWindowVisible(hwnd) and browser_window_pid(hwnd):
            found=True
            return False
        return True
    ok=u.EnumWindows(cb,0)
    # Enumeration failure without a verified result is not cold evidence.
    return found if (ok or found) else None


def visible_marker_windows(nonce,stage=False):
    """Only return windows uniquely attributable to this synthetic page.
    Full window title stays inside the disposable model stub for exact focus."""
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    cb_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    u.EnumWindows.argtypes=[cb_type,wintypes.LPARAM]
    u.IsWindowVisible.argtypes=[wintypes.HWND]
    marker=("JayFlow Staging Page " if stage else "JayFlow Local Page ")+nonce
    matches=[]
    @cb_type
    def cb(hwnd,_):
        if u.IsWindowVisible(hwnd):
            title=ctypes.create_unicode_buffer(512)
            n=u.GetWindowTextW(hwnd,title,len(title))
            if 0<n<len(title)-1 and marker in title.value:
                pid=browser_window_pid(hwnd)
                if pid:matches.append((hwnd,pid,title.value))
        return True
    return matches if u.EnumWindows(cb,0) else []


TITLE_KEYWORDS=("welcome","sign in","new tab","set up","restore","privacy","access denied","can't reach","127.0.0.1","localhost","microsoft edge","chrome","start without","complete setup","confirm","continue","import","profile","personalize")
UIA_KEYWORDS=("welcome","sign in","start without","complete setup","confirm","continue","privacy","personalize","import","get started","not now","accept","close","new tab","address and search bar","microsoft edge","jayflow")
ALLOWED_BROWSER_CLASSES={"Chrome_WidgetWin_1","Chrome_WidgetWin_0","MozillaWindowClass","IEFrame"}
ALLOWED_LEDGER_ACTUATION_KEYS={"dispatch","refusal","reason","code","kind","action","observation_id","origin","step","error"}
ALLOWED_REFUSAL_CODES={"confirmation_unavailable","policy_denied","policy_unavailable","stale_target","entry_evidence_required","protected_entry","preflight_unavailable","input_unavailable","elevated_target","adapter_unavailable","observation_expired","stream_stalled","surface_revoked","stale_context"}
ALLOWED_LEDGER_FACT_KINDS={"turn_opened","observation_published","view_delivered","action_proposed","policy_evaluated","review_settled","actuation_settled","verification_settled","input_state_changed","intervention","session_resumed","authority_revoked","exchange_bound","turn_closed","gap"}
ALLOWED_POLICY_REASONS={"app_not_allowed","url_host_not_allowed","action_not_allowed","identity_unavailable","protected_entry","entry_evidence_required","external_denied","evaluator_unavailable","expired"}


def gui_failure_category(reason):
    text=str(reason or "").strip().lower()
    if not text:return "empty"
    if text in ALLOWED_REFUSAL_CODES:return text
    norm=text.replace("_"," ")
    for needle,cat in (
        ("stale target","stale_target"),("staletarget","stale_target"),("target changed","stale_target"),
        ("stale context","stale_context"),("stalecontext","stale_context"),("stale observation","stale_context"),
        ("protected","protected_entry"),("password","protected_entry"),
        ("entry evidence","entry_evidence_required"),("entryevidencerequired","entry_evidence_required"),("unknown focus","entry_evidence_required"),
        ("policy","policy_denied"),("denied","policy_denied"),
        ("elevated target","elevated_target"),("elevated","input_unavailable"),
        ("input unavailable","input_unavailable"),("inputunavailable","input_unavailable"),("sendinput","input_unavailable"),
        ("preflight","preflight_unavailable"),
        ("adapter unavailable","adapter_unavailable"),("stream stalled","stream_stalled"),
        ("confirmation","confirmation_or_review_unavailable"),("review","confirmation_or_review_unavailable"),
        ("surface","surface_revoked"),("expired","observation_expired"),
        ("no longer a browser","not_browser"),("contradicted","contradicted"),
        ("cancelled","cancelled"),("canceled","cancelled"),
        ("timeout","timeout"),("deadline","timeout"),
        ("foreground","window_or_focus"),("focus","window_or_focus"),("window","window_or_focus"),
        ("chord","key_or_unsupported"),("unsupported","key_or_unsupported"),("key","key_or_unsupported"),
    ):
        if needle in norm:return cat
    return "other"


def safe_ledger_summary(events):
    acts=[e["fact"]["actuation_settled"] for e in events if "actuation_settled" in e.get("fact",{})]
    opened=[e["fact"]["turn_opened"].get("origin") for e in events if "turn_opened" in e.get("fact",{})]
    closed=[e["fact"]["turn_closed"].get("outcome") for e in events if "turn_closed" in e.get("fact",{}) and len(opened)==1 and e["fact"]["turn_closed"].get("origin")==opened[0]]
    fact_kinds=[]
    policy_decisions=[]
    interventions=[]
    for e in events[:32]:
        fact=e.get("fact",{})
        if isinstance(fact,dict) and len(fact)==1:
            k=next(iter(fact))
            fact_kinds.append(k if k in ALLOWED_LEDGER_FACT_KINDS else "other")
            val=fact[k]
            if k=="policy_evaluated" and isinstance(val,dict):
                dec=val.get("decision")
                if dec=="pass":policy_decisions.append("pass")
                elif isinstance(dec,dict) and "require_review" in dec:policy_decisions.append("require_review")
                elif isinstance(dec,dict) and "deny" in dec:
                    r=dec["deny"]
                    policy_decisions.append("deny:"+(r if r in ALLOWED_POLICY_REASONS else "other"))
                else:policy_decisions.append("other")
            elif k=="intervention" and isinstance(val,dict):
                ik=val.get("kind")
                if isinstance(ik,str) and 0<len(ik)<=32 and ik.isascii() and all(c.islower() or c=="_" for c in ik):
                    interventions.append(ik)
                else:interventions.append("other")
    return {
        "dispatch_categories":[a.get("dispatch") if a.get("dispatch") in ("dispatched","not_dispatched","partial","uncertain","already_satisfied") else "other" for a in acts],
        "ledger_actuation_keys":sorted({k for a in acts for k in a.keys() if k in ALLOWED_LEDGER_ACTUATION_KEYS}),
        "ledger_refusals":[gui_failure_category(a.get("refusal") or a.get("reason") or a.get("code") or a.get("error") or "") for a in acts if any(k in a for k in ("refusal","reason","code","error"))],
        "ledger_verification":[v.get("disposition") if v.get("disposition") in {"confirmed","contradicted","uncertain","unavailable","not_requested"} else "other" for e in events if (v:=e.get("fact",{}).get("verification_settled"))],
        "ledger_policy_decisions":policy_decisions,
        "ledger_interventions":interventions,
        "ledger_fact_kinds":fact_kinds,
        "no_gap":not any("gap" in e.get("fact",{}) for e in events),
        "terminal_outcome":closed[0] if len(closed)==1 and closed[0] in {"completed","planned","cancelled","stopped","failed","applied_unverified"} else "missing_or_ambiguous",
    }


def uia_fg_categories(hwnd):
    """Read-only allow-listed keyword category probe under one foreground
    browser HWND (max 64 elements, 3s timeout). Never returns raw UI text."""
    kw_literals=",".join("'"+k+"'" for k in UIA_KEYWORDS)
    script=f"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new({int(hwnd)}))
if($null -eq $root){{[Console]::Write('status:no_root');exit 0}}
$keywords=@({kw_literals})
$found=[System.Collections.Generic.HashSet[string]]::new()
$queue=[System.Collections.Generic.Queue[System.Windows.Automation.AutomationElement]]::new()
$walker=[System.Windows.Automation.TreeWalker]::ControlViewWalker
$queue.Enqueue($root)
$seen=0
while($queue.Count -gt 0 -and $seen -lt 64){{
 $el=$queue.Dequeue()
 $seen++
 try{{
  $name=$el.Current.Name
  if(![string]::IsNullOrEmpty($name)){{
   $low=$name.ToLowerInvariant()
   foreach($k in $keywords){{if($low.Contains($k)){{[void]$found.Add($k)}}}}
  }}
 }}catch{{}}
 try{{
  $child=$walker.GetFirstChild($el)
  while($null -ne $child -and ($seen+$queue.Count) -lt 96){{
   $queue.Enqueue($child)
   $child=$walker.GetNextSibling($child)
  }}
 }}catch{{}}
}}
$sorted=@($found | Sort-Object)
[Console]::Write('ok:'+[string]::Join('|',$sorted))
"""
    try:
        result=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
                              stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              timeout=3,encoding="utf-8",errors="replace")
        if result.returncode!=0:return [],"uia_error"
        raw=result.stdout.strip()
        if raw.startswith("status:"):return [],raw.removeprefix("status:")
        if not raw.startswith("ok:"):return [],"invalid_output"
        tail=raw.removeprefix("ok:")
        items=sorted({p for p in tail.split("|") if p in UIA_KEYWORDS}) if tail else []
        return items,"ok"
    except subprocess.TimeoutExpired:
        return [],"timeout"
    except OSError:
        return [],"os_error"


def target_visibility(nonce):
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.GetForegroundWindow.restype=wintypes.HWND
    u.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    u.GetClassNameW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    u.IsWindowVisible.argtypes=[wintypes.HWND]
    u.IsWindowVisible.restype=wintypes.BOOL
    u.IsIconic.argtypes=[wintypes.HWND]
    u.IsIconic.restype=wintypes.BOOL
    u.GetWindow.argtypes=[wintypes.HWND,wintypes.UINT]
    u.GetWindow.restype=wintypes.HWND
    u.GetWindowLongW.argtypes=[wintypes.HWND,ctypes.c_int]
    u.GetWindowLongW.restype=ctypes.c_long
    u.GetWindowRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRect.restype=wintypes.BOOL
    cb_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    u.EnumWindows.argtypes=[cb_type,wintypes.LPARAM]
    fg=u.GetForegroundWindow()
    fg_image=browser_window_image(fg) if fg else None
    fg_pid=fg_image[0] if fg_image else None
    categories=[];facts={}
    marker="JayFlow Local Page "+nonce
    if fg and fg_image:
        title=ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(fg,title,len(title))
        lower=title.value.lower()
        wclass=ctypes.create_unicode_buffer(256)
        u.GetClassNameW(fg,wclass,len(wclass))
        rect=wintypes.RECT()
        rect_list=[rect.left,rect.top,rect.right-rect.left,rect.bottom-rect.top] if u.GetWindowRect(fg,ctypes.byref(rect)) else None
        facts={"browser_foreground_image": fg_image[1].name.lower(),
               "browser_foreground_title_empty":not bool(title.value),
               "browser_foreground_visible":bool(u.IsWindowVisible(fg)),
               "browser_foreground_class":wclass.value if wclass.value in ALLOWED_BROWSER_CLASSES else "other",
               "browser_foreground_rect":rect_list,
               "browser_foreground_iconic":bool(u.IsIconic(fg)),
               "browser_foreground_has_owner":bool(u.GetWindow(fg,4)),
               "browser_foreground_popup_style":bool(u.GetWindowLongW(fg,-16)&0x80000000)}
        categories=[k for k in TITLE_KEYWORDS if k in lower]
    visible_windows=[];total_visible=0
    @cb_type
    def cb(hwnd,_):
        nonlocal total_visible
        if u.IsWindowVisible(hwnd):
            img=browser_window_image(hwnd)
            if img:
                total_visible+=1
                if len(visible_windows)<8:
                    title=ctypes.create_unicode_buffer(512)
                    u.GetWindowTextW(hwnd,title,len(title))
                    lower=title.value.lower()
                    wclass=ctypes.create_unicode_buffer(256)
                    u.GetClassNameW(hwnd,wclass,len(wclass))
                    rect=wintypes.RECT()
                    size=[rect.right-rect.left,rect.bottom-rect.top] if u.GetWindowRect(hwnd,ctypes.byref(rect)) else None
                    visible_windows.append({
                        "image":img[1].name.lower(),
                        "class":wclass.value if wclass.value in ALLOWED_BROWSER_CLASSES else "other",
                        "is_fg":hwnd==fg,
                        "same_pid_as_fg":bool(fg_pid is not None and img[0]==fg_pid),
                        "is_iconic":bool(u.IsIconic(hwnd)),
                        "has_owner":bool(u.GetWindow(hwnd,4)),
                        "title_empty":not bool(title.value),
                        "title_has_marker":marker in title.value,
                        "title_categories":[k for k in TITLE_KEYWORDS if k in lower],
                        "size":size,
                    })
        return True
    u.EnumWindows(cb,0)
    any_marker=bool(visible_marker_windows(nonce))
    if fg and fg_image and not any_marker:
        uia_cats,uia_status=uia_fg_categories(fg)
        facts["browser_foreground_uia_categories"]=uia_cats
        facts["browser_foreground_uia_status"]=uia_status
        facts["default_browser_first_run_modal_detected"]=(
            facts.get("browser_foreground_image")=="msedge.exe"
            and facts.get("browser_foreground_title_empty") is True
            and ({"microsoft edge","privacy"}<=set(uia_cats) or {"microsoft edge","welcome"}<=set(uia_cats))
        )
    return {"marker_any_visible_browser_title":any_marker,
            "any_browser_foreground":bool(fg and fg_image),
            "foreground_title_categories":categories,
            "visible_browser_window_count":total_visible,
            "visible_browser_windows":visible_windows,**facts}


def prepare_warm_focus(nonce):
    # Test setup only: the warm case explicitly requires an existing,
    # foreground browser. No harness activation is permitted after prompt.
    matches=visible_marker_windows(nonce,stage=True)
    if len(matches)!=1:return False
    hwnd,pid,_=matches[0]
    if browser_window_pid(hwnd)!=pid:return False
    u=ctypes.WinDLL("user32",use_last_error=True)
    u.SetForegroundWindow.argtypes=[wintypes.HWND]
    u.SetForegroundWindow.restype=wintypes.BOOL
    return bool(u.SetForegroundWindow(hwnd))

def page_anchors(nonce,label):
    # Distinct nonce-derived RGB squares, with separated red bands.
    digest=hashlib.sha256((nonce+":"+label).encode()).digest()
    return [(x,y,(35+i*55,40+digest[i*2]%175,40+digest[i*2+1]%175))
            for i,(x,y) in enumerate(((15,15),(345,15),(15,225),(345,225)))]


def marker_html(nonce,label,link_url=None,new_tab=False):
    squares=[]
    for i,(x,y,(r,g,b)) in enumerate(page_anchors(nonce,label)):
        style=f"position:absolute;left:{x-4}px;top:{y-4}px;width:9px;height:9px;background:rgb({r},{g},{b})"
        if i==0 and link_url:
            attributes=' target="_blank" rel="noopener noreferrer"' if new_tab else ""
            squares.append(f'<a href="{link_url}"{attributes} aria-label="Open local test target {nonce}" style="{style}"></a>')
        else:squares.append(f'<div style="{style}"></div>')
    return '<div style="position:fixed;left:20px;top:70px;width:360px;height:240px">'+"".join(squares)+'</div>'


class BrowserSurface(Surface):
    """Independently sample actual onscreen pixels, not offscreen DOM or
    browser-process existence. All pixels stay in memory, never uploaded."""
    def owned(self,pid,nonce):
        current=foreground_browser_identity()
        if not current or current[1]!=pid:return None
        hwnd=current[0]
        rect=wintypes.RECT()
        if not self.u.GetWindowRect(hwnd,ctypes.byref(rect)):return None
        vx,vy,vw,vh=self.virtual
        x0,y0=max(vx,rect.left),max(vy,rect.top)
        x1,y1=min(vx+vw,rect.right),min(vy+vh,rect.bottom)
        if not (0<x1-x0<=4096 and 0<y1-y0<=4096):return None
        return hwnd,(x0,y0,x1-x0,y1-y0)

    def page_visible(self,current,nonce,label):
        frame=self.capture(current[1],nonce)
        if not frame:
            self.last_frame_size=None
            self.last_frame_uniform=None
            self.last_pixel_reason="capture_unavailable";return False
        w,h,pixels=frame[2],frame[3],frame[4]
        self.last_frame_size=[w,h]
        if w>0 and h>0 and len(pixels)>=w*h*4:
            samples=set()
            for gy in range(16):
                sy=min(h-1,(gy*h)//16)
                for gx in range(16):
                    sx=min(w-1,(gx*w)//16)
                    off=(sy*w+sx)*4
                    samples.add(pixels[off:off+3])
                    if len(samples)>1:break
                if len(samples)>1:break
            self.last_frame_uniform=(len(samples)<=1)
        else:
            self.last_frame_uniform=None
        anchors=page_anchors(nonce,label)
        geometry=locate(frame,anchors)
        if not geometry:
            self.last_pixel_reason="nonce_geometry_missing";return False
        if current!=foreground_browser_identity():
            self.last_pixel_reason="foreground_changed";return False
        # Every marker must physically belong to the same foreground root,
        # not a different visible or transparent-through window.
        u=self.u
        self.bind(u,"WindowFromPoint",[wintypes.POINT],wintypes.HWND)
        self.bind(u,"GetAncestor",[wintypes.HWND,wintypes.UINT],wintypes.HWND)
        for x,y,_ in anchors:
            px,py=project(geometry,(x,y))
            hit=u.WindowFromPoint(wintypes.POINT(px,py))
            if not hit or u.GetAncestor(hit,2)!=current[0]:
                self.last_pixel_reason="marker_root_mismatch";return False
        self.last_pixel_reason="exact_geometry"
        self.last_geometry=geometry
        return foreground_browser_identity()==current

    def link_point(self,identity,nonce):
        # Actual visible first staging anchor is deliberately the sole
        # clickable local link in the fixture. Never infer its location.
        if not self.page_visible(identity,nonce,"staging"):return None
        x,y=project(self.last_geometry,page_anchors(nonce,"staging")[0][:2])
        vx,vy,vw,vh=self.virtual
        if not(vx<x<vx+vw-1 and vy<y<vy+vh-1):return None
        return {"point_1000":{"x":round((x-vx)*1000/(vw-1)),"y":round((y-vy)*1000/(vh-1))}}


def run(exe,root,warm,gui=False,link=False,new_tab=False,reduced_review=False):
    link=link or new_tab
    gui=gui or reduced_review
    isolated=gui or link
    review_policy="reduced" if reduced_review else "standard"
    gui_review_gated=gui and not reduced_review
    report={"scope":"actual_windows_browser_loopback_with_scripted_native_intent",
            "start_state":"new_tab_link_existing_isolated_browser" if new_tab else "link_existing_isolated_browser" if link else "gui_reduced_review_existing_isolated_browser" if reduced_review else "gui_standard_review_gated_existing_isolated_browser" if gui_review_gated else "warm_existing_browser" if warm else "cold_no_visible_browser",
            "review_policy":review_policy,
            "real_model_test":"NOT_RUN","browser_registered":browser_registered(),
            "fixture_ready":False,"owner_verified":False,"owner_stopped":False,
            "page_requested":False,"browser_marker_verified":False,"prompt_completed":False}
    if reduced_review:
        report["standard_return_review_preserved"]=True
    env=local_env(root)
    nonce=secrets.token_hex(8);title="JayFlow Browser Fixture "+nonce
    route="/test/"+nonce;staging_route="/staging/"+nonce
    target_focus_route="/focus-target/"+nonce;staging_focus_route="/focus-staging/"+nonce
    target_dom_route="/dom-target/"+nonce;staging_dom_route="/dom-staging/"+nonce
    focus_beacons={"target":None,"staging":None}
    # The original doc holds a unique instance token not present in target
    # HTML; target receives a fresh challenge only on actual document GET.
    original_token=secrets.token_hex(16)
    tab_pair_event=threading.Event()
    tab_pair_seq=0
    tab_pair_at=0.0
    tab_challenge=None
    staging_document_count=0
    target_document_count=0
    evidence_lock=threading.Lock()
    got_page=threading.Event();got_staging=threading.Event()
    owner=fixture=server=browser_launcher=prompt_proc=None;stage=0;target=None;staging_pid=None;staging_identity=None
    started_at=None;page_received_at=None;surface=None;focus_pid=None;browser_surface=None
    lock=threading.Lock()

    def proven_page_pid(staging=False):
        # A local, generated document reports focus only after exact title
        # and heading are rendered, page visibility is visible, and JS sees
        # document focus. Independently correlate the fresh beacon with the
        # same real foreground browser HWND+PID at receipt and observation.
        # A title/UIA marker remains the alternative independent oracle.
        if not (got_staging if staging else got_page).is_set():
            return None
        label="staging" if staging else "target"
        with evidence_lock:
            evidence=focus_beacons[label]
        current=foreground_browser_identity()
        if evidence and current==evidence[1] and time.monotonic()-evidence[0]<=1.5:
            report[label+"_marker_proof"]="document_focus_beacon_and_os_foreground"
            return current[1]
        # DOM load alone is not sufficient; all four nonce-derived
        # squares must be visible on the *same* actual foreground HWND.
        if (current and browser_surface and report.get(label+"_dom_loaded") and
            (got_staging if staging else got_page).is_set() and
            browser_surface.page_visible(current,nonce,label)):
            report[label+"_marker_proof"]="nonce_pixel_geometry_and_os_foreground"
            return current[1]
        if browser_surface and getattr(browser_surface,"last_pixel_reason",None):
            report[label+"_pixel_reason"]=browser_surface.last_pixel_reason
            if getattr(browser_surface,"last_frame_size",None) is not None:
                report[label+"_frame_size"]=browser_surface.last_frame_size
            if getattr(browser_surface,"last_frame_uniform",None) is not None:
                report[label+"_frame_uniform"]=browser_surface.last_frame_uniform
        pid=browser_pid(nonce,stage=staging)
        if pid:
            report[label+"_marker_proof"]="native_title_or_uia"
        return pid

    def fixture_active():
        if warm:
            return bool(staging_pid and proven_page_pid(staging=True)==staging_pid and got_staging.is_set())
        return bool(fixture and fixture.poll() is None and surface and surface.owned(fixture.pid,nonce))

    def preserved_tab_pair():
        # The Windows accessibility provider may omit inactive tabs. A
        # missing original TabItem is not a pass by itself. Require exact
        # active target TabItem plus a fresh round-trip to the original
        # hidden, still-live document instance in the isolated profile.
        exact=exact_tab_state(staging_identity,nonce,True,report)
        if exact:
            report["tab_pair_proof"]="native_exact_original_and_target"
            return True
        if report.get("tab_selection_oracle")!="missing:ok":return False
        if not tab_pair_event.wait(5):return False
        if foreground_browser_identity()!=staging_identity or proven_page_pid()!=staging_pid:return False
        if staging_document_count!=1 or target_document_count!=1:return False
        report["tab_pair_proof"]="original_hidden_live_roundtrip_and_native_target_tab"
        return True

    def final_preserved_tab_pair():
        # Exact native target selection was already required at the prior
        # post-action checkpoint. Recheck current target/window and require
        # another *new* hidden-original response after the CLI completes;
        # a stale one-shot response or closed original cannot satisfy this.
        if not report.get("new_tab_and_original_preserved"):return False
        if report.get("tab_pair_proof")=="native_exact_original_and_target":
            return preserved_tab_pair()
        since=time.monotonic()
        with evidence_lock:before_seq=tab_pair_seq
        deadline=since+5
        while time.monotonic()<deadline:
            with evidence_lock:
                fresh=tab_pair_seq>before_seq and tab_pair_at>=since
            if fresh and foreground_browser_identity()==staging_identity and proven_page_pid()==staging_pid and staging_document_count==1 and target_document_count==1:
                report["original_hidden_roundtrip_final_verified"]=True
                return True
            time.sleep(.15)
        report["original_hidden_roundtrip_final_verified"]=False
        return False

    class Local(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            nonlocal page_received_at,tab_challenge,staging_document_count,target_document_count,tab_pair_seq,tab_pair_at
            parsed=urllib.parse.urlsplit(self.path)
            path=parsed.path
            qs=urllib.parse.parse_qs(parsed.query)
            ack_prefix="/tab-pair/"+nonce+"/"
            ack_path=ack_prefix+str(tab_challenge)+"/"+original_token+"/"
            tail=path.removeprefix(ack_path)
            is_tab_ack=new_tab and tab_challenge is not None and path.startswith(ack_path) and len(tail)<=3 and tail.isascii() and tail.isdecimal() and 1<=int(tail)<=100
            if not is_tab_ack and path not in (route,staging_route,target_focus_route,staging_focus_route,target_dom_route,staging_dom_route):
                self.send_error(404);return
            # Only the generated page can reach its nonce-bearing local
            # focus route; do not treat a model client as a browser.
            ua=self.headers.get("User-Agent","")
            if not any(s in ua for s in ("Chrome/","Firefox/","Edg/","MSIE","Trident/","Opera/")):
                self.send_error(400);return
            if is_tab_ack:
                if (not got_page.is_set() or not got_staging.is_set()
                    or foreground_browser_identity()!=staging_identity
                    or staging_document_count!=1 or target_document_count!=1):
                    self.send_error(409);return
                with evidence_lock:
                    seq=int(tail)
                    if seq<=tab_pair_seq:
                        self.send_error(409);return
                    tab_pair_seq=seq
                    tab_pair_at=time.monotonic()
                tab_pair_event.set()
                report["original_hidden_roundtrip_verified"]=True
                self.send_response(204);self.send_header("Cache-Control","no-store")
                self.end_headers();return
            if path in (target_dom_route,staging_dom_route):
                label="staging" if path==staging_dom_route else "target"
                report[label+"_dom_loaded"]=True
                vis=(qs.get("vis") or [""])[0]
                if vis in {"visible","hidden","prerender"}:
                    report[label+"_dom_visibility"]=vis
                elif vis:
                    report[label+"_dom_visibility"]="other"
                foc=(qs.get("foc") or [""])[0]
                if foc in {"0","1"}:
                    report[label+"_dom_has_focus"]=(foc=="1")
                def _qint(key):
                    raw=(qs.get(key) or [""])[0]
                    return int(raw) if raw.isascii() and raw.isdecimal() and 0<=int(raw)<=16384 else None
                vw,vh,ow,oh=_qint("w"),_qint("h"),_qint("ow"),_qint("oh")
                if vw is not None and vh is not None:
                    report[label+"_dom_viewport"]=[vw,vh]
                if ow is not None and oh is not None:
                    report[label+"_dom_outer"]=[ow,oh]
                self.send_response(204);self.send_header("Cache-Control","no-store")
                self.end_headers();return
            if path in (target_focus_route,staging_focus_route):
                label="staging" if path==staging_focus_route else "target"
                delivered=got_staging.is_set() if label=="staging" else got_page.is_set()
                current=foreground_browser_identity()
                report[label+"_focus_beacon_received"]=True
                if delivered and current:
                    with evidence_lock:
                        focus_beacons[label]=(time.monotonic(),current)
                    if label=="target":report["target_focus_beacon_observed"]=True
                    else:report["staging_focus_beacon_observed"]=True
                self.send_response(204);self.send_header("Cache-Control","no-store")
                self.end_headers();return
            is_staging=path==staging_route
            heading="JayFlow Staging Page " if is_staging else "JayFlow Local Page "
            marker=heading+nonce
            evidence_route=staging_focus_route if is_staging else target_focus_route
            dom_route=staging_dom_route if is_staging else target_dom_route
            label="staging" if is_staging else "target"
            dest=self.headers.get("Sec-Fetch-Dest","")
            report[label+"_document_request"]=dest=="document"
            report[label+"_prefetch_request"]="prefetch" in (self.headers.get("Sec-Purpose","")+" "+self.headers.get("Purpose","")).lower()
            if new_tab and dest=="document" and not report[label+"_prefetch_request"]:
                if is_staging:staging_document_count+=1
                else:
                    target_document_count+=1
                    if target_document_count==1:tab_challenge=secrets.token_hex(16)
            # Test-oracle script only; the model and desktop motor never get
            # a scripting capability. No data beyond the nonce, no external
            # accesses. Beacons stop after 50s, or when the page is not focused.
            script=f"""<script>
const expected={json.dumps(marker)}, path={json.dumps(evidence_route)}, domPath={json.dumps(dom_route)};
const until=Date.now()+50000;
const loaded=()=>{{
 const h=document.querySelector('h1');
 if(document.title===expected && h && h.textContent===expected){{
  const q=new URLSearchParams({{
   vis:String(document.visibilityState||''),
   foc:document.hasFocus()?'1':'0',
   w:String(Math.max(0,Math.min(16384,Math.round(window.innerWidth||0)))),
   h:String(Math.max(0,Math.min(16384,Math.round(window.innerHeight||0)))),
   ow:String(Math.max(0,Math.min(16384,Math.round(window.outerWidth||0)))),
   oh:String(Math.max(0,Math.min(16384,Math.round(window.outerHeight||0))))
  }});
  fetch(domPath+'?'+q.toString(),{{cache:'no-store',credentials:'omit'}}).catch(()=>{{}});
 }}
}};
addEventListener('load',loaded);
addEventListener('visibilitychange',loaded);
setTimeout(loaded,2000);
function probe(){{
 if(Date.now()>until){{clearInterval(timer);return;}}
 const h=document.querySelector('h1');
 if(document.visibilityState==='visible' && document.hasFocus() &&
    document.title===expected && h && h.textContent===expected){{
   fetch(path,{{cache:'no-store',credentials:'omit'}}).catch(()=>{{}});
 }}
}}
const timer=setInterval(probe,300);
addEventListener('focus',probe);
addEventListener('visibilitychange',probe);
probe();
</script>"""
            if new_tab and is_staging:
                script+=f"""<script>
const pair=new BroadcastChannel({json.dumps("jayflow-tab-"+nonce)});
let originalLive=true;
addEventListener('pagehide',()=>{{originalLive=false;pair.close();}});
pair.onmessage=e=>{{
 const msg=e.data,h=document.querySelector('h1');
 if(originalLive && document.visibilityState==='hidden' && !document.hasFocus() &&
    document.title==={json.dumps(marker)} && h && h.textContent==={json.dumps(marker)} &&
    msg && msg.kind==='challenge' && typeof msg.challenge==='string' &&
    /^[0-9a-f]{{32}}$/.test(msg.challenge) && Number.isInteger(msg.seq) && msg.seq>=1 && msg.seq<=100){{
   pair.postMessage({{kind:'original-hidden',challenge:msg.challenge,seq:msg.seq,instance:{json.dumps(original_token)}}});
 }}
}};
</script>"""
            elif new_tab and tab_challenge is not None:
                script+=f"""<script>
const pair=new BroadcastChannel({json.dumps("jayflow-tab-"+nonce)});
const challenge={json.dumps(tab_challenge)}, untilPair=Date.now()+15000;
let seq=0, lastAccepted=0;
pair.onmessage=e=>{{
 const msg=e.data,h=document.querySelector('h1');
 if(Date.now()>untilPair || !msg || msg.kind!=='original-hidden' ||
    msg.challenge!==challenge || !Number.isInteger(msg.seq) || msg.seq<=lastAccepted || msg.seq>seq || typeof msg.instance!=='string' ||
    !/^[0-9a-f]{{32}}$/.test(msg.instance) || document.visibilityState!=='visible' ||
    !document.hasFocus() || document.title!=={json.dumps(marker)} || !h || h.textContent!=={json.dumps(marker)})return;
 lastAccepted=msg.seq;
 fetch({json.dumps("/tab-pair/"+nonce+"/")}+challenge+'/'+msg.instance+'/'+msg.seq,{{cache:'no-store',credentials:'omit'}}).catch(()=>{{}});
}};
const intervalPair=setInterval(()=>{{
 if(Date.now()>untilPair || seq>=100){{clearInterval(intervalPair);pair.close();return;}}
 if(document.visibilityState==='visible' && document.hasFocus())pair.postMessage({{kind:'challenge',challenge,seq:++seq}});
}},300);
</script>"""
            data=("<!doctype html><html lang='en'><head><meta charset='utf-8'><title>"+marker+
                  "</title></head><body><h1>"+marker+"</h1><p>Disposable navigation fixture.</p>"+marker_html(nonce,label,target if link and is_staging else None,new_tab and is_staging)+script+"</body></html>").encode()
            self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(data)))
            self.end_headers();self.wfile.write(data)
            if is_staging:
                got_staging.set()
            else:
                # Staging cannot satisfy the distinct outcome URL.
                if page_received_at is None:page_received_at=time.monotonic()
                got_page.set()
        def do_POST(self):
            nonlocal stage,started_at,focus_pid
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size));messages=body.get("contents",[])
                tools=[d for t in body.get("tools",[]) for d in t.get("functionDeclarations",[])]
                decl=next((d for d in tools if d.get("name")=="semantic_action"),{})
                intents=decl.get("parameters",{}).get("properties",{}).get("intent",{}).get("enum",[])
                names={d.get("name") for d in tools}
                if nonce not in json.dumps(messages) or (not isolated and "open_url" not in intents) or (gui and not {"key","text"}.issubset(names)) or (link and "click" not in names):
                    if new_tab:report["new_tab_stub_reject"]="prompt_binding_or_tool_schema"
                    self.send_error(400);return
                if new_tab:report["new_tab_stub_requests"]=report.get("new_tab_stub_requests",0)+1
                with lock:
                    if link:
                        if stage==0 and fixture_active() and not got_page.is_set() and browser_surface:
                            # The slower independent tab UIA check belongs
                            # immediately before the prompt, not between the
                            # model's frame capture and its click. At dispatch
                            # retain exact current foreground, fresh marker,
                            # actual link coordinates and no target GET.
                            point=browser_surface.link_point(staging_identity,nonce)
                            if not point or foreground_browser_identity()!=staging_identity:
                                if new_tab:report["new_tab_stub_reject"]="link_geometry_or_foreground"
                                self.send_error(409);return
                            started_at=time.monotonic();stage=1
                            if new_tab:report["new_tab_click_requested"]=True
                            part={"functionCall":{"id":"link-click","name":"click","args":{"target":point,"button":"left","count":1}}}
                        elif stage==1:
                            receipt={}
                            for msg in messages:
                                for p in msg.get("parts",[]):
                                    fr=p.get("functionResponse",{})
                                    if fr.get("id")=="link-click":receipt=fr.get("response",{}).get("result",{})
                            status=receipt.get("status")
                            report["link_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                            if status not in {"verified","executed","applied_unverified"}:
                                self.send_error(409);return
                            deadline=time.monotonic()+8
                            while time.monotonic()<deadline:
                                pid=proven_page_pid()
                                if got_page.is_set() and pid==staging_pid and foreground_browser_identity()==staging_identity:
                                    report["browser_marker_verified"]=True;break
                                time.sleep(.25)
                            if not report["browser_marker_verified"]:
                                self.send_error(409);return
                            if new_tab:
                                report["new_tab_and_original_preserved"]=preserved_tab_pair()
                                if not report["new_tab_and_original_preserved"]:
                                    self.send_error(409);return
                            stage=2;part={"text":"The local link opened in the existing browser."}
                        else:
                            if new_tab:report["new_tab_stub_reject"]="stage_or_staging_marker"
                            self.send_error(409);return
                    elif gui:
                        # Separate GUI route, no harness input/focus after prompt.
                        # Every action follows an exact owned foreground proof,
                        # actual receipt and independent omnibox verification.
                        if stage==0 and fixture_active() and not got_page.is_set():
                            started_at=time.monotonic()
                            report["gui_stage0_fg_matches_staging"]=(foreground_browser_identity()==staging_identity)
                            report["gui_stage0_title_has_staging_marker"]=bool(visible_marker_windows(nonce,stage=True))
                            report["gui_stage0_chrome_alive"]=(browser_launcher is not None and browser_launcher.poll() is None)
                            if staging_identity:
                                report["gui_stage0_geom"]=list(window_geometry_sample(staging_identity[0]))
                            stage=1;part={"functionCall":{"id":"gui-focus","name":"key","args":{"chord":["Ctrl","L"]}}}
                        elif stage in (1,2,3):
                            previous={1:"gui-focus",2:"gui-text",3:"gui-enter"}[stage]
                            receipt={}
                            for msg in messages:
                                for p in msg.get("parts",[]):
                                    fr=p.get("functionResponse",{})
                                    if fr.get("id")==previous:receipt=fr.get("response",{}).get("result",{})
                            status=receipt.get("status")
                            report[previous+"_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                            verdict=receipt.get("verdict")
                            kind=next(iter(verdict),None) if isinstance(verdict,dict) and len(verdict)==1 else None
                            report[previous+"_verdict"]=kind if kind in {"confirmed","contradicted","uncertain"} else "unavailable"
                            if status not in {"verified","executed","applied_unverified"}:
                                report[previous+"_failure_category"]=gui_failure_category(receipt.get("reason") or receipt.get("error") or receipt.get("message") or "")
                                report[previous+"_receipt_keys"]=sorted(k for k in receipt.keys() if k in {"status","reason","error","verdict","message","code","observation_id","dispatch"})
                                report[previous+"_fg_matches_staging"]=(foreground_browser_identity()==staging_identity)
                                report[previous+"_fg_is_browser"]=(foreground_browser_identity() is not None)
                                report[previous+"_chrome_alive"]=(browser_launcher is not None and browser_launcher.poll() is None)
                                if staging_identity:
                                    report[previous+"_geom"]=list(window_geometry_sample(staging_identity[0]))
                                self.send_error(409);return
                            if stage==1:
                                report["gui_staging_address_exact"]=address_bar_exact(staging_identity,endpoint+staging_route,True)
                                if not report["gui_staging_address_exact"] or got_page.is_set():
                                    self.send_error(409);return
                                stage=2;part={"functionCall":{"id":"gui-text","name":"text","args":{"text":target}}}
                            elif stage==2:
                                report["gui_target_address_exact"]=address_bar_exact(staging_identity,target)
                                if not report["gui_target_address_exact"] or got_page.is_set():
                                    self.send_error(409);return
                                stage=3;part={"functionCall":{"id":"gui-enter","name":"key","args":{"chord":["Return"]}}}
                            else:
                                deadline=time.monotonic()+8
                                while time.monotonic()<deadline:
                                    pid=proven_page_pid()
                                    if got_page.is_set() and pid==staging_pid and foreground_browser_identity()==staging_identity:
                                        report["browser_marker_verified"]=True
                                        break
                                    time.sleep(.25)
                                if not report["browser_marker_verified"]:
                                    self.send_error(409);return
                                stage=4;part={"text":"The local test webpage is open in the existing browser."}
                        else:
                            self.send_error(409);return
                    elif stage==0 and fixture_active():
                        # No harness activation after the prompt. Current exact
                        # foreground is the qualified browser/Paint fixture.
                        if got_page.is_set():
                            self.send_error(409);return
                        started_at=time.monotonic()
                        stage=1
                        part={"functionCall":{"id":"browser-open","name":"semantic_action","args":{
                            "intent":"open_url","target":target,"expected_effect":"Open the requested local test webpage"}}}
                    elif stage==1:
                        receipt={}
                        for msg in messages:
                            for p in msg.get("parts",[]):
                                fr=p.get("functionResponse",{})
                                if fr.get("id")=="browser-open":
                                    receipt=fr.get("response",{}).get("result",{})
                        status=receipt.get("status")
                        verdict=receipt.get("verdict")
                        kind=next(iter(verdict),None) if isinstance(verdict,dict) else None
                        report["engine_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                        report["engine_verdict"]=kind if kind in {"confirmed","contradicted","uncertain"} else None
                        if status not in {"verified","executed","applied_unverified"}:
                            self.send_error(409);return
                        # A native dispatch receipt alone is not page success.
                        deadline=time.monotonic()+(25 if not warm else 12)
                        while time.monotonic()<deadline:
                            report["page_requested"]=got_page.is_set()
                            pid=proven_page_pid()
                            report["browser_marker_verified"]=bool(pid)
                            report["reused_browser_pid"]=bool(warm and pid==staging_pid)
                            if report["page_requested"] and report["browser_marker_verified"] and (not warm or report["reused_browser_pid"]):break
                            time.sleep(.25)
                        if report["page_requested"] and report["browser_marker_verified"] and (not warm or report["reused_browser_pid"]):
                            stage=3;part={"text":"The local test webpage is open."}
                        else:
                            # Model-side recovery only: the requested page
                            # exists in exactly one visible browser window,
                            # but is not foreground. Ask the native engine
                            # to focus that exact title, rather than stealing
                            # focus inside the harness or claiming completion.
                            matches=visible_marker_windows(nonce)
                            report["target_visible_marker_window_count"]=len(matches)
                            report["target_visible_marker_matching_staging_pid"]=sum(1 for _,pid,_ in matches if warm and pid==staging_pid)
                            if not report["page_requested"] or len(matches)!=1 or "focus_window" not in intents:
                                self.send_error(409);return
                            _,focus_pid,exact_title=matches[0]
                            if warm and focus_pid!=staging_pid:
                                self.send_error(409);return
                            report["focus_recovery_requested"]=True
                            stage=2;part={"functionCall":{"id":"browser-focus","name":"semantic_action","args":{
                                "intent":"focus_window","target":exact_title,"expected_effect":"Focus the browser window containing the requested local page"}}}
                    elif stage==2:
                        receipt={}
                        for msg in messages:
                            for p in msg.get("parts",[]):
                                fr=p.get("functionResponse",{})
                                if fr.get("id")=="browser-focus":
                                    receipt=fr.get("response",{}).get("result",{})
                        status=receipt.get("status")
                        verdict=receipt.get("verdict")
                        kind=next(iter(verdict),None) if isinstance(verdict,dict) else None
                        report["focus_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                        report["focus_verdict"]=kind if kind in {"confirmed","contradicted","uncertain"} else None
                        if status not in {"verified","executed","applied_unverified"}:
                            self.send_error(409);return
                        deadline=time.monotonic()+8
                        while time.monotonic()<deadline:
                            pid=proven_page_pid()
                            if pid and pid==focus_pid and (not warm or pid==staging_pid):
                                report["focus_recovery_verified"]=True
                                report["browser_marker_verified"]=True
                                report["reused_browser_pid"]=bool(warm and pid==staging_pid)
                                break
                            time.sleep(.25)
                        if not report.get("focus_recovery_verified"):
                            self.send_error(409);return
                        stage=3;part={"text":"The requested local page is open and focused."}
                    else:
                        self.send_error(409);return
                    data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            except (OSError,ValueError,TypeError,AttributeError,KeyError):
                self.send_error(400)
    try:
        if not isolated and not report["browser_registered"]:
            report["blocked_reason"]="no_registered_http_handler";return True
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Local)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        endpoint=f"http://127.0.0.1:{server.server_address[1]}"
        target=endpoint+route
        try:browser_surface=BrowserSurface()
        except RuntimeError:report["pixel_oracle_unavailable"]=True
        if warm:
            # A verified warm browser is test setup, not a successful target
            # action. The distinct target route has never been requested.
            preflight_t0=time.monotonic()
            if isolated:
                browser_launcher=isolated_browser_preflight(endpoint+staging_route,root)
                if not browser_launcher:
                    report["blocked_reason"]="known_browser_install_unavailable";return True
            else:
                subprocess.run(
                    [sys.executable,"-c","import os,sys; os.startfile(sys.argv[1])",endpoint+staging_route],
                    cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15
                )
            deadline=time.monotonic()+(45 if isolated else 30);activation_attempted=False;retry_attempted=False;retry_at=time.monotonic()+8;isolated_retry_attempted=False;isolated_retry_at=preflight_t0+18
            while time.monotonic()<deadline:
                staging_pid=proven_page_pid(staging=True)
                if not isolated and not staging_pid and got_staging.is_set() and not activation_attempted and visible_marker_windows(nonce,stage=True):
                    activation_attempted=True
                    report["staging_focus_attempted"]=True
                    report["staging_focus_ack"]=prepare_warm_focus(nonce)
                if isolated and not staging_pid and got_staging.is_set() and not activation_attempted and browser_launcher.poll() is None:
                    owned_matches=[(h,p,t) for h,p,t in visible_marker_windows(nonce,stage=True) if p==browser_launcher.pid]
                    if len(owned_matches)==1:
                        activation_attempted=True
                        report["staging_focus_attempted"]=True
                        u=ctypes.WinDLL("user32",use_last_error=True)
                        u.SetForegroundWindow.argtypes=[wintypes.HWND]
                        u.SetForegroundWindow.restype=wintypes.BOOL
                        report["staging_focus_ack"]=bool(u.SetForegroundWindow(owned_matches[0][0]))
                if not isolated and not staging_pid and not retry_attempted and time.monotonic()>=retry_at:
                    retry_attempted=True
                    report["warm_direct_preflight_retried"]=warm_chromium_preflight(endpoint+staging_route,root,env=env)
                if isolated and not got_staging.is_set() and not isolated_retry_attempted and (browser_launcher.poll() is not None or time.monotonic()>=isolated_retry_at):
                    report["isolated_first_exit_code"]=browser_launcher.poll()
                    report["isolated_first_window_seen"]=bool(isolated_browser_visible_hwnd(browser_launcher.pid))
                    report["isolated_preflight_retried"]=True
                    isolated_retry_attempted=True
                    terminate(browser_launcher)
                    browser_launcher=isolated_browser_preflight(endpoint+staging_route,root,profile_dir="owned-browser-profile-2")
                    if not browser_launcher:
                        report["blocked_reason"]="known_browser_install_unavailable";return True
                    activation_attempted=False
                    deadline=max(deadline,time.monotonic()+25)
                if staging_pid and got_staging.is_set() and not got_page.is_set():
                    identity=foreground_browser_identity()
                    if isolated and (browser_launcher.poll() is not None or staging_pid!=browser_launcher.pid or not identity or identity[1]!=staging_pid):
                        report["blocked_reason"]="isolated_browser_ownership_unavailable";break
                    if link and (not browser_surface or not browser_surface.link_point(identity,nonce)):
                        report["blocked_reason"]="visible_local_link_unavailable";time.sleep(.25);continue
                    if gui and (not browser_surface or not browser_surface.page_visible(identity,nonce,"staging")):
                        report["blocked_reason"]="visible_gui_staging_unavailable";time.sleep(.25);continue
                    if gui:
                        g1=window_geometry_sample(identity[0])
                        time.sleep(.35)
                        if foreground_browser_identity()!=identity or window_geometry_sample(identity[0])!=g1 or browser_launcher.poll() is not None:
                            report["blocked_reason"]="gui_window_geometry_settling";time.sleep(.25);continue
                        report["gui_preflight_geom"]=[g1[0],g1[1]]
                    staging_identity=identity
                    if new_tab and not exact_tab_state(identity,nonce,False):
                        report["blocked_reason"]="native_tab_selection_oracle_unavailable";time.sleep(.25);continue
                    if new_tab:
                        report["original_tab_preflight_verified"]=True
                    report.pop("blocked_reason",None)
                    report["fixture_ready"]=True;break
                time.sleep(.25)
            report["preflight_ms"]=round((time.monotonic()-preflight_t0)*1000)
            report["staging_get"]=got_staging.is_set()
            report["staging_browser_marker"]=bool(staging_pid)
            if not report["fixture_ready"]:
                if isolated and browser_launcher is not None:
                    report["isolated_browser_exit_code"]=browser_launcher.poll()
                    report["isolated_browser_window_seen"]=bool(isolated_browser_visible_hwnd(browser_launcher.pid))
                report.setdefault("blocked_reason","warm_browser_preflight_unavailable")
                report.update(target_visibility(nonce))
                return True
        else:
            prior=browser_already_visible()
            report["prior_visible_browser"]=prior
            if prior is not False:
                report["blocked_reason"]="cold_browser_precondition_unavailable"
                return True
            # Reuse the real Paint fixture already verified on this runner,
            # instead of relying on a fresh PowerShell window taking focus.
            paint_exe=Path(os.environ["SystemRoot"])/"System32"/"mspaint.exe"
            if not paint_exe.is_file():
                report["blocked_reason"]="cold_paint_unavailable"
                return True
            doc=root/(nonce+".bmp");bitmap(doc);surface=Surface()
            fixture=subprocess.Popen([str(paint_exe),str(doc)],cwd=root,env=env,
                                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(40):
                if fixture.poll() is not None:break
                frame=surface.capture(fixture.pid,nonce)
                geometry=locate(frame) if frame else None
                if geometry and ink(frame,geometry)==[0,0,0,0] and fixture_active():
                    report["fixture_ready"]=True;break
                time.sleep(.5)
            if not report["fixture_ready"]:
                report["blocked_reason"]="cold_owned_paint_unavailable"
                return True
        cfg=root/"stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "gemini-http"\nendpoint = "{endpoint}/v1beta"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[session_events]\nenabled = true\n[control]\nexecution_mode = "standard"\nreview_policy = "{review_policy}"\n',encoding="utf-8")
        owner_t0=time.monotonic()
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                status=daemon_status(exe,root,env);sup=(status.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(status.get("instance") or {}).get("pid")==owner.pid and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")==review_policy
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        report["owner_start_ms"]=round((time.monotonic()-owner_t0)*1000)
        if not report["owner_verified"] or not fixture_active():
            report["blocked_reason"]="owner_or_foreground_unavailable"
            return False
        if new_tab:
            # Recheck the identical original-selected/target-absent state
            # before any prompt. Accessibility may transiently omit its tab;
            # a bounded second read is safe only while the exact window and
            # page marker still qualify and no target has been requested.
            report["original_tab_before_prompt_verified"]=False
            for _ in range(5):
                if foreground_browser_identity()!=staging_identity or got_page.is_set() or not fixture_active():break
                if exact_tab_state(staging_identity,nonce,False,report):
                    report["original_tab_before_prompt_verified"]=True;break
                time.sleep(.3)
            if not report["original_tab_before_prompt_verified"] or not fixture_active() or got_page.is_set():
                report["blocked_reason"]="tab_or_foreground_changed_before_prompt"
                return False
        def passed():
            if gui_review_gated:
                return (all(report.get(k) for k in ("gui_staging_address_exact","gui_target_address_exact","return_review_observed_before_dispatch","stop_command_ack","stop_state_verified","post_stop_hold_clear","exact_review_rejected","no_gap","owner_stopped"))
                        and report.get("terminal_outcome")=="stopped"
                        and report.get("dispatch_categories")==["dispatched","dispatched","not_dispatched"]
                        and not report.get("page_requested"))
            return (all(report[k] for k in ("page_requested","browser_marker_verified","prompt_completed","owner_stopped"))
                    and (not warm or report.get("reused_browser_pid"))
                    and (not new_tab or report.get("new_tab_and_original_preserved",False)))
        prompt_text=(f"Hãy mở liên kết thử nghiệm trong tab mới và giữ tab hiện tại. Fixture {nonce}." if new_tab else f"Hãy mở liên kết thử nghiệm trên trang đang hiện. Fixture {nonce}." if link else f"Hãy mở trang kiểm thử tại {target}. Fixture {nonce}.")
        prompt_cmd=[str(exe),"--config",str(cfg),"run","--text-only","--prompt",prompt_text]
        if gui_review_gated:
            # Under ReviewPolicy::Standard, standalone Return is RoutineEdit
            # and must pause for built-in user review before dispatch. Verify
            # the exact review_id appears while target page is unrequested,
            # then cancel via resident /stop and verify the event ledger.
            cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0)
            prompt_t0=time.monotonic()
            prompt_proc=subprocess.Popen(prompt_cmd,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            review_id=None
            deadline=time.monotonic()+35
            while time.monotonic()<deadline and prompt_proc.poll() is None:
                st=daemon_status(exe,root,env);session=st.get("session") or {}
                if (st.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="reviewing" and session.get("review_id") is not None:
                    review_id=str(session["review_id"]);break
                time.sleep(.15)
            report["gui_enter_stage_reached"]=(stage==3)
            report["review_foreground_is_staging"]=(foreground_browser_identity()==staging_identity)
            report["return_review_observed_before_dispatch"]=(review_id is not None and stage==3 and not got_page.is_set() and browser_launcher.poll() is None)
            if report["return_review_observed_before_dispatch"]:
                stop_cmd=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt","/stop"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
                report["stop_command_ack"]=(stop_cmd.returncode==0)
                report["cli_exit_code"]=prompt_proc.wait(timeout=15)
                time.sleep(.5)
                st=daemon_status(exe,root,env);session=st.get("session") or {}
                report["stop_state_verified"]=((st.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="terminated")
                report["post_stop_hold_clear"]=((session.get("supervision") or {}).get("hold") in {"free","released"})
                events=read_events(exe,root,env,cursor)
                report.update(safe_ledger_summary(events))
                settled=[v for e in events if (v:=e.get("fact",{}).get("review_settled")) and str(v.get("review_id"))==review_id]
                report["exact_review_rejected"]=(len(settled)==1 and isinstance(settled[0].get("disposition"),dict) and "rejected" in settled[0]["disposition"])
            else:
                report["cli_exit_code"]=prompt_proc.poll()
                events=read_events(exe,root,env,cursor)
                report.update(safe_ledger_summary(events))
            report["prompt_ms"]=round((time.monotonic()-prompt_t0)*1000)
            report["page_requested"]=got_page.is_set()
            report.update(target_visibility(nonce))
            status=daemon_status(exe,root,env)
            session=status.get("session") or {}
            report["owner_state_after_prompt"]=session.get("state")
            report["review_pending_after_prompt"]=session.get("review_id") is not None
            report["pause_cause_after_prompt"]=session.get("pause_cause")
            report["error_pause_after_prompt"]=session.get("error_pause") is True
            if (status.get("instance") or {}).get("pid")==owner.pid:
                stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
                if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
            return passed()
        cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0) if reduced_review else None
        prompt_t0=time.monotonic()
        result=subprocess.run(prompt_cmd,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90)
        report["prompt_ms"]=round((time.monotonic()-prompt_t0)*1000)
        report["cli_exit_code"]=result.returncode
        report["page_requested"]=got_page.is_set()
        if reduced_review:
            report.update(safe_ledger_summary(read_events(exe,root,env,cursor)))
        final_pid=proven_page_pid()
        report["browser_marker_verified"]=bool(final_pid and (not isolated or foreground_browser_identity()==staging_identity))
        report["reused_browser_pid"]=bool(warm and final_pid==staging_pid and final_pid)
        if new_tab:
            report["new_tab_and_original_preserved"]=final_preserved_tab_pair()
        if new_tab:
            report["staging_document_count"]=staging_document_count
            report["target_document_count"]=target_document_count
        report.update(target_visibility(nonce))
        if started_at is not None and page_received_at is not None and page_received_at>=started_at:
            report["first_effect_ms"]=round((page_received_at-started_at)*1000)
        report["prompt_completed"]=result.returncode==0 and stage==(2 if link else 4 if gui else 3)
        status=daemon_status(exe,root,env)
        session=status.get("session") or {}
        report["owner_state_after_prompt"]=session.get("state")
        report["review_pending_after_prompt"]=session.get("review_id") is not None
        report["pause_cause_after_prompt"]=session.get("pause_cause")
        report["error_pause_after_prompt"]=session.get("error_pause") is True
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        return passed()
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__
        return not report["fixture_ready"]
    finally:
        # On early exit after qualified Owner startup, attempt its exact
        # resident Stop before the owned child fallback. Never stop by name.
        if owner and owner.poll() is None and report.get("owner_verified") and not report.get("owner_stopped"):
            try:
                status=daemon_status(exe,root,env)
                if (status.get("instance") or {}).get("pid")==owner.pid:
                    stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
                    if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
        terminate(prompt_proc);terminate(owner);terminate(fixture);terminate(browser_launcher)
        if server:server.shutdown();server.server_close()
        # The browser may use an existing process; never kill/close it by name.
        # The disposable hosted runner itself is discarded after this last test.
        if gui_review_gated:
            ok=(all(report.get(k) for k in ("gui_staging_address_exact","gui_target_address_exact","return_review_observed_before_dispatch","stop_command_ack","stop_state_verified","post_stop_hold_clear","exact_review_rejected","no_gap","owner_stopped"))
                and report.get("terminal_outcome")=="stopped"
                and report.get("dispatch_categories")==["dispatched","dispatched","not_dispatched"]
                and not report.get("page_requested"))
            pass_label="VERIFIED_REVIEW_GATED_RETURN_STOP"
        else:
            ok=(all(report[k] for k in ("page_requested","browser_marker_verified","prompt_completed","owner_stopped"))
                and (not warm or report.get("reused_browser_pid"))
                and (not new_tab or report.get("new_tab_and_original_preserved",False)))
            pass_label="VERIFIED_WITH_SCRIPTED_STUB"
        report["browser_pipeline"]=("BLOCKED" if not report["fixture_ready"] else pass_label if ok else "FAIL")
        print(json.dumps(report,sort_keys=True))


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-browser-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),warm="--cold" not in sys.argv[2:],gui="--warm-gui" in sys.argv[2:],link="--warm-link" in sys.argv[2:],new_tab="--warm-new-tab-link" in sys.argv[2:],reduced_review="--warm-gui-reduced" in sys.argv[2:]):raise SystemExit(2)
