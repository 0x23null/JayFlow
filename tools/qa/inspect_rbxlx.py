#!/usr/bin/env python3
"""Read-only static QA evidence for an explicitly selected local Roblox XML place.

This never launches Roblox, evaluates scripts, inspects source, or certifies playability.
The tester must use a disposable authorized fixture, not an existing personal project.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import xml.etree.ElementTree as ET

MAX_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 50_000
MAX_DEPTH = 128
PART_CLASSES = {"Part", "MeshPart", "WedgePart", "CornerWedgePart", "TrussPart", "UnionOperation", "Seat", "VehicleSeat", "SpawnLocation"}
SCRIPT_CLASSES = {"Script", "LocalScript", "ModuleScript"}
GUI_CLASSES = {"ScreenGui", "SurfaceGui", "BillboardGui"}
# Count markers only; never output names or source/file paths.
FINISH_NAMES = {"finish", "finishline", "finish line", "goal", "đích", "dich"}
CHECKPOINT_NAMES = {"checkpoint", "check point", "điểm kiểm tra", "diem kiem tra"}


class InvalidFixture(ValueError):
    """Invalid, unsupported, or oversized QA fixture."""


def read_fixture(path: Path) -> bytes:
    if path.suffix.lower() != ".rbxlx":
        raise InvalidFixture("Expected a Roblox XML .rbxlx fixture; binary .rbxl is unsupported.")
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 0x400:
        raise InvalidFixture("Fixture must be a regular file, not a symlink or reparse point.")
    if meta.st_size > MAX_BYTES:
        raise InvalidFixture("Fixture exceeds static inspection size limit.")
    # Only read this explicit file, bounded even if modified after metadata check.
    with path.open("rb") as f:
        opened = os.fstat(f.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (meta.st_dev, meta.st_ino):
            raise InvalidFixture("Fixture identity changed during open.")
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise InvalidFixture("Fixture exceeds static inspection size limit.")
    return data


def inspect(data: bytes) -> dict[str, object]:
    if len(data) > MAX_BYTES:
        raise InvalidFixture("Fixture exceeds static inspection size limit.")
    # Roblox XML fixtures are UTF-8. Fail closed on other encodings/DTD/entity declarations.
    try:
        xml = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidFixture("Expected UTF-8 Roblox XML.") from None
    if "\x00" in xml or "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise InvalidFixture("DTD/entities and embedded NUL bytes are unsupported.")
    counts = dict(items=0, workspace_parts=0, anchored_workspace_parts=0, workspace_spawns=0,
                  finish_name_markers=0, checkpoint_name_markers=0, scripts=0, gui_objects=0)
    depth = 0
    stack: list[tuple[ET.Element, str, bool]] = []
    root_seen = False
    try:
        # Iterparse limits nesting and item count; do not evaluate script fields.
        import io
        for event, elem in ET.iterparse(io.StringIO(xml), events=("start", "end")):
            if event == "start":
                depth += 1
                if depth > MAX_DEPTH:
                    raise InvalidFixture("Fixture exceeds maximum XML nesting.")
                if not root_seen:
                    root_seen = True
                    if elem.tag != "roblox":
                        raise InvalidFixture("Root is not a Roblox XML place.")
                if elem.tag == "Item":
                    cls = elem.attrib.get("class", "")
                    in_workspace = cls == "Workspace" or bool(stack and stack[-1][2])
                    stack.append((elem, cls, in_workspace))
                    counts["items"] += 1
                    if counts["items"] > MAX_ITEMS:
                        raise InvalidFixture("Fixture exceeds maximum item count.")
            else:
                if elem.tag == "Item":
                    _, cls, in_workspace = stack.pop()
                    if cls in SCRIPT_CLASSES:
                        counts["scripts"] += 1
                    if cls in GUI_CLASSES:
                        counts["gui_objects"] += 1
                    if in_workspace and cls in PART_CLASSES:
                        counts["workspace_parts"] += 1
                        if cls == "SpawnLocation":
                            counts["workspace_spawns"] += 1
                        props = elem.find("Properties")
                        if props is not None:
                            anchored = props.find("bool[@name='Anchored']")
                            if anchored is not None and (anchored.text or "").strip().lower() == "true":
                                counts["anchored_workspace_parts"] += 1
                            name = props.find("string[@name='Name']")
                            marker = (name.text or "").strip().casefold() if name is not None else ""
                            if marker in FINISH_NAMES:
                                counts["finish_name_markers"] += 1
                            if marker in CHECKPOINT_NAMES:
                                counts["checkpoint_name_markers"] += 1
                    elem.clear()
                depth -= 1
    except ET.ParseError:
        raise InvalidFixture("Malformed Roblox XML.") from None
    if not root_seen:
        raise InvalidFixture("Empty Roblox XML.")
    return {
        "evidence": "static_structure_only",
        "counts": counts,
        "observations": {
            "spawn_present": counts["workspace_spawns"] > 0,
            "anchored_parts_present": counts["anchored_workspace_parts"] > 0,
            "named_finish_candidate_present": counts["finish_name_markers"] > 0,
            "named_checkpoint_candidate_present": counts["checkpoint_name_markers"] > 0,
        },
        "not_verified": ["geometry and reachable route", "script behavior", "checkpoint/timer/HUD functionality", "local Play Solo", "visual quality", "agent created the artifact"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(read_fixture(args.fixture)), ensure_ascii=False, indent=2))
    except (InvalidFixture, OSError) as e:
        # OSError may include a private path; never print its details.
        reason = str(e) if isinstance(e, InvalidFixture) else "Fixture could not be read."
        print(json.dumps({"evidence": "unavailable", "reason": reason}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
