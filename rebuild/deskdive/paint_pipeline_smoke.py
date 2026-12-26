"""Optional actual Microsoft Paint smoke on a disposable Windows CI runner.

Opens only an owned, generated BMP. An independent GDI readback locates four
unique canvas fiducials and verifies every intended stroke. The loopback
Gemini-wire model is scripted, not live AI. Never logs screenshots or uses a
provider credential. If classic Paint is absent/unowned, report BLOCKED
before dispatch; if a verified fixture fails a step, fail the test.
"""
import ctypes as c
from ctypes import wintypes as w
import http.server
import json
import os
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import tempfile
import threading
import time

from desktop_smoke import local_env, terminate
from model_pipeline_smoke import daemon_status
from wire_frame_probe import frame_receipt

W,H=360,240
ANCHORS=[(15,15,(215,35,131)),(345,15,(26,194,111)),
         (15,225,(40,70,209)),(345,225,(231,181,42))]
STROKES=[((75,60),(285,60)),((120,100),(120,155)),
         ((240,100),(240,155)),((100,190),(260,190))]

# Original simple side-profile dog, fully inside the disposable Paint BMP.
# This fixture tests native multi-stroke actuation, not live model planning.
DOG_OUTLINE=[(55,105),(82,82),(100,62),(126,87),(232,87),(278,58),
             (287,67),(251,109),(249,185),(235,185),(228,147),(152,147),
             (143,185),(130,185),(129,126),(76,124),(55,113),(55,105)]
DOG_STROKES=list(zip(DOG_OUTLINE,DOG_OUTLINE[1:]))+[
    ((102,79),(113,104)),((113,104),(129,88)),((84,95),(92,95)),((64,110),(76,110))]


def bitmap(path):
    stride=(W*3+3)&~3
    buf=bytearray(b"\xff"*(stride*H))
    for cx,cy,rgb in ANCHORS:
        for y in range(cy-4,cy+5):
            for x in range(cx-4,cx+5):
                i=(H-1-y)*stride+x*3
                buf[i:i+3]=bytes(reversed(rgb))
    path.write_bytes(struct.pack("<2sIHHI",b"BM",54+len(buf),0,0,54)
        +struct.pack("<IiiHHIIiiII",40,W,H,1,24,0,len(buf),0,0,0,0)+buf)


