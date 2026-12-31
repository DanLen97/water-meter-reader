"""Trusted model package compatibility, synthetic fixture bytes only."""
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from reader.phase_model import load_phase_model, PhaseModelProfile
from reader.wheel_phase import PhaseEngineUnavailable, PhasePolicy, recognize_wheel_phase


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def package(directory, profile, name="synthetic-phase"):
    data = b"synthetic-test-artifact"
    manifest = {
        "schema": 1, "model_id": name, "engine_contract": profile.value,
        "artifact": "model.onnx", "size": len(data), "sha256": digest(data),
        "input_shapes": {k: list(v) for k, v in profile.inputs.items()},
        "output_shapes": {k: list(v) for k, v in profile.outputs.items()},
        "dtype": "float32", "preprocessing": "min-rgb-bilinear-autocontrast-1pct-unit-float-v1",
        "output_semantics": profile.output_semantics,
    }
    raw = json.dumps(manifest).encode()
    (directory / "manifest.json").write_bytes(raw)
    (directory / "model.onnx").write_bytes(data)
    return digest(raw), data


class FixtureWorker:
    def __init__(self, artifact, profile):
        self.artifact, self.profile = artifact, profile
        self.available = True
        self.inputs = []
        self.closed = False

    def infer(self, pixels, deadline=None):
        self.inputs.append(pixels)
        if self.profile is PhaseModelProfile.PAIRED_LOG_MASS:
            return tuple(math.log(.96 if i == 30 else .0001) for i in range(100))
        return tuple(0. if i == 30 else 4. if i == 100 else -20. for i in range(101))

    def close(self):
        self.available = False
        self.closed = True


def crops():
    cell = Image.new("RGB", (32, 48), "white")
    ImageDraw.Draw(cell).line([(7, 11), (24, 11), (13, 36)], fill="black", width=5)
    context = Image.new("RGB", (64, 48), "white")
    context.paste(cell, (16, 0))
    return cell, context


