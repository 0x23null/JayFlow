# Static Blender artifact & PNG preview verifier (`tools/blender_qa`)

Pure-stdlib **offline-only** verifier for JayFlow creative QA scenarios `BLD1`,
`BLD2`, `BLD3`, and `XAPP1` (`Refs #24, #3, #13`). Not sufficient on its own for
acceptance or merge (`acceptance_sufficient: false`).

## What this checks
- **Symlink / NTFS reparse safety & exclusive output:** rejects symlinks and Windows reparse points (`0x400`) on targets, ancestors, and report destinations. `--out` refuses to overwrite any input file (path or inode/hardlink match) and writes through an exclusive temp file (`tempfile.mkstemp`, `flush` + `fsync` + atomic `os.replace`).
- **`.blend` structural inspection:** reads classic 12-byte uncompressed or gzip-compressed `.blend` headers (32/64-bit, little/big endian, 32 MiB decompression cap), walks `BHead` blocks, and requires `DNA1` starting with `SDNA`, `ENDB`, and **zero trailing bytes after `ENDB`**. Unsupported zstd-compressed `.blend` files (`\x28\xb5\x2f\xfd`) report `valid: false`, `status: "unsupported_zstd_compression"`, and `INCONCLUSIVE` (exit code `1`).
- **Strict PNG & alpha-aware preview inspection:** validates PNG signature, `IHDR` first chunk, consecutive `IDAT` chunks, zero-length `IEND` at exact EOF, per-chunk CRC-32, 8-bit non-interlaced `IHDR` (`0, 2, 4, 6`), bounded `IDAT` inflation requiring zlib `eof == true` and empty `unused_data`, and scanline reconstruction across filters `0..4`. Fully transparent pixels (`alpha == 0`) are excluded from visibility/distinctness metrics so RGB noise under `alpha == 0` never counts as non-blank or changed frames.
- **Optional `--manifest` binding:** validates scenario ID, non-empty `fixture_id`, and exact SHA-256 digests (`provenance_bound: true` only when supplied and matched).
- **Scenario verdicts:**
  - `bld1`: structurally valid `.blend` (`SC`/`OB`/`ME` + `SDNA` + `ENDB` + exact EOF) and visible non-blank PNG preview.
  - `bld2`: `bld1` + `AC` (Action) block + visible frame-to-frame pixel differences.
  - `bld3`: verifies untouched original SHA-256, distinct path and inode, **full structural validity of both original and saved-as `.blend`**, and changed saved-as digest.
  - `xapp1`: bounded UTF-8 term check + heuristic token-prefix check (`secret_scan_scope: "heuristic_prefix_patterns_only_not_exhaustive"` — **not** an exhaustive secret-absence or cross-app provenance proof).

## Usage
```sh
python tools/blender_qa/inspect_blend.py bld1 --blend scene.blend --preview preview.png [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py bld2 --blend anim.blend --preview-a f1.png --preview-b f2.png [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py bld3 --original orig.blend --expected-original-sha256 <hex> --saved-as copy.blend [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py xapp1 --note summary.txt --require scene.blend --require saved
```
Exit codes: `0` (`PASS`), `1` (`FAIL` or `INCONCLUSIVE`), `2` (input/security error).

## Honesty note and limitations
Every report explicitly emits `"scope": "offline_static_artifact_check_only"`, `"acceptance_sufficient": false`, `"real_model_test": "NOT_RUN"`, `"blender_gui_verified": false`, `"live_model_verified": false`, and `"not_verified"` listing `jayflow_execution_provenance`, `preview_rendered_from_blend`, `scene_semantic_validity`, `interactive_blender_gui`, `viewport_rendering_quality`, `live_model_planning`, and `real_user_save_dialog` (plus `artifact_provenance_unbound` when `--manifest` is omitted, and `exhaustive_secret_absence` / `cross_app_transfer_provenance` on `xapp1`). Do not generate substitute scenes/renders as JayFlow outputs.
