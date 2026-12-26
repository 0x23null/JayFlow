"""Read-only native engine comparison on a disposable Windows CI VM.

No model/provider, no screenshot upload, no personal files, no input automation.
A synthetic WinForms window is created by this script; real UIA observations
are checked against unique marker text. This is NOT high-level model QA.
"""
import hashlib
import json
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

CANDIDATES = {
    "deskdive": ("https://github.com/lymvista/DeskDive/releases/download/v0.5.1/deskdive-x86_64-pc-windows-msvc.zip",
                 "0c2884c875c00d1687a29beed7c20c1cacb06ec3cf1fd5f4035b0a06461f3421", 8096481),
    "zerodrag": ("https://github.com/GeekLuffy/ZeroDrag/releases/download/v1.4.1/zerodrag.exe",
                 "8dddae691d0128f72bf18a5a3a7839735326ef271d03d504ca6c363fc19f655e", 5907456),
}
TITLE = "JayFlow Evaluation Fixture 47291"
LABEL = "Native Evidence Marker 58302"

FORM = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object Windows.Forms.Form
$form.Text = 'JayFlow Evaluation Fixture 47291'
$form.Size = New-Object Drawing.Size(650,280)
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$label = New-Object Windows.Forms.Label
$label.Text = 'Native Evidence Marker 58302'
$label.AutoSize = $true
$label.Location = New-Object Drawing.Point(30,30)
$form.Controls.Add($label)
$box = New-Object Windows.Forms.TextBox
$box.AccessibleName = 'Native Evidence Marker 58302'
$box.Text = 'synthetic fixture only'
$box.Location = New-Object Drawing.Point(30,76)
$box.Width = 500
$form.Controls.Add($box)
$form.Add_Shown({$form.Activate(); $box.Focus()})
[void]$form.ShowDialog()
"""

def fetch(candidate, root):
    url, digest, size = CANDIDATES[candidate]
    with urllib.request.urlopen(url, timeout=35) as response:
        data = response.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError("pinned asset mismatch")
    asset = root / ("deskdive.zip" if candidate == "deskdive" else "zerodrag.exe")
    asset.write_bytes(data)
    if candidate != "deskdive":
        return asset
    with zipfile.ZipFile(asset) as archive:
        matches = [m for m in archive.infolist() if pathlib.PurePosixPath(m.filename).name.lower() == "deskdive.exe"]
        if len(matches) != 1 or matches[0].file_size > 32 * 1024 * 1024:
            raise RuntimeError("unexpected DeskDive archive layout")
        # Extract only the known executable, no external archive paths.
        exe = root / "deskdive.exe"
        exe.write_bytes(archive.read(matches[0]))
    return exe


def isolated_env(root):
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","SYSTEMDRIVE",
                              "NUMBER_OF_PROCESSORS","PROCESSOR_ARCHITECTURE","USERNAME",
                              "USERDOMAIN","SESSIONNAME","OS"}}
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "XDG_CONFIG_HOME"):
        path = root / key.lower()
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    env["ZERODRAG_MCP_MODE"] = "guide"
    return env


class Rpc:
    def __init__(self, argv, env, root):
        self.responses = queue.Queue()
        self.process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        text=True, encoding="utf-8", errors="replace", bufsize=1)
        self.ident = 0
        def read():
            for line in self.process.stdout:
                try:
                    packet = json.loads(line)
                    if isinstance(packet, dict) and "id" in packet:
                        self.responses.put(packet)
                except (ValueError, TypeError):
                    pass
        threading.Thread(target=read, daemon=True).start()

    def call(self, method, params=None, timeout=15):
        self.ident += 1
        ident = self.ident
        self.process.stdin.write(json.dumps({"jsonrpc":"2.0","id":ident,"method":method,"params":params or {}})+"\n")
        self.process.stdin.flush()
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            try: packet = self.responses.get(timeout=max(.01, deadline-time.monotonic()))
            except queue.Empty: break
            if packet.get("id") == ident:
                if "error" in packet:
                    raise RuntimeError("RPC refusal")
                return packet.get("result", {})
        raise TimeoutError("RPC timeout")

    def notify(self, method):
        self.process.stdin.write(json.dumps({"jsonrpc":"2.0","method":method})+"\n")
        self.process.stdin.flush()

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


def probe(candidate, root):
    exe = fetch(candidate, root)
    env = isolated_env(root)
    config = root / "probe.toml"
    config.write_text('version = 1\n[control]\nexecution_mode = "guide"\n[routing]\nbrain = "disabled"\nspeech = "disabled"\ndecide = "local"\nmotor = "direct"\nverify = "os"\n', encoding="utf-8")
    if candidate == "deskdive":
        argv = [str(exe), "--config", str(config), "mcp", "--headless", "--review-policy", "standard"]
        names = {"desktop_observe", "desktop_act", "session_status", "session_stop"}
    else:
        argv = [str(exe), "--mcp"]
        names = {"zerodrag_list_windows", "zerodrag_snapshot_uia", "zerodrag_fast_action"}
    rpc = None
    report = {"candidate":candidate,"asset_verified":True,"handshake":False,"tool_contract":False,
              "fixture_window_seen":False,"fixture_element_seen":False,
              "actual_high_level_model_test":"NOT_RUN","scope":"read_only_native_fixture"}
    try:
        rpc = Rpc(argv, env, root)
        rpc.call("initialize", {"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"jayflow-eval","version":"1"}})
        rpc.notify("notifications/initialized")
        report["handshake"] = True
        listed = rpc.call("tools/list")
        report["tool_contract"] = names <= {tool.get("name") for tool in listed.get("tools",[])}
        if candidate == "deskdive":
            result = rpc.call("tools/call", {"name":"desktop_observe","arguments":{"include_image":False}}, timeout=25)
            if not result.get("isError",False):
                text = json.dumps(result, ensure_ascii=False)
                report["fixture_window_seen"] = TITLE in text
                report["fixture_element_seen"] = LABEL in text
            report["stop_ack"] = not rpc.call("tools/call", {"name":"session_stop","arguments":{}}).get("isError",False)
        else:
            windows = rpc.call("tools/call", {"name":"zerodrag_list_windows","arguments":{}})
            elements = rpc.call("tools/call", {"name":"zerodrag_snapshot_uia","arguments":{}})
            report["fixture_window_seen"] = not windows.get("isError",False) and TITLE in json.dumps(windows,ensure_ascii=False)
            report["fixture_element_seen"] = not elements.get("isError",False) and LABEL in json.dumps(elements,ensure_ascii=False)
    except (RuntimeError, OSError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        report["blocked_reason"] = type(exc).__name__
    finally:
        if rpc: rpc.close()
        if candidate == "deskdive":
            try:
                subprocess.run([str(exe),"--config",str(config),"daemon","stop"],cwd=root,env=env,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
    report["native_readiness"] = "OBSERVED" if all(report[k] for k in ("handshake","tool_contract","fixture_window_seen","fixture_element_seen")) else "BLOCKED_OR_FAIL"
    print(json.dumps(report, sort_keys=True))
    return report["native_readiness"] == "OBSERVED"


def main():
    if sys.platform != "win32":
        raise SystemExit("This probe requires a disposable Windows runner.")
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("JAYFLOW_ENGINE_EVAL") != "1":
        raise SystemExit("Refusing outside explicitly designated Windows CI fixture.")
    candidate = sys.argv[1]
    if candidate not in CANDIDATES:
        raise SystemExit("Unknown pinned candidate.")
    with tempfile.TemporaryDirectory(prefix="jayflow-native-eval-") as d:
        root = pathlib.Path(d)
        script = root / "fixture.ps1"
        script.write_text(FORM, encoding="utf-8")
        fixture = subprocess.Popen(["powershell.exe","-NoProfile","-NonInteractive","-STA","-File",str(script)],
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            time.sleep(3)
            if fixture.poll() is not None:
                print(json.dumps({"candidate":candidate,"native_readiness":"BLOCKED_OR_FAIL","blocked_reason":"fixture failed to open","actual_high_level_model_test":"NOT_RUN"}))
                raise SystemExit(2)
            if not probe(candidate, root):
                raise SystemExit(2)
        finally:
            if fixture.poll() is None:
                fixture.terminate()
                fixture.wait(timeout=10)

if __name__ == "__main__":
    main()