class PhasePackageTests(unittest.TestCase):
    def test_swap_contract_without_changing_optical_decoder_or_renormalizing_unknown(self):
        cell, context = crops()
        for profile in PhaseModelProfile:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                sha, raw = package(directory, profile)
                with patch("reader.phase_model.PhaseModelWorker", side_effect=FixtureWorker) as factory:
                    model = load_phase_model(directory, sha)
                    self.addCleanup(model.close)
                    self.assertTrue(model.available)
                    self.assertEqual(model.model_id, "synthetic-phase")
                    factory.assert_called_once_with(raw, profile)
                    evidence = recognize_wheel_phase(cell, context, model, PhasePolicy(), alignment_valid=True)
                    if profile is PhaseModelProfile.PAIRED_LOG_MASS:
                        self.assertEqual(evidence.candidate, 3)
                        self.assertAlmostEqual(evidence.missing_mass, .0301)
                    else:
                        self.assertIsNone(evidence.candidate)
                        self.assertGreater(evidence.missing_mass, .98)


    def test_bad_manifest_or_artifact_never_reaches_native_worker(self):
        for fault in ("hash", "bytes", "missing", "contract", "shape", "duplicate"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                sha, raw = package(directory, PhaseModelProfile.PAIRED_LOG_MASS)
                if fault == "hash":
                    sha = "0"*64
                elif fault == "bytes":
                    (directory/"model.onnx").write_bytes(b"x"*len(raw))
                elif fault == "missing":
                    (directory/"model.onnx").unlink()
                else:
                    p = directory/"manifest.json"
                    data = json.loads(p.read_bytes())
                    if fault == "contract":
                        data["engine_contract"] = "unknown"
                    if fault == "shape":
                        data["input_shapes"]["cells"] = [1,1,10000,10000]
                    content = json.dumps(data).encode()
                    if fault == "duplicate":
                        content = content[:-1]+b', "size": 1}'
                    p.write_bytes(content)
                    sha = digest(content)
                with patch("reader.phase_model.PhaseModelWorker") as worker:
                    with self.assertRaises(PhaseEngineUnavailable):
                        load_phase_model(directory, sha)
                    worker.assert_not_called()

    def test_generic_package_is_diagnostic_only_via_existing_http_interface(self):
        from fastapi.testclient import TestClient
        from reader.app import create_app
        from test_recognition_diagnostic_api import CandidateEngine, setup_body
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            sha, _ = package(directory, PhaseModelProfile.PAIRED_LOG_MASS)
            with patch.dict("os.environ", {"WMR_PHASE_MODEL_MANIFEST_SHA256": sha,
                                           "WMR_WINDOW_MODEL_MANIFEST_SHA256": ""}), \
                 patch("reader.phase_model.PACKAGE_DIR", directory), \
                 patch("reader.phase_model.PhaseModelWorker", side_effect=FixtureWorker) as factory:
                with TestClient(create_app(directory/"db.sqlite3", digit_engine=CandidateEngine()),
                                base_url="http://localhost") as client:
                    state = client.get("/api/v1/recognition-engine").json()
                    self.assertEqual(state["phase"], {"available": True, "model_id":"synthetic-phase", "diagnostic_only": True})
                    self.assertNotIn("operational", state)
                    cfg = client.post("/api/v1/meters/setup", json=setup_body()).json()
                    endpoint = f"/api/v1/meters/{cfg['id']}/configuration"
                    result = client.post(endpoint+"/test-recognition", json={
                        "expected_revision": cfg["revision"], "reference_digest": cfg["reference"]["digest"]}).json()
                    self.assertEqual(result["model_id"], "synthetic-phase")
                    self.assertTrue(result["diagnostic_only"])
                    self.assertEqual(result["regions"][0]["candidate"], 3)
                    self.assertEqual(client.get(endpoint).json(), cfg)
                factory.assert_called_once()

    def test_conflicting_model_mounts_fail_closed_without_native_worker(self):
        from fastapi.testclient import TestClient
        from reader.app import create_app
        with tempfile.TemporaryDirectory() as temp, \
             patch.dict("os.environ", {"WMR_PHASE_MODEL_MANIFEST_SHA256":"a"*64,
                                       "WMR_WINDOW_MODEL_MANIFEST_SHA256":"b"*64}), \
             patch("reader.phase_model.PhaseModelWorker") as phase, \
             patch("reader.app.configured_window_model") as window:
            with TestClient(create_app(Path(temp)/"db.sqlite3"), base_url="http://localhost") as client:
                self.assertFalse(client.get("/api/v1/recognition-engine").json()["phase"]["available"])
            phase.assert_not_called()
            window.assert_not_called()


class PointerAdapterContractTests(unittest.TestCase):
    def test_pointer_optics_replaceable_without_changing_calibration(self):
        from reader.dials import AngleEvidence
        from test_dial_calibration import frame_image, configuration
        from reader.dial_calibration import recognize_calibrated_dials
        def observer(image, center):
            self.assertEqual(image.mode, "RGB")
            self.assertTrue(0 < center[0] < image.width)
            return AngleEvidence(91.0, 3.0, "ok", 50., 5., (1.,1.,1.), 5., 0.)
        result = recognize_calibrated_dials(frame_image(), configuration(), angle_engine=observer)
        self.assertEqual(result.contributions_ml, (200000,))
        self.assertEqual(result.regions[0].candidate, 2)
        def abstain(image, center):
            return AngleEvidence(None, None, "needle_missing_or_low_contrast", 0., 0., (0.,0.,0.), 0., 0.)
        result = recognize_calibrated_dials(frame_image(), configuration(), angle_engine=abstain)
        self.assertIsNone(result.contributions_ml)


class NativePhaseWorkerTests(unittest.TestCase):
    def test_fixed_pipe_protocol_and_timeout_for_both_profiles(self):
        import sys
        import time
        from reader.phase_model_worker import PhaseModelWorker
        peer = """
import struct,sys,time
i,o=sys.stdin.buffer,sys.stdout.buffer
def read(n):
    b=bytearray()
    while len(b)<n:
        a=i.read(n-len(b))
        if not a: raise EOFError()
        b.extend(a)
    return bytes(b)
size,=struct.unpack('!I',read(4))
assert read(size)==b'fake'
o.write(b'R');o.flush()
while True:
    assert read(1)==b'I'
    read(int(sys.argv[1]))
    if sys.argv[3]=='hang':time.sleep(60)
    if sys.argv[3]=='bad':
        o.write(b'R'+struct.pack('<f',float('nan'))+bytes(4*(int(sys.argv[2])-1)));o.flush();continue
    values=[-20.]*int(sys.argv[2]);values[30]=-0.05
    o.write(b'R'+struct.pack('<'+'f'*len(values),*values));o.flush()
"""
        for profile in PhaseModelProfile:
            for mode in ("ok", "hang", "bad"):
                with self.subTest(profile=profile, mode=mode):
                    command = [sys.executable, "-B", "-c", peer, str(profile.pixel_bytes),
                               str(profile.outputs["logits"][1]), mode]
                    worker = PhaseModelWorker(b"fake", profile, _command=command,
                                              startup_seconds=2, run_seconds=.4)
                    try:
                        if mode=="ok":
                            result=worker.infer(bytes(profile.pixel_bytes))
                            self.assertAlmostEqual(result[30], -.05)
                            self.assertTrue(worker.available)
                        else:
                            start=time.monotonic()
                            with self.assertRaises(PhaseEngineUnavailable):
                                worker.infer(bytes(profile.pixel_bytes))
                            self.assertLess(time.monotonic()-start, 2)
                            self.assertFalse(worker.available)
                    finally:
                        worker.close()

    def test_native_loader_rejects_non_model_bytes(self):
        from reader.phase_model_worker import PhaseModelWorker
        for profile in PhaseModelProfile:
            with self.subTest(profile=profile), self.assertRaises(PhaseEngineUnavailable):
                PhaseModelWorker(b"not valid ONNX", profile)


class AbstentionBoundaryTests(unittest.TestCase):
    def test_exact_tie_does_not_become_a_settled_candidate(self):
        class Engine:
            def infer(self, cell, context):
                return tuple(math.log(.49 if i in (30,31) else .0001) for i in range(100))
        cell, context = crops()
        evidence = recognize_wheel_phase(cell, context, Engine(), PhasePolicy(), alignment_valid=True)
        self.assertIsNone(evidence.candidate)
        self.assertIsNone(evidence.experimental_candidate)

    def test_essentially_all_unknown_retains_missing_mass_one(self):
        class Engine:
            def infer(self, cell, context):
                return (-1000.,)*100
        cell, context = crops()
        evidence = recognize_wheel_phase(cell, context, Engine(), PhasePolicy(), alignment_valid=True)
        self.assertIsNone(evidence.candidate)
        self.assertEqual(evidence.missing_mass, 1.)
