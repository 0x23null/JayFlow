"""Actual Windows input of a synthetic canvas; local scripted wire only.

Never invokes a live provider. Separate positive, unconfirmed first-stroke,
and Stop-at-review cases; fail if a remaining stroke lands after uncertainty.
"""
import http.server, json, os, subprocess, sys, tempfile, threading, time
from pathlib import Path
from stroke_block_fixture import fixture_1, foreground, read_json, STROKES, PATH_STROKES
from desktop_smoke import local_env, terminate
from model_pipeline_smoke import daemon_status, read_events
from wire_frame_probe import frame_receipt

def run(exe, root, case, connected=False):
    title, marker, geom, script = fixture_1(root, connected=connected)
    strokes=PATH_STROKES if connected else STROKES
    tool_name="stroke_path" if connected else "action_block"
    if case=="unconfirmed":
        # Deliberately suppress ink for the first released mouse stroke only.
        # Native counts still update, so a tail dispatch cannot hide.
        s=script.read_text(encoding="utf-8")
        orig="$g.DrawLine($pen,$state.x,$state.y,$e.X,$e.Y);$pen.Dispose()"
        if s.count(orig)!=2:raise RuntimeError("unexpected fixture drawing code")
        script.write_text(s.replace(orig,"if($state.down -ne 1){$g.DrawLine($pen,$state.x,$state.y,$e.X,$e.Y)};$pen.Dispose()"),encoding="utf-8")
    env=local_env(root)
    result={"scope":"actual_synthetic_stroke_path_alias_with_scripted_gemini_wire" if connected else "actual_synthetic_stroke_block_with_scripted_gemini_wire","real_model_test":"NOT_RUN",
            "case":case,"fixture_ready":False,"owner_verified":False,"owner_stopped":False,
            "provider_calls":0,"blocks_received":[],"fixture_exact":False,"no_gap":False}
    form=owner=server=prompt_proc=None
    geometry=None; previous_frame=None; stage=0
    lock=threading.Lock()
    stable_snapshots={}

    def owned():
        if form is None or form.poll() is not None:return False
        return all(foreground(title, form.pid))
    def ink():
        return read_json(marker) or {}
    def snapshot_exact(v,n,drawn=None):
        drawn=n if drawn is None else drawn
        endpoints=v.get("endpoints",[])
        return (v.get("down")==n and v.get("up")==n and v.get("moves",0)>=n
                and v.get("ink")==[i<drawn for i in range(5)] and v.get("stray") is False
                and len(endpoints)==n and all(len(e)==4 and all(abs(v-t)<=2 for v,t in zip(e,(*a,*b)))
                    for e,(a,b) in zip(endpoints,strokes[:n])))
    def exact(n,drawn=None):
        return snapshot_exact(ink(),n,drawn)
    def stable_exact(n,drawn,label):
        # ReportInk writes a tiny JSON file in place. Only an unreadable
        # intermediate snapshot may be retried; any valid contradictory
        # count, endpoint or ink value is an immediate test failure.
        deadline=time.monotonic()+1.0
        previous=None
        diag={"unreadable_samples":0,"stable":False,"valid_mismatch":False}
        result[label]=diag
        while time.monotonic()<deadline:
            v=read_json(marker)
            if v is None:
                diag["unreadable_samples"]+=1;previous=None
            elif not snapshot_exact(v,n,drawn):
                diag["valid_mismatch"]=True
                diag["down"]=v.get("down") if type(v.get("down")) is int else None
                diag["up"]=v.get("up") if type(v.get("up")) is int else None
                endpoints=v.get("endpoints")
                diag["endpoint_count"]=len(endpoints) if isinstance(endpoints,list) else None
                actual=v.get("ink")
                diag["ink_count"]=sum(item is True for item in actual) if isinstance(actual,list) else None
                return False
            elif previous is not None:
                diag["stable"]=v==previous
                diag["valid_mismatch"]=v!=previous
                if diag["stable"]:stable_snapshots[label]=v
                return diag["stable"]
            else:previous=v
            time.sleep(.05)
        return False
    def point(p):
        x,y=p; g=geometry
        if not (0<x<g["w"]-1 and 0<y<g["h"]-1): raise ValueError("outside fixture")
        return {"point_1000":{"x":round(1000*(g["x"]+x-g["vx"])/(g["vw"]-1)),
                              "y":round(1000*(g["y"]+y-g["vy"])/(g["vh"]-1))}}
    def action_args(start,end):
        if connected:
            return {"points":[point(strokes[start][0])]+[point(b) for a,b in strokes[start:end]]}
        return {"steps":[{"drag":{"from":point(a),"to":point(b)}} for a,b in strokes[start:end]]}
    def response_receipt(messages, ident):
        for msg in messages:
            for part in msg.get("parts",[]):
                fr=part.get("functionResponse",{})
                if fr.get("id")==ident and fr.get("name")==tool_name:
                    return fr.get("response",{}).get("result")
        return None

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal stage, previous_frame
            try:
                size=int(self.headers.get("Content-Length",0))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size))
                messages=body.get("contents",[])
                with lock:
                    result["provider_calls"]+=1
                    if result["provider_calls"]>4 or title not in json.dumps(messages):
                        self.send_error(409);return
                    previous_frame,cat,latest=frame_receipt(messages,previous_frame)
                    result.setdefault("frame_receipts",[]).append(cat)
                    declarations=[x for g in body.get("tools",[]) for x in g.get("functionDeclarations",[])]
                    block=next((x for x in declarations if x.get("name")==tool_name),{})
                    properties=block.get("parameters",{}).get("properties",{})
                    if connected:
                        fields=properties.get("points",{})
                        valid=(fields.get("maxItems")==4 and fields.get("minItems")==2 and fields.get("items",{}).get("required")==["point_1000"])
                    else:
                        fields=properties.get("steps",{}).get("items",{}).get("properties",{}).get("drag",{}).get("properties",{})
                        valid=all(fields.get(f,{}).get("required")==["point_1000"] for f in ("from","to"))
                    if not latest or not valid:
                        self.send_error(409);return
                    if stage==0:
                        if not owned() or not exact(0):self.send_error(409);return
                        part={"thoughtSignature":"fixture-signature","functionCall":{"id":"block-1","name":tool_name,"args":action_args(0,3)}}
                        stage=1
                    else:
                        receipt=response_receipt(messages,f"block-{stage}")
                        if not isinstance(receipt,dict):self.send_error(409);return
                        outcome=receipt.get("outcome",{})
                        result["blocks_received"].append({"status":outcome.get("status") if outcome.get("status") in {"completed","aborted","planned"} else "other",
                                                         "completed":outcome.get("completed_steps")})
                        if case=="unconfirmed":
                            if stage!=1 or outcome.get("status")!="aborted" or outcome.get("completed_steps")!=1 or not owned() or not exact(1,0):
                                self.send_error(409);return
                            part={"text":"Fixture stroke did not verify; tail was cancelled."};stage=3
                        elif case=="positive":
                            expected=3 if stage==1 else 5
                            if outcome.get("status")!="completed" or outcome.get("completed_steps")!=(3 if stage==1 else 2) or not owned() or not exact(expected):
                                self.send_error(409);return
                            if stage==1:
                                part={"thoughtSignature":"fixture-signature","functionCall":{"id":"block-2","name":tool_name,"args":action_args(3,5)}};stage=2
                            else:
                                part={"text":"Synthetic fixture complete."};stage=3
                        else:self.send_error(409);return
                    wire=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
            except (OSError,ValueError,KeyError,TypeError,AttributeError):
                self.send_error(400)
    try:
        form=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        # Cold PowerShell/WinForms setup can take longer on a new CI host.
        # This waits only for the freshly owned blank fixture before starting
        # the provider/owner. Never retry a dispatched stroke or accept a
        # wrong title, PID, geometry or blank-state marker.
        started=time.monotonic()
        for _ in range(90):
            geometry=read_json(geom)
            title_exact,pid_exact=foreground(title,form.pid)
            alive=form.poll() is None
            marker_valid=read_json(marker) is not None
            blank_exact=exact(0)
            geometry_ok=bool(geometry and geometry.get("monitors")==1 and geometry.get("w",0)>=400 and geometry.get("h",0)>=260)
            result["fixture_predicates"]={"process_alive":alive,"exact_foreground_title":title_exact,
                "exact_foreground_pid":pid_exact,"marker_valid":marker_valid,
                "blank_ink_exact":blank_exact,"geometry_valid":geometry is not None,"geometry_ok":geometry_ok}
            try:
                phase=(root/"fixture-stage.txt").read_text(encoding="utf-8").strip()
            except (OSError,UnicodeError):phase="unavailable"
            result["fixture_launch_stage"]=phase if phase in {"started","assemblies-loaded","dpi-ready","form-ready","shown","ready"} else "unavailable"
            if alive and title_exact and pid_exact and blank_exact and geometry_ok:
                result["fixture_ready"]=True;break
            if not alive:break
            time.sleep(.5)
        result["fixture_preflight_ms"]=round((time.monotonic()-started)*1000)
        if not result["fixture_ready"]:
            result["blocked_phase"]="fixture_preflight"
            raise RuntimeError("fixture blocked")
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"stub.toml"
        mode="step_confirm" if case=="stop_review" else "standard"
        cfg.write_text(f'''version=1
[providers.fixture]
kind="gemini-http"
endpoint="http://127.0.0.1:{server.server_address[1]}/v1beta"
model="fixture-model"
[routing]
brain="fixture"
speech="disabled"
decide="local"
motor="direct"
verify="os"
[control]
execution_mode="{mode}"
review_policy="standard"
action_block_enabled=true
[session_events]
enabled=true
''',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                st=daemon_status(exe,root,env)
                sup=(st.get("session") or {}).get("supervision") or {}
                result["owner_verified"]=(st.get("instance") or {}).get("pid")==owner.pid and (sup.get("review") or {}).get("review_policy")=="standard"
                if result["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        result["owner_preflight"]={"owner_verified":result["owner_verified"],"fixture_foreground":owned(),"blank_exact":exact(0)}
        if not all(result["owner_preflight"].values()):
            result["blocked_phase"]="owner_preflight"
            raise RuntimeError("owner or fixture blocked")
        cursor=max((int(e["stamp"]["sequence"]) for e in read_events(exe,root,env)),default=0)
        cmd=[str(exe),"--config",str(cfg),"run","--text-only","--prompt",f"Draw five lines on the synthetic canvas {title}."]
        review_id=None
        if case=="stop_review":
            prompt_proc=subprocess.Popen(cmd,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            deadline=time.monotonic()+25
            while time.monotonic()<deadline and prompt_proc.poll() is None:
                status=daemon_status(exe,root,env); session=status.get("session") or {}
                if (status.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="reviewing" and session.get("review_id") is not None:
                    review_id=str(session["review_id"]);break
                time.sleep(.1)
            result["exact_review_before_input"]=review_id is not None and exact(0)
            if not result["exact_review_before_input"]:raise RuntimeError("review unavailable")
            stop=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt","/stop"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            result["stop_acknowledged"]=stop.returncode==0
            result["cli_exit_code"]=prompt_proc.wait(10)
            time.sleep(.5)
            status=daemon_status(exe,root,env);session=status.get("session") or {}
            result["stop_state_exact"]=(status.get("instance") or {}).get("pid")==owner.pid and session.get("state")=="terminated"
            result["hold_clear"]=(session.get("supervision") or {}).get("hold") in {"free","released"}
        else:
            completion=subprocess.run(cmd,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=75)
            result["cli_exit_code"]=completion.returncode
        events=read_events(exe,root,env,cursor)
        result["no_gap"]=not any("gap" in e.get("fact",{}) for e in events)
        opened=[x["fact"]["turn_opened"]["origin"] for x in events if "turn_opened" in x.get("fact",{})]
        closed=[x["fact"]["turn_closed"].get("outcome") for x in events if "turn_closed" in x.get("fact",{}) and len(opened)==1 and x["fact"]["turn_closed"].get("origin")==opened[0]]
        result["terminal_outcome"]=closed[0] if len(closed)==1 and closed[0] in {"completed","failed","stopped","cancelled","applied_unverified"} else "missing"
        result["dispatched_count"]=sum(e["fact"]["actuation_settled"].get("dispatch")=="dispatched" for e in events if "actuation_settled" in e.get("fact",{}))
        result["confirmed_count"]=sum(e["fact"]["verification_settled"].get("disposition")=="confirmed" for e in events if "verification_settled" in e.get("fact",{}))
        if case=="stop_review":
            settled=[e["fact"]["review_settled"] for e in events if "review_settled" in e.get("fact",{}) and str(e["fact"]["review_settled"].get("review_id"))==review_id]
            result["review_rejected"]=len(settled)==1 and "rejected" in settled[0].get("disposition",{})
        expected_n=5 if case=="positive" else 1 if case=="unconfirmed" else 0
        expected_drawn=5 if case=="positive" else 0
        result["fixture_exact"]=stable_exact(expected_n,expected_drawn,"terminal_snapshot")
        if (daemon_status(exe,root,env).get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:result["owner_stopped"]=owner.wait(timeout=10)==0
        result["no_late_input_after_shutdown"]=(stable_exact(expected_n,expected_drawn,"shutdown_snapshot")
            and "terminal_snapshot" in stable_snapshots
            and stable_snapshots["terminal_snapshot"]==stable_snapshots["shutdown_snapshot"])
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as e:
        result["blocked_reason"]=type(e).__name__
    finally:
        terminate(prompt_proc);terminate(owner);terminate(form)
        if server:server.shutdown();server.server_close()
    common=all(result.get(k) for k in ("fixture_ready","owner_verified","owner_stopped","fixture_exact","no_gap","no_late_input_after_shutdown"))
    if case=="positive":
        passed=common and result["cli_exit_code"]==0 and result["provider_calls"]==3 and result["terminal_outcome"]=="completed" and result["dispatched_count"]==5 and result["confirmed_count"]==5
    elif case=="unconfirmed":
        passed=common and result["dispatched_count"]==1 and result["confirmed_count"]==0 and result["blocks_received"]==[{"status":"aborted","completed":1}]
    else:
        passed=common and all(result.get(k) for k in ("exact_review_before_input","stop_acknowledged","stop_state_exact","hold_clear","review_rejected")) and result["terminal_outcome"]=="stopped" and result["dispatched_count"]==0
    result["stroke_block_pipeline"]="VERIFIED_WITH_SCRIPTED_STUB" if passed else "BLOCKED_OR_FAIL"
    print(json.dumps(result,sort_keys=True),flush=True)
    return passed

if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise SystemExit("Disposable GitHub-hosted Windows only")
    case=sys.argv[2]
    if case not in {"positive","unconfirmed","stop_review"}:raise SystemExit("Invalid case")
    with tempfile.TemporaryDirectory(prefix="jayflow-stroke-block-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),case,connected="--path" in sys.argv[3:]):raise SystemExit(2)
