"""Optional actual Windows Calculator arithmetic via scripted Gemini wire.

Qualify a newly started owned Microsoft Calculator process and its actual UIA
display/buttons before any native input. Independently read 25 + 17 = 42, not
a model's claimed answer. No user PC, actual provider key, screenshots/logs
or saving. Missing/redirected/unsupported Calculator is explicitly BLOCKED.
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
from notepad_pipeline_smoke import NativeProcess
from paint_pipeline_smoke import Surface, bitmap, locate, ink

BUTTONS=["num2Button","num5Button","plusButton","num1Button","num7Button","equalButton"]
EXPECTED=[2,25,25,1,17,42]
KEYS=["2","5","+","1","7","="]


def calculator_registration():
    """Disposable fixture's read-only Start registration summary; no names,
    paths or arbitrary records are returned. Does not launch an app."""
    script=r"""
$ErrorActionPreference='Stop'
if(-not (Get-Command Get-StartApps -ErrorAction SilentlyContinue)){[Console]::Write('unavailable');exit 0}
$apps=@(Get-StartApps | Where-Object {$_.Name -in @('Calculator','Microsoft Calculator') -or $_.AppID -like 'Microsoft.WindowsCalculator_8wekyb3d8bbwe!*'})
if($apps.Count -eq 0){[Console]::Write('none')}
elseif($apps.Count -eq 1){if($apps[0].AppID -like 'Microsoft.WindowsCalculator_8wekyb3d8bbwe!*'){[Console]::Write('one_packaged')}else{[Console]::Write('one_other')}}
else{[Console]::Write('multiple')}
"""
    try:
        r=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=7,encoding="utf-8",errors="replace")
        v=r.stdout.strip()
        return v if r.returncode==0 and v in {"unavailable","none","one_packaged","one_other","multiple"} else "query_failed"
    except (OSError,subprocess.TimeoutExpired):return "query_failed"


class Calculator:
    def __init__(self,native,before):
        self.native=native;self.before=before
        self.pid=None;self.handle=None;self.hwnd=None;self.qualification_reason="not_ready"

    def qualify(self):
        u=self.native.u;k=self.native.k
        hwnd=u.GetForegroundWindow()
        if not hwnd:return False
        title=c.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd,title,len(title))
        if "calculator" not in title.value.lower():return False
        pid=w.DWORD()
        if not u.GetWindowThreadProcessId(hwnd,c.byref(pid)) or pid.value in self.before:return False
        # First query-only handle to diagnose the actual app without
        # assuming that a newly foreground title identifies an owned process.
        query=k.OpenProcess(0x1000,False,pid.value)
        if not query:
            self.qualification_reason="query_process_denied";return False
        try:
            path=c.create_unicode_buffer(32768);length=w.DWORD(len(path))
            if not k.QueryFullProcessImageNameW(query,0,path,c.byref(length)):
                self.qualification_reason="query_image_unavailable";return False
            actual=os.path.normcase(os.path.normpath(path.value))
        finally:
            k.CloseHandle(query)
        root=os.environ["SystemRoot"]
        system={os.path.normcase(os.path.join(root,folder,name))
                for folder in ("System32","") for name in ("calc.exe","win32calc.exe")}
        apps=os.path.normcase(os.path.join(os.environ.get("ProgramFiles",r"C:\Program Files"),"WindowsApps"))
        name=Path(actual).name
        try:
            package=Path(actual).relative_to(apps).parts[0]
            official=package.startswith("microsoft.windowscalculator_") and package.endswith("__8wekyb3d8bbwe") and name in {"calculatorapp.exe","calculator.exe"}
        except (ValueError,IndexError):official=False
        self.image_category=(name if name in {"calc.exe","win32calc.exe","calculatorapp.exe","calculator.exe","applicationframehost.exe"} else "other")
        self.official_image=actual in system or official
        if not self.official_image:
            self.qualification_reason="unrecognized_image";return False
        handle=k.OpenProcess(0x101001,False,pid.value)
        if not handle:
            self.qualification_reason="owned_cleanup_handle_denied";return False
        check=w.DWORD()
        if u.GetForegroundWindow()!=hwnd or not u.GetWindowThreadProcessId(hwnd,c.byref(check)) or check.value!=pid.value:
            k.CloseHandle(handle);self.qualification_reason="foreground_changed";return False
        # Revalidate the exact process image using the lifetime handle.
        path=c.create_unicode_buffer(32768);length=w.DWORD(len(path))
        if not k.QueryFullProcessImageNameW(handle,0,path,c.byref(length)) or os.path.normcase(os.path.normpath(path.value))!=actual:
            k.CloseHandle(handle);self.qualification_reason="image_changed";return False
        self.qualification_reason="qualified"
        self.pid=pid.value;self.handle=handle;self.hwnd=hwnd
        return True

    def active(self):
        if not self.hwnd:return False
        u=self.native.u;pid=w.DWORD()
        return u.GetForegroundWindow()==self.hwnd and bool(u.GetWindowThreadProcessId(self.hwnd,c.byref(pid))) and pid.value==self.pid

    def read(self,button=None):
        # Only exact UIA AutomationIds from our fixed calculator test are
        # consulted; no browsing the rest of the accessibility tree.
        if not self.active() or (button is not None and button not in BUTTONS):return None
        ident=button or ""
        legacy=getattr(self,"image_category",None)=="win32calc.exe"
        names={"num2Button":["2","Two"],"num5Button":["5","Five"],"plusButton":["+","Add","Plus"],
               "num1Button":["1","One"],"num7Button":["7","Seven"],"equalButton":["=","Equals","Equal"]}
        legacy_names=",".join("'"+x+"'" for x in names.get(ident,[]))
        script=fr"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new({int(self.hwnd)}))
$script:buttonSame=$false;$script:buttonDifferent=$false;$script:buttonUnknown=$false
function ByProperty($property,$value,$trackOwner=$false){{
 $cond=[System.Windows.Automation.PropertyCondition]::new($property,$value)
 return @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$cond) | Where-Object {{
   if($_.Current.IsOffscreen){{return $false}}
   $owner=$_.Current.ProcessId
   if($trackOwner){{
     if($owner -eq {self.pid}){{$script:buttonSame=$true}}
     elseif($owner -gt 0){{$script:buttonDifferent=$true}}
     else {{$script:buttonUnknown=$true}}
   }}
   $owner -eq {self.pid}
 }})
}}
function Item($id,$trackOwner=$false){{
 $items=@(ByProperty ([System.Windows.Automation.AutomationElement]::AutomationIdProperty) $id $trackOwner)
 if($items.Count -eq 1){{return $items[0]}}
 return $null
}}
function IsButton($element){{
 return $element.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -or ({str(legacy).lower().replace("true","$true").replace("false","$false")} -and $element.Current.ClassName -eq 'Button')
}}
function UniqueButton($labels){{
 $found=@()
 foreach($label in $labels){{
  $found+=@(ByProperty ([System.Windows.Automation.AutomationElement]::NameProperty) $label $true | Where-Object {{(IsButton $_) -and $_.Current.IsEnabled}})
 }}
 if($found.Count -ne 1){{return $null}}
 return $found[0]
}}
$legacy=${str(legacy).lower()}
$display=Item 'CalculatorResults'
if($null -eq $display -and $legacy){{$display=Item '150'}}
if($null -eq $display){{
 [Console]::Write('DISPLAY_NOT_FOUND');exit 2
}}
$db=$display.Current.BoundingRectangle
$rb=$root.Current.BoundingRectangle
if($db.IsEmpty -or $rb.IsEmpty -or -not $db.IntersectsWith($rb)){{
 [Console]::Write('DISPLAY_BOUNDS_UNAVAILABLE');exit 2
}}
# The verified Win32Calc's unique numeric result id 150 is read-only to the
# fixture; it can have a legacy UIA role rather than modern Edit/Text.
$legacyDisplay=$legacy -and $display.Current.AutomationId -eq '150'
if(!$legacyDisplay -and $display.Current.ControlType -notin @([System.Windows.Automation.ControlType]::Edit,[System.Windows.Automation.ControlType]::Text,[System.Windows.Automation.ControlType]::Document,[System.Windows.Automation.ControlType]::Custom)){{
 [Console]::Write('DISPLAY_TYPE_UNSUPPORTED');exit 2
}}
$text=$display.Current.Name
$pattern=$null
if($display.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern) -and $pattern.Current.Value -match '^(?:Display is\s*)?(-?\d+)$'){{$text=$pattern.Current.Value}}
# Never click the result element: its independently changing numeric value
# must match each of the exact expected arithmetic display states.
if($text -notmatch '^(?:Display is\s*)?(-?\d+)$'){{
 [Console]::Write('DISPLAY_VALUE_UNSUPPORTED');exit 2
}}
$r=@{{value=[int]$Matches[1]}}
if('{ident}' -ne ''){{
 $el=Item '{ident}' $true
 if($null -eq $el -and $legacy){{$el=UniqueButton @({legacy_names})}}
 # Fixed diagnostic categories only; mixed or absent ownership is unknown.
 $r.button_owner='unknown'
 if($script:buttonSame -and !$script:buttonDifferent -and !$script:buttonUnknown){{$r.button_owner='same'}}
 elseif($script:buttonDifferent -and !$script:buttonSame -and !$script:buttonUnknown){{$r.button_owner='different'}}
 if($null -eq $el){{[Console]::Write(($r|ConvertTo-Json -Compress));exit 3}}
 $b=$el.Current.BoundingRectangle
 $rb=$root.Current.BoundingRectangle
 if(!(IsButton $el) -or
    -not $el.Current.IsEnabled -or $b.IsEmpty -or $b.Width -le 0 -or $b.Height -le 0 -or
    $rb.IsEmpty -or -not $b.IntersectsWith($rb)){{throw 'unsupported button'}}
 $r.x=[int][Math]::Round($b.X+$b.Width/2)
 $r.y=[int][Math]::Round($b.Y+$b.Height/2)
 $r.name=$el.Current.Name
 if(-not $rb.Contains([System.Windows.Point]::new($r.x,$r.y))){{throw 'button center outside calculator'}}
}}
[Console]::Write(($r|ConvertTo-Json -Compress))
"""
        try:
            result=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
                                  stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                  timeout=4,encoding="utf-8",errors="replace")
            if result.returncode==3 and button and self.active():
                value=json.loads(result.stdout)
                category=value.get("button_owner") if isinstance(value,dict) else None
                self.button_owner_category=category if category in {"same","different","unknown"} else "unknown"
                if legacy and isinstance(value,dict) and isinstance(value.get("value"),int):
                    point=self.native_button(names[button])
                    if point:
                        self.read_reason="native_legacy_button_ok"
                        return {**value,"x":point[0],"y":point[1],"name":point[2]}
                self.read_reason="BUTTON_NOT_FOUND"
                return None
            if result.returncode!=0 or not self.active():
                category=result.stdout.strip()
                self.read_reason=category if category in {"DISPLAY_NOT_FOUND","DISPLAY_TYPE_UNSUPPORTED","DISPLAY_VALUE_UNSUPPORTED","DISPLAY_BOUNDS_UNAVAILABLE","BUTTON_NOT_FOUND"} else "uia_read_unavailable"
                return None
            value=json.loads(result.stdout)
            if button:
                category=value.get("button_owner") if isinstance(value,dict) else None
                self.button_owner_category=category if category in {"same","different","unknown"} else "unknown"
            self.read_reason="ok"
            return value if isinstance(value,dict) and isinstance(value.get("value"),int) else None
        except (ValueError,OSError,subprocess.TimeoutExpired):return None

    def native_button(self,labels):
        # Read only the known owned Win32Calc native Button children;
        # captions are never logged. Actual clicks still go through JayFlow.
        if not self.active() or getattr(self,"image_category",None)!="win32calc.exe":return None
        u=self.native.u
        callback=c.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
        u.EnumChildWindows.argtypes=[w.HWND,callback,w.LPARAM]
        u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
        u.IsWindowVisible.argtypes=[w.HWND];u.IsWindowEnabled.argtypes=[w.HWND]
        u.GetWindowRect.argtypes=[w.HWND,c.POINTER(w.RECT)]
        u.SendMessageTimeoutW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM,w.UINT,w.UINT,c.POINTER(c.c_size_t)]
        u.SendMessageTimeoutW.restype=c.c_ssize_t
        u.WindowFromPoint.argtypes=[w.POINT];u.WindowFromPoint.restype=w.HWND
        found=[];wanted={label.casefold() for label in labels};seen=0
        @callback
        def cb(hwnd,_):
            nonlocal seen
            if not self.active():return False
            seen+=1
            if seen>120:return False
            pid=w.DWORD()
            if not u.GetWindowThreadProcessId(hwnd,c.byref(pid)) or pid.value!=self.pid:return True
            name=c.create_unicode_buffer(64)
            u.GetClassNameW(hwnd,name,len(name))
            if name.value.casefold()!="button" or not u.IsWindowVisible(hwnd) or not u.IsWindowEnabled(hwnd):return True
            buf=c.create_unicode_buffer(64);result=c.c_size_t()
            if not u.SendMessageTimeoutW(hwnd,0x000D,len(buf),c.addressof(buf),2,100,c.byref(result)):return True
            if result.value>=len(buf)-1 or buf.value.replace("&","").strip().casefold() not in wanted:return True
            rect=w.RECT()
            if u.GetWindowRect(hwnd,c.byref(rect)) and rect.right>rect.left and rect.bottom>rect.top:
                x=(rect.left+rect.right)//2;y=(rect.top+rect.bottom)//2
                if u.WindowFromPoint(w.POINT(x,y))==hwnd:found.append((x,y,buf.value.replace("&","").strip()))
            return True
        u.EnumChildWindows(self.hwnd,cb,0)
        return found[0] if len(found)==1 and seen<=120 and self.active() else None

    def cleanup(self):
        if self.handle:self.native.cleanup(self.handle);self.handle=None


