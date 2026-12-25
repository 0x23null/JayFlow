#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
cargo fmt --check
cargo test --locked
cargo check --locked
cargo test --locked --manifest-path vendor/freefall/clients/Cargo.toml -p freefall-client-core --lib
