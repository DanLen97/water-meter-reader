"""Offline smoke tests: generated examples and mocked parquet rows only."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import torch

import inputs
import licensed_crops as crops
import train_original_strip as v1
import train_original_rollover_v2 as v2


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
        self.assertEqual(manifest["datasets"][1]["role"], "holdout only")

    def test_downloader_only_installs_matching_bytes(self):
        blob = b"synthetic download fixture"
        manifest = {"fonts": [], "datasets": [{
            "path": "datasets/example.parquet", "url": "https://example.invalid/data",
            "sha256": hashlib.sha256(blob).hexdigest(),
        }]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / manifest["datasets"][0]["path"]
            with patch.object(inputs, "urlopen", return_value=io.BytesIO(b"wrong")):
                with self.assertRaises(ValueError):
                    inputs.download(root, manifest)
            self.assertFalse(target.exists())
            with patch.object(inputs, "urlopen", return_value=io.BytesIO(blob)):
                inputs.download(root, manifest)
            self.assertEqual(target.read_bytes(), blob)
            with patch.object(inputs, "urlopen", side_effect=AssertionError("expected cached input")):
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