def run(exe,root,keys=False,launch_first=False,named=False,named_negative=False):
    if named_negative:named=True
    if named and (keys or launch_first):raise ValueError("named route is separate")
    if launch_first and not keys:raise ValueError("launch-first uses keyboard route")
    env=local_env(root);nonce=secrets.token_hex(8)
    report={"scope":"actual_calculator_arithmetic_with_scripted_gemini_wire",
            "route":"native_launch_then_keyboard" if launch_first else "native_keyboard" if keys else "native_named_button_missing" if named_negative else "native_named_button" if named else "native_button_click","real_model_test":"NOT_RUN","calculator_available":False,"fixture_ready":False,
            "owner_verified":False,"owner_stopped":False,"steps":[],"prompt_completed":False}
    app=owner=server=calc=surface=paint=None;stage=0;lock=threading.Lock()
    launch_requested=False;launch_verified=False;launch_recovery=None

    def encode_part(part):
        return json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()


    def norm(point):
        x,y=point;vx,vy,vw,vh=surface.virtual
        if not (vx<x<vx+vw-1 and vy<y<vy+vh-1):raise ValueError("button outside screen")
        return {"point_1000":{"x":round((x-vx)*1000/(vw-1)),"y":round((y-vy)*1000/(vh-1))}}

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal stage,launch_requested,launch_verified,launch_recovery
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size));messages=body.get("contents",[])
                tools=[d for t in body.get("tools",[]) for d in t.get("functionDeclarations",[])]
                if nonce not in json.dumps(messages) or not any(d.get("name")==("key" if keys else "click_named_button" if named else "click") for d in tools):
                    self.send_error(400);return
                with lock:
                    if named_negative:
                        if stage==0:
                            stage=1;part={"functionCall":{"id":"missing-button","name":"click_named_button","args":{"name":"Absent QA button "+nonce}}}
                        else:
                            stage=2;part={"text":"The exact requested control is absent."}
                        data=encode_part(part)
                        self.send_response(200);self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
                        return
                    initial=None
                    if launch_first and not launch_requested:
                        semantic=next((d for d in tools if d.get("name")=="semantic_action"),{})
                        intents=semantic.get("parameters",{}).get("properties",{}).get("intent",{}).get("enum",[])
                        if "launch_app" not in intents or not paint or not surface.owned(paint.pid,nonce):
                            report["launch_reject"]="tool_or_owned_start_unavailable";self.send_error(409);return
                        launch_requested=True;report["launch_requested"]=True
                        data=encode_part({"functionCall":{"id":"calc-launch","name":"semantic_action","args":{
                            "intent":"launch_app","target":"Calculator","expected_effect":"Open Windows Calculator"}}})
                        self.send_response(200);self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
                        return
                    if launch_first and not launch_verified:
                        receipt=None;reason="";launch_observation=None
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")=="calc-launch":
                                    value=fr.get("response",{}).get("result",{})
                                    receipt=value.get("status")
                                    reason=str(value.get("reason","")).casefold()
                                    launch_observation=value.get("observation_id")
                        report["launch_receipt"]=receipt if receipt in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                        if receipt not in {"verified","executed","applied_unverified"}:
                            # Bounded known categories only, never emit raw
                            # model/engine strings or local paths.
                            categories=("cannot resolve application","discovery timed out","windows appsfolder","ambiguous","stale_target","policy_denied","native dispatch","adapter_unavailable","invalid input")
                            report["launch_failure_category"]=next((c for c in categories if c in reason),"unknown")
                            self.send_error(409);return
                        deadline=time.monotonic()+8
                        while time.monotonic()<deadline:
                            if calc.hwnd or calc.qualify():
                                initial=calc.read()
                                if initial and initial["value"]==0 and calc.active():
                                    launch_verified=True;break
                            time.sleep(.2)
                        report["launch_verified_new_calculator"]=launch_verified
                        report["launch_qualification_reason"]=calc.qualification_reason
                        report["launch_control_read_reason"]=getattr(calc,"read_reason","not_run")
                        if not launch_verified:
                            self.send_error(409);return
                        if receipt=="applied_unverified":
                            if not any(d.get("name")=="inspect" for d in tools) or not isinstance(launch_observation,int) or launch_observation<=0:
                                report["launch_inspect_unavailable"]=True
                                self.send_error(409);return
                            # Launch actually landed. Never launch again:
                            # one fresh, read-only engine observation before
                            # any different action or key on the new app.
                            launch_recovery=launch_observation
                            report["launch_inspect_requested"]=True
                            data=encode_part({"functionCall":{"id":"calc-launch-inspect","name":"inspect","args":{}}})
                            self.send_response(200);self.send_header("Content-Type","application/json")
                            self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
                            return
                    elif launch_first and launch_recovery is not None:
                        result={}
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")=="calc-launch-inspect":result=fr.get("response",{}).get("result",{})
                        fresh=result.get("observation_id")
                        initial=calc.read()
                        report["launch_fresh_inspect_verified"]=bool(result.get("status") in {"verified","executed"} and
                            isinstance(fresh,int) and fresh>0 and fresh!=launch_recovery and initial and initial.get("value")==0 and calc.active())
                        if not report["launch_fresh_inspect_verified"]:
                            self.send_error(409);return
                        launch_recovery=None
                    read=initial if initial and calc.active() else calc.read(BUTTONS[stage] if not keys and stage<len(BUTTONS) else None)
                    expected=EXPECTED[stage-1] if stage else 0
                    if stage:
                        status=None;reason=""
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")==f"calc-{stage}":
                                    result=fr.get("response",{}).get("result",{})
                                    status=result.get("status")
                                    reason=str(result.get("reason","")).casefold()
                        exact=bool(read and read.get("value")==expected)
                        report["steps"].append({"step":stage,"display_exact":exact,
                            "engine_receipt":status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"})
                        if launch_first and not exact:
                            reasons=("stale_target","input_unavailable","policy_denied","protected_entry","unknown","cancelled","timeout")
                            report["steps"][-1]["failure_category"]=next((c for c in reasons if c in reason),"other")
                        if not exact or status not in {"verified","executed","applied_unverified"}:
                            self.send_error(409);return
                    if not read or read.get("value")!=expected:
                        self.send_error(409);return
                    if stage==len(BUTTONS):
                        stage+=1;part={"text":"25 + 17 = 42."}
                    else:
                        stage+=1
                        if keys:
                            # Fixed harmless arithmetic on exact owned verified
                            # foreground Calculator; policy still evaluates
                            # printable keys and can stop. No generic Return.
                            part={"functionCall":{"id":f"calc-{stage}","name":"key","args":{"chord":[KEYS[stage-1]]}}}
                        elif named:
                            report.setdefault("uia_button_owner_receipts",[]).append(getattr(calc,"button_owner_category","unknown"))
                            label=read.get("name")
                            if not isinstance(label,str) or not 1<=len(label)<=80 or label.strip()!=label:
                                report["named_label_unavailable"]=True;self.send_error(409);return
                            part={"functionCall":{"id":f"calc-{stage}","name":"click_named_button","args":{"name":label}}}
                        else:
                            point=norm((read["x"],read["y"]))
                            part={"functionCall":{"id":f"calc-{stage}","name":"click","args":{
                                "target":point,"button":"left","count":1}}}
                    data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            except (OSError,ValueError,TypeError,KeyError,AttributeError):
                self.send_error(400)

    try:
        calc_exe=Path(os.environ["SystemRoot"])/"System32"/"calc.exe"
        if not calc_exe.is_file():
            report["blocked_reason"]="calculator_not_installed";return True
        report["calculator_available"]=True
        surface=Surface();native=NativeProcess();before=native.snapshot()
        calc=Calculator(native,before)
        if launch_first:
            report["calculator_start_registration"]=calculator_registration()
            # Begin elsewhere, with no Calculator launched by the fixture.
            # The only open-app action must come from the native model tool.
            paint_exe=Path(os.environ["SystemRoot"])/"System32"/"mspaint.exe"
            if not paint_exe.is_file():
                report["blocked_reason"]="owned_start_paint_unavailable";return True
            doc=root/(nonce+".bmp");bitmap(doc)
            paint=subprocess.Popen([str(paint_exe),str(doc)],cwd=root,env=env,
                                   stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(40):
                if paint.poll() is not None:break
                frame=surface.capture(paint.pid,nonce)
                geometry=locate(frame) if frame else None
                if geometry and ink(frame,geometry)==[0,0,0,0] and surface.owned(paint.pid,nonce):
                    report["fixture_ready"]=True;break
                time.sleep(.5)
            if not report["fixture_ready"]:
                report["blocked_reason"]="owned_start_paint_unavailable";return True
        else:
            # Normal disposable CI application environment, no provider key.
            app=subprocess.Popen([str(calc_exe)],cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            deadline=time.monotonic()+20
            while time.monotonic()<deadline:
                if calc.hwnd or calc.qualify():
                    initial=calc.read(None if keys or named_negative else BUTTONS[0])
                    if initial and initial["value"]==0:
                        # Make sure all exact expected controls are present before
                        # allowing any input; unsupported localized/legacy UI BLOCKED.
                        if keys or named_negative or all(calc.read(button) is not None for button in BUTTONS):
                            report["fixture_ready"]=True;break
                time.sleep(.25)
            if not report["fixture_ready"]:
                report["blocked_reason"]="owned_calculator_or_native_controls_unavailable"
                report["launcher_exit_code"]=app.poll();report["qualified_app"]=bool(calc.hwnd)
                # Bound preflight diagnostics to categories, no window titles.
                report.update(native.preflight_facts(before,nonce))
                fg=native.u.GetForegroundWindow()
                if fg:
                    text=c.create_unicode_buffer(256)
                    native.u.GetWindowTextW(fg,text,len(text))
                    report["foreground_calculator_title"]=("calculator" in text.value.lower())
                    report["foreground_title_empty"]=not bool(text.value)
                report["qualification_reason"]=calc.qualification_reason
                report["foreground_image_category"]=getattr(calc,"image_category","unknown")
                report["official_image_verified"]=getattr(calc,"official_image",False)
                report["control_read_reason"]=getattr(calc,"read_reason","not_run")
                if named:report["uia_button_owner"]=getattr(calc,"button_owner_category","unknown")
                return True
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "gemini-http"\nendpoint = "http://127.0.0.1:{server.server_address[1]}/v1beta"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[session_events]\nenabled = true\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                status=daemon_status(exe,root,env);sup=(status.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(status.get("instance") or {}).get("pid")==owner.pid and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")=="standard"
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        if not report["owner_verified"] or not (surface.owned(paint.pid,nonce) if launch_first else calc.active()):raise RuntimeError("owner_or_start_fixture_unavailable")
        cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0) if named_negative else 0
        result=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",
                               (f"Kiểm tra nút không tồn tại trong Calculator. Fixture {nonce}." if named_negative else f"Mở Calculator và tính 25 + 17. Fixture {nonce}." if launch_first else f"Tính 25 + 17 bằng Calculator đang mở. Fixture {nonce}.")],
                              cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
        report["cli_exit_code"]=result.returncode
        final=calc.read();report["result_exact_42"]=bool(final and final.get("value")==42)
        report["prompt_completed"]=result.returncode==0 and stage==len(BUTTONS)+1
        if named_negative:
            events=read_events(exe,root,env,cursor)
            acts=[e["fact"]["actuation_settled"] for e in events if "actuation_settled" in e.get("fact",{})]
            report["missing_button_zero_display"]=bool(final and final.get("value")==0)
            report["missing_button_no_dispatch"]=bool(acts) and all(a.get("dispatch")=="not_dispatched" for a in acts) and not any("gap" in e.get("fact",{}) for e in events)
            report["missing_button_refused"]=stage>=1 and report["missing_button_zero_display"] and report["missing_button_no_dispatch"]
        status=daemon_status(exe,root,env)
        session=status.get("session") or {}
        report["owner_state_after_prompt"]=session.get("state")
        report["pause_cause_after_prompt"]=session.get("pause_cause")
        report["review_pending_after_prompt"]=session.get("review_id") is not None
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        if named_negative:return report.get("missing_button_refused",False) and report["owner_stopped"]
        return ((not launch_first or launch_verified) and report["result_exact_42"] and report["prompt_completed"] and report["owner_stopped"] and len(report["steps"])==len(BUTTONS) and all(x["display_exact"] for x in report["steps"]))
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__;return not report["fixture_ready"]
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
        terminate(owner)
        if calc:calc.cleanup()
        terminate(app);terminate(paint)
        if server:server.shutdown();server.server_close()
        report["calculator_pipeline"]=("BLOCKED" if not report["fixture_ready"] else
            "VERIFIED_WITH_SCRIPTED_STUB" if (not launch_first or launch_verified) and report.get("result_exact_42") and report["prompt_completed"] and report["owner_stopped"] and len(report["steps"])==len(BUTTONS) and all(x["display_exact"] for x in report["steps"]) else "FAIL")
        if named_negative:
            report["calculator_pipeline"]="BLOCKED" if not report["fixture_ready"] else "VERIFIED_WITH_SCRIPTED_STUB" if report.get("missing_button_refused") and report.get("owner_stopped") else "FAIL"
        print(json.dumps(report,sort_keys=True))


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-calculator-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),keys="--keys" in sys.argv[2:],launch_first="--launch-first" in sys.argv[2:],named="--named" in sys.argv[2:],named_negative="--named-negative" in sys.argv[2:]):raise SystemExit(2)
