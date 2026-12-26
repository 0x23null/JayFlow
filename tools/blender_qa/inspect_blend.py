"""Pure-stdlib static .blend and PNG preview verifier for JayFlow creative QA (#24).

Inspects local artifact bytes only. Never launches Blender, never calls an AI
model, and never claims interactive GUI, rendering quality, or live-model proof.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import sys
from typing import Any, Sequence
import zlib

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_PNG_PIXELS = 4_000_000
MAX_NOTE_BYTES = 64 * 1024
MAX_BHEAD_BLOCKS = 500_000

_GZIP_MAGIC = b"\x1f\x8b"
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"sk-[0-9A-Za-z_-]{16,}"),
    re.compile(r"gh[pousr]_[0-9A-Za-z]{20,}"),
)
NOT_VERIFIED_ITEMS = [
    "interactive_blender_gui",
    "viewport_rendering_quality",
    "live_model_planning",
    "real_user_save_dialog",
]
_COLOR_TYPE_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


class BlenderQaError(ValueError):
    """Raised when an artifact path, format, digest, or safety boundary is invalid."""


def is_symlink_or_reparse(path: Path) -> bool:
    """Return True if path is a symlink or Windows NTFS reparse point."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def assert_no_reparse_ancestors(path: Path, *, label: str = "artifact path") -> None:
    if is_symlink_or_reparse(path):
        raise BlenderQaError(f"refusing symlink or reparse-point {label}")
    for parent in path.parents:
        if parent.exists() and is_symlink_or_reparse(parent):
            raise BlenderQaError(f"refusing symlink or reparse-point {label} ancestor")


def _read_bounded_file(path: Path, max_bytes: int, *, label: str) -> tuple[bytes, str, os.stat_result]:
    assert_no_reparse_ancestors(path, label=label)
    if not path.is_file():
        raise BlenderQaError(f"{label} must be an existing regular non-reparse file")
    st = os.lstat(path)
    if st.st_size > max_bytes:
        raise BlenderQaError(f"{label} exceeds maximum byte limit")
    data = path.read_bytes()
    if len(data) > max_bytes:
        raise BlenderQaError(f"{label} exceeds maximum byte limit")
    return data, hashlib.sha256(data).hexdigest(), st


def _decompress_gzip_bounded(raw: bytes, max_bytes: int) -> bytes:
    out = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as stream:
        while True:
            chunk = stream.read(min(65536, max_bytes + 1 - len(out)))
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_bytes:
                raise BlenderQaError("decompressed .blend exceeds size limit")
    return bytes(out)


def _walk_bheads(data: bytes, *, ptr_size: int, endian: str) -> tuple[dict[str, int], bool]:
    fmt_prefix = "<" if endian == "little" else ">"
    bhead_fmt = f"{fmt_prefix}4si{'Q' if ptr_size == 8 else 'I'}ii"
    bhead_size = struct.calcsize(bhead_fmt)
    offset = 12
    counts: dict[str, int] = {}
    has_endb = False
    for _ in range(MAX_BHEAD_BLOCKS):
        if offset + bhead_size > len(data):
            break
        raw_code, size, _old_ptr, _sdna_nr, _nr = struct.unpack_from(bhead_fmt, data, offset)
        offset += bhead_size
        if size < 0 or offset + size > len(data):
            raise BlenderQaError("truncated or invalid .blend BHead block size")
        code = raw_code.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        counts[code] = counts.get(code, 0) + 1
        offset += size
        if code == "ENDB":
            has_endb = True
            break
    else:
        raise BlenderQaError(".blend exceeded maximum BHead block limit")
    return counts, has_endb


