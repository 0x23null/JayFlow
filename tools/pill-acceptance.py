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
import re
import subprocess
import sys
import tempfile
import threading
from time import perf_counter as now, sleep

EXE_SHA = "49e1625092fd071cc3a653dc7e1bf98801a9197e734615a8b1eb21f55f0c5b3e"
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
            check(run.allowed and b"data:image/" in body and run.marker in json.dumps(json.loads(body), ensure_ascii=False),
                  "missing consent, frame or task marker")
            del body
            run.calls += 1
            check(run.calls <= 3, "unexpected retry")
            log(f"{run.name} loopback POST {run.calls} with frame and marker")
            if run.name == "paint":
                check(u.GetForegroundWindow() == run.paint, "Paint not foreground")
                if run.calls == 1:
                    run.lines = paint_pattern(run.paint)
                    check(sum(read_strokes(run)) == 0, "expected empty canvas")
                    log("blank Paint patch verified, returning six real drag commands")
                    reply = "\n".join(f"drag {a} {b} {d} {e}" for (a,b),(d,e) in run.lines)
                else:
                    hits = read_strokes(run)
                    log(f"Paint before done samples={hits}")
                    check(min(hits) >= 16, "no visible ink before done")
                    reply = 'done "House drawn"'
            elif run.name == "stop":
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


def submit(prompt):
    t = now()
    keys(17, 16, 32)
    wait("shortcut", lambda: size()[0] == 760 and u.GetForegroundWindow() == pill)
    log(f"focused_pill_ms={ms(t)}")
    sleep(.25)
    # Paste the literal Vietnamese request through the focused textbox.
    kernel = c.windll.kernel32
    kernel.GlobalAlloc.restype = kernel.GlobalLock.restype = c.c_void_p
    data = (prompt + "\0").encode("utf-16-le")
    handle = c.c_void_p(kernel.GlobalAlloc(2, len(data)))
    ptr = kernel.GlobalLock(handle)
    check(ptr, "clipboard allocation")
    c.memmove(ptr, data, len(data))
    kernel.GlobalUnlock(handle)
    check(u.OpenClipboard(pill), "clipboard busy")
    try:
        check(u.EmptyClipboard() and u.SetClipboardData(13, handle), "paste setup")
    finally:
        u.CloseClipboard()
    check(u.GetForegroundWindow() == pill, "prompt lost focus")
    keys(17, 86)
    sleep(.25)
    check(u.GetForegroundWindow() == pill, "submit lost focus")
    enter = now()
    keys(13)
    return enter


def consent(run, enter):
    wait("Drive consent", lambda: size() == (760, 345), 40)
    log(f"consent observed enter_ms={ms(enter)}")
    sleep(.45)
    check(not run.calls and not run.failed, "unexpected pre-consent request")
    run.allowed = True
    grant = click((760, 345), 219, 240)
    log("clicked Only once")
    wait("consent dismissed", lambda: size() != (760, 345), 3)
    return grant


def paint_pattern(hwnd):
    # Require a blank patch inside the actual visible classic Paint view.
    view = u.FindWindowExW(hwnd, 0, "MSPaintView", None)
    r = w.RECT()
    check(view and u.GetWindowRect(view, c.byref(r)), "no Paint view")
    x, y = max(30, r.left + 60), max(285, r.top + 50)
    check(x + 160 < min(r.right, 1024) and y + 145 < min(r.bottom, 768), "small view")
    pts = [(x, y+60), (x+70, y), (x+140, y+60), (x+140, y+135),
           (x, y+135), (x, y+60), (x+140, y+60)]
    return list(zip(pts, pts[1:]))


def read_strokes(run):
    # Copy just the test patch into an in-memory DC. Never persist desktop pixels.
    g = c.windll.gdi32
    x, y = run.lines[0][0][0] - 5, run.lines[0][1][1] - 5
    dc = u.GetDC(0)
    mem = g.CreateCompatibleDC(dc)
    bmp = g.CreateCompatibleBitmap(dc, 150, 145)
    prev = g.SelectObject(mem, bmp)
    try:
        check(g.BitBlt(mem, 0, 0, 150, 145, dc, x, y, 0x00CC0020), "cannot inspect Paint")
        hits = []
        for (a, b), (d, e) in run.lines:
            n = 0
            for i in range(1, 20):
                px, py = round(a+(d-a)*i/20), round(b+(e-b)*i/20)
                check(pid(u.WindowFromPoint(w.POINT(px, py))) == pid(run.paint), "canvas covered")
                if any(0 <= g.GetPixel(mem, px-x+dx, py-y+dy) < 0x808080
                       for dx in (-2,-1,0,1,2) for dy in (-2,-1,0,1,2)):
                    n += 1
            hits.append(n)
        return hits
    finally:
        g.SelectObject(mem, prev)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(0, dc)


