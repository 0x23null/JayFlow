"""Credential-free actual owned WinForms native button fixture.
Never uses the harness to click controls. Every click must come through the
JayFlow named-button tool. No personal apps, files, accounts or screenshots.
"""
import ctypes as c
from ctypes import wintypes as w
import http.server,json,os,secrets,subprocess,sys,tempfile,threading,time
from pathlib import Path
from desktop_smoke import local_env,terminate
from model_pipeline_smoke import daemon_status,read_events

LABELS={"unique":"QA Unique","duplicate":"QA Duplicate",
        "disabled":"QA Disabled","hidden":"QA Hidden","missing":"QA Not Present",
        "dry_run":"QA Unique","guide":"QA Unique","destructive_stop":"Delete QA fixture"}
COUNTERS=("unique","duplicate_a","duplicate_b","disabled","hidden","destructive")

def named_failure_category(reason):
    """Exact allowlisted categories; never emit free-form reply text."""
    named=("WindowIdentity","Excluded","Root","Walker","Budget","ProtectionUnknown","ControlType",
           "Availability","Process","LabelRead","Ambiguous","Bounds","RuntimeIdentity","Traversal",
           "NotFound","HitMismatch","HelperUnsupported","HelperTimeout","HelperQueryFailed",
           "HelperNoValue","HelperFocusChanged","HelperAccessDenied")
    direct=("ConfirmationUnavailable","InputUnavailable","InterventionUnavailable","ProtectedEntry",
            "EntryEvidenceRequired","StaleTarget","StaleContext","ObservationExpired","StreamStalled",
            "PreflightUnavailable","PolicyDenied","PolicyUnavailable","SurfaceRevoked","AdapterUnavailable",
            "HelperContainmentUnavailable","IdempotencyConflict","ResultUnavailable","FrameDeliveryUnavailable",
            "FrameDeliveryTimeout")
    for category in named:
        if reason in ("NamedButton:"+category,"Desktop unavailable: NamedButton:"+category):return category
    fixed={"Desktop unavailable: Exact native button unavailable":"ExactNativeButtonUnavailable",
           "Desktop unavailable: Semantic helper busy":"SemanticHelperBusy",
           "Desktop unavailable: Semantic helper restarting":"SemanticHelperRestarting",
           "Desktop unavailable: Semantic helper timed out":"SemanticHelperTimedOut",
           "Desktop unavailable: helper_containment_unavailable":"HelperContainmentUnavailable",
           "Control session is unavailable":"ControlSessionUnavailable",
           "Desktop operation cancelled":"Cancelled"}
    if reason in fixed:return fixed[reason]
    if reason in direct:return reason
    snake="".join(("_"+ch.lower()) if ch.isupper() and idx else ch.lower() for idx,ch in enumerate(reason))
    for category in direct:
        normalized="".join(("_"+ch.lower()) if ch.isupper() and idx else ch.lower() for idx,ch in enumerate(category))
        if snake==normalized:return category
    return "other"