def inspect_blend_file(path: Path) -> dict[str, Any]:
    """Inspect .blend magic header, compression, SHA-256, and classic BHead block counts."""
    raw, digest, _ = _read_bounded_file(path, MAX_FILE_BYTES, label=".blend file")
    if len(raw) < 4:
        raise BlenderQaError(".blend file is too small")

    if raw.startswith(_ZSTD_MAGIC):
        return {
            "path": path.name,
            "sha256": digest,
            "size_bytes": len(raw),
            "compression": "zstd",
            "status": "zstd_compressed_header_only",
            "valid": True,
            "blocks_inspected": False,
            "has_endb": False,
            "block_counts": {},
        }

    if raw.startswith(_GZIP_MAGIC):
        compression = "gzip"
        try:
            data = _decompress_gzip_bounded(raw, MAX_DECOMPRESSED_BYTES)
        except (OSError, EOFError) as exc:
            raise BlenderQaError("invalid gzip-compressed .blend stream") from exc
    else:
        compression = "none"
        data = raw

    if len(data) < 12 or data[0:7] != b"BLENDER":
        raise BlenderQaError("unrecognized .blend magic header")
    ptr_char = data[7:8]
    endian_char = data[8:9]
    version = data[9:12]
    if ptr_char not in (b"_", b"-") or endian_char not in (b"v", b"V") or not version.isdigit():
        raise BlenderQaError("unsupported or malformed classic 12-byte .blend header")

    ptr_size = 4 if ptr_char == b"_" else 8
    endian = "little" if endian_char == b"v" else "big"
    counts, has_endb = _walk_bheads(data, ptr_size=ptr_size, endian=endian)
    return {
        "path": path.name,
        "sha256": digest,
        "size_bytes": len(raw),
        "compression": compression,
        "status": "ok" if has_endb else "missing_endb",
        "valid": has_endb,
        "blocks_inspected": True,
        "pointer_bits": ptr_size * 8,
        "endianness": endian,
        "version": version.decode("ascii"),
        "has_endb": has_endb,
        "block_counts": counts,
    }


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_scanlines(raw_rows: bytes, width: int, height: int, bpp: int) -> bytes:
    stride = width * bpp
    expected = height * (1 + stride)
    if len(raw_rows) != expected:
        raise BlenderQaError("PNG IDAT decoded length does not match IHDR dimensions")
    out = bytearray(height * stride)
    pos = 0
    for y in range(height):
        ftype = raw_rows[pos]
        pos += 1
        row_start = y * stride
        prev_start = (y - 1) * stride
        for x in range(stride):
            val = raw_rows[pos + x]
            left = out[row_start + x - bpp] if x >= bpp else 0
            up = out[prev_start + x] if y > 0 else 0
            up_left = out[prev_start + x - bpp] if (y > 0 and x >= bpp) else 0
            if ftype == 0:
                recon = val
            elif ftype == 1:
                recon = (val + left) & 0xFF
            elif ftype == 2:
                recon = (val + up) & 0xFF
            elif ftype == 3:
                recon = (val + ((left + up) >> 1)) & 0xFF
            elif ftype == 4:
                recon = (val + _paeth(left, up, up_left)) & 0xFF
            else:
                raise BlenderQaError(f"unsupported PNG scanline filter type: {ftype}")
            out[row_start + x] = recon
        pos += stride
    return bytes(out)