class Surface:
    def __init__(self):
        self.u=c.WinDLL("user32",use_last_error=True)
        self.g=c.WinDLL("gdi32",use_last_error=True)
        self.u.SetProcessDpiAwarenessContext.argtypes=[c.c_void_p]
        self.u.SetProcessDpiAwarenessContext(c.c_void_p(-4))
        self.bind(self.u,"GetForegroundWindow",[],w.HWND)
        self.bind(self.u,"GetWindowTextW",[w.HWND,w.LPWSTR,c.c_int],c.c_int)
        self.bind(self.u,"GetWindowThreadProcessId",[w.HWND,c.POINTER(w.DWORD)],w.DWORD)
        self.bind(self.u,"GetWindowRect",[w.HWND,c.POINTER(w.RECT)],w.BOOL)
        self.bind(self.u,"GetSystemMetrics",[c.c_int],c.c_int)
        self.bind(self.u,"GetDC",[w.HWND],c.c_void_p)
        self.bind(self.u,"ReleaseDC",[w.HWND,c.c_void_p],c.c_int)
        self.bind(self.g,"CreateCompatibleDC",[c.c_void_p],c.c_void_p)
        self.bind(self.g,"CreateCompatibleBitmap",[c.c_void_p,c.c_int,c.c_int],c.c_void_p)
        self.bind(self.g,"SelectObject",[c.c_void_p,c.c_void_p],c.c_void_p)
        self.bind(self.g,"BitBlt",[c.c_void_p,c.c_int,c.c_int,c.c_int,c.c_int,c.c_void_p,c.c_int,c.c_int,w.DWORD],w.BOOL)
        self.bind(self.g,"GetDIBits",[c.c_void_p,c.c_void_p,w.UINT,w.UINT,c.c_void_p,c.c_void_p,w.UINT],c.c_int)
        self.bind(self.g,"DeleteObject",[c.c_void_p],w.BOOL)
        self.bind(self.g,"DeleteDC",[c.c_void_p],w.BOOL)
        self.virtual=tuple(self.u.GetSystemMetrics(k) for k in (76,77,78,79))
        if self.u.GetSystemMetrics(80)!=1 or min(self.virtual[2:])<400:
            raise RuntimeError("unsupported_display")

    @staticmethod
    def bind(lib,name,args,ret):
        fn=getattr(lib,name);fn.argtypes=args;fn.restype=ret

    def owned(self,pid,nonce):
        hwnd=self.u.GetForegroundWindow()
        owner=w.DWORD()
        if not hwnd or not self.u.GetWindowThreadProcessId(hwnd,c.byref(owner)) or owner.value!=pid:
            return None
        title=c.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd,title,len(title))
        if nonce not in title.value or "paint" not in title.value.lower():
            return None
        rect=w.RECT()
        if not self.u.GetWindowRect(hwnd,c.byref(rect)):return None
        vx,vy,vw,vh=self.virtual
        x0,y0=max(vx,rect.left),max(vy,rect.top)
        x1,y1=min(vx+vw,rect.right),min(vy+vh,rect.bottom)
        if not (0<x1-x0<=4096 and 0<y1-y0<=4096):return None
        return hwnd,(x0,y0,x1-x0,y1-y0)

    def park_fixture_pointer(self,pid,nonce,geometry):
        """Test setup only, before owner/provider startup. Move the cursor
        to a known blank point inside the exact newly owned Paint canvas.
        Never click, change app settings or move after sending a prompt."""
        owned=self.owned(pid,nonce)
        if not owned:return False
        hwnd,_=owned
        x,y=project(geometry,(25,40))
        vx,vy,vw,vh=self.virtual
        if not (vx<x<vx+vw-1 and vy<y<vy+vh-1):return False
        u=self.u
        self.bind(u,"WindowFromPoint",[w.POINT],w.HWND)
        self.bind(u,"GetAncestor",[w.HWND,w.UINT],w.HWND)
        self.bind(u,"SetCursorPos",[c.c_int,c.c_int],w.BOOL)
        self.bind(u,"GetCursorPos",[c.POINTER(w.POINT)],w.BOOL)
        self.bind(u,"GetAsyncKeyState",[c.c_int],c.c_short)
        target=u.WindowFromPoint(w.POINT(x,y))
        if not target or u.GetAncestor(target,2)!=hwnd or self.owned(pid,nonce)!=owned:return False
        if any(u.GetAsyncKeyState(button)&0x8000 for button in (1,2,4,5,6)):return False
        if not u.SetCursorPos(x,y):return False
        pos=w.POINT()
        return bool(u.GetCursorPos(c.byref(pos)) and (pos.x,pos.y)==(x,y) and self.owned(pid,nonce)==owned)

    def capture(self,pid,nonce):
        owned=self.owned(pid,nonce)
        if not owned:return None
        hwnd,(x,y,width,height)=owned
        dc=self.u.GetDC(None)
        if not dc:return None
        mem=bmp=old=None
        try:
            mem=self.g.CreateCompatibleDC(dc)
            if not mem:return None
            bmp=self.g.CreateCompatibleBitmap(dc,width,height)
            if not bmp:return None
            old=self.g.SelectObject(mem,bmp)
            if not old:return None
            ok=self.g.BitBlt(mem,0,0,width,height,dc,x,y,0x00CC0020)
            self.g.SelectObject(mem,old);old=None
            if not ok:return None
            hdr=c.create_string_buffer(struct.pack("<IiiHHIIiiII",40,width,-height,1,32,0,0,0,0,0,0))
            data=c.create_string_buffer(width*height*4)
            if self.g.GetDIBits(dc,bmp,0,height,data,hdr,0)!=height:return None
            if self.owned(pid,nonce)!=owned:return None
            return (x,y,width,height,data.raw)
        finally:
            if old:self.g.SelectObject(mem,old)
            if bmp:self.g.DeleteObject(bmp)
            if mem:self.g.DeleteDC(mem)
            self.u.ReleaseDC(None,dc)


