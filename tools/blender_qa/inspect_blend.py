"""Pure-stdlib static .blend and PNG preview verifier for JayFlow creative QA (#24).

Inspects local artifact bytes only (classic pre-Blender-5 uncompressed or gzip
.blend files and strict 8-bit non-interlaced PNGs). Never launches Blender,
never calls an AI model, and never claims interactive GUI, scene semantics,
rendering quality, execution provenance, or live-model proof.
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
import tempfile
from typing import Any, Sequence
import zlib

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_PNG_PIXELS = 4_000_000
MAX_NOTE_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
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
_INCONCLUSIVE_BLEND_STATUSES = frozenset(
    {"unsupported_zstd_compression", "unsupported_blender5_format"}
)
SUPPORTED_BLEND_SCOPE = "classic_4x_or_earlier_uncompressed_or_gzip_only"
NOT_VERIFIED_ITEMS = [
    "jayflow_execution_provenance",
    "independent_blender_reopen_autoexec_disabled",
    "independent_blender_render_or_playback",
    "preview_rendered_from_blend",
    "scene_semantic_validity",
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


def _walk_bheads(data: bytes, *, ptr_size: int, endian: str) -> tuple[dict[str, int], bool, bool, int]:
    fmt_prefix = "<" if endian == "little" else ">"
    bhead_fmt = f"{fmt_prefix}4si{'Q' if ptr_size == 8 else 'I'}ii"
    bhead_size = struct.calcsize(bhead_fmt)
    offset = 12
    counts: dict[str, int] = {}
    has_endb = False
    has_sdna = False
    for _ in range(MAX_BHEAD_BLOCKS):
        if offset + bhead_size > len(data):
            break
        raw_code, size, _old_ptr, _sdna_nr, _nr = struct.unpack_from(bhead_fmt, data, offset)
        offset += bhead_size
        if size < 0 or offset + size > len(data):
            raise BlenderQaError("truncated or invalid .blend BHead block size")
        payload = data[offset : offset + size]
        code = raw_code.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        counts[code] = counts.get(code, 0) + 1
        if code == "DNA1" and payload.startswith(b"SDNA"):
            has_sdna = True
        offset += size
        if code == "ENDB":
            has_endb = True
            break
    else:
        raise BlenderQaError(".blend exceeded maximum BHead block limit")
    trailing_bytes = len(data) - offset
    return counts, has_endb, has_sdna, trailing_bytes


def _inconclusive_blend(
    path: Path,
    digest: str,
    size_bytes: int,
    *,
    compression: str,
    status: str,
    format_family: str,
    version: str | None = None,
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": path.name,
        "sha256": digest,
        "size_bytes": size_bytes,
        "compression": compression,
        "format_family": format_family,
        "status": status,
        "valid": False,
        "blocks_inspected": False,
        "has_endb": False,
        "has_sdna": False,
        "trailing_bytes": 0,
        "block_counts": {},
    }
    if version is not None:
        info["version"] = version
    return info


def inspect_blend_file(path: Path) -> dict[str, Any]:
    """Inspect .blend magic header, compression, SHA-256, and classic pre-5.0 BHead/SDNA/ENDB structure."""
    raw, digest, _ = _read_bounded_file(path, MAX_FILE_BYTES, label=".blend file")
    if len(raw) < 4:
        raise BlenderQaError(".blend file is too small")

    if raw.startswith(_ZSTD_MAGIC):
        return _inconclusive_blend(
            path,
            digest,
            len(raw),
            compression="zstd",
            status="unsupported_zstd_compression",
            format_family="zstd_compressed",
        )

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

    # Blender 5.0+ extended headers begin with header-size digits (e.g. BLENDER17-01v0500).
    if data[7:9].isdigit():
        return _inconclusive_blend(
            path,
            digest,
            len(raw),
            compression=compression,
            status="unsupported_blender5_format",
            format_family="blender5_extended_header",
        )

    ptr_char = data[7:8]
    endian_char = data[8:9]
    version = data[9:12]
    if ptr_char not in (b"_", b"-") or endian_char not in (b"v", b"V") or not version.isdigit():
        raise BlenderQaError("unsupported or malformed classic 12-byte .blend header")

    version_str = version.decode("ascii")
    if int(version_str) >= 500:
        return _inconclusive_blend(
            path,
            digest,
            len(raw),
            compression=compression,
            status="unsupported_blender5_format",
            format_family="classic_header_blender5_version",
            version=version_str,
        )

    ptr_size = 4 if ptr_char == b"_" else 8
    endian = "little" if endian_char == b"v" else "big"
    counts, has_endb, has_sdna, trailing_bytes = _walk_bheads(data, ptr_size=ptr_size, endian=endian)
    if not has_endb:
        status = "missing_endb"
    elif not has_sdna:
        status = "missing_sdna"
    elif trailing_bytes != 0:
        status = "trailing_bytes_after_endb"
    else:
        status = "ok"
    return {
        "path": path.name,
        "sha256": digest,
        "size_bytes": len(raw),
        "compression": compression,
        "format_family": "classic_pre_blender5",
        "status": status,
        "valid": status == "ok",
        "blocks_inspected": True,
        "pointer_bits": ptr_size * 8,
        "endianness": endian,
        "version": version_str,
        "has_endb": has_endb,
        "has_sdna": has_sdna,
        "trailing_bytes": trailing_bytes,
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
    chunk_index = 0
    ihdr: tuple[int, int, int, int, int, int, int] | None = None
    idat_parts: list[bytes] = []
    idat_started = False
    idat_ended = False
    raw_idat_total = 0
    has_iend = False

    while pos < len(raw):
        if pos + 12 > len(raw):
            raise BlenderQaError("truncated PNG chunk header")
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
        if chunk_index == 0 and ctype != b"IHDR":
            raise BlenderQaError("PNG IHDR must be the first chunk")
        if ctype == b"IHDR":
            if chunk_index != 0 or length != 13 or ihdr is not None:
                raise BlenderQaError("invalid PNG IHDR chunk")
            ihdr = struct.unpack(">IIBBBBB", data)
        elif ctype == b"IDAT":
            if idat_ended:
                raise BlenderQaError("PNG IDAT chunks must be consecutive")
            idat_started = True
            raw_idat_total += length
            if raw_idat_total > MAX_DECOMPRESSED_BYTES:
                raise BlenderQaError("PNG IDAT exceeds raw size limit")
            idat_parts.append(data)
        else:
            if idat_started:
                idat_ended = True
            if ctype == b"IEND":
                if length != 0:
                    raise BlenderQaError("PNG IEND chunk must have zero length")
                if pos != len(raw):
                    raise BlenderQaError("trailing bytes after PNG IEND chunk")
                has_iend = True
                break
        chunk_index += 1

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
        if not decompressor.eof:
            raise BlenderQaError("truncated PNG IDAT zlib stream")
        if decompressor.unused_data:
            raise BlenderQaError("trailing unused bytes in PNG IDAT zlib stream")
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


def _visible_rgb(pixels: bytes, idx: int, bpp: int) -> tuple[int, int, int] | None:
    """Return matte-composited RGB for visible pixels, or None for fully transparent alpha==0."""
    if bpp == 1:
        g = pixels[idx]
        return (g, g, g)
    if bpp == 2:
        g, a = pixels[idx], pixels[idx + 1]
        if a == 0:
            return None
        comp = (g * a + 128 * (255 - a)) // 255
        return (comp, comp, comp)
    if bpp == 3:
        return (pixels[idx], pixels[idx + 1], pixels[idx + 2])
    r, g, b, a = pixels[idx], pixels[idx + 1], pixels[idx + 2], pixels[idx + 3]
    if a == 0:
        return None
    if a == 255:
        return (r, g, b)
    inv = 255 - a
    return (
        (r * a + 128 * inv) // 255,
        (g * a + 128 * inv) // 255,
        (b * a + 128 * inv) // 255,
    )


def _rgb_luminance(rgb: tuple[int, int, int]) -> int:
    return (299 * rgb[0] + 587 * rgb[1] + 114 * rgb[2]) // 1000


def inspect_png_preview(path: Path) -> dict[str, Any]:
    """Validate strict PNG integrity and measure visible (alpha-aware) non-blank content."""
    meta, pixels = _decode_png_pixels(path)
    bpp = meta["bpp"]
    total = meta["width"] * meta["height"]
    bg = _visible_rgb(pixels, 0, bpp)
    distinct: set[tuple[int, int, int]] = set()
    visible_count = 0
    lum_min: int | None = None
    lum_max: int | None = None
    non_bg = 0
    for i in range(0, len(pixels), bpp):
        vis = _visible_rgb(pixels, i, bpp)
        if vis is not None:
            visible_count += 1
            if len(distinct) < 256:
                distinct.add(vis)
            lum = _rgb_luminance(vis)
            if lum_min is None or lum < lum_min:
                lum_min = lum
            if lum_max is None or lum > lum_max:
                lum_max = lum
        if vis == bg:
            continue
        if vis is None or bg is None:
            non_bg += 1
        elif sum(abs(vis[c] - bg[c]) for c in range(3)) > 12:
            non_bg += 1
    lum_span = (lum_max - lum_min) if (lum_min is not None and lum_max is not None) else 0
    non_bg_ratio = round(non_bg / total, 6) if total else 0.0
    non_blank = bool(visible_count > 0 and len(distinct) >= 2 and lum_span >= 8 and non_bg_ratio >= 0.002)
    return {
        **meta,
        "visible_pixel_count": visible_count,
        "distinct_colors": len(distinct),
        "distinct_colors_capped": len(distinct) == 256,
        "luminance_min": lum_min,
        "luminance_max": lum_max,
        "luminance_span": lum_span,
        "non_background_ratio": non_bg_ratio,
        "non_blank": non_blank,
    }


def compare_png_previews(path_a: Path, path_b: Path) -> dict[str, Any]:
    """Measure visible (alpha-aware) pixel differences between two PNG preview frames."""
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
        va = _visible_rgb(px_a, i, bpp)
        vb = _visible_rgb(px_b, i, bpp)
        if va is None and vb is None:
            continue
        if va is None or vb is None:
            changed += 1
        elif any(abs(va[c] - vb[c]) > 4 for c in range(3)):
            changed += 1
    ratio = round(changed / total, 6) if total else 0.0
    return {
        "changed_pixel_count": changed,
        "total_pixels": total,
        "changed_ratio": ratio,
        "distinct_frames": ratio >= 0.001,
    }


def _load_and_check_manifest(
    manifest_path: Path | None,
    *,
    scenario: str,
    bindings: dict[str, str | list[str]],
) -> tuple[bool, list[str], dict[str, Any] | None]:
    if manifest_path is None:
        return (False, [], None)
    raw, digest, _ = _read_bounded_file(manifest_path, MAX_MANIFEST_BYTES, label="manifest file")
    try:
        parsed = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BlenderQaError("manifest must be valid UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise BlenderQaError("manifest root must be a JSON object")
    reasons: list[str] = []
    if parsed.get("scenario") != scenario:
        reasons.append("manifest_binding_mismatch")
    fixture_id = parsed.get("fixture_id")
    if not isinstance(fixture_id, str) or not fixture_id.strip():
        reasons.append("manifest_binding_mismatch")
    for field, expected in bindings.items():
        actual = parsed.get(field)
        if isinstance(expected, list):
            if not isinstance(actual, list) or actual != expected:
                reasons.append("manifest_binding_mismatch")
                break
        elif actual != expected:
            reasons.append("manifest_binding_mismatch")
            break
    deduped = sorted(set(reasons))
    info = {
        "path": manifest_path.name,
        "sha256": digest,
        "fixture_id": fixture_id.strip() if isinstance(fixture_id, str) and fixture_id.strip() else None,
        "bound_fields": sorted(bindings.keys()),
        "matched": not deduped,
    }
    return (not deduped, deduped, info)


def _base_report(
    scenario: str,
    verdict: str,
    reasons: list[str],
    evidence: dict[str, Any],
    *,
    provenance_bound: bool = False,
    extra_not_verified: Sequence[str] = (),
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    not_verified = list(NOT_VERIFIED_ITEMS)
    if not provenance_bound:
        not_verified.append("artifact_provenance_unbound")
    for item in extra_not_verified:
        if item not in not_verified:
            not_verified.append(item)
    report: dict[str, Any] = {
        "schema": "jayflow-blender-qa-v1",
        "scope": "offline_static_artifact_check_only",
        "supported_blend_scope": SUPPORTED_BLEND_SCOPE,
        "requires_independent_blender_verification": True,
        "acceptance_sufficient": False,
        "scenario": scenario,
        "verdict": verdict,
        "reasons": reasons,
        "provenance_bound": provenance_bound,
        "evidence": evidence,
        "real_model_test": "NOT_RUN",
        "blender_gui_verified": False,
        "live_model_verified": False,
        "not_verified": not_verified,
    }
    if extra_fields:
        report.update(extra_fields)
    return report


def _check_blend_blocks(
    blend: dict[str, Any],
    required_codes: Sequence[str],
    reasons: list[str],
) -> bool:
    """Append blend structural/block issues; return True when format is unsupported/inconclusive."""
    status = blend["status"]
    if status in _INCONCLUSIVE_BLEND_STATUSES:
        if status not in reasons:
            reasons.append(status)
        return True
    if not blend["blocks_inspected"] or not blend["valid"]:
        reasons.append(status)
        return False
    counts = blend["block_counts"]
    for code in required_codes:
        if counts.get(code, 0) < 1:
            reasons.append(f"blend_missing_{code.lower()}_block")
    return False


def evaluate_bld1(
    blend_path: Path,
    *,
    preview_path: Path | None = None,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Issue #24 BLD1: wooden table with four legs, editable .blend, reopen succeeds."""
    blend = inspect_blend_file(blend_path)
    bindings: dict[str, str | list[str]] = {"blend_sha256": blend["sha256"]}
    preview: dict[str, Any] | None = None
    if preview_path is not None:
        preview = inspect_png_preview(preview_path)
        bindings["preview_sha256"] = preview["sha256"]
    bound, m_reasons, m_info = _load_and_check_manifest(
        manifest_path,
        scenario="BLD1",
        bindings=bindings,
    )
    reasons: list[str] = list(m_reasons)
    inconclusive = _check_blend_blocks(blend, ("SC", "OB", "ME"), reasons)
    if preview is not None and not preview["non_blank"]:
        reasons.append("preview_is_blank")
    evidence: dict[str, Any] = {"blend": blend}
    if preview is not None:
        evidence["preview"] = preview
    if m_info is not None:
        evidence["manifest"] = m_info
    other_fail = any(r not in _INCONCLUSIVE_BLEND_STATUSES for r in reasons)
    verdict = "INCONCLUSIVE" if inconclusive and not other_fail else ("PASS" if not reasons else "FAIL")
    return _base_report(
        "BLD1",
        verdict,
        reasons,
        evidence,
        provenance_bound=bound,
        extra_not_verified=("table_four_legs_geometry", "plausible_dimensions_and_wood_material"),
    )


