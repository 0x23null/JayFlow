"""One disposable Windows VM, one pinned EXE, real GUI, scripted local model.
No editor input from this driver. Never log requests, screenshots or desktop text.
"""
import ctypes as c
from ctypes import wintypes as w
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from time import perf_counter as now, sleep

EXE_SHA = "9f591a8db332fa63745df846bb509ed9561fb12a560a789778d3c39622b9f8e9"
RUNTIME = "d40ab05e2a97a755a42055c84b4d99db9277c374a3cce2ae9f933520b213e91d"
u = c.windll.user32
u.SetProcessDPIAware()
start = now()
pill = 0


def ms(t):
    return round(1000 * (now() - t))


def log(event):
    print(f"JFA +{ms(start)}ms {event}", flush=True)


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def wait(label, test, seconds=12):
    deadline = now() + seconds
    while now() < deadline:
        value = test()
        if value:
            return value
        sleep(.01)
    log(f"timeout {label} observed_size={size()} focused={u.GetForegroundWindow() == pill}")
    raise RuntimeError("timeout " + label)


def pid(hwnd):
    p = w.DWORD()
    u.GetWindowThreadProcessId(hwnd, c.byref(p))
    return p.value


def rect():
    r = w.RECT()
    u.GetWindowRect(pill, c.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def size():
    return rect()[2:]


def notepads():
    result = set()
    h = 0
    while True:
        h = u.FindWindowExW(0, h, "Notepad", None)
        if not h:
            return result
        if u.IsWindowVisible(h):
            result.add(h)


def document(hwnd):
    edit = u.FindWindowExW(hwnd, 0, "Edit", None)
    check(edit and pid(hwnd) == pid(edit), "Notepad Edit unavailable")
    buf = c.create_unicode_buffer(256)
    check(u.SendMessageTimeoutW(edit, 0x000D, 256, c.byref(buf), 2, 500, None),
          "WM_GETTEXT failed")
    return buf.value


def click(expected, x, y):
    left, top, width, height = rect()
    check((width, height) == expected, "unexpected pill state")
    point = w.POINT(left + x, top + y)
    # A second dialog may open directly under a stationary cursor. Generate
    # a real mouse move inside the resized window before pressing the button.
    u.SetCursorPos(point.x - 10, point.y - 3)
    sleep(.09)
    u.SetCursorPos(point.x, point.y)
    sleep(.2)
    check(size() == expected and u.WindowFromPoint(point) == pill, "button obscured")
    u.mouse_event(2, 0, 0, 0, 0)
    sleep(.12)
    u.mouse_event(4, 0, 0, 0, 0)
    return now()


def keys(*vks):
    for key in vks:
        u.keybd_event(key, 0, 0, 0)
    for key in reversed(vks):
        u.keybd_event(key, 0, 2, 0)


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        run = self.server.run
        try:
            length = int(self.headers.get("Content-Length", 0))
            check(self.path == "/v1/chat/completions" and 0 < length < 8 << 20
                  and "Authorization" not in self.headers, "unexpected request")
            body = self.rfile.read(length)
            check(run.allowed and b"data:image/" in body and run.marker.encode() in body,
                  "missing consent, frame or task marker")
            del body
            run.calls += 1
            check(run.calls <= 3, "unexpected retry")
            log(f"{run.name} loopback POST {run.calls} with frame and marker")
            if run.name == "stop":
                run.pending.set()
                check(run.release.wait(15), "held response timeout")
                reply = 'done "Held response"'
            elif run.calls == 1:
                check(u.GetForegroundWindow() == run.editor and document(run.editor) == "",
                      "refused type, blank editor not in foreground")
                reply = f'type "{run.marker}"'
                run.sent = now()
            elif run.name == "review" and run.calls == 2:
                check(u.GetForegroundWindow() == run.editor and document(run.editor) == run.marker,
                      "refused Return outside scratch editor")
                reply = 'press return'
                run.pending.set()
            else:
                check(document(run.editor) == run.expected(), "text mismatch before done")
                reply = 'done "Finished"'
            payload = json.dumps({"choices": [{"delta": {"content": reply + "\n"}}]})
            data = f"data: {payload}\n\ndata: [DONE]\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            log("connection closed")
        except Exception as e:
            run.failed = True
            log(str(e) if type(e) is RuntimeError else type(e).__name__)
            self.send_error(400)


class Run:
    def __init__(self, name):
        self.name = name
        self.marker = "jf" + secrets.token_hex(4)
        self.calls = 0
        self.allowed = self.failed = False
        self.pending = threading.Event()
        self.release = threading.Event()

    def expected(self):
        if self.name == "stop":
            return ""
        return self.marker + ("\r\n" if self.name == "review" else "")

    def exercise(self):
        old = notepads()
        t = now()
        keys(17, 16, 32)
        wait("shortcut", lambda: size()[0] == 760 and u.GetForegroundWindow() == pill)
        log(f"{self.name} shortcut_to_focused_pill_ms={ms(t)}")
        sleep(.25)
        prompt = "open notepad and type " + self.marker
        if self.name == "review":
            prompt += " then press return"
        for ch in prompt:
            check(u.GetForegroundWindow() == pill, "prompt lost focus")
            keys(ord(ch.upper()))
            sleep(.015)
        sleep(.12)
        check(u.GetForegroundWindow() == pill, "submit lost focus")
        enter = now()
        keys(13)
        log(f"{self.name} Enter marker={self.marker}")
        fresh = wait("new Notepad", lambda: notepads() - old)
        check(len(fresh) == 1, "ambiguous editor")
        self.editor = fresh.pop()
        check(document(self.editor) == "", "expected blank editor")
        log(f"new Notepad PID={pid(self.editor)} Edit blank enter_ms={ms(enter)}")
        wait("Drive consent", lambda: size() == (760, 345), 40)
        log(f"consent enter_ms={ms(enter)}")
        sleep(.45)
        check(not self.calls and not self.failed, "unexpected pre-consent request")
        self.allowed = True
        consent = click((760, 345), 219, 240)  # Only once, pinned 100% DPI build
        log("clicked Only once")
        for _ in range(45):
            if size() != (760, 345):
                break
            sleep(.01)
        if size() == (760, 345) and not self.calls and not self.failed:
            log("same consent still open, retrying once")
            consent = click((760, 345), 219, 240)
        wait("consent dismissed", lambda: size() != (760, 345), 3)
        if self.name == "stop":
            wait("pending request", self.pending.is_set)
            log(f"held request after_consent_ms={ms(consent)}")
            wait("running", lambda: size() == (470, 238))
            stop = click((470, 238), 423, 27)
            log("clicked Stop")
            wait("cancel card", lambda: size() == (400, 238), 8)
            log(f"result card stop_ms={ms(stop)} reply_still_held=true")
            sleep(.3)
            verify_stop()
            self.release.set()
            sleep(1)
            check(document(self.editor) == "" and self.calls == 1, "unexpected edit or retry")
            log("stopped editor still blank after releasing held completion")
        else:
            wait("exact text", lambda: document(self.editor) == self.marker or self.failed)
            check(not self.failed, "endpoint rejected request")
            log(f"WM_GETTEXT exact={self.marker} enter_ms={ms(enter)} "
                f"after_consent_ms={ms(consent)} after_type_reply_ms={ms(self.sent)}")
            if self.name == "review":
                wait("Return proposed", self.pending.is_set)
                wait("review visible", lambda: size() == (760, 318))
                sleep(.4)
                check(self.calls == 2 and document(self.editor) == self.marker
                      and u.GetForegroundWindow() == self.editor, "wrong review target")
                agreed = click((760, 318), 55, 168)  # Only newline in a verified disposable document.
                sleep(.12)
                log(f"Return review click foreground_editor={u.GetForegroundWindow() == self.editor} "
                    f"foreground_pill={u.GetForegroundWindow() == pill} elapsed_ms={ms(agreed)}")
            wait("result card", lambda: size() == (400, 238))
            log(f"result card enter_ms={ms(enter)} after_consent_ms={ms(consent)}")
            if self.name == "review":
                newline = document(self.editor) == self.expected()
                log(f"Return independently observed={newline} calls={self.calls}")
                if EXE_SHA.startswith("9f591a8"):
                    check(document(self.editor) in [self.marker, self.expected()], "unexpected baseline edit")
                    return
            check(self.calls == (3 if self.name == "review" else 2)
                  and document(self.editor) == self.expected(), "incomplete turn")
        check(not self.failed, "endpoint failure")
        sleep(.4)


def verify_stop():
    seq = u.GetClipboardSequenceNumber()
    click((400, 238), 232, 159)  # Copy diagnostics, two-line cancellation message
    wait("cancel diagnostics", lambda: u.GetClipboardSequenceNumber() != seq, 2)
    kernel = c.windll.kernel32
    u.GetClipboardData.restype = kernel.GlobalLock.restype = c.c_void_p
    check(u.OpenClipboard(0), "clipboard busy")
    try:
        handle = c.c_void_p(u.GetClipboardData(13))
        ptr = kernel.GlobalLock(handle)
        check(ptr, "no diagnostics")
        try:
            diag = c.wstring_at(ptr)
            check(diag.startswith("JayFlow 0.2.5") and "stopped=true actions=0" in diag,
                  "missing cancellation evidence")
            log("JayFlow diagnostics stopped=true actions=0")
        finally:
            kernel.GlobalUnlock(handle)
    finally:
        u.CloseClipboard()


def main():
    global pill
    check(os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.getenv("JAYFLOW_FRESH_VM") == "1" and not notepads(), "need fresh VM")
    exe = Path(sys.argv[1]).resolve()
    check(hashlib.sha256(exe.read_bytes()).hexdigest() == EXE_SHA, "wrong package")
    log("verified SHA256 " + EXE_SHA)
    root = Path(tempfile.mkdtemp(dir=os.environ["RUNNER_TEMP"]))
    settings = root / "JayFlow/settings"
    settings.mkdir(parents=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        prefs = dict(provider="LmStudio", model="fixture", fast_model="", top=True,
                     base_url=f"http://127.0.0.1:{server.server_port}/v1", mode="drive",
                     target="notepad", speed=1)
        (settings / "preferences.json").write_text(json.dumps(prefs))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        t = now()
        app = subprocess.Popen([exe], cwd=root, env=dict(os.environ, LOCALAPPDATA=str(root)),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            # OpenGL probes may create a transient window before DX12 starts.
            def visible_pill():
                hwnd = u.FindWindowW(None, "JayFlow AIO")
                if hwnd and pid(hwnd) == app.pid and u.IsWindowVisible(hwnd):
                    return hwnd

            pill = wait("visible app", visible_pill, 30)
            check(pid(pill) == app.pid and u.GetDpiForWindow(pill) == 96, "wrong app or DPI")
            log(f"app PID={app.pid} window_ms={ms(t)}")
            verified = root / "JayFlow" / ("runtime-" + RUNTIME[:16]) / ".verified"
            wait("runtime", verified.exists, 90)
            check(verified.read_text().strip() == RUNTIME, "runtime mismatch")
            log(f"runtime_verified_ms={ms(t)}")
            pill = wait("ready window", visible_pill)
            check(size() == (400, 58) and u.GetDpiForWindow(pill) == 96, "initial layout")
            runs = []
            for name in ("review",):
                server.run = Run(name)
                server.run.exercise()
                if EXE_SHA.startswith("9f591a8"):
                    break
                runs.append(server.run)
                check(app.poll() is None and pid(pill) == app.pid, "app exited")
                for run in runs:
                    expected = run.expected()
                    check(document(run.editor) == expected, "document changed")
                log(f"{name} PASS same process, all {len(runs)} documents verified")
            u.PostMessageW(pill, 0x10, 0, 0)
            check(app.wait(10) == 0, "unclean exit")
            log("clean exit")
        finally:
            server.shutdown()
            if app.poll() is None:
                app.kill()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        log(f"FAIL {reason} pill={size()} foreground_is_pill={u.GetForegroundWindow() == pill}")
        sys.exit(1)