def locate(frame,anchors=ANCHORS):
    x,y,width,height,pixels=frame
    centers=[]
    for _,_,rgb in anchors:
        pattern=bytes(reversed(rgb));positions=[];i=0
        while True:
            i=pixels.find(pattern,i)
            if i<0:break
            if i%4==0:
                k=i//4;positions.append((k%width,k//width))
                if len(positions)>1600:return None
            i+=1
        if len(positions)<9:return None
        xs,ys=zip(*positions)
        if not (3<=max(xs)-min(xs)<=35 and 3<=max(ys)-min(ys)<=35):return None
        centers.append((x+(min(xs)+max(xs))/2,y+(min(ys)+max(ys))/2))
    a,b,d,e=centers
    sx=(b[0]-a[0])/330;sy=(d[1]-a[1])/210
    if not (.5<=sx<=2 and .5<=sy<=2 and abs(sx-sy)<.04
            and abs(a[1]-b[1])<=2 and abs(a[0]-d[0])<=2
            and abs(b[0]-e[0])<=2 and abs(d[1]-e[1])<=2):return None
    return (a[0]-15*sx,a[1]-15*sy,sx,sy)


def project(geometry,point):
    x,y,sx,sy=geometry
    return round(x+point[0]*sx),round(y+point[1]*sy)


def ink(frame,geometry):
    x,y,width,height,pixels=frame
    results=[]
    for a,b in STROKES:
        hits=0
        for step in range(1,10):
            t=step/10
            p=project(geometry,(a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t))
            xx,yy=p[0]-x,p[1]-y
            if not (3<=xx<width-3 and 3<=yy<height-3):return None
            found=False
            for dy in range(-2,3):
                for dx in range(-2,3):
                    i=((yy+dy)*width+xx+dx)*4
                    if max(pixels[i:i+3])<180:found=True
            hits+=int(found)
        results.append(hits)
    return results


def dog_pixels(frame,geometry,stage,baseline=frozenset()):
    """Independently qualify the cumulative intended path and all unexpected
    dark pixels inside the original BMP. Only inset line samples score each
    segment so adjoining endpoints do not falsely count as another stroke."""
    x,y,width,height,pixels=frame
    allowed=set();planned=set()
    def black(px,py):
        xx,yy=px-x,py-y
        if not (0<=xx<width and 0<=yy<height):return False
        i=(yy*width+xx)*4
        return max(pixels[i:i+3])<180
    counts=[]
    for idx,(a,b) in enumerate(DOG_STROKES):
        px,py=project(geometry,a);qx,qy=project(geometry,b)
        length=max(abs(qx-px),abs(qy-py),1)
        for t in range(length+1):
            cx=round(px+(qx-px)*t/length);cy=round(py+(qy-py)*t/length)
            for dy in range(-3,4):
                for dx in range(-3,4):
                    point=(cx+dx,cy+dy)
                    planned.add(point)
                    if idx<stage:allowed.add(point)
        hits=0
        for t in (.24,.32,.40,.48,.56,.64,.72,.80):
            cx=round(px+(qx-px)*t);cy=round(py+(qy-py)*t)
            hits+=int(any(black(cx+dx,cy+dy) for dx in range(-2,3) for dy in range(-2,3)))
        counts.append(hits)
    left,top=project(geometry,(3,3));right,bottom=project(geometry,(W-4,H-4))
    if not(x<=left<right<x+width and y<=top<bottom<y+height):return None
    dark=set()
    for py in range(top,bottom+1):
        for px in range(left,right+1):
            if black(px,py):dark.add((px,py))
    stray=len(dark-allowed-baseline)
    # Any preexisting dark pixels may only be frozen from the independently
    # verified blank fixture, bounded, unchanged across two captures, and
    # disjoint from every planned segment. Never absorb a new stray pixel.
    return {"counts":counts,"unexpected_dark_pixels":stray,
            "dark_pixels":frozenset(dark),"overlaps_plan":bool(dark&planned),
            "exact":all(n>=7 for n in counts[:stage]) and stray==0 and not bool(baseline&planned)}


