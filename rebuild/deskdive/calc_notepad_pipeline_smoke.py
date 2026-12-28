"""Native cross-app goal on disposable Windows: calculate and write the
independently observed result into an owned blank Notepad. Scripted provider,
no user files, credentials, downloads, clipboard or saving."""
import ctypes as c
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
from model_pipeline_smoke import daemon_status
from notepad_pipeline_smoke import NativeProcess, Editor
from calculator_pipeline_smoke import Calculator, KEYS, EXPECTED
from paint_pipeline_smoke import Surface

VALID={"verified","executed","applied_unverified"}

def launch(path,args,root):
    return subprocess.Popen([str(path),*args],cwd=root,stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

def run(exe,root):
    nonce="JFCross"+secrets.token_hex(5)
    doc=root/(nonce+".txt");doc.write_bytes(b"")
    env=local_env(root)
    report={"scope":"actual_windows_calculator_notepad_cross_app",
            "real_model_test":"NOT_RUN","fixture_ready":False,"owner_verified":False,
            "owner_stopped":False,"prompt_completed":False,"steps":[]}
    note_app=calc_app=owner=server=native=note_handle=editor=calc=None
    note_title=None;stage=0;result_value=None;expected_text=None
    lock=threading.Lock()

    def own_note_title():
        if not editor or editor.read()!="":return None
        hwnd=native.u.GetForegroundWindow()
        title=c.create_unicode_buffer(512)
        native.u.GetWindowTextW(hwnd,title,len(title))
        return title.value if nonce in title.value and "notepad" in title.value.lower() else None

    def status_of(messages,ident):
        for msg in messages:
            for p in msg.get("parts",[]):
                fr=p.get("functionResponse",{})
                if fr.get("id")==ident:
                    result=fr.get("response",{}).get("result",{})
                    status=result.get("status")
                    return status if status in VALID|{"failed","nack"} else "unknown"
        return "missing"

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal stage,result_value,expected_text
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size))
                messages=body.get("contents",[])
                tools=[d for t in body.get("tools",[]) for d in t.get("functionDeclarations",[])]
                names={d.get("name") for d in tools}
                semantic=next((d for d in tools if d.get("name")=="semantic_action"),{})
                intents=semantic.get("parameters",{}).get("properties",{}).get("intent",{}).get("enum",[])
                if nonce not in json.dumps(messages) or not {"key","text","semantic_action"}.issubset(names) or "focus_window" not in intents:
                    self.send_error(400);return
                with lock:
                    if stage<=len(KEYS):
                        read=calc.read()
                        expected=EXPECTED[stage-1] if stage else 0
                        exact=bool(read and read.get("value")==expected)
                        if stage:
                            status=status_of(messages,f"calc-{stage}")
                            report["steps"].append({"step":f"calc-{stage}","display_exact":exact,"receipt":status})
                            if status not in VALID or not exact:
                                self.send_error(409);return
                        if not exact:
                            self.send_error(409);return
                        if stage<len(KEYS):
                            stage+=1
                            part={"functionCall":{"id":f"calc-{stage}","name":"key","args":{"chord":[KEYS[stage-1]]}}}
                        else:
                            # Use the independently observed actual value, not
                            # the scripted model's mental arithmetic answer.
                            result_value=read["value"]
                            expected_text=f"Kết quả: {result_value}"
                            report["calculator_result_exact"]=result_value==42
                            stage+=1
                            part={"functionCall":{"id":"focus-note","name":"semantic_action","args":{
                                "intent":"focus_window","target":note_title,"expected_effect":"Focus the owned blank Notepad document"}}}
                    elif stage==len(KEYS)+1:
                        status=status_of(messages,"focus-note")
                        deadline=time.monotonic()+3
                        while time.monotonic()<deadline and editor.read()!="":
                            time.sleep(.1)
                        exact=editor.read()==""
                        report["steps"].append({"step":"focus-note","owned_blank_editor":exact,"receipt":status})
                        if status not in VALID or not exact:
                            self.send_error(409);return
                        stage+=1
                        part={"functionCall":{"id":"write-note","name":"text","args":{"text":expected_text}}}
                    elif stage==len(KEYS)+2:
                        status=status_of(messages,"write-note")
                        exact=editor.read()==expected_text
                        report["steps"].append({"step":"write-note","text_exact":exact,"receipt":status})
                        if status not in VALID or not exact:
                            self.send_error(409);return
                        stage+=1;part={"text":"The calculator result is written in Notepad."}
                    else:
                        self.send_error(409);return
                    data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            except (OSError,ValueError,TypeError,KeyError,AttributeError):
                self.send_error(400)

    try:
        system=Path(os.environ["SystemRoot"])/"System32"
        if not (system/"notepad.exe").is_file() or not (system/"calc.exe").is_file():
            report["blocked_reason"]="native_app_unavailable";return True
        # Set the fixture's physical-pixel awareness; normal disposable app
        # environment, separate isolated agent config, no external provider.
        Surface()
        native=NativeProcess();before=native.snapshot()
        note_app=launch(system/"notepad.exe",[str(doc)],root)
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            if editor is None:
                pid,note_handle=native.qualify(before,nonce)
                if pid:editor=Editor(pid,nonce)
            note_title=own_note_title()
            if note_title:break
            time.sleep(.25)
        if not note_title:
            report["blocked_reason"]="owned_blank_notepad_unavailable";return True
        report["notepad_owned_preflight"]=True
        before=native.snapshot();calc=Calculator(native,before)
        calc_app=launch(system/"calc.exe",[],root)
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            if calc.hwnd or calc.qualify():
                read=calc.read()
                if read and read["value"]==0:
                    report["fixture_ready"]=True;break
            time.sleep(.25)
        if not report["fixture_ready"]:
            report["blocked_reason"]="owned_calculator_display_unavailable";return True
        report["calculator_owned_preflight"]=True
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"stub.toml"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "gemini-http"\nendpoint = "http://127.0.0.1:{server.server_address[1]}/v1beta"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n',encoding="utf-8")
        owner=subprocess.Popen([str(exe),"--config",str(cfg),"daemon","run"],cwd=root,env=env,
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if owner.poll() is not None:break
            try:
                status=daemon_status(exe,root,env)
                sup=(status.get("session") or {}).get("supervision") or {}
                report["owner_verified"]=(status.get("instance") or {}).get("pid")==owner.pid and sup.get("hud_visible") is True and (sup.get("review") or {}).get("review_policy")=="standard"
                if report["owner_verified"]:break
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(.5)
        if not report["owner_verified"] or not calc.active():raise RuntimeError("owner_or_calculator_unavailable")
        # No harness focus or input after prompt. Natural high-level goal,
        # provider fixture's native actions separately verified by app state.
        result=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",
                               f"Tính 25 + 17 bằng Calculator, ghi kết quả vào Notepad đang mở. Fixture {nonce}."],
                              cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,timeout=120)
        report["cli_exit_code"]=result.returncode
        report["notepad_result_exact"]=expected_text is not None and editor.read()==expected_text
        report["disk_document_unchanged"]=doc.read_bytes()==b""
        report["prompt_completed"]=result.returncode==0 and stage==len(KEYS)+3
        status=daemon_status(exe,root,env)
        session=status.get("session") or {}
        report["owner_state_after_prompt"]=session.get("state")
        report["review_pending_after_prompt"]=session.get("review_id") is not None
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        return all(report.get(k) for k in ("calculator_result_exact","notepad_result_exact","disk_document_unchanged","prompt_completed","owner_stopped")) and len(report["steps"])==len(KEYS)+2
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__;return not report["fixture_ready"]
    finally:
        terminate(owner)
        if calc:calc.cleanup()
        if native:native.cleanup(note_handle)
        terminate(calc_app);terminate(note_app)
        if server:server.shutdown();server.server_close()
        report["cross_app_pipeline"]=("BLOCKED" if not report["fixture_ready"] else
            "VERIFIED_WITH_SCRIPTED_STUB" if all(report.get(k) for k in ("calculator_result_exact","notepad_result_exact","disk_document_unchanged","prompt_completed","owner_stopped")) and len(report["steps"])==len(KEYS)+2 else "FAIL")
        print(json.dumps(report,sort_keys=True))

if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-native-cross-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder)):raise SystemExit(2)