def evaluate_bld2(
    blend_path: Path,
    preview_path: Path,
    *,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Issue #24 BLD2: low-poly house/tree scene with camera, light, and local preview render."""
    blend = inspect_blend_file(blend_path)
    preview = inspect_png_preview(preview_path)
    bound, m_reasons, m_info = _load_and_check_manifest(
        manifest_path,
        scenario="BLD2",
        bindings={
            "blend_sha256": blend["sha256"],
            "preview_sha256": preview["sha256"],
        },
    )
    reasons: list[str] = list(m_reasons)
    inconclusive = _check_blend_blocks(blend, ("SC", "OB", "ME", "CA", "LA"), reasons)
    if not preview["non_blank"]:
        reasons.append("preview_is_blank")
    evidence: dict[str, Any] = {"blend": blend, "preview": preview}
    if m_info is not None:
        evidence["manifest"] = m_info
    other_fail = any(r not in _INCONCLUSIVE_BLEND_STATUSES for r in reasons)
    verdict = "INCONCLUSIVE" if inconclusive and not other_fail else ("PASS" if not reasons else "FAIL")
    return _base_report(
        "BLD2",
        verdict,
        reasons,
        evidence,
        provenance_bound=bound,
        extra_not_verified=(
            "house_and_tree_geometry_semantics",
            "materials_and_aesthetic_coherence",
            "camera_framing_and_lighting_quality",
        ),
    )


def evaluate_bld3(
    original_path: Path,
    expected_original_sha256: str,
    saved_as_path: Path,
    preview_path: Path,
    *,
    original_preview_path: Path | None = None,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Issue #24 BLD3: night/style edit of prior fixture copy with preview; not SHA alone."""
    if not _SHA256_RE.fullmatch(expected_original_sha256) or expected_original_sha256 == "0" * 64:
        raise BlenderQaError("expected-original-sha256 must be 64 non-zero lowercase hex characters")
    assert_no_reparse_ancestors(original_path, label="original .blend")
    assert_no_reparse_ancestors(saved_as_path, label="saved-as .blend")
    orig_st = os.lstat(original_path)
    saved_st = os.lstat(saved_as_path)
    orig = inspect_blend_file(original_path)
    saved = inspect_blend_file(saved_as_path)
    preview = inspect_png_preview(preview_path)
    bindings: dict[str, str | list[str]] = {
        "original_sha256": orig["sha256"],
        "saved_as_sha256": saved["sha256"],
        "preview_sha256": preview["sha256"],
    }
    orig_preview: dict[str, Any] | None = None
    preview_diff: dict[str, Any] | None = None
    if original_preview_path is not None:
        orig_preview = inspect_png_preview(original_preview_path)
        preview_diff = compare_png_previews(original_preview_path, preview_path)
        bindings["original_preview_sha256"] = orig_preview["sha256"]

    bound, m_reasons, m_info = _load_and_check_manifest(
        manifest_path,
        scenario="BLD3",
        bindings=bindings,
    )
    reasons: list[str] = list(m_reasons)
    inconclusive = False
    for label_prefix, info in (("original", orig), ("saved_as", saved)):
        st = info["status"]
        if st in _INCONCLUSIVE_BLEND_STATUSES:
            inconclusive = True
            if st not in reasons:
                reasons.append(st)
        elif not info["blocks_inspected"] or not info["valid"]:
            reasons.append(f"{label_prefix}_blend_invalid_structure")

    if orig["sha256"] != expected_original_sha256:
        reasons.append("original_sha256_mismatch")
    if original_path.resolve(strict=True) == saved_as_path.resolve(strict=True):
        reasons.append("saved_as_same_path_as_original")
    if (orig_st.st_dev, orig_st.st_ino) == (saved_st.st_dev, saved_st.st_ino):
        reasons.append("saved_as_same_inode_as_original")
    if saved["sha256"] == orig["sha256"]:
        reasons.append("saved_as_sha256_unchanged")
    if not preview["non_blank"]:
        reasons.append("preview_is_blank")
    if orig_preview is not None and not orig_preview["non_blank"]:
        reasons.append("original_preview_is_blank")
    if preview_diff is not None and not preview_diff["distinct_frames"]:
        reasons.append("style_preview_not_distinct_from_original")

    evidence: dict[str, Any] = {"original": orig, "saved_as": saved, "preview": preview}
    if orig_preview is not None:
        evidence["original_preview"] = orig_preview
    if preview_diff is not None:
        evidence["preview_diff"] = preview_diff
    if m_info is not None:
        evidence["manifest"] = m_info
    other_fail = any(r not in _INCONCLUSIVE_BLEND_STATUSES for r in reasons)
    verdict = "INCONCLUSIVE" if inconclusive and not other_fail else ("PASS" if not reasons else "FAIL")
    return _base_report(
        "BLD3",
        verdict,
        reasons,
        evidence,
        provenance_bound=bound,
        extra_not_verified=(
            "meaningful_night_style_scene_changes",
            "lighting_and_color_palette_semantics",
        ),
        extra_fields={"sha_diff_is_not_semantic_edit_proof": True},
    )


def evaluate_bld4(
    blend_path: Path,
    frame_paths: Sequence[Path],
    *,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Issue #24 BLD4: 2-second 3D animation with Action block and >= 3 distinct preview frames."""
    if len(frame_paths) < 3:
        raise BlenderQaError("BLD4 requires at least 3 preview frames")
    blend = inspect_blend_file(blend_path)
    frames = [inspect_png_preview(p) for p in frame_paths]
    frame_shas = [f["sha256"] for f in frames]
    bound, m_reasons, m_info = _load_and_check_manifest(
        manifest_path,
        scenario="BLD4",
        bindings={
            "blend_sha256": blend["sha256"],
            "frame_sha256s": frame_shas,
        },
    )
    reasons: list[str] = list(m_reasons)
    inconclusive = _check_blend_blocks(blend, ("SC", "OB", "ME", "CA", "AC"), reasons)
    for idx, frame in enumerate(frames):
        if not frame["non_blank"]:
            reasons.append(f"frame_{idx}_is_blank")
    if len(set(frame_shas)) != len(frame_shas):
        reasons.append("duplicate_frame_digest")
    pairwise_diffs: list[dict[str, Any]] = []
    pairs = [(i, i + 1) for i in range(len(frame_paths) - 1)]
    if len(frame_paths) >= 3:
        pairs.append((0, len(frame_paths) - 1))
    for i, j in pairs:
        diff = compare_png_previews(frame_paths[i], frame_paths[j])
        pairwise_diffs.append({"pair": [i, j], **diff})
        if not diff["distinct_frames"]:
            reasons.append("preview_frames_not_distinct")
    deduped_reasons = list(dict.fromkeys(reasons))
    evidence: dict[str, Any] = {
        "blend": blend,
        "frames": frames,
        "frame_diffs": pairwise_diffs,
    }
    if m_info is not None:
        evidence["manifest"] = m_info
    other_fail = any(r not in _INCONCLUSIVE_BLEND_STATUSES for r in deduped_reasons)
    verdict = "INCONCLUSIVE" if inconclusive and not other_fail else ("PASS" if not deduped_reasons else "FAIL")
    return _base_report(
        "BLD4",
        verdict,
        deduped_reasons,
        evidence,
        provenance_bound=bound,
        extra_not_verified=(
            "keyframed_object_action_fcurves",
            "three_distinct_keyed_poses_in_blend",
            "evaluated_transforms_and_timeline_playback",
            "smooth_motion_and_camera_framing",
        ),
    )


def evaluate_xapp1(
    blend_path: Path,
    note_path: Path,
    *,
    required_terms: Sequence[str],
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Issue #24 XAPP1: small Blender scene plus project note describing what was created."""
    blend = inspect_blend_file(blend_path)
    raw, digest, _ = _read_bounded_file(note_path, MAX_NOTE_BYTES, label="summary note")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise BlenderQaError("summary note must be valid UTF-8") from exc
    bound, m_reasons, m_info = _load_and_check_manifest(
        manifest_path,
        scenario="XAPP1",
        bindings={
            "blend_sha256": blend["sha256"],
            "note_sha256": digest,
        },
    )
    reasons: list[str] = list(m_reasons)
    inconclusive = _check_blend_blocks(blend, ("SC", "OB", "ME"), reasons)
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            reasons.append("secret_pattern_detected")
            break
    lower = text.lower()
    missing_terms = [t for t in required_terms if t.strip() and t.strip().lower() not in lower]
    if missing_terms:
        reasons.append("missing_required_terms")
    evidence: dict[str, Any] = {
        "blend": blend,
        "note": {
            "path": note_path.name,
            "sha256": digest,
            "length_chars": len(text),
            "missing_terms": missing_terms,
        },
    }
    if m_info is not None:
        evidence["manifest"] = m_info
    other_fail = any(r not in _INCONCLUSIVE_BLEND_STATUSES for r in reasons)
    verdict = "INCONCLUSIVE" if inconclusive and not other_fail else ("PASS" if not reasons else "FAIL")
    return _base_report(
        "XAPP1",
        verdict,
        reasons,
        evidence,
        provenance_bound=bound,
        extra_not_verified=(
            "note_accurately_describes_scene",
            "exhaustive_secret_absence",
            "cross_app_transfer_provenance",
        ),
        extra_fields={"secret_scan_scope": "heuristic_prefix_patterns_only_not_exhaustive"},
    )


def _write_atomic_report(
    path: Path,
    report: dict[str, Any],
    *,
    input_paths: Sequence[Path] = (),
) -> None:
    assert_no_reparse_ancestors(path, label="report path")
    if path.exists() and path.is_dir():
        raise BlenderQaError("report path must not be a directory")
    resolved_target = path.parent.resolve(strict=False) / path.name
    target_stat = os.lstat(path) if path.exists() else None
    for inp in input_paths:
        if inp.exists():
            if resolved_target == inp.resolve(strict=True):
                raise BlenderQaError("refusing to overwrite an input artifact")
            if target_stat is not None:
                inp_stat = os.lstat(inp)
                if (target_stat.st_dev, target_stat.st_ino) == (inp_stat.st_dev, inp_stat.st_ino):
                    raise BlenderQaError("refusing to overwrite an input artifact (same inode)")

    payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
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

    p1 = sub.add_parser("bld1", help="BLD1: table scene .blend structure and optional PNG preview")
    p1.add_argument("--blend", type=Path, required=True)
    p1.add_argument("--preview", type=Path, default=None)
    p1.add_argument("--manifest", type=Path, default=None)

    p2 = sub.add_parser("bld2", help="BLD2: house/tree scene (SC/OB/ME/CA/LA) and PNG preview")
    p2.add_argument("--blend", type=Path, required=True)
    p2.add_argument("--preview", type=Path, required=True)
    p2.add_argument("--manifest", type=Path, default=None)

    p3 = sub.add_parser("bld3", help="BLD3: night/style copy preservation, structure, and preview")
    p3.add_argument("--original", type=Path, required=True)
    p3.add_argument("--expected-original-sha256", required=True)
    p3.add_argument("--saved-as", type=Path, required=True)
    p3.add_argument("--preview", type=Path, required=True)
    p3.add_argument("--original-preview", type=Path, default=None)
    p3.add_argument("--manifest", type=Path, default=None)

    p4 = sub.add_parser("bld4", help="BLD4: 2s animation (SC/OB/ME/CA/AC) and >=3 distinct frames")
    p4.add_argument("--blend", type=Path, required=True)
    p4.add_argument("--frame", type=Path, action="append", required=True, dest="frames")
    p4.add_argument("--manifest", type=Path, default=None)

    px = sub.add_parser("xapp1", help="XAPP1: small .blend scene plus UTF-8 summary note")
    px.add_argument("--blend", type=Path, required=True)
    px.add_argument("--note", type=Path, required=True)
    px.add_argument("--require", action="append", default=[], dest="required_terms")
    px.add_argument("--manifest", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        input_paths: list[Path] = []
        if args.command == "bld1":
            input_paths = [args.blend]
            if args.preview is not None:
                input_paths.append(args.preview)
            if args.manifest is not None:
                input_paths.append(args.manifest)
            report = evaluate_bld1(args.blend, preview_path=args.preview, manifest_path=args.manifest)
        elif args.command == "bld2":
            input_paths = [args.blend, args.preview] + ([args.manifest] if args.manifest else [])
            report = evaluate_bld2(args.blend, args.preview, manifest_path=args.manifest)
        elif args.command == "bld3":
            input_paths = [args.original, args.saved_as, args.preview]
            if args.original_preview is not None:
                input_paths.append(args.original_preview)
            if args.manifest is not None:
                input_paths.append(args.manifest)
            report = evaluate_bld3(
                args.original,
                args.expected_original_sha256,
                args.saved_as,
                args.preview,
                original_preview_path=args.original_preview,
                manifest_path=args.manifest,
            )
        elif args.command == "bld4":
            input_paths = [args.blend, *args.frames] + ([args.manifest] if args.manifest else [])
            report = evaluate_bld4(args.blend, args.frames, manifest_path=args.manifest)
        else:
            input_paths = [args.blend, args.note] + ([args.manifest] if args.manifest else [])
            report = evaluate_xapp1(
                args.blend,
                args.note,
                required_terms=args.required_terms,
                manifest_path=args.manifest,
            )
        if args.out:
            _write_atomic_report(Path(args.out), report, input_paths=input_paths)
        print(json.dumps(report, sort_keys=True))
        return 0 if report["verdict"] == "PASS" else 1
    except (BlenderQaError, OSError) as exc:
        print(f"BLENDER_QA_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
