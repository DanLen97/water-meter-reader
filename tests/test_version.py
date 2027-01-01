from pathlib import Path
import tempfile
import unittest
from tools.version import bump, current_version, increment, parse, verify_bump, FIELDS, CHANGELOG, ROOT


class VersionTests(unittest.TestCase):
    def test_metadata_synchronized(self):
        self.assertEqual(len(parse(current_version(ROOT))), 3)

    def test_semver_rules(self):
        self.assertEqual(increment("0.2.9", "patch"), "0.2.10")
        self.assertEqual(increment("0.2.9", "minor"), "0.3.0")
        self.assertEqual(increment("0.2.9", "major"), "1.0.0")
        for value in ("01.2.3", "v1.2.3", "1.2", "1.2.3-rc", "1.2.3+build"):
            with self.assertRaises(ValueError):
                parse(value)
        for new in ("0.2.10", "0.3.0", "1.0.0"):
            verify_bump("0.2.9", new, ["web/app.js"])
        for new in ("0.2.9", "0.2.8", "0.2.11", "0.3.1", "1.0.1"):
            with self.assertRaises(ValueError):
                verify_bump("0.2.9", new, ["reader/app.py"])
        verify_bump("0.2.9", "0.2.9", ["docs/development.md", "tests/test_version.py"])
        for path in ("compose.yaml", "compose.v3-shadow.yaml", "Dockerfile", "water_meter_reader/config.yaml", "demo_camera/server.py"):
            with self.assertRaises(ValueError):
                verify_bump("0.2.9", "0.2.9", [path])

    def test_bump_updates_metadata_and_changelog_without_changing_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (*FIELDS, CHANGELOG):
                target = root/name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((ROOT/name).read_bytes())
            old = current_version(root)
            new = bump("patch", "Synthetic test change", root)
            self.assertEqual(new, increment(old, "patch"))
            self.assertIn(f"## {new} (experimental)\n\n- Synthetic test change", (root/CHANGELOG).read_text())
            file = root/"Dockerfile"
            file.write_text(file.read_text().replace(f"BUILD_VERSION={new}", f"BUILD_VERSION={old}"))
            with self.assertRaises(ValueError):
                current_version(root)
