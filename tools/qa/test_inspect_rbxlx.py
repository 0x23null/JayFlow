import json
from pathlib import Path
import tempfile
import unittest

from inspect_rbxlx import InvalidFixture, inspect, read_fixture

FIXTURE = b"""<roblox version="4">
<Item class="Workspace">
 <Properties><string name="Name">private-workspace-name</string></Properties>
 <Item class="SpawnLocation"><Properties><bool name="Anchored">true</bool></Properties></Item>
 <Item class="Folder"><Item class="Part"><Properties><string name="Name">Finish</string><bool name="Anchored">true</bool></Properties></Item></Item>
 <Item class="Part"><Properties><string name="Name">Checkpoint</string><bool name="Anchored">false</bool></Properties></Item>
 <Item class="Script"><Properties><ProtectedString name="Source">PRIVATE_SCRIPT_FIXTURE</ProtectedString></Properties></Item>
</Item>
<Item class="ReplicatedStorage"><Item class="Part"><Properties><string name="Name">Finish</string><bool name="Anchored">true</bool></Properties></Item></Item>
<Item class="StarterGui"><Item class="ScreenGui" /></Item>
</roblox>"""


class InspectTests(unittest.TestCase):
    def test_structure_only_and_redacted_output(self):
        result = inspect(FIXTURE)
        self.assertEqual(result["evidence"], "static_structure_only")
        self.assertEqual(result["counts"]["workspace_parts"], 3)
        self.assertEqual(result["counts"]["anchored_workspace_parts"], 2)
        self.assertEqual(result["counts"]["workspace_spawns"], 1)
        self.assertEqual(result["counts"]["finish_name_markers"], 1)
        self.assertEqual(result["counts"]["checkpoint_name_markers"], 1)
        self.assertEqual(result["counts"]["scripts"], 1)
        self.assertEqual(result["counts"]["gui_objects"], 1)
        self.assertIn("local Play Solo", result["not_verified"])
        output = json.dumps(result)
        self.assertNotIn("PRIVATE_SCRIPT_FIXTURE", output)
        self.assertNotIn("private-workspace-name", output)
        self.assertNotIn('"PASS"', output)

    def test_empty_roblox_is_not_success(self):
        result = inspect(b"<roblox/>")
        self.assertFalse(result["observations"]["spawn_present"])
        self.assertFalse(result["observations"]["anchored_parts_present"])

    def test_malformed_and_external_entity_rejected(self):
        for bad in (b"<html/>", b"<roblox>", b'<!DOCTYPE roblox [<!ENTITY a SYSTEM "file:///secret">]><roblox>&a;</roblox>', b"\xff", "<roblox/>".encode("utf-16")):
            with self.subTest(bad=bad), self.assertRaises(InvalidFixture):
                inspect(bad)

    def test_depth_limit(self):
        with self.assertRaises(InvalidFixture):
            inspect(b"<roblox>" + b"<x>" * 129 + b"</x>" * 129 + b"</roblox>")

    def test_explicit_file_and_binary_refusal(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "fixture.rbxlx"
            p.write_bytes(FIXTURE)
            self.assertEqual(read_fixture(p), FIXTURE)
            binary = Path(d) / "fixture.rbxl"
            binary.write_bytes(b"binary")
            with self.assertRaises(InvalidFixture):
                read_fixture(binary)
            link = Path(d) / "link.rbxlx"
            try:
                link.symlink_to(p)
            except OSError:
                self.skipTest("symlink creation unavailable")
            with self.assertRaises(InvalidFixture):
                read_fixture(link)


if __name__ == "__main__":
    unittest.main()