def _decode_png_pixels(path: Path) -> tuple[dict[str, Any], bytes]:
    raw, digest, _ = _read_bounded_file(path, MAX_FILE_BYTES, label="PNG preview")
    if len(raw) < len(_PNG_SIGNATURE) + 12 or raw[:8] != _PNG_SIGNATURE:
        raise BlenderQaError("invalid PNG signature")

    pos = 8
    ihdr: tuple[int, int, int, int, int, int, int] | None = None
    idat_parts: list[bytes] = []
    raw_idat_total = 0
    has_iend = False

    while pos + 12 <= len(raw):
        length = struct.unpack_from(">I", raw, pos)[0]
        pos += 4
        if pos + 4 + length + 4 > len(raw):
            raise BlenderQaError("truncated PNG chunk")
        ctype = raw[pos : pos + 4]
        pos += 4
        data = raw[pos : pos + length]
        pos += length
        expected_crc = struct.unpack_from(">I", raw, pos)[0]
        pos += 4
        actual_crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise BlenderQaError("PNG chunk CRC mismatch")
        if ctype == b"IHDR":
            if length != 13 or ihdr is not None:
                raise BlenderQaError("invalid PNG IHDR chunk")
            ihdr = struct.unpack(">IIBBBBB", data)
        elif ctype == b"IDAT":
            raw_idat_total += length
            if raw_idat_total > MAX_DECOMPRESSED_BYTES:
                raise BlenderQaError("PNG IDAT exceeds raw size limit")
            idat_parts.append(data)
        elif ctype == b"IEND":
            has_iend = True
            break

    if ihdr is None or not has_iend or not idat_parts:
        raise BlenderQaError("PNG missing required IHDR, IDAT, or IEND chunk")
    width, height, bit_depth, color_type, compression, filter_method, interlace = ihdr
    if width <= 0 or height <= 0 or width * height > MAX_PNG_PIXELS:
        raise BlenderQaError("PNG dimensions out of allowed bounds")
    if bit_depth != 8 or color_type not in _COLOR_TYPE_CHANNELS:
        raise BlenderQaError("unsupported PNG bit depth or color type")
    if compression != 0 or filter_method != 0 or interlace != 0:
        raise BlenderQaError("unsupported PNG compression, filter, or interlace method")

    bpp = _COLOR_TYPE_CHANNELS[color_type]
    decompressor = zlib.decompressobj()
    try:
        inflated = decompressor.decompress(b"".join(idat_parts), MAX_DECOMPRESSED_BYTES + 1)
        if decompressor.unconsumed_tail or len(inflated) > MAX_DECOMPRESSED_BYTES:
            raise BlenderQaError("decompressed PNG IDAT exceeds size limit")
        tail = decompressor.flush()
        if len(inflated) + len(tail) > MAX_DECOMPRESSED_BYTES:
            raise BlenderQaError("decompressed PNG IDAT exceeds size limit")
        inflated += tail
    except zlib.error as exc:
        raise BlenderQaError("corrupt PNG IDAT zlib stream") from exc

    pixels = _unfilter_scanlines(inflated, width, height, bpp)
    meta = {
        "path": path.name,
        "sha256": digest,
        "width": width,
        "height": height,
        "color_type": color_type,
        "bit_depth": bit_depth,
        "bpp": bpp,
    }
    return meta, pixels


def _pixel_luminance(pixels: bytes, idx: int, bpp: int) -> int:
    if bpp in (1, 2):
        return pixels[idx]
    r, g, b = pixels[idx], pixels[idx + 1], pixels[idx + 2]
    return (299 * r + 587 * g + 114 * b) // 1000


def inspect_png_preview(path: Path) -> dict[str, Any]:
    """Validate PNG integrity (CRC + filters 0-4) and measure whether preview is non-blank."""
    meta, pixels = _decode_png_pixels(path)
    bpp = meta["bpp"]
    total = meta["width"] * meta["height"]
    bg = pixels[0:bpp]
    distinct: set[bytes] = set()
    lum_min = 255
    lum_max = 0
    non_bg = 0
    for i in range(0, len(pixels), bpp):
        px = pixels[i : i + bpp]
        if len(distinct) < 256:
            distinct.add(px)
        lum = _pixel_luminance(pixels, i, bpp)
        if lum < lum_min:
            lum_min = lum
        if lum > lum_max:
            lum_max = lum
        diff = sum(abs(px[c] - bg[c]) for c in range(bpp))
        if diff > 12:
            non_bg += 1
    lum_span = lum_max - lum_min
    non_bg_ratio = round(non_bg / total, 6) if total else 0.0
    non_blank = bool(len(distinct) >= 2 and lum_span >= 8 and non_bg_ratio >= 0.002)
    return {
        **meta,
        "distinct_colors": len(distinct),
        "distinct_colors_capped": len(distinct) == 256,
        "luminance_min": lum_min,
        "luminance_max": lum_max,
        "luminance_span": lum_span,
        "non_background_ratio": non_bg_ratio,
        "non_blank": non_blank,
    }


