# Run on a disposable Windows desktop without a configured account or key.
param([Parameter(Mandatory)][string] $Exe)
$ErrorActionPreference = 'Stop'
$oldData = $env:LOCALAPPDATA
$env:LOCALAPPDATA = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid())
$root = Join-Path $env:LOCALAPPDATA "JayFlow/runtime-$($env:JAYFLOW_RUNTIME_SHA256.Substring(0,16))"
try {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $stderr = Join-Path $env:LOCALAPPDATA "startup.txt"
    New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null
    $app = Start-Process $Exe -PassThru -RedirectStandardError $stderr
    do {
        Start-Sleep -Milliseconds 100
        $app.Refresh()
        if ($app.HasExited) { throw "JayFlow exited early ($($app.ExitCode))" }
        if ($watch.Elapsed.TotalSeconds -gt 90) { throw "Window or extraction timeout" }
        if (!$windowMs -and $app.MainWindowTitle -eq 'JayFlow AIO') {
            $windowMs = $watch.ElapsedMilliseconds
        }
    } until ($windowMs -and (Test-Path "$root/.verified"))
    if ((Get-Content "$root/.verified" -Raw) -ne $env:JAYFLOW_RUNTIME_SHA256) { throw "Wrong runtime" }
    Write-Output "First window observed at ${windowMs}ms, runtime ready by $($watch.ElapsedMilliseconds)ms"
    & "$root/brain/python/python.exe" -I -B -m freefall.cli serve --help | Out-Null
    if ($LASTEXITCODE) { throw "Bundled CLI could not load" }
    # Hosted VM only. Prove that a fresh user can actually launch a local app
    # through the shipping UI. Never type unless this process has focus.
    if ($env:RUNNER_ENVIRONMENT -eq "github-hosted") {
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class JayFlowWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hwnd, out Rect rect);
    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left, Top, Right, Bottom; }
    public static int Width(IntPtr hwnd) {
        Rect r;
        return GetWindowRect(hwnd, out r) ? r.Right - r.Left : 0;
    }
}
'@
        $hwnd = $app.MainWindowHandle
        $initial = [JayFlowWindow]::Width($hwnd)
        if (!$initial) { throw "Cannot locate JayFlow pill" }
        $prior = @(Get-Process -Name notepad -ErrorAction SilentlyContinue | ForEach-Object Id)
        $timer = [Diagnostics.Stopwatch]::StartNew()
        foreach ($pass in 1..5) {
            $expand = ($pass % 2 -eq 1)
            $timer.Restart()
            [System.Windows.Forms.SendKeys]::SendWait("^+ ")
            $sendMs = $timer.ElapsedMilliseconds
            do {
                $width = [JayFlowWindow]::Width($hwnd)
                $ready = $width -gt 0 -and (($width -ge 1.5 * $initial) -eq $expand)
                if ($timer.Elapsed.TotalSeconds -gt 10) { throw "Shortcut did not toggle the pill" }
                if (!$ready) { Start-Sleep -Milliseconds 10 }
            } until ($ready)
            Write-Output "Shortcut pass=$pass expand=$expand send_ms=$sendMs observed_ms=$($timer.ElapsedMilliseconds)"
            Start-Sleep -Milliseconds 250
        }
        foreach ($keys in @("open notepad", "{ENTER}")) {
            if ([JayFlowWindow]::GetForegroundWindow() -ne $hwnd) { throw "JayFlow lost focus" }
            $timer.Restart()
            [System.Windows.Forms.SendKeys]::SendWait($keys)
            Start-Sleep -Milliseconds 50
        }
        do {
            $editor = Get-Process -Name notepad -ErrorAction SilentlyContinue |
                Where-Object { $_.Id -notin $prior -and $_.MainWindowHandle -ne 0 } |
                Select-Object -First 1
            if ($timer.Elapsed.TotalSeconds -gt 15) { throw "No new Notepad window" }
            if (!$editor) { Start-Sleep -Milliseconds 50 }
        } until ($editor)
        Write-Output "Keyless local launch: Notepad window observed by $($timer.ElapsedMilliseconds)ms after Enter"
        [void] $editor.CloseMainWindow()
    }
    if (!$app.Responding -or !$app.CloseMainWindow() -or !$app.WaitForExit(10000) -or $app.ExitCode) {
        throw "JayFlow did not close cleanly"
    }
} finally {
    if ($app -and !$app.HasExited) { $app.Kill() }
    # Report only graphics categories from this fresh, credential-free launch.
    if (Test-Path $stderr) {
        $messages = Get-Content $stderr -Raw
        foreach ($category in "OpenGL unavailable", "Glutin", "Wgpu", "Winit", "OpenGL", "panicked") {
            if ($messages -match $category) { Write-Output "Startup diagnostic: $category" }
        }
    }
    $env:LOCALAPPDATA = $oldData
}