def draw(run):
    check(not u.FindWindowW("MSPaintApp", None), "unexpected existing Paint")
    run.marker = "Hãy mở paint và vẽ 1 gì đó"
    t = submit(run.marker)
    log("Paint submitted")
    run.paint = wait("visible Paint", lambda: u.FindWindowW("MSPaintApp", None)
                     if u.IsWindowVisible(u.FindWindowW("MSPaintApp", None)) else 0)
    log(f"Paint visible PID={pid(run.paint)} enter_ms={ms(t)}")
    grant = consent(run, t)
    wait("first draw request", lambda: run.calls or run.failed)
    check(not run.failed, "invalid drawing request")
    log(f"draw request after_consent_ms={ms(grant)}")
    wait("first ink", lambda: run.failed or (hasattr(run, "lines") and max(read_strokes(run)) >= 8))
    check(not run.failed, "stroke failure")
    log(f"first ink enter_ms={ms(t)} after_consent_ms={ms(grant)}")
    wait("draw result", lambda: size() == (400, 238))
    log(f"Paint result enter_ms={ms(t)} after_consent_ms={ms(grant)}")
    sleep(.3)
    hits = read_strokes(run)
    log(f"Paint visible house samples per line of 19={hits} posts={run.calls}")
    check(min(hits) >= 16 and run.calls == 2 and not run.failed, "incomplete drawing")
    # Remove the pointer from the drawing then force Paint to repaint its own content.
    u.SetCursorPos(10, 10)
    u.InvalidateRect(run.paint, None, True)
    sleep(.3)
    retained = read_strokes(run)
    log(f"after repaint samples={retained}")
    check(min(retained) >= 16, "drawing disappeared")
    log("Paint PASS retained after repaint")
    diagnostics(False)


def browse(run):
    browser = u.FindWindowW("Chrome_WidgetWin_1", None)
    log(f"browser present before prompt={bool(browser)}")
    t = submit("mở youtube")
    log("YouTube submitted")
    def edge():
        h = u.GetForegroundWindow()
        cls = c.create_unicode_buffer(80)
        u.GetClassNameW(h, cls, 80)
        return h if cls.value == "Chrome_WidgetWin_1" else 0
    h = wait("browser window", edge, 25)
    log(f"browser foreground enter_ms={ms(t)}")
    def title_category(hwnd):
        value = c.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, value, 256)
        return [v for v in ("youtube","edge","welcome","set up","new tab","error","first run","security","blank","profile","sign in","browser")
                if v in value.value.lower()]
    title = c.create_unicode_buffer(256)
    def youtube_title():
        h = 0
        while True:
            h = u.FindWindowExW(0, h, "Chrome_WidgetWin_1", None)
            if not h:
                return 0
            if u.IsWindowVisible(h):
                u.GetWindowTextW(h, title, 256)
                if "youtube" in title.value.lower():
                    return h
    until = now() + 12
    while not youtube_title() and now() < until:
        sleep(.05)
    w0 = 0
    while True:
        w0 = u.FindWindowExW(0, w0, "Chrome_WidgetWin_1", None)
        if not w0:
            break
        if u.IsWindowVisible(w0):
            r = w.RECT()
            u.GetWindowRect(w0, c.byref(r))
            log(f"browser PID={pid(w0)} active={w0==edge()} width={r.right-r.left} categories={title_category(w0)}")
    h = youtube_title() or edge()
    check(h, "browser lost")
    u.GetWindowTextW(h, title, 256)
    categories = [v for v in ("youtube","edge","welcome","set up","new tab","error","first run","security")
                  if v in title.value.lower()]
    log(f"tab title categories={categories} enter_ms={ms(t)}")
    check(u.GetForegroundWindow() == h and not run.calls and not run.failed, "browser focus")
    keys(17, 76)
    sleep(.3)
    check(u.GetForegroundWindow() == h, "address bar focus")
    seq = u.GetClipboardSequenceNumber()
    keys(17, 67)
    wait("address copied", lambda: u.GetClipboardSequenceNumber() != seq)
    url = clipboard()
    log(f"address contains youtube={'youtube.com' in url.lower()} setup={'edge://' in url.lower()}")
    check("youtube" in categories, "no YouTube title")
    check(url.rstrip("/") in ("https://www.youtube.com", "https://youtube.com"), "wrong host")
    log(f"browser address verified https YouTube root enter_ms={ms(t)} loopback_calls={run.calls}")
    keys(27)
    log("YouTube PASS")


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
        prompt = "open notepad and type " + self.marker
        if self.name == "review":
            prompt += " then press return"
        enter = submit(prompt)
        log(f"{self.name} Enter marker={self.marker}")
        fresh = wait("new Notepad", lambda: notepads() - old)
        check(len(fresh) == 1, "ambiguous editor")
        self.editor = fresh.pop()
        check(document(self.editor) == "", "expected blank editor")
        log(f"new Notepad PID={pid(self.editor)} Edit blank enter_ms={ms(enter)}")
        grant = consent(self, enter)
        if self.name == "stop":
            wait("pending request", self.pending.is_set)
            log(f"held request after_consent_ms={ms(grant)}")
            wait("running", lambda: size() == (470, 238))
            stop = click((470, 238), 423, 27)
            log("clicked Stop")
            wait("cancel card", lambda: size() == (400, 238), 8)
            log(f"result card stop_ms={ms(stop)} reply_still_held=true")
            sleep(.3)
            diagnostics(True)
            self.release.set()
            sleep(1)
            check(document(self.editor) == "" and self.calls == 1, "unexpected edit or retry")
            log("stopped editor still blank after releasing held completion")
        else:
            wait("exact text", lambda: document(self.editor) == self.marker or self.failed)
            check(not self.failed, "endpoint rejected request")
            log(f"WM_GETTEXT exact={self.marker} enter_ms={ms(enter)} "
                f"after_consent_ms={ms(grant)} after_type_reply_ms={ms(self.sent)}")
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
            log(f"result card enter_ms={ms(enter)} after_consent_ms={ms(grant)}")
            if self.name == "review":
                newline = document(self.editor) == self.expected()
                log(f"Return independently observed={newline} calls={self.calls}")
                sleep(.3)
                diagnostics(False)
            check(self.calls == (3 if self.name == "review" else 2)
                  and document(self.editor) == self.expected(), "incomplete turn")
        check(not self.failed, "endpoint failure")
        sleep(.4)


