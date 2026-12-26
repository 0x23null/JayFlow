# Static Blender artifact & PNG preview verifier (`tools/blender_qa`)

Pure-stdlib offline verifier for JayFlow creative QA scenarios `BLD1`, `BLD2`,
`BLD3`, and `XAPP1` (`Refs #24, #3, #13`).

## What this checks
- **Symlink / NTFS reparse safety:** rejects symlinks and Windows reparse points (`0x400`) on target paths, ancestors, and temp report files.
- **`.blend` inspection:** reads classic 12-byte uncompressed or gzip-compressed `.blend` headers (32/64-bit, little/big endian, bounded 32 MiB decompression cap) and walks `BHead` blocks up to `ENDB`, recording file SHA-256 and block counts (`SC`, `OB`, `ME`, `AC`, `DNA1`, `ENDB`, etc.). Zstd-compressed `.blend` files (`\x28\xb5\x2f\xfd`) are reported honestly as `zstd_compressed_header_only` (`blocks_inspected: false`).
- **PNG preview inspection:** validates PNG signature, CRC-32 on every chunk, 8-bit `IHDR` (color types `0, 2, 4, 6`, non-interlaced), bounded `IDAT` inflation (32 MiB cap), `IEND`, and full scanline reconstruction across filters `0..4` (`None`, `Sub`, `Up`, `Average`, `Paeth`), measuring color diversity, luminance span, non-background ratio, and frame-to-frame pixel diffs for `BLD2`.
- **Scenario verdicts:**
  - `bld1`: valid `.blend` with `ENDB` + `SC`/`OB`/`ME` blocks and a non-blank PNG preview.
  - `bld2`: `bld1` + `AC` (Action) block + distinct `preview_a` vs `preview_b` frames.
  - `bld3`: verifies untouched original SHA-256, distinct path and inode, valid saved-as `.blend`, and changed saved-as digest.
  - `xapp1`: verifies UTF-8 summary note contains required terms and no secret/token patterns (`AIza...`, `sk-...`, `gh*...`).

## Usage
```sh
python tools/blender_qa/inspect_blend.py bld1 --blend scene.blend --preview preview.png
python tools/blender_qa/inspect_blend.py bld2 --blend anim.blend --preview-a f1.png --preview-b f2.png
python tools/blender_qa/inspect_blend.py bld3 --original orig.blend --expected-original-sha256 <hex> --saved-as copy.blend
python tools/blender_qa/inspect_blend.py xapp1 --note summary.txt --require scene.blend --require saved
```
Exit codes: `0` (`PASS`), `1` (`FAIL`), `2` (input/security error).

## Honesty note and limitations
Every report explicitly emits `"real_model_test": "NOT_RUN"`, `"blender_gui_verified": false`, `"live_model_verified": false`, and `"not_verified": ["interactive_blender_gui", "viewport_rendering_quality", "live_model_planning", "real_user_save_dialog"]`. Static byte verification does not prove Blender GUI usability, artistic quality, or live-model planning.
