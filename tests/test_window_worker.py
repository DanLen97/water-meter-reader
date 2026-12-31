"""Subprocess regression tests with synthetic pipe peers only."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reader.app import create_app
from reader.wheel_phase import PhaseEngineUnavailable
from reader.window_worker import WindowWorker, PIXEL_BYTES, OUTPUT_BYTES, MEMORY_BYTES

ARTIFACT = b"synthetic-worker-fixture"
PIXELS = bytes(PIXEL_BYTES)

# The fixture is a fresh child process, not a pickle/monkeypatch substitute
# for a hung native worker. It emits only bounded synthetic output.
PEER = """
import struct,sys,time
inp,out=sys.stdin.buffer,sys.stdout.buffer
mode=sys.argv[1]
def read(n):
    value=inp.read(n)
    if len(value)!=n: raise EOFError()
    return value
def send(value):
    out.write(value); out.flush()
if mode=='hung_start':
    time.sleep(60)
size,=struct.unpack('!I',read(4))
assert read(size)==b'synthetic-worker-fixture'
if mode=='failed_start':
    sys.exit(1)
if mode=='bad_start':
    send(b'X'); time.sleep(60)
send(b'R')
while True:
    assert read(1)==b'I'
    read(36864)
    if mode=='hung_run': time.sleep(60)
    if mode=='bad_run':
        send(b'X'); time.sleep(60)
    if mode=='short_run':
        send(b'R'+bytes(7)); sys.exit(0)
    if mode=='nonfinite':
        send(b'R'+struct.pack('<f',float('nan'))+bytes(43776-4)); continue
    send(b'R'+bytes(43776))
"""


def worker(mode, *, startup_seconds=2.0, run_seconds=.2):
    return WindowWorker(ARTIFACT, _command=[sys.executable, "-B", "-c", PEER, mode],
                        startup_seconds=startup_seconds, run_seconds=run_seconds)


class WorkerTests(unittest.TestCase):
    def test_reads_fixed_outputs_and_closes(self):
        w = worker("ok", run_seconds=2)
        self.addCleanup(w.close)
        pid = w._process.pid
        for _ in range(2):
            self.assertTrue(w.available)
            outputs = w.infer(PIXELS)
            self.assertEqual(sum(v.nbytes for v in outputs.values()), OUTPUT_BYTES)
            self.assertEqual(w._process.pid, pid)
        w.close()
        self.assertFalse(w.available)
        self.assertIsNotNone(w._process.poll())

    def test_startup_timeout_failure_and_bad_protocol(self):
        for mode in ("hung_start", "failed_start", "bad_start"):
            with self.subTest(mode=mode):
                created = []
                real_popen = subprocess.Popen
                def spawn(*args, **kwargs):
                    process = real_popen(*args, **kwargs)
                    created.append(process)
                    return process
                start = time.monotonic()
                with patch("reader.window_worker.subprocess.Popen", side_effect=spawn):
                    with self.assertRaises(PhaseEngineUnavailable):
                        worker(mode, startup_seconds=.3 if mode=="hung_start" else 2)
                self.assertLess(time.monotonic()-start, 3.5)
                self.assertEqual(len(created), 1)
                self.assertIsNotNone(created[0].poll())

    def test_startup_timeout_also_bounds_blocked_model_transfer(self):
        # Larger than anonymous pipe capacity, not a model or a large graph.
        start = time.monotonic()
        with self.assertRaises(PhaseEngineUnavailable):
            WindowWorker(b"x" * (1024*1024),
                _command=[sys.executable, "-B", "-c", PEER, "hung_start"],
                startup_seconds=.3)
        self.assertLess(time.monotonic()-start, 1.8)

    def test_run_timeout_deadline_and_corrupt_output_kill_without_retry(self):
        for mode in ("hung_run", "bad_run", "short_run", "nonfinite"):
            with self.subTest(mode=mode):
                w = worker(mode, run_seconds=2)
                self.addCleanup(w.close)
                start = time.monotonic()
                with self.assertRaises(PhaseEngineUnavailable):
                    w.infer(PIXELS, deadline=start+.2)
                self.assertLess(time.monotonic()-start, 1.8)
                self.assertFalse(w.available)
                self.assertIsNotNone(w._process.poll())
                pid = w._process.pid
                with self.assertRaises(PhaseEngineUnavailable):
                    w.infer(PIXELS)
                self.assertEqual(w._process.pid, pid)

    def test_normal_run_cap_even_without_caller_deadline(self):
        w = worker("hung_run")
        self.addCleanup(w.close)
        start = time.monotonic()
        with self.assertRaises(PhaseEngineUnavailable):
            w.infer(PIXELS)
        self.assertLess(time.monotonic()-start, 1.8)
        self.assertFalse(w.available)
        self.assertIsNotNone(w._process.poll())

    def test_native_loader_rejects_non_onnx_bytes(self):
        with self.assertRaises(PhaseEngineUnavailable):
            WindowWorker(ARTIFACT)

    def test_application_owns_worker_lifetime(self):
        w = worker("ok")
        self.addCleanup(w.close)
        w.model_id = "synthetic-window"
        with tempfile.TemporaryDirectory() as tmp, patch(
                "reader.app.configured_window_model", return_value=w) as configure:
            app = create_app(Path(tmp)/"db.sqlite3", start_scheduler=False)
            configure.assert_not_called()
            with TestClient(app, base_url="http://localhost") as client:
                self.assertTrue(client.get("/api/v1/recognition-engine").json()["phase"]["available"])
                configure.assert_called_once()
                w.close()
                self.assertEqual(client.get("/api/v1/recognition-engine").json()["phase"],
                                 {"available":False,"model_id":None,"diagnostic_only":True})
            self.assertFalse(w.available)
            self.assertIsNotNone(w._process.poll())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Official runtime is Linux")
    def test_linux_worker_address_space_limit(self):
        # Apply the hard limit in a disposable process; never allocate large
        # tensors or intentionally exhaust the service/host memory.
        checked = subprocess.run([sys.executable, "-c",
            "from reader.window_worker import _restrict_resources; "
            "import resource; _restrict_resources(); "
            "print(*resource.getrlimit(resource.RLIMIT_AS))"],
            text=True, capture_output=True, check=True, timeout=5)
        limits = tuple(map(int, checked.stdout.split()))
        self.assertEqual(len(limits), 2)
        self.assertTrue(all(0 < bound <= MEMORY_BYTES for bound in limits))
