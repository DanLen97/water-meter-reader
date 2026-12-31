"""Synthetic package/inference/HTTP tests; no private meter frames or model weights."""
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from reader.app import create_app
from reader.model_package import (INPUT_SHAPES, OUTPUT_SHAPES, MANIFEST_ENV,
    WindowModelSpec, load_package)
from reader.wheel_phase import PhaseEngineUnavailable
from reader.window_model import WindowDiagnosticModel, configured_window_model, _phase_evidence, _raw_digit
from test_recognition_diagnostic_api import CandidateEngine, setup_body


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def manifest(raw):
    return {"schema":1,"model_id":"synthetic-window-v9","engine_contract":"wheel-window-v1",
            "artifact":"model.onnx","size":len(raw),"sha256":digest(raw),"dtype":"float32",
            "input_shapes":INPUT_SHAPES,"output_shapes":OUTPUT_SHAPES,
            "preprocessing":"min-rgb-bilinear-unit-float-v1",
            "output_semantics":"presence-digit-phase-logits-center-offset-v1"}


def write_package(directory):
    artifact=b"synthetic-model-bytes"
    raw=json.dumps(manifest(artifact)).encode()
    (directory/"manifest.json").write_bytes(raw)
    (directory/"model.onnx").write_bytes(artifact)
    return raw,artifact


class SyntheticSession:
    def __init__(self):
        self.calls=0
        self.bad_output=None
        self.extra_center=False
        self.providers=["CPUExecutionProvider"]
        self.grid_width="dynamic_grid"
        self.input_width=384
        self.last_input=None

    def get_providers(self):
        return self.providers

    def get_inputs(self):
        return [SimpleNamespace(name="window",shape=["batch",1,96,self.input_width],type="tensor(float)")]

    def get_outputs(self):
        return [SimpleNamespace(name=name,shape=["batch",*shape[1:-1],self.grid_width],
                                type="tensor(float)") for name,shape in OUTPUT_SHAPES.items()]

    def run(self,names,inputs):
        self.calls+=1
        self.last_input=inputs["window"]
        assert self.last_input.shape==(1,1,96,384) and self.last_input.dtype==np.float32
        outputs={name:np.full((1,*shape[1:]),-20,dtype=np.float32)
                 for name,shape in OUTPUT_SHAPES.items()}
        outputs["center_offset"].fill(0)
        for center,digit,phase in ((15,7,70),(47,9,95),(79,2,20)):
            outputs["presence"][0,center]=20
            outputs["digit"][0,digit,center]=20
            outputs["phase"][0,phase,center]=20
        if self.extra_center:
            outputs["presence"][0,19]=20
        if self.bad_output=="unmatched":
            outputs["presence"][0,15]=-20
        if self.bad_output=="tied_phase":
            outputs["phase"][0,71,15]=20
        if self.bad_output=="low_phase":
            outputs["phase"][0,100,15]=20
        if self.bad_output=="unknown_digit":
            outputs["digit"][0,10,15]=21
        if self.bad_output=="tied_digit":
            outputs["digit"][0,10,15]=20
        if self.bad_output=="shape":
            outputs["phase"]=outputs["phase"][:,:,:95]
        if self.bad_output=="nan":
            outputs["phase"][0,0,0]=np.nan
        if self.bad_output=="dtype":
            outputs["phase"]=outputs["phase"].astype(np.float64)
        if self.bad_output=="offset":
            outputs["center_offset"][0,15]=.7
        return [outputs[name] for name in names]


def model(session):
    raw=b"synthetic"
    return WindowDiagnosticModel(WindowModelSpec.from_manifest(json.dumps(manifest(raw)).encode()),
                                 raw,session_factory=lambda _:session)


def three_digits():
    setup=setup_body()
    setup["digits"]=[{"id":f"digit-{i}","rect":{"x":100000+i*160000,"y":200000,
                     "width":160000,"height":400000},"exponent":2-i} for i in range(3)]
    return setup


