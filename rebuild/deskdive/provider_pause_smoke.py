"""Actual disposable Windows owner pause on scripted upstream 503; no API, no input.
Native HUD visibility and Stop are checked; text rendering is covered separately
by the surface layout unit test, not a screenshot assertion.
"""
import hashlib,http.server,json,os,subprocess,sys,tempfile,threading,time
from pathlib import Path
from stroke_block_fixture import fixture_1, foreground, read_json
from desktop_smoke import local_env, terminate
from model_pipeline_smoke import daemon_status, read_events

def run(exe, root):
    title,marker,geom,script=fixture_1(root,connected=True)
    env=local_env(root)
    report={"scope":"actual_native_provider_failure_with_scripted_gemini_wire","real_model_test":"NOT_RUN","fixture_ready":False,"owner_verified":False,"owner_stopped":False,"calls":0}
    owner=form=server=None
    prior=None;lock=threading.Lock()
    def blank():
        d=read_json(marker)
        g=read_json(geom)
        return bool(form and form.poll() is None and all(foreground(title,form.pid)) and d and g
                    and g.get("monitors")==1 and d.get("down")==0 and d.get("up")==0
                    and d.get("ink")==[False]*5 and d.get("endpoints")==[] and d.get("stray") is False)
    class Stub(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal prior
            try:
                n=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<n<=12*1024*1024:
                    self.send_error(400);return
                raw=self.rfile.read(n);body=json.loads(raw)
                if title not in json.dumps(body.get("contents",[])) or not blank():
                    self.send_error(409);return
                with lock:
                    report["calls"]+=1
                    if report["calls"]>2:self.send_error(409);return
                    digest=hashlib.sha256(raw).digest()
                    if prior is not None:report["identical_retry"]=prior==digest
                    prior=digest
                self.send_response(503)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length","2")
                self.end_headers();self.wfile.write(b"{}")
            except (ValueError,OSError,TypeError):self.send_error(400)
    try:
        form=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(90):
            if blank():report["fixture_ready"]=True;break
            if form.poll() is not None:break
            time.sleep(.5)
        if not report["fixture_ready"]:raise RuntimeError("fixture_preflight")
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Stub)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"stub.toml"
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
[control]
execution_mode = "standard"
review_policy = "standard"
[logging]
max_file_bytes = 0
[session_events]
enabled = true
''',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                st=daemon_status(exe,root,env)
                sup=(st.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(st.get("instance") or {}).get("pid")==owner.pid and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")=="standard"
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        if not report["owner_verified"] or not blank():raise RuntimeError("owner_preflight")
        cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0)
        r=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",f"Describe the blank synthetic canvas. Fixture {title}."],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=45)
        report["cli_exit_code"]=r.returncode
        st=daemon_status(exe,root,env);session=st.get("session") or {}
        report["paused_error"]=(st.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="paused" and session.get("error_pause") is True
        report["blank_after_failure"]=blank()
        events=read_events(exe,root,env,cursor)
        opens=[e["fact"]["turn_opened"].get("origin") for e in events if "turn_opened" in e.get("fact",{})]
        closed=[e["fact"]["turn_closed"].get("outcome") for e in events if "turn_closed" in e.get("fact",{}) and len(opens)==1 and e["fact"]["turn_closed"].get("origin")==opens[0]]
        report["terminal_failed"]=closed==["failed"]
        report["no_event_gap"]=not any("gap" in e.get("fact",{}) for e in events)
        report["dispatch_count"]=sum(1 for e in events if e.get("fact",{}).get("actuation_settled",{}).get("dispatch")=="dispatched")
        if (st.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        report["blank_after_shutdown"]=blank()
        return (r.returncode!=0 and report["calls"]==2 and report["dispatch_count"]==0
                and all(report.get(k) for k in ("identical_retry","paused_error","blank_after_failure","terminal_failed","no_event_gap","owner_stopped","blank_after_shutdown")))
    except (RuntimeError,OSError,ValueError,subprocess.TimeoutExpired) as e:
        report["blocked_reason"]=type(e).__name__;return False
    finally:
        terminate(owner);terminate(form)
        if server:server.shutdown();server.server_close()
        print(json.dumps(report,sort_keys=True))
if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":raise SystemExit("Disposable GitHub-hosted Windows only")
    with tempfile.TemporaryDirectory(prefix="jayflow-provider-pause-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder)):raise SystemExit(2)
