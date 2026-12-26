"""Actual native mouse drawing via a scripted model; no key or real model.

Independent WinForms bitmap and native down/move/up event evidence distinguish
a true failed drag from ink that the engine's progress heuristic ignores.
Only a disposable synthetic canvas, never the operator's desktop.
"""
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
from model_pipeline_smoke import active_title, daemon_status, read_text
from wire_frame_probe import frame_receipt

STROKES = [((80,80),(220,80)), ((110,120),(110,150)),
           ((160,120),(160,150)), ((210,120),(210,150)),
           ((80,210),(220,210))]


def run(exe, root, gemini_grid=False, responses_wire=False, anthropic_wire=False, held_out=False, lossless_png=False):
    if lossless_png and not gemini_grid:raise ValueError("PNG test requires Gemini grid")
    if held_out and not anthropic_wire:raise ValueError("held-out fixture requires Messages wire")
    strokes=([((65,65),(95,65)),((125,95),(137,95)),((180,130),(196,130)),
              ((230,160),(238,160)),((100,205),(126,205))] if held_out else STROKES)
    width,height=(480,290) if held_out else (620,340)
    targets=",".join("@("+",".join(str(v) for pt in (a,b) for v in pt)+")" for a,b in strokes)
    hover_point=(300,120)
    variant_ps="$true" if held_out else "$false"
    nonce=secrets.token_hex(6)
    title=f"JayFlow Synthetic Canvas {nonce}"
    env=local_env(root)
    marker=root/"ink.json"; geom=root/"geometry.json"; script=root/"canvas.ps1"
    esc=lambda p:str(p).replace("'","''")
    script.write_text(f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class Dpi {{ [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value); }}
'@
[void][Dpi]::SetProcessDpiAwarenessContext([IntPtr](-4))
$form=New-Object Windows.Forms.Form
$form.Text='{title}'
$form.AutoScaleMode=[Windows.Forms.AutoScaleMode]::None
$form.ClientSize=New-Object Drawing.Size({width},{height})
$variant={variant_ps}
$form.StartPosition='CenterScreen';$form.TopMost=$true
if($variant){{
 $area=[Windows.Forms.Screen]::PrimaryScreen.WorkingArea
 $form.StartPosition='Manual'
 $form.Location=[Drawing.Point]::new($area.X+35,$area.Y+70)
}}
$canvas=New-Object Windows.Forms.Panel
$canvas.Dock='Fill';$canvas.BackColor=[Drawing.Color]::White
$form.Controls.Add($canvas)
$bmp=New-Object Drawing.Bitmap({width},{height})
$g=[Drawing.Graphics]::FromImage($bmp)
$g.Clear([Drawing.Color]::White)
$state=@{{down=0;up=0;moves=0;dragging=$false;x=0;y=0;hover=$false;endpoints=@();start=@()}}
$targets=@({targets})
$midpoints=@(@(150,80),@(110,135),@(160,135),@(210,135),@(150,210))
$utf8=[System.Text.UTF8Encoding]::new($false)
$markerPath='{esc(marker)}'
function InkNear($x,$y,$radius=3) {{
  for($dx=-$radius;$dx -le $radius;$dx++) {{
    for($dy=-$radius;$dy -le $radius;$dy++) {{
      $p=$bmp.GetPixel($x+$dx,$y+$dy)
      if ($p.R -lt 180 -and $p.G -lt 180 -and $p.B -lt 180) {{ return $true }}
    }}
  }}
  return $false
}}
function ReportInk {{
  $results=@()
  if($variant){{
   foreach($line in $targets){{
    $ok=$true
    foreach($t in @(0.2,0.5,0.8)){{
     $x=[int][Math]::Round($line[0]+($line[2]-$line[0])*$t)
     $y=[int][Math]::Round($line[1]+($line[3]-$line[1])*$t)
     $ok=$ok -and (InkNear $x $y 1)
    }}
    $results+=$ok
   }}
  }}else{{foreach($pt in $midpoints){{$results+=(InkNear $pt[0] $pt[1])}}}}
  $report=@{{down=$state.down;up=$state.up;moves=$state.moves;ink=$results;stray=(InkNear 300 250);hover=$state.hover;hover_ink=(InkNear 300 120 1);endpoints=$state.endpoints}}
  [IO.File]::WriteAllText($markerPath,($report|ConvertTo-Json -Depth 5 -Compress),$utf8)
}}
$canvas.Add_Paint({{param($sender,$eventArgs);$eventArgs.Graphics.DrawImageUnscaled($bmp,0,0)}})
$canvas.Add_MouseDown({{param($sender,$e)
 if($e.Button -ne [Windows.Forms.MouseButtons]::Left){{return}}
 $state.down++;$state.dragging=$true;$state.x=$e.X;$state.y=$e.Y;$state.start=@($e.X,$e.Y)
}})
$canvas.Add_MouseMove({{param($sender,$e)
 if(!$state.dragging -or $e.Button -ne [Windows.Forms.MouseButtons]::Left){{
  if($variant -and !$state.hover -and !$state.dragging -and [Math]::Abs($e.X-300) -le 2 -and [Math]::Abs($e.Y-120) -le 2){{
   $state.hover=$true;ReportInk
  }}
  return
 }}
 $state.moves++
 $pen=New-Object Drawing.Pen([Drawing.Color]::Black,1)
 $g.DrawLine($pen,$state.x,$state.y,$e.X,$e.Y);$pen.Dispose()
 $state.x=$e.X;$state.y=$e.Y;$canvas.Invalidate()
}})
$canvas.Add_MouseUp({{param($sender,$e)
 if(!$state.dragging){{return}}
 $pen=New-Object Drawing.Pen([Drawing.Color]::Black,1)
 $g.DrawLine($pen,$state.x,$state.y,$e.X,$e.Y);$pen.Dispose()
 $state.up++;$state.dragging=$false
 $state.endpoints+=,@($state.start[0],$state.start[1],$e.X,$e.Y)
 $canvas.Invalidate();$canvas.Update()
 ReportInk
}})
$form.Add_Shown({{
 $form.Activate()
 $pt=$canvas.PointToScreen([Drawing.Point]::new(0,0))
 $v=[Windows.Forms.SystemInformation]::VirtualScreen
 $geometry=@{{x=$pt.X;y=$pt.Y;w=$canvas.Width;h=$canvas.Height;vx=$v.X;vy=$v.Y;vw=$v.Width;vh=$v.Height;monitors=[Windows.Forms.Screen]::AllScreens.Count}}
 [IO.File]::WriteAllText('{esc(geom)}',($geometry|ConvertTo-Json -Compress),$utf8)
 ReportInk
}})
[void]$form.ShowDialog()
$g.Dispose();$bmp.Dispose()
""",encoding="utf-8")
    report={"scope":"scripted_model_native_drawing_canvas","real_model_test":"NOT_RUN",
            "fixture_ready":False,"owner_verified":False,"prompt_reached_provider":False,
            "provider_dialect":"gemini_http_grid_lossless_png" if lossless_png else "gemini_http_grid" if gemini_grid else "openai_responses" if responses_wire else "anthropic_messages" if anthropic_wire else "openai_compat",
            "steps":[],"prompt_completed":False,"owner_stopped":False,"held_out":held_out}
    owner=form=server=None
    lock=threading.Lock()
    stage=0;geometry=None;hover_sent=False;recovery_stage=None;recovery_observation=None
    previous_frame=None

    def ink():
        try:
            value=json.loads(read_text(marker) or "")
            if len(value.get("ink",[]))==len(strokes): return value
        except (ValueError,TypeError): pass
        return {}

    def endpoints_exact(n):
        if not held_out:return True
        events=ink().get("endpoints",[])
        return len(events)==n and all(len(event)==4 and all(abs(actual-target)<=2
            for actual,target in zip(event,(*a,*b))) for event,(a,b) in zip(events,strokes[:n]))

    def ink_exact(n):
        value=ink()
        return (value.get("down")==n and value.get("up")==n
                and value.get("moves",0)>=n
                and value.get("ink")==[i<n for i in range(len(strokes))]
                and value.get("stray") is False)

    def exact(n):
        return ink_exact(n) and endpoints_exact(n)

    def norm(point):
        x,y=point
        g=geometry
        if not 0<x<g["w"]-1 or not 0<y<g["h"]-1:raise ValueError("outside canvas")
        px=(g["x"]+x-g["vx"])/(g["vw"]-1)
        py=(g["y"]+y-g["vy"])/(g["vh"]-1)
        if gemini_grid:
            return {"point_1000":{"x":round(px*1000),"y":round(py*1000)}}
        return {"point":{"x":px,"y":py}}

    def receipt(messages,ident):
        data=None
        for msg in messages:
            if gemini_grid:
                for part in msg.get("parts",[]):
                    fr=part.get("functionResponse",{})
                    if fr.get("id")==ident and fr.get("name")=="drag":
                        data=fr.get("response",{}).get("result")
            elif anthropic_wire and isinstance(msg.get("content"),list):
                for part in msg["content"]:
                    if part.get("type")=="tool_result" and part.get("tool_use_id")==ident:
                        val=part.get("content","")
                        data=json.loads(val) if isinstance(val,str) else val
            elif responses_wire and msg.get("type")=="function_call_output" and msg.get("call_id")==ident:
                val=msg.get("output","")
                data=json.loads(val) if isinstance(val,str) else val
            elif msg.get("role")=="tool" and msg.get("tool_call_id")==ident:
                val=msg.get("content","")
                data=json.loads(val) if isinstance(val,str) else val
        if isinstance(data,dict):
            status=data.get("status")
            verdict=data.get("verdict")
            kind=next(iter(verdict),None) if isinstance(verdict,dict) else None
            detail=verdict.get(kind,{}) if kind else {}
            return {"status":status if status in {"verified","executed","applied_unverified","failed","nack","planned"} else "unknown",
                    "observation_id":data.get("observation_id") if isinstance(data.get("observation_id"),int) else None,
                    "code":str(data.get("code",""))[:100],
                    "reason":str(data.get("reason",""))[:200],
                    "verdict":kind,
                    "verdict_reason":str(detail.get("reason",""))[:200] if isinstance(detail,dict) else ""}
        return {"status":"missing","code":"","reason":"","verdict":None}

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self,*_):pass

        def do_POST(self):
            nonlocal stage,hover_sent,recovery_stage,recovery_observation,previous_frame
            try:
                size=int(self.headers.get("Content-Length","0"))
                expected_path="/v1beta/models/fixture-model:generateContent" if gemini_grid else "/v1/responses" if responses_wire else "/v1/messages" if anthropic_wire else "/v1/chat/completions"
                if self.path!=expected_path or not 0<size<=12*1024*1024:
                    if anthropic_wire:report["anthropic_rejection"]={"stage":stage,"reason":"path_or_size"}
                    self.send_error(400);return
                body=json.loads(self.rfile.read(size))
                if gemini_grid:
                    messages=body.get("contents",[])
                    # The local stub knows coordinates, but a real stateless
                    # planner needs the latest clean JPEG in each request.
                    with lock:
                        previous_frame, category, latest=frame_receipt(messages,previous_frame,mime="image/png" if lossless_png else "image/jpeg")
                        report.setdefault("gemini_frame_receipts",[]).append(category)
                    if not latest:
                        self.send_error(409);return
                    declarations=[x for group in body.get("tools",[]) for x in group.get("functionDeclarations",[])]
                    names={x.get("name") for x in declarations}
                    drag=next((d for d in declarations if d.get("name")=="drag"),{})
                    fields=drag.get("parameters",{}).get("properties",{})
                    for key in ("from","to"):
                        target=fields.get(key,{})
                        grid=target.get("properties",{}).get("point_1000",{})
                        if (target.get("required")!=["point_1000"] or
                            any(grid.get("properties",{}).get(axis,{}).get("maximum")!=1000 for axis in ("x","y"))):
                            self.send_error(400);return
                    # Each original signed call must be replayed in its
                    # original provider coordinate convention before the reply.
                    if stage:
                        replayed=[p for msg in messages for p in msg.get("parts",[])
                                  if p.get("functionCall",{}).get("id")==f"stroke-{stage}"]
                        if (len(replayed)!=1 or replayed[0].get("thoughtSignature")!="fixture-signature"
                            or replayed[0]["functionCall"]["args"]!={"from":norm(strokes[stage-1][0]),"to":norm(strokes[stage-1][1])}):
                            self.send_error(400);return
                elif responses_wire:
                    messages=body.get("input",[])
                    names={x.get("name") for x in body.get("tools",[])}
                    # Responses must preserve its explicit non-storing
                    # configuration, exact previous tool call and opaque
                    # reasoning replay, rather than mirroring Chat or Gemini.
                    if body.get("store") is not False:
                        self.send_error(400);return
                    if stage:
                        previous=[x for x in messages if x.get("type")=="function_call" and x.get("call_id")==f"stroke-{stage}"]
                        opaque=[x for x in messages if x.get("type")=="reasoning" and x.get("id")==f"rs-{stage}"]
                        if (len(previous)!=1 or previous[0].get("name")!="drag" or
                            json.loads(previous[0].get("arguments","{}"))!={"from":norm(strokes[stage-1][0]),"to":norm(strokes[stage-1][1])} or
                            len(opaque)!=1 or opaque[0].get("encrypted_content")!=f"fixture-opaque-{stage}"):
                            self.send_error(400);return
                elif anthropic_wire:
                    messages=body.get("messages",[])
                    names={x.get("name") for x in body.get("tools",[])}
                    if self.headers.get("anthropic-version")!="2023-06-01":
                        report["anthropic_rejection"]={"stage":stage,"reason":"version"}
                        self.send_error(400);return
                    if stage:
                        parts=[x for msg in messages if isinstance(msg.get("content"),list) for x in msg["content"]]
                        previous=[x for x in parts if x.get("type")=="tool_use" and x.get("id")==f"stroke-{stage}"]
                        signed=[x for x in parts if x.get("type")=="thinking" and x.get("signature")==f"fixture-signature-{stage}"]
                        call_exact=(len(previous)==1 and previous[0].get("name")=="drag" and
                            previous[0].get("input")=={"from":norm(strokes[stage-1][0]),"to":norm(strokes[stage-1][1])})
                        thinking_exact=len(signed)==1 and signed[0].get("thinking")==f"fixture-reasoning-{stage}"
                        if not call_exact or not thinking_exact:
                            # Never log raw input, thought, signatures or screenshots.
                            report["anthropic_rejection"]={"stage":stage,"reason":"exact_replay",
                                "call_count":len(previous),"signed_count":len(signed),
                                "call_exact":call_exact,"thinking_exact":thinking_exact}
                            self.send_error(400);return
                else:
                    messages=body.get("messages",[])
                    names={x.get("function",{}).get("name") for x in body.get("tools",[])}
                with lock:
                    if nonce not in json.dumps(messages) or "drag" not in names:
                        if anthropic_wire:report["anthropic_rejection"]={"stage":stage,"reason":"prompt_or_tool"}
                        self.send_error(400);return
                    report["prompt_reached_provider"]=True
                    if held_out and not hover_sent:
                        if not exact(0) or ink().get("hover") is not False or not active_title(title) or "move" not in names:
                            self.send_error(409);return
                        hover_sent=True
                        records=[{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"held-hover","name":"move","input":{}}},
                                 {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":json.dumps({"target":norm(hover_point)})}},
                                 {"type":"content_block_stop","index":0},{"type":"message_stop"}]
                        wire="".join("data: "+json.dumps(x)+"\n\n" for x in records).encode()
                        self.send_response(200);self.send_header("Content-Type","text/event-stream")
                        self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
                        return
                    if held_out and stage==0:
                        observed=ink()
                        info=receipt(messages,"held-hover")
                        report["hover_negative"]={"no_ink":exact(0) and observed.get("hover_ink") is False,
                            "native_hover":observed.get("hover") is True,"engine_status":info["status"]}
                        if not (report["hover_negative"]["no_ink"] and report["hover_negative"]["native_hover"]
                                and info["status"] in {"verified","executed","applied_unverified"}):
                            self.send_error(409);return
                    if held_out and recovery_stage==stage:
                        info=receipt(messages,f"recover-{stage}")
                        fresh=info.get("observation_id")
                        report["steps"][-1]["fresh_inspect_reconciled"]=(
                            info["status"] in {"executed","verified"} and isinstance(fresh,int) and
                            fresh>0 and fresh!=recovery_observation and exact(stage) and active_title(title))
                        if not report["steps"][-1]["fresh_inspect_reconciled"]:
                            self.send_error(409);return
                        recovery_stage=None;recovery_observation=None
                    elif stage:
                        info=receipt(messages,f"stroke-{stage}")
                        token=info["status"]
                        entry={"step":stage,"engine_status":token,"native_ink_exact":ink_exact(stage),
                               "fixture_foreground":active_title(title),"endpoints_exact":endpoints_exact(stage),
                               "stroke_px":sum(abs(x-y) for x,y in zip(*strokes[stage-1])),
                               "engine_code":info["code"],"engine_reason":info["reason"],"engine_verdict":info["verdict"],"engine_verdict_reason":info.get("verdict_reason","")}
                        report["steps"].append(entry)
                        if token not in {"verified","executed","applied_unverified"} or not entry["native_ink_exact"] or not entry["endpoints_exact"] or not entry["fixture_foreground"]:
                            self.send_error(409);return
                        if held_out and token=="applied_unverified":
                            # Landed ink is never replayed. Request one safe
                            # read-only fresh frame; guard admission remains
                            # authoritative for subsequent distinct strokes.
                            if "inspect" not in names or not info.get("observation_id"):
                                self.send_error(409);return
                            recovery_stage=stage;recovery_observation=info["observation_id"]
                            entry["inspect_requested"]=True
                            records=[{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":f"recover-{stage}","name":"inspect","input":{}}},
                                     {"type":"content_block_stop","index":0},{"type":"message_stop"}]
                            wire="".join("data: "+json.dumps(x)+"\n\n" for x in records).encode()
                            self.send_response(200);self.send_header("Content-Type","text/event-stream")
                            self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
                            return
                    if stage==len(strokes):
                        delta={"content":"Synthetic drawing task complete."};reason="stop";stage+=1
                    else:
                        if not active_title(title) or not exact(stage):
                            self.send_error(409);return
                        start,end=strokes[stage];stage+=1
                        args={"from":norm(start),"to":norm(end)}
                        delta={"tool_calls":[{"index":0,"id":f"stroke-{stage}","type":"function",
                               "function":{"name":"drag","arguments":json.dumps(args)}}]}
                        reason="tool_calls"
                    if gemini_grid:
                        part={"text":delta["content"]} if reason=="stop" else {
                            "thoughtSignature":"fixture-signature",
                            "functionCall":{"id":f"stroke-{stage}","name":"drag","args":args}}
                        wire=json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[part]}}]}).encode()
                        content_type="application/json"
                    elif responses_wire:
                        if reason=="stop":
                            records=[{"type":"response.output_text.delta","delta":delta["content"]}]
                        else:
                            records=[
                                {"type":"response.output_item.done","output_index":0,"item":{"type":"reasoning","id":f"rs-{stage}","encrypted_content":f"fixture-opaque-{stage}"}},
                                {"type":"response.output_item.done","output_index":1,"item":{"type":"function_call","id":f"fc-{stage}","call_id":f"stroke-{stage}","name":"drag","arguments":json.dumps(args),"status":"completed"}}
                            ]
                        records.append({"type":"response.completed"})
                        wire="".join("data: "+json.dumps(x)+"\n\n" for x in records).encode()
                        content_type="text/event-stream"
                    elif anthropic_wire:
                        if reason=="stop":
                            records=[{"type":"content_block_start","index":0,"content_block":{"type":"text","text":delta["content"]}},
                                     {"type":"content_block_stop","index":0}]
                        else:
                            records=[
                                {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}},
                                {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":f"fixture-reasoning-{stage}"}},
                                {"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":f"fixture-signature-{stage}"}},
                                {"type":"content_block_stop","index":0},
                                {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":f"stroke-{stage}","name":"drag","input":{}}},
                                {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":json.dumps(args)}},
                                {"type":"content_block_stop","index":1}
                            ]
                        records.append({"type":"message_stop"})
                        wire="".join("data: "+json.dumps(x)+"\n\n" for x in records).encode()
                        content_type="text/event-stream"
                    else:
                        chunks=[{"choices":[{"index":0,"delta":delta,"finish_reason":None}]},
                                {"choices":[{"index":0,"delta":{},"finish_reason":reason}]}]
                        wire=("".join("data: "+json.dumps(c)+"\n\n" for c in chunks)+"data: [DONE]\n\n").encode()
                        content_type="text/event-stream"
                self.send_response(200);self.send_header("Content-Type",content_type);self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
            except (ValueError,OSError,TypeError,KeyError,IndexError,AttributeError) as exc:
                if anthropic_wire:report["anthropic_rejection"]={"stage":stage,"reason":type(exc).__name__}
                self.send_error(400)

    try:
        form=subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(30):
            if active_title(title) and exact(0):
                try:geometry=json.loads(read_text(geom) or "")
                except ValueError:pass
                if geometry and geometry.get("monitors")==1 and geometry["w"]>=400 and geometry["h"]>=260 and (not held_out or (geometry["w"],geometry["h"])==(width,height)):
                    report["fixture_ready"]=True
                    report["canvas_geometry"]={"width":geometry["w"],"height":geometry["h"],"screen_width":geometry["vw"],"screen_height":geometry["vh"],
                                               "offset_x":geometry["x"]-geometry["vx"],"offset_y":geometry["y"]-geometry["vy"]}
                    break
            time.sleep(.5)
        if not report["fixture_ready"]:raise RuntimeError("Canvas fixture not ready")
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=root/"stub.toml"
        dialect="gemini-http" if gemini_grid else "openai-responses" if responses_wire else "anthropic" if anthropic_wire else "openai-compat"
        version="v1beta" if gemini_grid else "v1"
        cfg.write_text(f'version = 1\n[providers.fixture]\nkind = "{dialect}"\nendpoint = "http://127.0.0.1:{server.server_address[1]}/{version}"\nmodel = "fixture-model"\n[routing]\nbrain = "fixture"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n[control]\nexecution_mode = "standard"\nreview_policy = "standard"\n',encoding="utf-8")
        if lossless_png:
            config=cfg.read_text(encoding="utf-8").replace('model = "fixture-model"','model = "fixture-model"\nvision_detail = "original"',1)
            cfg.write_text(config,encoding="utf-8")
        if responses_wire:
            config=cfg.read_text(encoding="utf-8").replace('model = "fixture-model"','model = "fixture-model"\nsupports_store_false = true',1)
            cfg.write_text(config,encoding="utf-8")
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
        if not report["owner_verified"] or not active_title(title):raise RuntimeError("Owner or canvas unavailable")
        result=subprocess.run([str(exe),"--config",str(cfg),"run","--text-only","--prompt",f"Draw the five simple test strokes on the synthetic canvas. Fixture {nonce}."],
                              cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90)
        report["prompt_completed"]=result.returncode==0 and stage==len(strokes)+1
        report["ink_final"]=ink()
        report["all_ink_exact"]=ink_exact(len(strokes))
        report["all_endpoints_exact"]=endpoints_exact(len(strokes))
        observed_up=report["ink_final"].get("up",0)
        report["observed_endpoints_exact"]=0<=observed_up<=len(strokes) and endpoints_exact(observed_up)
        status=daemon_status(exe,root,env)
        session=status.get("session") or {}
        report["pause_observed"]=session.get("state")=="paused"
        report["pause_cause"]=session.get("pause_cause")
        report["cli_exit_code"]=result.returncode
        if (status.get("instance") or {}).get("pid")==owner.pid:
            stop=subprocess.run([str(exe),"daemon","stop","--json"],cwd=root,env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if stop.returncode==0:report["owner_stopped"]=owner.wait(timeout=10)==0
    except (RuntimeError,OSError,ValueError,subprocess.TimeoutExpired) as exc:
        report["blocked_reason"]=type(exc).__name__
        report["ink_final"]=ink()
    finally:
        terminate(owner);terminate(form)
        if server:server.shutdown();server.server_close()
    ok=(all(report.get(k) for k in ("fixture_ready","owner_verified","prompt_reached_provider","prompt_completed","all_ink_exact","owner_stopped"))
        and report.get("all_endpoints_exact") is True and len(report["steps"])==len(strokes) and all(x["native_ink_exact"] and x["endpoints_exact"] and x["fixture_foreground"] and x["engine_status"] in {"verified","executed","applied_unverified"} for x in report["steps"]))
    report["draw_pipeline"]="VERIFIED_WITH_SCRIPTED_STUB" if ok else "BLOCKED_OR_FAIL"
    if isinstance(report.get("ink_final"),dict):
        report["ink_final"].pop("endpoints",None)
    print(json.dumps(report,sort_keys=True));return ok


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE")!="1":
        raise SystemExit("Disposable Windows CI only.")
    with tempfile.TemporaryDirectory(prefix="jayflow-draw-",ignore_cleanup_errors=True) as folder:
        if not run(Path(sys.argv[1]).resolve(strict=True),Path(folder),gemini_grid="--gemini-grid" in sys.argv[2:],responses_wire="--responses" in sys.argv[2:],anthropic_wire="--anthropic" in sys.argv[2:],held_out="--held-out" in sys.argv[2:],lossless_png="--lossless-png" in sys.argv[2:]):raise SystemExit(2)
