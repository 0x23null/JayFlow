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
