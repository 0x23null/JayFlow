# Rebuild JayFlow AIO 0.2.5 for Windows x64

The portable app is a single unsigned EXE. The build uses the official
[Freefall v0.3.1](https://github.com/walidboulanouar/freefall/releases/tag/v0.3.1)
Windows MSI as data. Its Python 3.13 brain runs in the app. The vendored
Python is a source reference. The Rust client is built from the checkout.

## Automated build

Use the exact source commit recorded with the EXE. The
[portable workflow](../.github/workflows/portable.yml) runs for PRs touching
the build or app, and supports manual dispatch once on the default branch.
Both jobs use the same head SHA. A fresh Ubuntu 24.04 runner builds the
archive. A fresh Windows Server 2025 runner builds and tests it with stable
Rust MSVC. The JayFlow-AIO-windows-x64 artifact contains only the EXE and
checksum, retained for 30 days. GitHub requires a signed-in account to
download Actions artifacts. Extract that outer transport ZIP once.

## Rebuild the runtime on Linux

Use a clean checkout and an empty directory outside it. Install Python 3,
curl and msitools. Run from the repository root.

```sh
set -eu
assets=$(mktemp -d)
for asset in SHA256SUMS Freefall-windows-x64.msi freefall-sbom.spdx.json; do
  curl --retry 3 -fsSL -o "$assets/$asset" \
    "https://github.com/walidboulanouar/freefall/releases/download/v0.3.1/$asset"
done
python3 tools/package-runtime.py "$assets" "$assets/brain.zip"
sha256sum "$assets/brain.zip"
```

The script checks the pinned release manifest, verifies both downloads,
uses msiextract without installing or executing the MSI, and packages all
2,543 brain files plus Freefall's MIT license and the original SBOM. It
uses fixed ZIP timestamps, permissions, ordering and Deflate level 9.
Keep the archive outside Git. Do not repack an installed runtime.

| Input | SHA-256 |
|---|---|
| SHA256SUMS | `eceb8a0d544d27b82f4eeea6c69c52f58f81df671d25716a777643a4832ea938` |
| Freefall-windows-x64.msi | `b77bcde14680b6ed3bdc911cbbb604e88d149e8f4d581507bfbb9a40cf45cddc` |
| freefall-sbom.spdx.json | `52fa727756289284e7d9be1185c81167cc380e57f66e5f4dfc583e9e05df0a18` |
| brain.zip | `d40ab05e2a97a755a42055c84b4d99db9277c374a3cce2ae9f933520b213e91d` |

The old 0.2.3 archive digest was `522b3551dafe5430ea4f55f1c3efb4a5c75c46d10b2610b56667b3ab4eb5e1d2`.
The new archive was independently rebuilt from the release assets. A
different compressor can change ZIP bytes. Investigate any mismatch
before proceeding. Runtime extraction uses a digest-specific user directory.
The marker checks provenance and required files, without rehashing every
extracted file on subsequent starts.

## Build the EXE on Windows

Install the x64 MSVC Rust toolchain and Visual Studio C++ Build Tools with
the Windows SDK on the build machine. CI used Rust 1.100.1. Copy the
verified archive into the checkout as brain.zip. In PowerShell 7 run

```powershell
if (Test-Path Env:JAYFLOW_PERSONAL_GEMINI_KEY) { throw "Refusing a personal build" }
$env:JAYFLOW_RUNTIME_ZIP = (Resolve-Path .\brain.zip).Path
$env:JAYFLOW_RUNTIME_SHA256 = "d40ab05e2a97a755a42055c84b4d99db9277c374a3cce2ae9f933520b213e91d"
if ((Get-FileHash $env:JAYFLOW_RUNTIME_ZIP).Hash -ne $env:JAYFLOW_RUNTIME_SHA256) { throw "Wrong runtime" }
rustup toolchain install 1.100.1 --profile minimal
$env:CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS = "-C target-feature=+crt-static"
cargo +1.100.1 build --locked --release --features aio --target x86_64-pc-windows-msvc
if ($LASTEXITCODE) { throw "Build failed" }
cargo +1.100.1 test --locked --release --features aio --target x86_64-pc-windows-msvc -- --test-threads=1
if ($LASTEXITCODE) { throw "AIO checks failed" }
$exe = "JayFlow-AIO-0.2.5.exe"
Copy-Item .\target\x86_64-pc-windows-msvc\release\jayflow.exe $exe
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $exe" | Set-Content "$exe.sha256" -Encoding ascii
```

The explicit MSVC target keeps static CRT flags off host build tools.
The launcher must start without VCRUNTIME140.dll installed. The embedded
Python interpreter retains its own original runtime DLLs.
The checksum identifies one built EXE. Compiler, linker, SDK and runner
updates can change the binary. Keep the source SHA and checksum together.
The EXE embeds no developer credential. Never include settings, DPAPI
files, logs, runtime directories, or a personal executable in delivery.

## Verification boundaries

Run the interactive checks only in a fresh disposable Windows VM. The
workflow checks the window, verified first extraction, CLI import,
Ctrl+Shift+Space expansion, keyless Notepad launch and clean exit. A separate test uses the real bundled brain with a scripted
loopback LM Studio endpoint and a disposable user directory. It exercises
Guide, Stop, scoped consent and reuse. No screenshot is uploaded. The
native smoke workflow separately exercises Win32 fixture input, password
rejection, capture and keyboard hooks. Live-provider timing and real
task quality still require an authorized device trial.