class PackageTests(unittest.TestCase):
    def test_exact_hashes_and_local_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            raw,artifact=write_package(folder)
            spec,opened=load_package(folder,digest(raw))
            self.assertEqual(opened,artifact)
            self.assertEqual(spec.model_id,"synthetic-window-v9")
            self.assertEqual(spec.manifest_sha256,digest(raw))
            with self.assertRaises(PhaseEngineUnavailable):
                load_package(folder,"0"*64)
            (folder/"model.onnx").write_bytes(b"x"*len(artifact))
            with self.assertRaises(PhaseEngineUnavailable):
                load_package(folder,digest(raw))
            (folder/"model.onnx").write_bytes(artifact+b"x")
            with self.assertRaises(PhaseEngineUnavailable):
                load_package(folder,digest(raw))
            (folder/"model.onnx").unlink()
            with self.assertRaises(PhaseEngineUnavailable):
                load_package(folder,digest(raw))

    def test_refuse_schema_path_and_shape_errors(self):
        good=manifest(b"test")
        for changes in ({"artifact":"../model.onnx"},{"schema":True},{"model_id":"bad/path"},
                        {"size":True},{"size":64*1024*1024+1},{"sha256":"A"*64},
                        {"input_shapes":{"window":[-1,1,96,True]}},{"output_shapes":{}},
                        {"dtype":"float16"},{"url":"https://invalid.example/model"}):
            with self.subTest(changes=changes),self.assertRaises(PhaseEngineUnavailable):
                WindowModelSpec.from_manifest(json.dumps({**good,**changes}).encode())
        for raw in (b'{"schema":1,"schema":1}',b'{"schema":NaN}',b"x"*17000,b"\xff"):
            with self.assertRaises(PhaseEngineUnavailable):
                WindowModelSpec.from_manifest(raw)

    def test_missing_opt_in_does_not_open_package(self):
        with patch.dict("os.environ",{},clear=True),patch("reader.window_model.load_package") as load:
            self.assertIsNone(configured_window_model())
            load.assert_not_called()
        with patch.dict("os.environ",{MANIFEST_ENV:"incorrect"},clear=True),patch(
                "reader.window_model.load_package",side_effect=PhaseEngineUnavailable):
            self.assertIsNone(configured_window_model())


