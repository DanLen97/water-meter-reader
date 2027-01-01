"""Package metadata and exact source staging, no external image publication."""
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch
from tools.stage_haos_app import stage,ROOT,_Snapshot
from test_build_context import PUBLIC_BUILD_FILES
from tools.version import current_version

class HAOSPackageTests(unittest.TestCase):
    def test_release_metadata_has_only_ingress_and_own_readonly_config(self):
        config=(ROOT/"water_meter_reader/config.yaml").read_text()
        for expected in ("slug: water_meter_reader",f'version: "{current_version(ROOT)}"',"ingress: true","ingress_port: 8080",
                         "panel_admin: true","host_network: false","homeassistant_api: false","hassio_api: false",
                         "supervisor_api_tcp: false",
                         "auth_api: false","docker_api: false","full_access: false","read_only: true",
                         "type: app_config","path: /opt/wmr-model-package","model_manifest_sha256: \"\"",
                         "image: ghcr.io/danlen97/water-meter-reader-haos"):
            self.assertIn(expected,config)
        for prohibited in ("\nports:","\nprivileged:","\nwebui:","\nservices:","\n-discovery:"):
            self.assertNotIn(prohibited,config)

    def test_only_haos_health_probe_has_slow_start_allowance(self):
        dockerfile=(ROOT/"Dockerfile").read_text()
        standalone,haos=dockerfile.split("FROM reader-runtime AS haos",1)
        self.assertIn("--interval=10s --timeout=3s --start-period=10s --retries=3",standalone)
        self.assertIn("/healthz', timeout=2)",standalone)
        self.assertIn("--interval=10s --timeout=8s --start-period=90s --retries=3",haos)
        self.assertIn("('127.0.0.1',8080), timeout=5)",haos)

    def test_staged_local_build_has_exact_public_source_and_no_registry_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=stage(Path(tmp)/"water_meter_reader")
            copied={p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
            self.assertEqual(copied,PUBLIC_BUILD_FILES|{".dockerignore","config.yaml","README.md","DOCS.md","CHANGELOG.md"})
            config=(target/"config.yaml").read_text()
            self.assertNotIn("\nimage:",config)
            self.assertTrue((target/"Dockerfile").read_text().rstrip().endswith("FROM haos AS local-app"))
            self.assertEqual((target/"reader/security.py").read_bytes(),_Snapshot(ROOT,"HEAD").read("reader/security.py"))
            with self.assertRaises(ValueError):stage(target)

class CommittedStagingTests(unittest.TestCase):
    """Use a disposable synthetic Git repo, never modify the real checkout."""
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.base=Path(temp.name);self.repo=self.base/"repo";self.repo.mkdir()
        self.git("init","--quiet")
        self.git("config","core.autocrlf","false")
        self.files={".dockerignore":b"**\n!Dockerfile\n!requirements.txt\n!reader/app.py\n!water_meter_reader/start.py\n",
                    "Dockerfile":b"FROM scratch AS haos\nFROM scratch AS standalone\n",
                    "requirements.txt":b"synthetic-dependency\n", "reader/app.py":b"# committed public runtime\n",
                    "water_meter_reader/start.py":b"# committed startup\n",
                    "water_meter_reader/config.yaml":b"name: Synthetic\nsupervisor_api_tcp: false\nimage: test.example/synthetic\n",
                    "water_meter_reader/README.md":b"committed readme\n","water_meter_reader/DOCS.md":b"committed docs\n",
                    "water_meter_reader/CHANGELOG.md":b"committed changelog\n","water_meter_reader/logo.png":b"synthetic public logo"}
        for name,content in self.files.items():self.write(name,content)
        self.git("add","--",*self.files)
        self.commit("initial public commit")
        self.initial=self.git("rev-parse","HEAD").decode().strip()

    def git(self,*args,raw=None):
        return subprocess.run(["git","-C",str(self.repo),"-c","user.name=Synthetic","-c","user.email=synthetic@example.test",
                               "-c","commit.gpgsign=false","-c",f"core.hooksPath={self.base/'unused-hooks'}",*args],
                              input=raw,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=10).stdout

    def write(self,name,data):
        path=self.repo/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)

    def commit(self,message):
        self.git("commit","--quiet","-m",message)

    def stage(self,revision="HEAD",name="staged"):
        return stage(self.base/name,revision,repository=self.repo)

    def test_dirty_and_untracked_canaries_never_enter_stage(self):
        for name in self.files:
            self.write(name,b"UNCOMMITTED SYNTHETIC CANARY")
        self.write("water_meter_reader/icon.png",b"UNTRACKED PRIVATE-LABEL CANARY")
        self.write("reader/private.py",b"UNTRACKED PRIVATE-LABEL CANARY")
        self.write("secrets/example.txt",b"UNTRACKED PRIVATE-LABEL CANARY")
        target=self.stage()
        self.assertFalse((target/"icon.png").exists())
        self.assertFalse((target/"reader/private.py").exists())
        self.assertFalse((target/"secrets").exists())
        for name,expected in self.files.items():
            if name=="Dockerfile":expected+=b"\nFROM haos AS local-app\n"
            elif name=="water_meter_reader/config.yaml":
                name="config.yaml";expected=b"name: Synthetic\nsupervisor_api_tcp: false\n"
            elif name.startswith("water_meter_reader/") and not name.endswith("start.py"):
                name=name.split("/",1)[1]
            self.assertEqual((target/name).read_bytes(),expected,name)

    def test_revision_is_pinned_and_invalid_revision_fails_closed(self):
        self.write("water_meter_reader/README.md",b"new committed readme\n")
        self.git("add","--","water_meter_reader/README.md");self.commit("second revision")
        self.assertEqual((self.stage(self.initial,"old")/"README.md").read_bytes(),b"committed readme\n")
        self.assertEqual((self.stage(name="new")/"README.md").read_bytes(),b"new committed readme\n")
        with self.assertRaises(ValueError):self.stage("not-a-revision","invalid")
        self.assertFalse((self.base/"invalid").exists())

    def test_unsafe_allowed_path_rejected_before_private_blob_read(self):
        self.write(".dockerignore",self.files[".dockerignore"]+b"!secrets/example.txt\n")
        self.write("secrets/example.txt",b"SYNTHETIC PRIVATE-LABEL CANARY")
        self.git("add","--",".dockerignore","secrets/example.txt");self.commit("unsafe public list")
        read=_Snapshot.read
        queried=[]
        def spy(snapshot,name,**kwargs):
            queried.append(name);return read(snapshot,name,**kwargs)
        with patch.object(_Snapshot,"read",spy),self.assertRaises(ValueError):self.stage()
        self.assertEqual(queried,[".dockerignore"])
        self.assertFalse((self.base/"staged").exists())

    def test_symlink_blob_rejected_even_without_worktree_symlink_support(self):
        blob=self.git("hash-object","-w","--stdin",raw=b"../../private.png").decode().strip()
        self.git("update-index","--add","--cacheinfo",f"120000,{blob},water_meter_reader/icon.png")
        self.commit("tracked symlink instead of public icon")
        with self.assertRaises(ValueError):self.stage()
        self.assertFalse((self.base/"staged").exists())

    def test_oversized_blob_rejected_before_output(self):
        self.write("reader/app.py",b"x"*513)
        self.git("add","--","reader/app.py");self.commit("oversized synthetic source")
        with patch("tools.stage_haos_app.MAX_FILE_BYTES",512),self.assertRaises(ValueError):self.stage()
        self.assertFalse((self.base/"staged").exists())
