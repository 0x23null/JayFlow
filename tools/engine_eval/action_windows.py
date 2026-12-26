"""Two-step real Windows native URL exercise, no AI or personal data.

Only a disposable GitHub Windows runner may run this. Both candidate
engines receive fixed local HTTP URLs under their normal attended review
policy. We do not attempt to bypass approval or browser first-run screens.
"""
import ctypes
from ctypes import wintypes
import http.server
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import threading
import time

from probe_windows import CANDIDATES, Rpc, fetch, isolated_env


def deskdive_status(response):
    """Result status is distinct from JSON-RPC acceptance (review is not execution)."""
    data = response.get("structuredContent", {})
    status = data.get("status", "unknown") if isinstance(data, dict) else "unknown"
    if status not in {"executed", "verified", "applied_unverified", "reviewing", "planned", "nack", "failed"}:
        status = "unknown"
    return status


def native_title_seen(title):
    """Independent, visible HWND title check; never log unrelated window titles."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    found = False

    @callback_type
    def inspect(hwnd, _):
        nonlocal found
        if user32.IsWindowVisible(hwnd):
            text = ctypes.create_unicode_buffer(1024)
            user32.GetWindowTextW(hwnd, text, len(text))
            if title in text.value:
                found = True
        return True

    user32.EnumWindows(inspect, 0)
    return found


def test(candidate, root):
    exe = fetch(candidate, root)
    env = isolated_env(root)
    env["ZERODRAG_MCP_MODE"] = "drive"
    config = root / "probe.toml"
    config.write_text('version = 1\n[control]\nexecution_mode = "standard"\n[routing]\nbrain = "disabled"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n',encoding="utf-8")
    if candidate == "deskdive":
        argv = [str(exe),"--config",str(config),"mcp","--headless","--review-policy","standard"]
    else:
        user_cfg = pathlib.Path(env["APPDATA"])/"ZeroDrag"/"config.json"
        user_cfg.parent.mkdir(parents=True,exist_ok=True)
        user_cfg.write_text(json.dumps({"mcp_mode":"drive","permission_mode":"request_review","private_capture":False,"live_voice_enabled":False,"auto_startup":False}))
        argv = [str(exe),"--mcp"]

    nonce = secrets.token_hex(8)
    pages = {f"/{nonce}/one":f"JayFlow Native Route One {nonce}",
             f"/{nonce}/two":f"JayFlow Native Route Two {nonce}"}
    seen = set()
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in pages:
                self.send_error(404)
                return
            title = pages[self.path]
            data = f"<!doctype html><html><head><title>{title}</title></head><body><h1>{title}</h1></body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            with lock:
                seen.add(self.path)
        def log_message(self,*args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    port = server.server_address[1]
    report = {"candidate":candidate,"scope":"controlled_loopback_navigation","real_model_test":"NOT_RUN","steps":[]}
    rpc = None
    try:
        rpc=Rpc(argv,env,root)
        rpc.call("initialize", {"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"jayflow-eval","version":"1"}})
        rpc.notify("notifications/initialized")

        def observe(pixels=False):
            if candidate == "deskdive":
                return rpc.call("tools/call", {"name":"desktop_observe","arguments":{"include_image":pixels}},timeout=20)
            return rpc.call("tools/call", {"name":"zerodrag_list_windows","arguments":{}},timeout=20)

        for i,(path,title) in enumerate(pages.items(),1):
            result = {"step":i,"request_ack":False,"http_seen":False,"visible_title_seen":False,"engine_title_seen":False,"os_title_seen":False}
            report["steps"].append(result)
            url = f"http://127.0.0.1:{port}{path}"
            prior = observe(pixels=candidate=="deskdive")
            if prior.get("isError",False):
                result["blocked"]="observation refused"
                break
            if candidate == "deskdive":
                response = rpc.call("tools/call", {"name":"desktop_act","arguments":{
                    "request_id":str(i),"update":{"semantic_action":{"intent":"open_url","target":url,"expected_effect":f"Open the disposable local test page {i}"}},
                }}, timeout=25)
            else:
                response = rpc.call("tools/call", {"name":"zerodrag_fast_action","arguments":{"command":f"open {url}"}},timeout=25)
            result["request_ack"] = not response.get("isError",False)
            if candidate == "deskdive":
                status = deskdive_status(response)
                result["engine_status"] = status
                result["request_ack"] &= status in {"executed","verified","applied_unverified"}
            # Do not automatically retry a refusal or confirmation request.
            if not result["request_ack"]:
                result["blocked"]="action refused or needs review"
                break
            for _ in range(12):
                with lock:
                    result["http_seen"] = path in seen
                if result["http_seen"]:
                    break
                time.sleep(1)
            for _ in range(12):
                # Full DeskDive observation includes actual active-window metadata;
                # semantic-only observation may omit this field. No images logged.
                subsequent = observe(pixels=candidate=="deskdive")
                if not subsequent.get("isError",False):
                    metadata = [part.get("text", "") for part in subsequent.get("content", [])
                                if part.get("type") == "text"]
                    result["engine_title_seen"] |= any(title in item for item in metadata)
                result["os_title_seen"] |= native_title_seen(title)
                result["visible_title_seen"] = result["engine_title_seen"] and result["os_title_seen"]
                if result["visible_title_seen"]:
                    break
                time.sleep(1)
            if not (result["http_seen"] and result["visible_title_seen"]):
                result["blocked"]="no verified browser outcome"
                break
        if candidate == "deskdive":
            report["stop_ack"] = not rpc.call("tools/call",{"name":"session_stop","arguments":{}}).get("isError",False)
    except (RuntimeError,OSError,TimeoutError,ValueError,KeyError,TypeError) as exc:
        report["blocked_reason"]=type(exc).__name__
    finally:
        if rpc: rpc.close()
        if candidate=="deskdive":
            try:
                subprocess.run([str(exe),"--config",str(config),"daemon","stop"],cwd=root,env=env,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
            except (OSError,subprocess.TimeoutExpired):
                pass
        server.shutdown()
        server.server_close()
    verified = len(report["steps"])==2 and all(s["request_ack"] and s["http_seen"] and s["visible_title_seen"] for s in report["steps"])
    report["native_navigation"]="VERIFIED_TWO_STEPS" if verified else "BLOCKED_OR_FAIL"
    print(json.dumps(report,sort_keys=True))
    return verified


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("JAYFLOW_ENGINE_EVAL")!="1":
        raise SystemExit("Refusing outside explicitly designated Windows CI fixture.")
    candidate=sys.argv[1]
    if candidate not in CANDIDATES:
        raise SystemExit("Unknown pinned engine.")
    # The browser owns profile files until it exits. The CI VM is disposable;
    # do not kill unrelated browser processes or hide the actual test result.
    with tempfile.TemporaryDirectory(prefix="jayflow-nav-eval-", ignore_cleanup_errors=True) as d:
        if not test(candidate,pathlib.Path(d)):
            raise SystemExit(2)
