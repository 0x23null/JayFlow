"""Offline unit tests for tools/blender_qa static .blend and PNG preview verifier."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from tools.blender_qa.inspect_blend import (
    MAX_DECOMPRESSED_BYTES,
    BlenderQaError,
    compare_png_previews,
    evaluate_bld1,
    evaluate_bld2,
    evaluate_bld3,
    evaluate_xapp1,
    inspect_blend_file,
    inspect_png_preview,
    main as cli_main,
)

INSPECTOR = Path(__file__).resolve().parent / "inspect_blend.py"


def _make_bhead(code: bytes, payload: bytes, *, ptr_size: int = 8, endian: str = "little") -> bytes:
    fmt = f"{'<' if endian == 'little' else '>'}4si{'Q' if ptr_size == 8 else 'I'}ii"
    return struct.pack(fmt, code.ljust(4, b"\x00"), len(payload), 0x1000, 1, 1) + payload


def _make_blend(
    blocks: list[tuple[bytes, bytes]],
    *,
    ptr_size: int = 8,
    endian: str = "little",
    version: bytes = b"402",
    include_endb: bool = True,
    include_sdna: bool = True,
    trailing: bytes = b"",
) -> bytes:
    ptr_ch = b"_" if ptr_size == 4 else b"-"
    end_ch = b"v" if endian == "little" else b"V"
    header = b"BLENDER" + ptr_ch + end_ch + version
    body = bytearray(header)
    for code, payload in blocks:
        body.extend(_make_bhead(code, payload, ptr_size=ptr_size, endian=endian))
    if include_sdna and not any(c == b"DNA1" for c, _ in blocks):
        body.extend(_make_bhead(b"DNA1", b"SDNAfixture", ptr_size=ptr_size, endian=endian))
    if include_endb:
        body.extend(_make_bhead(b"ENDB", b"", ptr_size=ptr_size, endian=endian))
    body.extend(trailing)
    return bytes(body)


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def _make_png(
    rows: list[bytes],
    *,
    width: int,
    height: int,
    color_type: int = 2,
    filters: list[int] | None = None,
    idat_payload: bytes | None = None,
) -> bytes:
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    raw = bytearray()
    for y in range(height):
        ftype = filters[y] if filters is not None else 0
        row = rows[y]
        prev = rows[y - 1] if y > 0 else bytes(stride)
        raw.append(ftype)
        for x in range(stride):
            left = row[x - bpp] if x >= bpp else 0
            up = prev[x]
            up_left = prev[x - bpp] if x >= bpp else 0
            if ftype == 0:
                encoded = row[x]
            elif ftype == 1:
                encoded = (row[x] - left) & 0xFF
            elif ftype == 2:
                encoded = (row[x] - up) & 0xFF
            elif ftype == 3:
                encoded = (row[x] - ((left + up) >> 1)) & 0xFF
            elif ftype == 4:
                p = left + up - up_left
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - up_left)
                pred = left if (pa <= pb and pa <= pc) else (up if pb <= pc else up_left)
                encoded = (row[x] - pred) & 0xFF
            else:
                raise ValueError(ftype)
            raw.append(encoded)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    compressed = idat_payload if idat_payload is not None else zlib.compress(bytes(raw))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _sample_rgb_rows(width: int, height: int, *, shift: int = 0) -> list[bytes]:
    rows: list[bytes] = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            if shift <= x < shift + 4 and 2 <= y < 6:
                row.extend((220, 40, 20))
            else:
                row.extend((24, 24, 28))
        rows.append(bytes(row))
    return rows


class BlendInspectorTests(unittest.TestCase):
    def test_classic_32_and_64_bit_little_and_big_endian(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-blend-") as tmp:
            root = Path(tmp)
            for ptr_size, endian in ((4, "little"), (4, "big"), (8, "little"), (8, "big")):
                p = root / f"t_{ptr_size}_{endian}.blend"
                p.write_bytes(
                    _make_blend(
                        [(b"SC", b"scene"), (b"OB", b"cube"), (b"ME", b"mesh")],
                        ptr_size=ptr_size,
                        endian=endian,
                    )
                )
                info = inspect_blend_file(p)
                self.assertTrue(info["valid"])
                self.assertTrue(info["blocks_inspected"])
                self.assertTrue(info["has_endb"])
                self.assertTrue(info["has_sdna"])
                self.assertEqual(info["trailing_bytes"], 0)
                self.assertEqual(info["pointer_bits"], ptr_size * 8)
                self.assertEqual(info["endianness"], endian)

    def test_gzip_blend_bomb_cap_zstd_unsupported_and_structural_failures(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-blend-comp-") as tmp:
            root = Path(tmp)
            gz = root / "scene.blend"
            gz.write_bytes(gzip.compress(_make_blend([(b"SC", b"a"), (b"OB", b"b"), (b"ME", b"c")])))
            info = inspect_blend_file(gz)
            self.assertEqual(info["compression"], "gzip")
            self.assertTrue(info["valid"])

            bomb = root / "bomb.blend"
            bomb.write_bytes(gzip.compress(b"BLENDER-v402" + (b"\x00" * (MAX_DECOMPRESSED_BYTES + 16))))
            with self.assertRaises(BlenderQaError):
                inspect_blend_file(bomb)

            zstd = root / "modern.blend"
            zstd.write_bytes(b"\x28\xb5\x2f\xfd" + b"\x00" * 16)
            zinfo = inspect_blend_file(zstd)
            self.assertEqual(zinfo["status"], "unsupported_zstd_compression")
            self.assertFalse(zinfo["valid"])
            self.assertFalse(zinfo["blocks_inspected"])

            no_endb = root / "noend.blend"
            no_endb.write_bytes(_make_blend([(b"SC", b"s")], include_endb=False))
            self.assertEqual(inspect_blend_file(no_endb)["status"], "missing_endb")

            no_sdna = root / "nosdna.blend"
            no_sdna.write_bytes(_make_blend([(b"SC", b"s")], include_sdna=False))
            self.assertEqual(inspect_blend_file(no_sdna)["status"], "missing_sdna")
            self.assertFalse(inspect_blend_file(no_sdna)["valid"])

            trailing = root / "trailing.blend"
            trailing.write_bytes(_make_blend([(b"SC", b"s")], trailing=b"junk"))
            self.assertEqual(inspect_blend_file(trailing)["status"], "trailing_bytes_after_endb")
            self.assertFalse(inspect_blend_file(trailing)["valid"])

            bad_len = root / "badlen.blend"
            bad_len.write_bytes(b"BLENDER-v402" + struct.pack("<4siQii", b"SC\x00\x00", 999, 0, 0, 0))
            with self.assertRaises(BlenderQaError):
                inspect_blend_file(bad_len)

    def test_strict_png_decoder_and_transparent_alpha_noise_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-png-") as tmp:
            root = Path(tmp)
            rows = _sample_rgb_rows(16, 10, shift=2)
            filtered = root / "filters.png"
            filtered.write_bytes(
                _make_png(rows, width=16, height=10, color_type=2, filters=[0, 1, 2, 3, 4, 0, 1, 2, 3, 4])
            )
            info = inspect_png_preview(filtered)
            self.assertTrue(info["non_blank"])
            self.assertGreaterEqual(info["distinct_colors"], 2)

            blank = root / "blank.png"
            blank.write_bytes(_make_png([bytes((30, 30, 30)) * 10 for _ in range(8)], width=10, height=8))
            self.assertFalse(inspect_png_preview(blank)["non_blank"])

            # Fully transparent RGB noise must NEVER count as visible or distinct frames.
            noise_a = [b"".join(bytes(((x * 17) % 256, (y * 31) % 256, ((x + y) * 19) % 256, 0)) for x in range(10)) for y in range(8)]
            noise_b = [b"".join(bytes((255 - (x * 17) % 256, 0, 200, 0)) for x in range(10)) for _ in range(8)]
            pa = root / "alpha_a.png"
            pb = root / "alpha_b.png"
            pa.write_bytes(_make_png(noise_a, width=10, height=8, color_type=6))
            pb.write_bytes(_make_png(noise_b, width=10, height=8, color_type=6))
            ia = inspect_png_preview(pa)
            self.assertEqual(ia["visible_pixel_count"], 0)
            self.assertFalse(ia["non_blank"])
            diff = compare_png_previews(pa, pb)
            self.assertEqual(diff["changed_pixel_count"], 0)
            self.assertFalse(diff["distinct_frames"])

            # Adversarial PNG container/zlib corruption checks.
            valid_raw = zlib.compress(b"".join(b"\x00" + r for r in rows))
            trunc_zlib = root / "trunc.png"
            trunc_zlib.write_bytes(_make_png(rows, width=16, height=10, idat_payload=valid_raw[:-3]))
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(trunc_zlib)

            extra_zlib = root / "extra_zlib.png"
            extra_zlib.write_bytes(_make_png(rows, width=16, height=10, idat_payload=valid_raw + b"junk"))
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(extra_zlib)

            ihdr = struct.pack(">IIBBBBB", 16, 10, 8, 2, 0, 0, 0)
            bad_order = root / "bad_order.png"
            bad_order.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                + _png_chunk(b"tEXt", b"k\x00v")
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", valid_raw)
                + _png_chunk(b"IEND", b"")
            )
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(bad_order)

            split_idat = root / "nonconsec.png"
            split_idat.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", valid_raw[:10])
                + _png_chunk(b"tEXt", b"k\x00v")
                + _png_chunk(b"IDAT", valid_raw[10:])
                + _png_chunk(b"IEND", b"")
            )
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(split_idat)

            bad_iend_len = root / "bad_iend_len.png"
            bad_iend_len.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", valid_raw)
                + _png_chunk(b"IEND", b"x")
            )
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(bad_iend_len)

            after_iend = root / "after_iend.png"
            after_iend.write_bytes(filtered.read_bytes() + b"\x00")
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(after_iend)

            corrupt = bytearray(filtered.read_bytes())
            corrupt[-1] ^= 0xFF
            bad_crc = root / "bad_crc.png"
            bad_crc.write_bytes(bytes(corrupt))
            with self.assertRaises(BlenderQaError):
                inspect_png_preview(bad_crc)

    def test_bld1_bld2_bld3_manifest_xapp1_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-scenarios-") as tmp:
            root = Path(tmp)
            blend = root / "scene.blend"
            blend.write_bytes(_make_blend([(b"SC", b"1"), (b"OB", b"2"), (b"ME", b"3"), (b"AC", b"4")]))
            orig_sha = hashlib.sha256(blend.read_bytes()).hexdigest()

            prev_a = root / "a.png"
            prev_a.write_bytes(_make_png(_sample_rgb_rows(16, 10, shift=1), width=16, height=10))
            prev_a_sha = hashlib.sha256(prev_a.read_bytes()).hexdigest()
            prev_b = root / "b.png"
            prev_b.write_bytes(_make_png(_sample_rgb_rows(16, 10, shift=8), width=16, height=10))

            r1 = evaluate_bld1(blend, prev_a)
            self.assertEqual(r1["verdict"], "PASS")
            self.assertEqual(r1["scope"], "offline_static_artifact_check_only")
            self.assertFalse(r1["acceptance_sufficient"])
            self.assertFalse(r1["provenance_bound"])
            self.assertIn("artifact_provenance_unbound", r1["not_verified"])
            self.assertIn("jayflow_execution_provenance", r1["not_verified"])

            manifest_ok = root / "manifest_ok.json"
            manifest_ok.write_text(
                json.dumps(
                    {
                        "scenario": "BLD1",
                        "fixture_id": "fx-1",
                        "blend_sha256": orig_sha,
                        "preview_sha256": prev_a_sha,
                    }
                ),
                encoding="utf-8",
            )
            r1_bound = evaluate_bld1(blend, prev_a, manifest_path=manifest_ok)
            self.assertEqual(r1_bound["verdict"], "PASS")
            self.assertTrue(r1_bound["provenance_bound"])

            manifest_bad = root / "manifest_bad.json"
            manifest_bad.write_text(
                json.dumps(
                    {
                        "scenario": "BLD1",
                        "fixture_id": "fx-1",
                        "blend_sha256": "a" * 64,
                        "preview_sha256": prev_a_sha,
                    }
                ),
                encoding="utf-8",
            )
            r1_bad = evaluate_bld1(blend, prev_a, manifest_path=manifest_bad)
            self.assertEqual(r1_bad["verdict"], "FAIL")
            self.assertIn("manifest_binding_mismatch", r1_bad["reasons"])

            r2_ok = evaluate_bld2(blend, prev_a, prev_b)
            self.assertEqual(r2_ok["verdict"], "PASS")
            r2_same = evaluate_bld2(blend, prev_a, prev_a)
            self.assertEqual(r2_same["verdict"], "FAIL")
            self.assertIn("preview_frames_not_distinct", r2_same["reasons"])

            # BLD3 must reject zstd magic (INCONCLUSIVE, exit 1) and invalid structure.
            zstd_a = root / "za.blend"
            zstd_b = root / "zb.blend"
            zstd_a.write_bytes(b"\x28\xb5\x2f\xfd" + b"1" * 16)
            zstd_b.write_bytes(b"\x28\xb5\x2f\xfd" + b"2" * 16)
            za_sha = hashlib.sha256(zstd_a.read_bytes()).hexdigest()
            self.assertEqual(evaluate_bld3(zstd_a, za_sha, zstd_b)["verdict"], "INCONCLUSIVE")
            self.assertEqual(
                cli_main(["bld3", "--original", str(zstd_a), "--expected-original-sha256", za_sha, "--saved-as", str(zstd_b)]),
                1,
            )

            bad_saved = root / "bad_saved.blend"
            bad_saved.write_bytes(_make_blend([(b"SC", b"1")], include_sdna=False))
            self.assertIn("saved_as_blend_invalid_structure", evaluate_bld3(blend, orig_sha, bad_saved)["reasons"])

            bad_orig = root / "bad_orig.blend"
            bad_orig.write_bytes(_make_blend([(b"SC", b"1")], trailing=b"x"))
            bad_orig_sha = hashlib.sha256(bad_orig.read_bytes()).hexdigest()
            saved_ok = root / "scene_copy.blend"
            saved_ok.write_bytes(_make_blend([(b"SC", b"1"), (b"OB", b"2"), (b"ME", b"3"), (b"AC", b"edited")]))
            self.assertIn("original_blend_invalid_structure", evaluate_bld3(bad_orig, bad_orig_sha, saved_ok)["reasons"])
            self.assertEqual(evaluate_bld3(blend, orig_sha, saved_ok)["verdict"], "PASS")
            self.assertIn("saved_as_same_path_as_original", evaluate_bld3(blend, orig_sha, blend)["reasons"])

            note_ok = root / "note.txt"
            note_ok.write_text("Blender scene.blend saved cleanly; frame diff verified.", encoding="utf-8")
            nx = evaluate_xapp1(note_ok, required_terms=["scene.blend", "saved"])
            self.assertEqual(nx["verdict"], "PASS")
            self.assertEqual(nx["secret_scan_scope"], "heuristic_prefix_patterns_only_not_exhaustive")
            self.assertIn("exhaustive_secret_absence", nx["not_verified"])
            self.assertIn("cross_app_transfer_provenance", nx["not_verified"])

            note_secret = root / "secret.txt"
            note_secret.write_text("scene.blend AIzaSyCanaryNotARealKeyValue1234567890", encoding="utf-8")
            self.assertIn("secret_pattern_detected", evaluate_xapp1(note_secret, required_terms=["scene.blend"])["reasons"])

            link = root / "link.blend"
            try:
                link.symlink_to(blend)
            except (OSError, NotImplementedError):
                return
            with self.assertRaises(BlenderQaError):
                inspect_blend_file(link)

    def test_cli_exit_codes_and_refuses_overwriting_input(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-cli-") as tmp:
            root = Path(tmp)
            blend = root / "s.blend"
            orig_bytes = _make_blend([(b"SC", b"1"), (b"OB", b"2"), (b"ME", b"3")])
            blend.write_bytes(orig_bytes)
            prev = root / "p.png"
            prev.write_bytes(_make_png(_sample_rgb_rows(16, 10, shift=2), width=16, height=10))
            out = root / "out.json"
            self.assertEqual(cli_main(["--out", str(out), "bld1", "--blend", str(blend), "--preview", str(prev)]), 0)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["verdict"], "PASS")

            # Must refuse overwriting an input path directly or via hardlink.
            self.assertEqual(cli_main(["--out", str(blend), "bld1", "--blend", str(blend), "--preview", str(prev)]), 2)
            self.assertEqual(blend.read_bytes(), orig_bytes)
            hl = root / "blend_hl.blend"
            try:
                os.link(blend, hl)
                self.assertEqual(cli_main(["--out", str(hl), "bld1", "--blend", str(blend), "--preview", str(prev)]), 2)
                self.assertEqual(blend.read_bytes(), orig_bytes)
            except (OSError, NotImplementedError):
                pass

            blank = root / "blank.png"
            blank.write_bytes(_make_png([bytes((0, 0, 0)) * 10 for _ in range(8)], width=10, height=8))
            self.assertEqual(cli_main(["bld1", "--blend", str(blend), "--preview", str(blank)]), 1)

            proc = subprocess.run(
                [sys.executable, str(INSPECTOR), "bld1", "--blend", str(root / "missing.blend"), "--preview", str(prev)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
