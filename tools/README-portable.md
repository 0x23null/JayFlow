# Reproduce portable runtime
Download Freefall v0.3.1 MSI, SHA256SUMS and freefall-sbom.spdx.json from:
https://github.com/walidboulanouar/freefall/releases/tag/v0.3.1
Verify both MSI and SBOM against the release SHA256SUMS. Extract the MSI as
data using a trusted MSI extractor (on Linux, msiextract), without executing it.
Copy only the complete Freefall/brain directory beside your built JayFlow.exe.
Ensure brain/python/python.exe, python313.dll, python313.zip,
python313._pth and Lib/site-packages/freefall/cli.py exist. Preserve all
runtime licenses, upstream MIT license and original release SBOM. JayFlow
finds the runtime relative to the executable with no MSI installation.

## Current provenance
The pinned brain runtime is the official v0.3.1 MSI; the vendored Python
is a source reference, **not executed by AIO**. The modified Rust client
is at the vendor commit recorded in README. Current verified embedded ZIP
SHA-256: 522b3551dafe5430ea4f55f1c3efb4a5c75c46d10b2610b56667b3ab4eb5e1d2.
This is the exact packaged archive's digest, not a claim that every local
ZIP rebuild is byte-identical. The 0.2.3 protocol inspection checked the
actual included runtime supports client.state.ax_focus with after_cmd.
Local extracted files are in a user-trusted directory; the .verified marker
checks provenance and required files, not all files' ongoing integrity.