def diagnostics(stopped):
    seq = u.GetClipboardSequenceNumber()
    # Find the footer row on the idle result card regardless of summary wrapping.
    # At 96 DPI the copy button crosses both x=180 and x=210.
    left, top, _, _ = rect()
    dc = u.GetDC(0)
    try:
        rows = [y for y in range(128, 225)
                if all(0x262626 < c.windll.gdi32.GetPixel(dc,left+x,top+y) < 0x666666
                       for x in [180, 210])]
    finally:
        u.ReleaseDC(0, dc)
    for y in ([rows[-1]-7] if rows else []) + [159, 140, 176, 195, 213]:
        if u.GetClipboardSequenceNumber() != seq:
            break
        click((400,238), 190, y)
        sleep(.35)
    wait("diagnostics", lambda: u.GetClipboardSequenceNumber() != seq, 2)
    diag = clipboard()
    check(diag.startswith("JayFlow 0.2.6") and "error=false" in diag, "invalid diagnostics")
    if stopped:
        check("stopped=true actions=0" in diag, "missing cancellation evidence")
        log("JayFlow diagnostics stopped=true actions=0")
    for line in diag.splitlines():
        if re.fullmatch(r"timing: (?:[a-z_]+=(?:[0-9]+|true|false|approved) ?)+", line):
            log(line)


def clipboard():
    kernel = c.windll.kernel32
    u.GetClipboardData.restype = kernel.GlobalLock.restype = c.c_void_p
    check(u.OpenClipboard(0), "clipboard busy")
    try:
        handle = c.c_void_p(u.GetClipboardData(13))
        ptr = kernel.GlobalLock(handle)
        check(ptr, "no diagnostics")
        try:
            return c.wstring_at(ptr)
        finally:
            kernel.GlobalUnlock(handle)
    finally:
        u.CloseClipboard()


def main():
    global pill
    check(sys.argv[2] in ("paint","review","stop","youtube","cold"), "bad case")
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
            case = sys.argv[2]
            if case == "paint":
                server.run = Run("paint")
                draw(server.run)
            if case in ("youtube","cold"):
                server.run = Run("youtube")
                browse(server.run)
            for name in {"review": ["review"], "stop": ["stop", "recovery"]}.get(case, []):
                server.run = Run(name)
                server.run.exercise()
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