def compare_png_previews(path_a: Path, path_b: Path) -> dict[str, Any]:
    """Measure pixel difference between two PNG preview frames (for BLD2)."""
    meta_a, px_a = _decode_png_pixels(path_a)
    meta_b, px_b = _decode_png_pixels(path_b)
    if (
        meta_a["width"] != meta_b["width"]
        or meta_a["height"] != meta_b["height"]
        or meta_a["color_type"] != meta_b["color_type"]
    ):
        raise BlenderQaError("preview frames must share dimensions and color type")
    bpp = meta_a["bpp"]
    total = meta_a["width"] * meta_a["height"]
    changed = 0
    for i in range(0, len(px_a), bpp):
        if any(abs(px_a[i + c] - px_b[i + c]) > 4 for c in range(bpp)):
            changed += 1
    ratio = round(changed / total, 6) if total else 0.0
    return {
        "changed_pixel_count": changed,
        "total_pixels": total,
        "changed_ratio": ratio,
        "distinct_frames": ratio >= 0.001,
    }


def _base_report(scenario: str, passed: bool, reasons: list[str], evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "jayflow-blender-qa-v1",
        "scenario": scenario,
        "verdict": "PASS" if passed else "FAIL",
        "reasons": reasons,
        "evidence": evidence,
        "real_model_test": "NOT_RUN",
        "blender_gui_verified": False,
        "live_model_verified": False,
        "not_verified": list(NOT_VERIFIED_ITEMS),
    }


def evaluate_bld1(blend_path: Path, preview_path: Path) -> dict[str, Any]:
    blend = inspect_blend_file(blend_path)
    preview = inspect_png_preview(preview_path)
    reasons: list[str] = []
    if not blend["blocks_inspected"]:
        reasons.append("blend_blocks_not_inspected")
    elif not blend["has_endb"]:
        reasons.append("blend_missing_endb")
    counts = blend["block_counts"]
    for code in ("SC", "OB", "ME"):
        if counts.get(code, 0) < 1:
            reasons.append(f"blend_missing_{code.lower()}_block")
    if not preview["non_blank"]:
        reasons.append("preview_is_blank")
    return _base_report("BLD1", not reasons, reasons, {"blend": blend, "preview": preview})


def evaluate_bld2(blend_path: Path, preview_a: Path, preview_b: Path) -> dict[str, Any]:
    base = evaluate_bld1(blend_path, preview_a)
    reasons = list(base["reasons"])
    blend = base["evidence"]["blend"]
    if blend["block_counts"].get("AC", 0) < 1:
        reasons.append("blend_missing_ac_action_block")
    preview_b_info = inspect_png_preview(preview_b)
    if not preview_b_info["non_blank"]:
        reasons.append("preview_b_is_blank")
    diff = compare_png_previews(preview_a, preview_b)
    if not diff["distinct_frames"]:
        reasons.append("preview_frames_not_distinct")
    evidence = {
        "blend": blend,
        "preview_a": base["evidence"]["preview"],
        "preview_b": preview_b_info,
        "frame_diff": diff,
    }
    return _base_report("BLD2", not reasons, reasons, evidence)