class ModelTests(unittest.TestCase):
    def test_session_validation_before_availability(self):
        for attr,value in (("providers",["OtherProvider"]),("grid_width",95),
                           ("input_width",None),("bad_output","shape"),
                           ("bad_output","dtype"),("bad_output","nan")):
            session=SyntheticSession()
            setattr(session,attr,value)
            with self.subTest(attr=attr,value=value),self.assertRaises(PhaseEngineUnavailable):
                model(session)
        session=SyntheticSession();m=model(session)
        self.assertEqual(session.calls,1) # startup contract check
        m.infer(Image.new("RGB",(80,40),(120,60,220)))
        self.assertTrue(np.allclose(session.last_input,60/255))
        session.bad_output="nan"
        with self.assertRaises(PhaseEngineUnavailable):
            m.infer(Image.new("RGB",(384,96)))

    def test_phase_unknown_and_disagreement_are_not_candidates(self):
        digit=np.full(11,-20,dtype=np.float32);digit[7]=20
        phase=np.full(101,-20,dtype=np.float32);phase[70]=20;phase[100]=20
        e=_phase_evidence(digit,phase)
        self.assertIsNone(e.candidate);self.assertAlmostEqual(e.missing_mass,.5)
        self.assertEqual(_raw_digit(digit)[0],7)
        self.assertAlmostEqual(_raw_digit(digit)[1],1.)
        digit[10]=19
        self.assertAlmostEqual(_raw_digit(digit)[1],1/(1+np.exp(-1)))
        digit[10]=20
        self.assertEqual(_raw_digit(digit),(None,None))
        digit[10]=-20
        phase[100]=-20;digit[8]=21
        e=_phase_evidence(digit,phase)
        self.assertIsNone(e.candidate)

    def test_api_status_single_full_window_inference_and_explicit_stock(self):
        with tempfile.TemporaryDirectory() as tmp:
            stock=CandidateEngine();session=SyntheticSession();m=model(session)
            app=create_app(Path(tmp)/"db.sqlite3",digit_engine=stock,window_model=m,start_scheduler=False)
            with TestClient(app,base_url="http://localhost") as client:
                self.assertEqual(client.get("/api/v1/recognition-engine").json(),{
                    "phase":{"available":True,"model_id":"synthetic-window-v9","diagnostic_only":True},
                    "stock":{"available":True,"diagnostic_only":True}})
                created=client.post("/api/v1/meters/setup",json=three_digits())
                self.assertEqual(created.status_code,201,created.text)
                config=created.json();path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"]}
                result=client.post(path+"/test-recognition",json={**body,"engine":"phase"}).json()
                self.assertEqual(result["model_id"],"synthetic-window-v9")
                self.assertIs(result["diagnostic_only"],True)
                self.assertEqual([r["candidate"] for r in result["regions"]],[7,None,2])
                self.assertEqual(result["regions"][1]["phase"]["adjacent"],[9,0])
                self.assertEqual([r["raw_candidate"] for r in result["regions"]],[7,9,2])
                self.assertTrue(all(.99 <= r["raw_confidence"] <= 1 for r in result["regions"]))
                self.assertEqual(session.calls,2) # three wheels in one inference
                self.assertEqual(stock.calls,0)
                self.assertEqual(client.get(path).json(),config)
                self.assertEqual(client.get(path.removesuffix("/configuration")).json()["mode"],"demo")
                for uncertain_phase in ("low_phase","tied_phase"):
                    session.bad_output=uncertain_phase
                    row=client.post(path+"/test-recognition",json=body).json()["regions"][0]
                    self.assertEqual(row["status"],"uncertain")
                    self.assertIsNone(row["candidate"])
                    self.assertEqual(row["raw_candidate"],7)
                    self.assertAlmostEqual(row["raw_confidence"],1.)
                for bad in ("unknown_digit","tied_digit"):
                    session.bad_output=bad
                    row=client.post(path+"/test-recognition",json=body).json()["regions"][0]
                    self.assertIsNone(row["candidate"])
                    self.assertIsNone(row["raw_candidate"])
                    self.assertIsNone(row["raw_confidence"])
                self.assertEqual(client.get(path).json(),config)
                self.assertEqual(client.get(path.removesuffix("/configuration")).json()["mode"],"demo")
                session.bad_output="unmatched"
                row=client.post(path+"/test-recognition",json=body).json()["regions"][0]
                self.assertEqual(row["reason"],"window_center_unmatched")
                self.assertIsNone(row["raw_candidate"])
                self.assertIsNone(row["raw_confidence"])
                session.bad_output=None
                session.extra_center=True
                row=client.post(path+"/test-recognition",json=body).json()["regions"][0]
                self.assertEqual(row["reason"],"window_center_ambiguous")
                self.assertIsNone(row["candidate"])
                self.assertIsNone(row["raw_candidate"])
                self.assertIsNone(row["raw_confidence"])
                session.extra_center=False;session.bad_output="offset"
                result=client.post(path+"/test-recognition",json=body).json()
                self.assertTrue(all(r["candidate"] is None for r in result["regions"]))
                self.assertTrue(all(r["raw_candidate"] is None and r["raw_confidence"] is None for r in result["regions"]))
                session.bad_output="nan"
                result=client.post(path+"/test-recognition",json=body).json()
                self.assertTrue(all(r["reason"]=="phase_engine_unavailable" for r in result["regions"]))
                self.assertTrue(all(r["raw_candidate"] is None and r["raw_confidence"] is None for r in result["regions"]))
                self.assertEqual(stock.calls,0)
                before=session.calls
                result=client.post(path+"/test-recognition",json={**body,"engine":"stock"}).json()
                self.assertIsNone(result["model_id"]);self.assertIs(result["diagnostic_only"],True)
                self.assertEqual(session.calls,before)
                self.assertEqual(stock.calls,1) # other synthetic wheels have no optical detail

    def test_invalid_full_strip_does_not_run_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            stock=CandidateEngine();session=SyntheticSession();m=model(session)
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=stock,
                                       window_model=m,start_scheduler=False),base_url="http://localhost") as client:
                config=client.post("/api/v1/meters/setup",json=setup_body()).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],
                      "engine":"phase"}
                result=client.post(path+"/test-recognition",json=body).json()
                self.assertEqual(result["regions"][0]["reason"],"window_geometry_invalid")
                self.assertIsNone(result["regions"][0]["raw_candidate"])
                self.assertIsNone(result["regions"][0]["raw_confidence"])
                self.assertIsNone(result["regions"][0]["candidate"])
                self.assertEqual(session.calls,1)
                self.assertEqual(stock.calls,0)

    def test_no_model_status_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict("os.environ",{},clear=True):
            with TestClient(create_app(Path(tmp)/"db.sqlite3",start_scheduler=False),
                            base_url="http://localhost") as client:
                self.assertEqual(client.get("/api/v1/recognition-engine").json()["phase"],
                                 {"available":False,"model_id":None,"diagnostic_only":True})
