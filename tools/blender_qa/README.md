# Static Blender artifact & PNG preview verifier (`tools/blender_qa`)

Pure-stdlib **offline-only** verifier aligned with JayFlow creative QA
scenarios `BLD1`, `BLD2`, `BLD3`, `BLD4`, and `XAPP1` (`Refs #24, #3, #13`).
Not sufficient on its own for acceptance, creative test credit, or merge
(`acceptance_sufficient: false`, `requires_independent_blender_verification: true`).

## Supported `.blend` scope
- **Supported:** classic **4.x or earlier** 12-byte `.blend` headers (`BLENDER` + `_`/`-` + `v`/`V` + version `< 500`), uncompressed or gzip-compressed (32 MiB decompression cap), walking `BHead` blocks and requiring `DNA1` starting with `SDNA`, `ENDB`, and **zero trailing bytes after `ENDB`**.
- **Explicitly `INCONCLUSIVE` (exit code `1`, `valid: false`):**
  - Default **zstd-compressed** `.blend` files (`\x28\xb5\x2f\xfd` -> `status: "unsupported_zstd_compression"`).
  - **Blender 5.x** extended headers (e.g. `BLENDER17-01v0500`) and classic headers with version `>= 500` (`status: "unsupported_blender5_format"`).

## Scenario IDs (matching issue `#24`)
- **`bld1`** (table with four legs): classic `.blend` structure (`SC`/`OB`/`ME` + `SDNA` + `ENDB` + exact EOF) and optional visible non-blank PNG `--preview`. Manifest binds `blend_sha256` (and `preview_sha256` when provided).
- **`bld2`** (low-poly house/tree scene with camera, light, and preview render): classic `.blend` structure (`SC`/`OB`/`ME`/`CA`/`LA` + `SDNA` + `ENDB` + exact EOF) and visible non-blank PNG `--preview`. Manifest binds `blend_sha256` and `preview_sha256`.
- **`bld3`** (night/style edit of prior fixture copy; **not SHA alone**): verifies untouched original SHA-256, distinct path and inode, full structure of **both** original and saved-as `.blend`, changed saved-as SHA-256, visible non-blank `--preview`, and optional `--original-preview` pixel diff. Manifest **must bind** `original_sha256`, **`saved_as_sha256`**, `preview_sha256` (and `original_preview_sha256` when provided) — omitting or mismatching `saved_as_sha256` fails with `manifest_binding_mismatch` and `provenance_bound: false`.
- **`bld4`** (2-second 3D animation, `>= 3` distinct keyed poses): classic `.blend` structure (`SC`/`OB`/`ME`/`CA`/`AC` + `SDNA` + `ENDB` + exact EOF) and **at least 3** visible non-blank PNG `--frame` images with unique SHA-256 digests and alpha-aware pixel differences across consecutive frames and first-to-last frame. Manifest binds `blend_sha256` and exact ordered list `frame_sha256s`.
- **`xapp1`** (small Blender scene + project note): classic `.blend` structure (`SC`/`OB`/`ME`) plus bounded UTF-8 note term check and heuristic token-prefix scan (`secret_scan_scope: "heuristic_prefix_patterns_only_not_exhaustive"`). Manifest binds `blend_sha256` and `note_sha256`.

## Safety checks
- **Symlink / NTFS reparse safety & exclusive output:** rejects symlinks and Windows reparse points (`0x400`) on inputs, ancestors, and report destinations. `--out` refuses directories and refuses overwriting any input artifact (path or `(st_dev, st_ino)` hardlink match), writing via `tempfile.mkstemp` (`O_CREAT|O_EXCL`) + `flush()` + `os.fsync()` + atomic `os.replace()`.
- **Strict PNG & alpha-aware visibility:** validates signature, `IHDR` first chunk, consecutive `IDAT` chunks, zero-length `IEND` at exact EOF, CRC-32, 8-bit non-interlaced `IHDR` (`0, 2, 4, 6`), bounded `IDAT` inflation requiring zlib `eof == true` and empty `unused_data`, and scanline filters `0..4`. Transparent pixels (`alpha == 0`) are excluded from visibility and diff counts.

## Usage
```sh
python tools/blender_qa/inspect_blend.py bld1 --blend table.blend [--preview table.png] [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py bld2 --blend scene.blend --preview scene.png [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py bld3 --original orig.blend --expected-original-sha256 <hex> --saved-as night.blend --preview night.png [--original-preview day.png] [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py bld4 --blend anim.blend --frame f1.png --frame f2.png --frame f3.png [--manifest manifest.json]
python tools/blender_qa/inspect_blend.py xapp1 --blend scene.blend --note summary.txt --require scene.blend --require saved [--manifest manifest.json]
```
Exit codes: `0` (`PASS`), `1` (`FAIL` or `INCONCLUSIVE`), `2` (input/security error).

## Honesty note and limitations
Every report explicitly emits `"scope": "offline_static_artifact_check_only"`, `"supported_blend_scope": "classic_4x_or_earlier_uncompressed_or_gzip_only"`, `"requires_independent_blender_verification": true`, `"acceptance_sufficient": false`, `"real_model_test": "NOT_RUN"`, `"blender_gui_verified": false`, `"live_model_verified": false`, and `"not_verified"` listing `jayflow_execution_provenance`, `independent_blender_reopen_autoexec_disabled`, `independent_blender_render_or_playback`, `preview_rendered_from_blend`, `scene_semantic_validity`, `interactive_blender_gui`, `viewport_rendering_quality`, `live_model_planning`, and `real_user_save_dialog` (plus scenario-specific semantic gaps and `artifact_provenance_unbound` when `--manifest` is omitted). Keep this static helper strictly separate from actual JayFlow-produced artifacts and independent read-only Blender reopen with `--disable-autoexec`, render, and timeline playback; standalone fixtures receive zero creative test credit.