def run(exe,root,dog=False):
    env=local_env(root)
    strokes=DOG_STROKES if dog else STROKES
    nonce="JFPaint"+secrets.token_hex(6)
    path=root/(nonce+".bmp")
    report={"scope":"actual_microsoft_paint_with_scripted_gemini_wire",
            "real_model_test":"NOT_RUN","drawing":"dog_outline" if dog else "four_strokes","paint_available":False,"fixture_ready":False,
            "owner_verified":False,"owner_stopped":False,"steps":[]}
    paint=owner=server=None;stage=0;geometry=None;surface=None
    dog_baseline=None;baseline_candidate=None;baseline_geometry=None
    recovery_stage=None;recovery_observation=None
    previous_frame=None
    lock=threading.Lock()

    def observe(n):
        nonlocal dog_baseline,baseline_candidate,baseline_geometry
        frame=surface.capture(paint.pid,nonce)
        if not frame:return False
        found=locate(frame)
        if found!=geometry:return False
        if dog:
            evidence=dog_pixels(frame,geometry,n,dog_baseline or frozenset())
            if evidence is None:return False
            if dog_baseline is None:
                # Before owner/model startup, calibrate a tiny stable screen
                # artifact only outside the future drawing, not a moved or
                # painted pixel. Never update after any input.
                dark=evidence["dark_pixels"]
                report["preflight_dark_pixel_count"]=len(dark)
                report["preflight_dark_overlaps_drawing"]=evidence["overlaps_plan"]
                if n!=0 or len(dark)>8 or evidence["overlaps_plan"] or any(evidence["counts"]):
                    baseline_candidate=None;baseline_geometry=None
                    return False
                if baseline_candidate!=dark or baseline_geometry!=geometry:
                    baseline_candidate=dark;baseline_geometry=geometry
                    return False
                dog_baseline=dark
                report["frozen_baseline_dark_pixels"]=len(dog_baseline)
                evidence=dog_pixels(frame,geometry,n,dog_baseline)
            report["drawing_pixels"]={"stage":n,"verified_segments":sum(v>=7 for v in evidence["counts"][:n]),
                                      "unexpected_dark_pixels":evidence["unexpected_dark_pixels"]}
            return bool(evidence["exact"])
        counts=ink(frame,geometry)
        if counts is None:return False
        return all(c>=7 if i<n else c==0 for i,c in enumerate(counts))

    def norm(point):
        x,y=project(geometry,point)
        vx,vy,vw,vh=surface.virtual
        if not (vx<x<vx+vw-1 and vy<y<vy+vh-1):raise ValueError()
        return {"point_1000":{"x":round((x-vx)*1000/(vw-1)),"y":round((y-vy)*1000/(vh-1))}}

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            nonlocal stage,recovery_stage,recovery_observation,previous_frame
            try:
                size=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1beta/models/fixture-model:generateContent" or not 0<size<=12*1024*1024:
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size));messages=body.get("contents",[])
                declarations=[d for tool in body.get("tools",[]) for d in tool.get("functionDeclarations",[])]
                if nonce not in json.dumps(messages) or not any(d.get("name")=="drag" for d in declarations):
                    self.send_error(400);return
                with lock:
                    previous_frame, category, latest=frame_receipt(messages,previous_frame)
                    report.setdefault("gemini_frame_receipts",[]).append(category)
                    if not latest:
                        self.send_error(409);return
                    def result_for(ident):
                        for msg in messages:
                            for part in msg.get("parts",[]):
                                fr=part.get("functionResponse",{})
                                if fr.get("id")==ident:
                                    return fr.get("response",{}).get("result",{})
                        return {}
                    if dog and recovery_stage==stage:
                        result=result_for(f"recover-{stage}")
                        fresh=result.get("observation_id")
                        entry=report["steps"][-1]
                        entry["fresh_inspect_reconciled"]=(result.get("status") in {"executed","verified"} and
                            isinstance(fresh,int) and fresh>0 and fresh!=recovery_observation and observe(stage))
                        if not entry["fresh_inspect_reconciled"]:
                            self.send_error(409);return
                        recovery_stage=None;recovery_observation=None
                    elif stage:
                        result=result_for(f"paint-{stage}")
                        status=result.get("status")
                        actual=observe(stage)
                        verdict=result.get("verdict")
                        entry={"step":stage,"ink_verified":actual,
                            "engine_receipt":status if status in ("verified","executed","applied_unverified","failed","nack") else "unknown",
                            "engine_reason":str(result.get("reason",""))[:100],
                            "engine_verdict":next(iter(verdict),None) if isinstance(verdict,dict) else None}
                        report["steps"].append(entry)
                        if not actual or status not in ("verified","executed","applied_unverified"):
                            self.send_error(409);return
                        if dog and status=="applied_unverified":
                            observation=result.get("observation_id")
                            if not any(d.get("name")=="inspect" for d in declarations) or not isinstance(observation,int) or observation<=0:
                                self.send_error(409);return
                            # Never replay ink already observed. Ask one
                            # fresh read-only inspect; the engine decides
                            # whether a later, different action is admitted.
                            recovery_stage=stage;recovery_observation=observation
                            entry["inspect_requested"]=True
                            part={"functionCall":{"id":f"recover-{stage}","name":"inspect","args":{}}}
                            data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                            self.send_response(200);self.send_header("Content-Type","application/json")
                            self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
                            return
                    if not observe(stage):
                        self.send_error(409);return
                    if stage==len(strokes):
                        stage+=1;part={"text":"Drawing fixture complete."}
                    else:
                        a,b=strokes[stage];stage+=1
                        part={"functionCall":{"id":f"paint-{stage}","name":"drag","args":{"from":norm(a),"to":norm(b)}}}
                    data=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            except (OSError,ValueError,TypeError,KeyError,AttributeError):
                self.send_error(400)

    try:
        # Classic Microsoft Paint only; do not search PATH nor attach to a
        # pre-existing/redirected process, even if the window looks similar.
        paint_exe=Path(os.environ["SystemRoot"])/"System32"/"mspaint.exe"
        if not paint_exe.is_file():
            report["blocked_reason"]="paint_not_installed";return True
        report["paint_available"]=True
        bitmap(path)
        surface=Surface()
        paint=subprocess.Popen([str(paint_exe),str(path)],cwd=root,env=env,stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            if paint.poll() is not None:break
            frame=surface.capture(paint.pid,nonce)
            if frame:
                geometry=locate(frame)
                if geometry and dog and not report.get("preflight_pointer_parked"):
                    # Successive dog trials otherwise leave the previous
                    # cursor/preview over the last target in the new blank
                    # image. Park once before any owner starts, then qualify
                    # the two unchanged clean foreground frames as before.
                    report["preflight_pointer_parked"]=surface.park_fixture_pointer(paint.pid,nonce,geometry)
                    if report["preflight_pointer_parked"]:
                        time.sleep(.25)
                        continue
                if geometry and (not dog or report.get("preflight_pointer_parked")) and observe(0):
                    report["fixture_ready"]=True;break
            time.sleep(.5)
        if not report["fixture_ready"]:
            report["blocked_reason"]="owned_visible_canvas_unavailable";return True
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
        if not report["owner_verified"] or not observe(0):raise RuntimeError("owner_or_paint_unavailable")
        result=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",
                               (f"Vẽ một con chó trong Paint. Fixture {nonce}." if dog else f"Vẽ các nét kiểm thử đơn giản trong hình ảnh Paint. Fixture {nonce}.")],
                              cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=180 if dog else 90)
        report["cli_exit_code"]=result.returncode
        report["all_ink_verified"]=observe(len(strokes))
        if dog and stage<=len(strokes):
            report["observed_prefix"]={"stage":stage,"complete":observe(stage)}
        report["prompt_completed"]=result.returncode==0 and stage==len(strokes)+1
        status=daemon_status(exe,root,env)
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
        return (report["all_ink_verified"] and report["prompt_completed"] and report["owner_stopped"]
                and len(report["steps"])==len(strokes) and all(x["ink_verified"] for x in report["steps"]))
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__
        return not report["fixture_ready"]
    finally:
        terminate(owner);terminate(paint)
        if server:server.shutdown();server.server_close()
        report["paint_pipeline"]=("BLOCKED" if not report["fixture_ready"] else
            "VERIFIED_WITH_SCRIPTED_STUB" if report.get("all_ink_verified") and report.get("prompt_completed") and report["owner_stopped"] and len(report["steps"])==len(strokes) and all(x["ink_verified"] for x in report["steps"]) else "FAIL")
        print(json.dumps(report,sort_keys=True))


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-paint-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),dog="--dog-outline" in sys.argv[2:]):raise SystemExit(2)
