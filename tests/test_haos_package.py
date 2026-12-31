"""Package metadata and exact source staging, no external image publication."""
from pathlib import Path
import tempfile
import unittest
from tools.stage_haos_app import stage,ROOT
from test_build_context import PUBLIC_BUILD_FILES

class HAOSPackageTests(unittest.TestCase):
    def test_release_metadata_has_only_ingress_and_own_readonly_config(self):
        config=(ROOT/"water_meter_reader/config.yaml").read_text()
        for expected in ("slug: water_meter_reader","version: \"0.1.0\"","ingress: true","ingress_port: 8080",
                         "panel_admin: true","host_network: false","homeassistant_api: false","hassio_api: false",
                         "auth_api: false","docker_api: false","full_access: false","read_only: true",
                         "type: app_config","path: /opt/wmr-model-package","model_manifest_sha256: \"\"",
                         "image: ghcr.io/danlen97/water-meter-reader-haos"):
            self.assertIn(expected,config)
        for prohibited in ("\nports:","\nprivileged:","\nwebui:","\nservices:","\n-discovery:"):
            self.assertNotIn(prohibited,config)

    def test_staged_local_build_has_exact_public_source_and_no_registry_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=stage(Path(tmp)/"water_meter_reader")
            copied={p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
            self.assertEqual(copied,PUBLIC_BUILD_FILES|{".dockerignore","config.yaml","README.md","DOCS.md","CHANGELOG.md"})
            config=(target/"config.yaml").read_text()
            self.assertNotIn("\nimage:",config)
            self.assertTrue((target/"Dockerfile").read_text().rstrip().endswith("FROM haos AS local-app"))
            self.assertEqual((target/"reader/security.py").read_bytes(),(ROOT/"reader/security.py").read_bytes())
            with self.assertRaises(ValueError):stage(target)