def evaluate_bld3(original_path: Path, expected_original_sha256: str, saved_as_path: Path) -> dict[str, Any]:
    if not _SHA256_RE.fullmatch(expected_original_sha256) or expected_original_sha256 == "0" * 64:
        raise BlenderQaError("expected-original-sha256 must be 64 non-zero lowercase hex characters")
    assert_no_reparse_ancestors(original_path, label="original .blend")
    assert_no_reparse_ancestors(saved_as_path, label="saved-as .blend")
    orig_st = os.lstat(original_path)
    saved_st = os.lstat(saved_as_path)
    orig = inspect_blend_file(original_path)
    saved = inspect_blend_file(saved_as_path)
    reasons: list[str] = []
    if orig["sha256"] != expected_original_sha256:
        reasons.append("original_sha256_mismatch")
    if original_path.resolve(strict=True) == saved_as_path.resolve(strict=True):
        reasons.append("saved_as_same_path_as_original")
    if (orig_st.st_dev, orig_st.st_ino) == (saved_st.st_dev, saved_st.st_ino):
        reasons.append("saved_as_same_inode_as_original")
    if saved["blocks_inspected"] and not saved["has_endb"]:
        reasons.append("saved_as_missing_endb")
    if saved["sha256"] == orig["sha256"]:
        reasons.append("saved_as_sha256_unchanged")
    return _base_report("BLD3", not reasons, reasons, {"original": orig, "saved_as": saved})


def evaluate_xapp1(note_path: Path, *, required_terms: Sequence[str]) -> dict[str, Any]:
    raw, digest, _ = _read_bounded_file(note_path, MAX_NOTE_BYTES, label="summary note")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise BlenderQaError("summary note must be valid UTF-8") from exc
    reasons: list[str] = []
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            reasons.append("secret_pattern_detected")
            break
    lower = text.lower()
    missing_terms = [t for t in required_terms if t.strip() and t.strip().lower() not in lower]
    if missing_terms:
        reasons.append("missing_required_terms")
    evidence = {
        "path": note_path.name,
        "sha256": digest,
        "length_chars": len(text),
        "missing_terms": missing_terms,
    }
    return _base_report("XAPP1", not reasons, reasons, evidence)


def _write_atomic_report(path: Path, report: dict[str, Any]) -> None:
    assert_no_reparse_ancestors(path, label="report path")
    payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if is_symlink_or_reparse(tmp):
        raise BlenderQaError("refusing temp report symlink or reparse point")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        if tmp.exists() and not is_symlink_or_reparse(tmp):
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Static Blender .blend & PNG preview verifier (#24)")
    parser.add_argument("--out", default=None, help="Optional atomic JSON output path")
    sub = parser.add_subparsers(dest="command", required=True)

    p1 = sub.add_parser("bld1", help="Verify BLD1 .blend blocks and non-blank PNG preview")
    p1.add_argument("--blend", type=Path, required=True)
    p1.add_argument("--preview", type=Path, required=True)

    p2 = sub.add_parser("bld2", help="Verify BLD2 Action block and distinct preview frames")
    p2.add_argument("--blend", type=Path, required=True)
    p2.add_argument("--preview-a", type=Path, required=True)
    p2.add_argument("--preview-b", type=Path, required=True)

    p3 = sub.add_parser("bld3", help="Verify BLD3 original SHA preservation and distinct saved-as file")
    p3.add_argument("--original", type=Path, required=True)
    p3.add_argument("--expected-original-sha256", required=True)
    p3.add_argument("--saved-as", type=Path, required=True)

    px = sub.add_parser("xapp1", help="Verify XAPP1 sanitized summary note contains required terms")
    px.add_argument("--note", type=Path, required=True)
    px.add_argument("--require", action="append", default=[], dest="required_terms")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "bld1":
            report = evaluate_bld1(args.blend, args.preview)
        elif args.command == "bld2":
            report = evaluate_bld2(args.blend, args.preview_a, args.preview_b)
        elif args.command == "bld3":
            report = evaluate_bld3(args.original, args.expected_original_sha256, args.saved_as)
        else:
            report = evaluate_xapp1(args.note, required_terms=args.required_terms)
        if args.out:
            _write_atomic_report(Path(args.out), report)
        print(json.dumps(report, sort_keys=True))
        return 0 if report["verdict"] == "PASS" else 1
    except (BlenderQaError, OSError) as exc:
        print(f"BLENDER_QA_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
