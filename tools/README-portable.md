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