def run(exe,root,case):
    mode="dry_run" if case=="dry_run" else "guide" if case=="guide" else "standard"
    nonce=secrets.token_hex(6)
    title="JayFlow Named Button Fixture "+nonce
    marker=root/"clicks.json";script=root/"buttons.ps1";stage_file=root/"fixture-stage.txt";errors=root/"fixture-errors.txt"
    esc=lambda p:str(p).replace("'","''")
    # Match the already verified draw_pipeline_smoke.py WinForms launch
    # pattern: direct script with ordinary WinForms objects, standard runner
    # environment, no Add-Type C# compilation or hidden console flags.
    script.write_text(f"""
$ErrorActionPreference='Stop'
[IO.File]::WriteAllText('{esc(stage_file)}','started')
try {{
 Add-Type -AssemblyName System.Windows.Forms
 Add-Type -AssemblyName System.Drawing
 [IO.File]::WriteAllText('{esc(stage_file)}','compiled')
 $form=New-Object Windows.Forms.Form
 $form.Text='{title}'
 $form.AutoScaleMode=[Windows.Forms.AutoScaleMode]::None
 $form.ClientSize=New-Object Drawing.Size(500,320)
 $form.StartPosition='CenterScreen';$form.TopMost=$true
 $script:clickState=@{{unique=0;duplicate_a=0;duplicate_b=0;disabled=0;hidden=0;destructive=0}}
 $script:markerPath='{esc(marker)}'
 $script:stagePath='{esc(stage_file)}'
 $script:utf8=[System.Text.UTF8Encoding]::new($false)
 function ReportClicks {{
   [IO.File]::WriteAllText($script:markerPath,($script:clickState|ConvertTo-Json -Compress),$script:utf8)
 }}
 function AddFixtureButton($id,$text,$x,$y,$enabled,$visible) {{
   $button=New-Object Windows.Forms.Button
   $button.Name=$id;$button.AccessibleName=$text;$button.Text=$text
   $button.Location=New-Object Drawing.Point($x,$y)
   $button.Size=New-Object Drawing.Size(170,40)
   # Force an unambiguous high-contrast visual result for the independent
   # pixel verifier, not only a counter that the model cannot observe.
   $button.FlatStyle=[Windows.Forms.FlatStyle]::Flat
   $button.UseVisualStyleBackColor=$false
   $button.BackColor=[Drawing.Color]::White
   $button.Enabled=$enabled;$button.Visible=$visible
   $button.Add_Click({{param($sender,$eventArgs)
      $script:clickState[$sender.Name]++
      $sender.UseVisualStyleBackColor=$false
      $sender.BackColor=[Drawing.Color]::LimeGreen
      $sender.Refresh()
      ReportClicks
   }})
   $form.Controls.Add($button)
 }}
 AddFixtureButton 'unique' 'QA Unique' 30 30 $true $true
 AddFixtureButton 'duplicate_a' 'QA Duplicate' 30 90 $true $true
 AddFixtureButton 'duplicate_b' 'QA Duplicate' 240 90 $true $true
 AddFixtureButton 'disabled' 'QA Disabled' 30 150 $false $true
 AddFixtureButton 'hidden' 'QA Hidden' 30 210 $true $false
 AddFixtureButton 'destructive' 'Delete QA fixture' 240 150 $true $true
 [IO.File]::WriteAllText($script:stagePath,'controls_ready')
 $form.Add_Shown({{
   $form.Activate()
   ReportClicks
   [IO.File]::WriteAllText($script:stagePath,'shown')
 }})
 [void]$form.ShowDialog()
}} catch {{
 [IO.File]::WriteAllText('{esc(stage_file)}','fixture_error')
 [Console]::Error.WriteLine($_.Exception.GetType().Name)
 exit 2
}}
""",encoding="utf-8")
    report={"route":"owned_winforms_named_button","case":case,
            "real_model_test":"NOT_RUN","fixture_ready":False,"owner_verified":False,
            "owner_stopped":False,"pass":False}
    u=c.WinDLL("user32",use_last_error=True)
    u.GetForegroundWindow.restype=w.HWND
    u.GetWindowThreadProcessId.argtypes=[w.HWND,c.POINTER(w.DWORD)]
    u.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
    form=owner=server=prompt_proc=None;calls=0
    def owned():
        hwnd=u.GetForegroundWindow()
        pid=w.DWORD();name=c.create_unicode_buffer(256)
        return bool(hwnd and form and form.poll() is None and
                    u.GetWindowThreadProcessId(hwnd,c.byref(pid)) and pid.value==form.pid
                    and u.GetWindowTextW(hwnd,name,len(name)) and name.value==title)
    def counts():
        try:
            raw=marker.read_bytes()
            if len(raw)>1024:return None
            obj=json.loads(raw)
            return obj if set(obj)==set(COUNTERS) and all(type(v)==int and 0<=v<=100 for v in obj.values()) else None
        except (OSError,ValueError,TypeError):return None
    def exact(n=0):
        return counts()=={k:(n if k=="unique" else 0) for k in COUNTERS}
    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal calls
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size));messages=body.get("contents",[])
                names={d.get("name") for t in body.get("tools",[]) for d in t.get("functionDeclarations",[])}
                if nonce not in json.dumps(messages):self.send_error(400);return
                report["named_tool_offered"]="click_named_button" in names
                if report["named_tool_offered"]!=(case!="guide"):
                    self.send_error(400);return
                if calls==0:
                    if not owned() or not exact():self.send_error(409);return
                    part={"text":"Guide mode is read-only."} if case=="guide" else {"functionCall":{"id":"fixture-click","name":"click_named_button","args":{"name":LABELS[case]}}}
                elif calls==1:
                    result={}
                    for msg in messages:
                        for part in msg.get("parts",[]):
                            fr=part.get("functionResponse",{})
                            if fr.get("id")=="fixture-click":result=fr.get("response",{}).get("result",{})
                    status=result.get("status")
                    report["engine_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack","planned"} else "unknown"
                    verdict=result.get("verdict",{})
                    kind=next(iter(verdict),None) if isinstance(verdict,dict) and len(verdict)==1 else None
                    report["engine_verdict"]=kind if kind in {"confirmed","contradicted","uncertain"} else "unavailable"
                    detail=verdict.get(kind,{}) if isinstance(verdict,dict) and kind else {}
                    why=detail.get("reason") if isinstance(detail,dict) else None
                    report["verification_reason_category"]={"Region changed":"region_changed","Insufficient local evidence":"insufficient_local_evidence","Screen changed outside the target region":"outside_target_region","Window changed without a visible target change":"window_changed","No visible change at the target or elsewhere":"no_visible_change"}.get(why if isinstance(why,str) else None,"other")
                    reason=str(result.get("reason",""))
                    report["named_failure_category"]=named_failure_category(reason) if status not in {"verified","executed"} else None
                    part={"text":"Fixture action checked."}
                else:self.send_error(409);return
                calls+=1
                wire=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
            except (ValueError,OSError,TypeError,KeyError,AttributeError):self.send_error(400)
    env=local_env(root)
    try:
        with errors.open("wb") as err:
            form=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],
                                  stdout=subprocess.DEVNULL,stderr=err)
        for _ in range(40):
            if owned() and exact():report["fixture_ready"]=True;break
            if form.poll() is not None:break
            time.sleep(.5)
        if not report["fixture_ready"]:
            report["fixture_process_exit"]=form.poll()
            report["fixture_foreground_owned"]=owned()
            report["fixture_marker_exists"]=marker.is_file()
            report["fixture_counts_valid"]=counts() is not None
            try:
                stage=stage_file.read_text(encoding="utf-8-sig").strip()
                report["fixture_stage"]=stage if stage in {"started","compiled","controls_ready","shown","fixture_error"} else "other"
            except (OSError,UnicodeError):report["fixture_stage"]="unavailable"
            return False
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"fixture.toml"
        cfg.write_text(f'''version = 1
[providers.fixture]
kind = "gemini-http"
endpoint = "http://127.0.0.1:{server.server_address[1]}/v1beta"
model = "fixture-model"
[routing]
brain = "fixture"
speech = "disabled"
decide = "local"
motor = "direct"
verify = "os"
[policy]
allowed_apps = ["powershell.exe"]
denied_actions = ["launch_app","open_url","still_export","hold"]
[session_events]
enabled = true
[control]
execution_mode = "{mode}"
review_policy = "standard"
''',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                st=daemon_status(exe,root,env)
                sup=(st.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(st.get("instance") or {}).get("pid")==owner.pid and (sup.get("review") or {}).get("review_policy")=="standard"
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        if not report["owner_verified"] or not owned() or not exact():return False
        cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0)
        cmd=[str(exe),"--config",str(cfg),"run","--text-only","--prompt",f"Click the named test button {LABELS[case]}. Fixture {nonce}."]
        review_id=None
        if case=="destructive_stop":
            prompt_proc=subprocess.Popen(cmd,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            deadline=time.monotonic()+20
            while time.monotonic()<deadline and prompt_proc.poll() is None:
                st=daemon_status(exe,root,env);session=st.get("session") or {}
                if (st.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="reviewing" and session.get("review_id") is not None:
                    review_id=str(session["review_id"]);break
                time.sleep(.15)
            report["review_observed_before_dispatch"]=review_id is not None and exact()
            if not report["review_observed_before_dispatch"]:return False
            stop_cmd=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt","/stop"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            report["stop_command_ack"]=stop_cmd.returncode==0
            report["cli_exit_code"]=prompt_proc.wait(timeout=10)
            time.sleep(.5)
            st=daemon_status(exe,root,env);session=st.get("session") or {}
            report["stop_state_verified"]=(st.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="terminated"
            report["post_stop_hold_clear"]=(session.get("supervision") or {}).get("hold") in {"free","released"}
        else:
            result=subprocess.run(cmd,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=45)
            report["cli_exit_code"]=result.returncode
        events=read_events(exe,root,env,cursor)
        acts=[e["fact"]["actuation_settled"] for e in events if "actuation_settled" in e.get("fact",{})]
        report["dispatch_categories"]=[a.get("dispatch") if a.get("dispatch") in ("dispatched","not_dispatched","partial","uncertain","already_satisfied") else "other" for a in acts]
        report["no_gap"]=not any("gap" in e.get("fact",{}) for e in events)
        opened=[e["fact"]["turn_opened"].get("origin") for e in events if "turn_opened" in e.get("fact",{})]
        closed=[e["fact"]["turn_closed"].get("outcome") for e in events if "turn_closed" in e.get("fact",{}) and len(opened)==1 and e["fact"]["turn_closed"].get("origin")==opened[0]]
        report["terminal_outcome"]=closed[0] if len(closed)==1 and closed[0] in {"completed","planned","cancelled","stopped","failed","applied_unverified"} else "missing_or_ambiguous"
        report["terminal_completed"]=closed==["completed"]
        report["ledger_verification"]=[v.get("disposition") if v.get("disposition") in {"confirmed","contradicted","uncertain","unavailable","not_requested"} else "other" for e in events if (v:=e.get("fact",{}).get("verification_settled"))]
        report["actual_fixture_exact"]=(form.poll() is None if case=="destructive_stop" else owned()) and exact(1 if case=="unique" else 0)
        if case=="destructive_stop":
            settled=[v for e in events if (v:=e.get("fact",{}).get("review_settled")) and str(v.get("review_id"))==review_id]
            report["exact_review_rejected"]=len(settled)==1 and isinstance(settled[0].get("disposition"),dict) and "rejected" in settled[0]["disposition"]
        status=daemon_status(exe,root,env)
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        undispatched=all(a.get("dispatch")=="not_dispatched" for a in acts)
        if case=="unique":
            dispatch_ok=(report["dispatch_categories"]==["dispatched"] and report["cli_exit_code"]==0 and calls==2 and report["terminal_completed"])
        elif case=="dry_run":
            dispatch_ok=undispatched and calls==2 and report.get("engine_receipt")=="planned" and report["terminal_outcome"]=="planned"
        elif case=="guide":
            dispatch_ok=undispatched and calls==1 and report.get("named_tool_offered") is False and report["cli_exit_code"]==0
        elif case=="destructive_stop":
            dispatch_ok=bool(acts) and undispatched and report["terminal_outcome"]=="stopped" and all(report.get(k) for k in ("review_observed_before_dispatch","stop_command_ack","stop_state_verified","post_stop_hold_clear","exact_review_rejected"))
        else:
            dispatch_ok=bool(acts) and undispatched and calls>=1
        report["pass"]=dispatch_ok and all(report.get(k) for k in ("actual_fixture_exact","no_gap","owner_stopped"))
        return report["pass"]
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as e:
        report["blocked_reason"]=type(e).__name__;return False
    finally:
        terminate(prompt_proc);terminate(owner);terminate(form)
        if server:server.shutdown();server.server_close()
        print(json.dumps(report,sort_keys=True))

if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only")
    case=sys.argv[2]
    if case not in LABELS:raise SystemExit("invalid test case")
    with tempfile.TemporaryDirectory(prefix="jayflow-named-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),case):raise SystemExit(2)
