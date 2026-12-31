"""Offline smoke tests: generated examples and mocked parquet rows only."""
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image
import torch

import inputs
import licensed_crops as crops
import train_original_strip as v1
import train_original_rollover_v2 as v2


class FakeResponse(io.BytesIO):
    def __init__(self, data=b"", status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value


class InputsTest(unittest.TestCase):
    def test_exact_assets_and_data_allowlist(self):
        manifest = inputs.MANIFEST
        expected = ["datasets/badger-55/slots.parquet",
                    "datasets/nliaudat-licensed/GWF_watermeter.parquet",
                    "datasets/nliaudat-licensed/real_integra.parquet",
                    "datasets/nliaudat-licensed/real_integra_bad_predictions.parquet"]
        self.assertEqual([x["path"] for x in manifest["datasets"]], expected)
        self.assertEqual(len(manifest["fonts"]), 20)
        for f in manifest["fonts"]:
            inputs.verify_file(inputs.ROOT / f["path"], f["sha256"])
        for d in manifest["datasets"]:
            self.assertRegex(d["url"], r"^https://huggingface.co/datasets/.+/resolve/[a-f0-9]{40}/.+\.parquet$")
            self.assertRegex(d["sha256"], r"^[a-f0-9]{64}$")
            self.assertEqual(d["license"], "CC BY 4.0")
        self.assertEqual([d['size_bytes'] for d in manifest['datasets']], [29511245,861585,2440126,2540833])
        self.assertEqual(manifest["datasets"][1]["role"], "holdout only")

    def test_downloader_only_installs_matching_bytes(self):
        blob = b"synthetic download fixture"
        entry = self._entry(blob)
        manifest = {"fonts": [], "datasets": [entry]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / entry["path"]
            for wrong in (b"wrong", b"x" * len(blob)):
                with patch.object(inputs, "_run_fetch", side_effect=lambda e,p,t: p.write_bytes(wrong)):
                    with self.assertRaises(ValueError):
                        inputs.download(root, manifest)
                self.assertFalse(target.exists())
                self.assertEqual(list(target.parent.iterdir()), [])
            with patch.object(inputs, "_run_fetch", side_effect=lambda e,p,t: p.write_bytes(blob)):
                inputs.download(root, manifest)
            self.assertEqual(target.read_bytes(), blob)
            with patch.object(inputs, "_run_fetch", side_effect=AssertionError("expected cached input")):
                inputs.download(root, manifest)

    @staticmethod
    def _entry(blob):
        return {"path": "datasets/example.parquet",
                "url": inputs.MANIFEST["datasets"][0]["url"],
                "size_bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}

    @staticmethod
    def _connection(response):
        conn = MagicMock()
        conn.getresponse.return_value = response
        return conn

    def test_redirect_allowlist_and_https_socket_timeout(self):
        blob = b"synthetic"
        entry = self._entry(blob)
        for location in (
            "http://us.aws.cdn.hf.co/object",
            "https://127.0.0.1/object",
            "https://[::1]/object",
            "https://us.aws.cdn.hf.co.evil.example/object",
            "https://fake-us.aws.cdn.hf.co/object",
            "https://evil@us.aws.cdn.hf.co/object",
            "https://us.aws.cdn.hf.co:8443/object",
            "https://huggingface.co/unauthorized/data",
            "https://us.aws.cdn.hf.co/object#fragment",
        ):
            with self.subTest(location=location):
                redirect = FakeResponse(status=302, headers={"Location":location})
                with patch.object(inputs.http.client, "HTTPSConnection", return_value=self._connection(redirect)) as https:
                    with self.assertRaises(ValueError):
                        inputs._fetch(entry["url"], io.BytesIO(), entry)
                    self.assertEqual(https.call_count, 1)
        with patch.object(inputs.http.client, "HTTPSConnection") as https:
            with self.assertRaises(ValueError):
                inputs._fetch("https://evil.example/data", io.BytesIO(), entry)
            https.assert_not_called()
        target = io.BytesIO()
        redirect = FakeResponse(status=302, headers={"Location":"https://us.aws.cdn.hf.co/object?signed=1"})
        data = FakeResponse(blob, headers={"Content-Length":str(len(blob))})
        with patch.object(inputs.http.client, "HTTPSConnection",
                          side_effect=[self._connection(redirect),self._connection(data)]) as https:
            inputs._fetch(entry["url"], target, entry)
        self.assertEqual(target.getvalue(), blob)
        self.assertEqual([c.args[0] for c in https.call_args_list], ["huggingface.co","us.aws.cdn.hf.co"])
        self.assertTrue(all(c.kwargs == {"port":443, "timeout":inputs.READ_TIMEOUT} for c in https.call_args_list))

    def test_redirect_limit(self):
        entry = self._entry(b"fixture")
        def connection(*args, **kwargs):
            return self._connection(FakeResponse(status=302, headers={"Location":"https://us.aws.cdn.hf.co/object"}))
        with patch.object(inputs.http.client, "HTTPSConnection", side_effect=connection) as https:
            with self.assertRaisesRegex(ValueError, "redirect limit"):
                inputs._fetch(entry["url"], io.BytesIO(), entry)
            self.assertEqual(https.call_count, inputs.MAX_REDIRECTS + 1)

    def test_response_byte_limit_hash_and_read_timeout(self):
        blob = b"synthetic"
        entry = self._entry(blob)
        for response, message in (
            (FakeResponse(blob + b"X"), "exceeds pinned size"),
            (FakeResponse(blob[:-1]), "shorter"),
            (FakeResponse(b"x"*len(blob)), "SHA-256"),
            (FakeResponse(blob, headers={"Content-Length":str(len(blob)+1)}), "Content-Length"),
        ):
            with self.subTest(message=message):
                target = io.BytesIO()
                with patch.object(inputs.http.client, "HTTPSConnection", return_value=self._connection(response)):
                    with self.assertRaisesRegex(ValueError, message):
                        inputs._fetch(entry["url"], target, entry)
                self.assertLessEqual(len(target.getvalue()), len(blob))
        response = FakeResponse(blob)
        with patch.object(response, "read1", side_effect=TimeoutError("simulated socket timeout")):
            with patch.object(inputs.http.client, "HTTPSConnection", return_value=self._connection(response)):
                with self.assertRaises(TimeoutError):
                    inputs._fetch(entry["url"], io.BytesIO(), entry)

    def test_hard_deadline_leaves_no_temporary_file(self):
        entry = self._entry(b"fixture")
        manifest = {"fonts": [], "datasets": [entry]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / entry["path"]
            with patch.object(inputs.subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 180)) as run:
                with self.assertRaisesRegex(TimeoutError, "deadline"):
                    inputs.download(root, manifest)
            self.assertFalse(target.exists())
            self.assertEqual(list(target.parent.iterdir()), [])
            self.assertLessEqual(run.call_args.kwargs["timeout"], inputs.FILE_TIMEOUT)
            with patch.object(inputs.time, "monotonic", side_effect=[0, inputs.TOTAL_TIMEOUT + 1]):
                with self.assertRaisesRegex(TimeoutError, "deadline"):
                    inputs.download(root, manifest)

    def test_hash_and_v1_receipt_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = root / "strip-original.pth"
            model.write_bytes(b"synthetic test fixture")
            receipt = root / "v1-provenance.json"
            with self.assertRaises(FileNotFoundError):
                inputs.verify_v1(root)
            receipt.write_text(json.dumps({"recipe": "original-strip-v1", "checkpoint_sha256": inputs.sha256(model)}))
            inputs.verify_v1(root)
            model.write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                inputs.verify_v1(root)


def pic(color):
    data = io.BytesIO()
    Image.new("RGB", (4, 8), color).save(data, format="PNG")
    return data.getvalue()


class FakeTable:
    def __init__(self, rows):
        self.rows = rows

    def to_pylist(self):
        return self.rows


class CropTest(unittest.TestCase):
    def test_gwf_holdout_precedes_dedup_and_conflicts_removed(self):
        def row(color, label):
            return {"image": {"bytes": pic(color)}, "label100": label,
                    "file_name": "capture_1600000000.jpg"}
        rows = {
            "GWF_watermeter": [row("red", 20)],
            "real_integra": [row("red", 20), row("green", 30), row("blue", 40)],
            "real_integra_bad_predictions": [row("green", 31), row("blue", 40)],
        }
        with patch.object(crops.pq, "read_table", side_effect=lambda p: FakeTable(rows[p.stem])):
            result = crops.collect()
        self.assertEqual([r[1] for r in result["gwf"]], [20])
        train_test = result["train"] + result["val"] + result["test"]
        self.assertEqual([r[1] for r in train_test], [40])
        self.assertEqual(train_test[0][0].shape, (1, 48, 32))

    def test_badger_grouped_days_and_burst_exclusion(self):
        def row(day, target):
            return {"captured_at": day + "T01:00:00", "tier": "gold",
                    "mechanism": "geneva", "digit": target, "image_bytes": pic("red"),
                    "frame": "mock"}
        rows = [row("2026-05-10", 2), row("2026-05-11", 4), row("2026-05-11", 6)]
        with patch.object(crops.pq, "read_table", return_value=FakeTable(rows)):
            result = crops.wheel_data()
        expected = crops.choose(crops.bucket("2026-05-11"))
        self.assertEqual([r[1] for r in result[expected]], [40, 60])
        self.assertEqual(sum(map(len, result.values())), 2)


class SyntheticModelTest(unittest.TestCase):
    def test_exported_architecture_cpu_parity(self):
        import onnxruntime as ort
        torch.manual_seed(7)
        torch.set_num_threads(2)
        net = v1.StripReader().eval()
        sample = v1.arrays(1,0,"cal",882002)[0].float()/255
        names = ["window","presence","digit","phase","center_offset"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "generated-check.onnx"
            torch.onnx.export(net, sample, str(path), input_names=names[:1],
                              output_names=names[1:], dynamic_axes={k:{0:"batch"} for k in names},
                              opset_version=17, dynamo=False)
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            sess = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
            with torch.inference_mode():
                ref = net(sample)
            self.assertTrue(all(np.allclose(x,y.numpy(),rtol=1e-4,atol=1e-4)
                                for x,y in zip(sess.run(None,{"window":sample.numpy()}),ref)))

    def test_synthetic_and_mosaic_train_step(self):
        torch.manual_seed(101)
        torch.set_num_threads(2)
        pool = [(np.full((1,48,32), 120, np.uint8), 42)]
        data1 = v1.arrays(2, 1, "train", 882001, pool)
        data2 = v2.build(2, 2, 1, "train", 882193, pool)
        self.assertTrue(torch.equal(data1[0], v1.arrays(2, 1, "train", 882001, pool)[0]))
        model = v1.StripReader()
        self.assertEqual(sum(p.numel() for p in model.parameters()), 211666)
        for tensors, criterion in [(data1, v1.criterion), (data2, v2.loss)]:
            x, obj, digit, phase, offset = tensors
            self.assertEqual(x.shape[1:], (1,96,384))
            output = model(x.float()/255)
            self.assertEqual([tuple(o.shape[1:]) for o in output],
                             [(96,), (11,96), (101,96), (96,)])
            loss = criterion(output, obj, digit, phase, offset)
            self.assertTrue(torch.isfinite(loss))
            model.zero_grad()
            loss.backward()
        self.assertGreater(int((data2[1] == .25).sum()), 0)
        self.assertGreater(v2.evaluate(model, data1, torch.device("cpu"))["loss"], 0)


if __name__ == "__main__":
    unittest.main()
