$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
cargo fmt --check
if ($LASTEXITCODE) { exit $LASTEXITCODE }
cargo test --locked
if ($LASTEXITCODE) { exit $LASTEXITCODE }
cargo check --locked
if ($LASTEXITCODE) { exit $LASTEXITCODE }
cargo test --locked --manifest-path vendor/freefall/clients/Cargo.toml -p freefall-client-core --lib
exit $LASTEXITCODE
