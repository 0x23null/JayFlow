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
        "disabled":"QA Disabled","hidden":"QA Hidden","missing":"QA Not Present"}
COUNTERS=("unique","duplicate_a","duplicate_b","disabled","hidden")

def run(exe,root,case):
    nonce=secrets.token_hex(6)
    title="JayFlow Named Button Fixture "+nonce
    marker=root/"clicks.json";script=root/"buttons.ps1";stage_file=root/"fixture-stage.txt";errors=root/"fixture-errors.txt"
    esc=lambda p:str(p).replace("'","''")
    # Use ordinary compiled WinForms events rather than PowerShell closure scope.
    # Synthetic fixture only: all click counters are fixed non-user data.
    script.write_text(f"""
$ErrorActionPreference='Stop'
[IO.File]::WriteAllText('{esc(stage_file)}','started')
try {{
 Add-Type -AssemblyName System.Windows.Forms
 Add-Type -AssemblyName System.Drawing
 Add-Type -ReferencedAssemblies @('System.Windows.Forms.dll','System.Drawing.dll') -TypeDefinition @'
using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Windows.Forms;
using System.Collections.Generic;
public static class JFNamedFixture {{
 public static void Run(string title,string output,string stage) {{
  var state=new Dictionary<string,int>{{{{"unique",0}},{{"duplicate_a",0}},{{"duplicate_b",0}},{{"disabled",0}},{{"hidden",0}}}};
  Action report=delegate {{
   var b=new StringBuilder("{{");
   bool first=true;
   foreach(var pair in state) {{ if(!first)b.Append(",");first=false;b.Append('"').Append(pair.Key).Append('"').Append(':').Append(pair.Value); }}
   b.Append("}}"); File.WriteAllText(output,b.ToString(),new UTF8Encoding(false));
  }};
  using(var form=new Form()) {{
   form.Text=title;form.ClientSize=new Size(500,320);
   form.StartPosition=FormStartPosition.CenterScreen;form.TopMost=true;form.AutoScaleMode=AutoScaleMode.None;
   Action<string,string,int,int,bool,bool> add=delegate(string id,string text,int x,int y,bool enabled,bool visible) {{
    var btn=new Button();btn.Name=id;btn.Text=text;btn.AccessibleName=text;
    btn.Location=new Point(x,y);btn.Size=new Size(170,40);btn.Enabled=enabled;btn.Visible=visible;
    btn.Click+=delegate {{state[id]++;btn.UseVisualStyleBackColor=false;btn.BackColor=Color.LightGreen;btn.Refresh();report();}};
    form.Controls.Add(btn);
   }};
   add("unique","QA Unique",30,30,true,true);
   add("duplicate_a","QA Duplicate",30,90,true,true);
   add("duplicate_b","QA Duplicate",240,90,true,true);
   add("disabled","QA Disabled",30,150,false,true);
   add("hidden","QA Hidden",30,210,true,false);
   File.WriteAllText(stage,"controls_ready");
   form.Shown+=delegate {{form.Activate();report();File.WriteAllText(stage,"shown");}};
   Application.Run(form);
  }}
 }}
}}
'@
 [IO.File]::WriteAllText('{esc(stage_file)}','compiled')
 [JFNamedFixture]::Run('{title}','{esc(marker)}','{esc(stage_file)}')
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
    form=owner=server=None;calls=0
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
                if nonce not in json.dumps(messages) or "click_named_button" not in names:
                    self.send_error(400);return
                if calls==0:
                    if not owned() or not exact():self.send_error(409);return
                    part={"functionCall":{"id":"fixture-click","name":"click_named_button","args":{"name":LABELS[case]}}}
                elif calls==1:
                    result={}
                    for msg in messages:
                        for part in msg.get("parts",[]):
                            fr=part.get("functionResponse",{})
                            if fr.get("id")=="fixture-click":result=fr.get("response",{}).get("result",{})
                    status=result.get("status")
                    report["engine_receipt"]=status if status in {"verified","executed","applied_unverified","failed","nack"} else "unknown"
                    part={"text":"Fixture action checked."}
                else:self.send_error(409);return
                calls+=1
                wire=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
            except (ValueError,OSError,TypeError,KeyError,AttributeError):self.send_error(400)
    env=local_env(root)
    fixture_env={k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","SYSTEMDRIVE","NUMBER_OF_PROCESSORS","PROCESSOR_ARCHITECTURE",
        "USERNAME","USERDOMAIN","SESSIONNAME","OS","HOME","USERPROFILE","APPDATA","LOCALAPPDATA","TEMP","TMP","PROGRAMFILES","PROGRAMFILES(X86)","PROGRAMW6432"}}
    try:
        with errors.open("wb") as err:
            form=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],
                                  cwd=root,env=fixture_env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=err,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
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
execution_mode = "standard"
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
        result=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",
                               f"Click the named test button {LABELS[case]}. Fixture {nonce}."],cwd=root,env=env,
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=45)
        report["cli_exit_code"]=result.returncode
        events=read_events(exe,root,env,cursor)
        acts=[e["fact"]["actuation_settled"] for e in events if "actuation_settled" in e.get("fact",{})]
        report["dispatch_categories"]=[a.get("dispatch") if a.get("dispatch") in ("dispatched","not_dispatched","partial","uncertain","already_satisfied") else "other" for a in acts]
        report["no_gap"]=not any("gap" in e.get("fact",{}) for e in events)
        opened=[e["fact"]["turn_opened"].get("origin") for e in events if "turn_opened" in e.get("fact",{})]
        closed=[e["fact"]["turn_closed"].get("outcome") for e in events if "turn_closed" in e.get("fact",{}) and len(opened)==1 and e["fact"]["turn_closed"].get("origin")==opened[0]]
        report["terminal_completed"]=closed==["completed"]
        report["actual_fixture_exact"]=owned() and exact(1 if case=="unique" else 0)
        status=daemon_status(exe,root,env)
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        positive=case=="unique"
        dispatch_ok=(report["dispatch_categories"]==["dispatched"] and result.returncode==0 and calls==2 and report["terminal_completed"]) if positive else (bool(acts) and all(a.get("dispatch")=="not_dispatched" for a in acts) and calls>=1)
        report["pass"]=dispatch_ok and all(report.get(k) for k in ("actual_fixture_exact","no_gap","owner_stopped"))
        return report["pass"]
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as e:
        report["blocked_reason"]=type(e).__name__;return False
    finally:
        terminate(owner);terminate(form)
        if server:server.shutdown();server.server_close()
        print(json.dumps(report,sort_keys=True))

if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only")
    case=sys.argv[2]
    if case not in LABELS:raise SystemExit("invalid test case")
    with tempfile.TemporaryDirectory(prefix="jayflow-named-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),case):raise SystemExit(2)
