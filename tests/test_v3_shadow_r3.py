"""Synthetic R3 package, target binding, quality gate and optional evidence tests."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.digit_evidence import PendingDigitEvidence
from reader.reading_store import DiagnosticPair
from reader.scheduler_runtime import AcquisitionRuntime
from reader.v3_shadow import frame_evidence,configured_model
from reader import v3_shadow_r3 as r3
import test_operational_provenance as fixture


class R3Tests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture.OperationalStoreTests('runTest');self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)

    def spec(self):
        cfg=self.fixture.config
        return r3.R3Spec('a'*64,cfg['reference']['digest'],r3.geometry_fingerprint(cfg),'b'*64,'c'*64)

    def test_strict_data_only_package_and_target(self):
        cfg=self.fixture.config
        for value in ('','R3',' r3','3',True):self.assertIsNone(configured_model(value))
        self.assertEqual(configured_model(None),'legacy');self.assertEqual(configured_model('r3'),'r3')
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);artifacts={}
            for name,size in r3.ARTIFACTS.items():
                raw=b'X'*size;(path/name).write_bytes(raw);artifacts[name]={'size':size,'sha256':hashlib.sha256(raw).hexdigest()}
            manifest={'schema':r3.PACKAGE_SCHEMA,'model_id':r3.MODEL_ID,'experimental_only':True,
                'reference_digest':cfg['reference']['digest'],'geometry_fingerprint':r3.geometry_fingerprint(cfg),
                'recipe':r3.RECIPE,'quality_threshold_ppm':970000,'artifacts':artifacts,'source_manifest_sha256':'a'*64}
            def write(m):
                raw=json.dumps(m).encode();(path/'manifest.json').write_bytes(raw);return hashlib.sha256(raw).hexdigest()
            digest=write(manifest);spec=r3.load_spec(path,digest)
            self.assertTrue(spec.matches(cfg,cfg['reference']['digest']))
            self.assertFalse(spec.matches(cfg,'0'*64))
            self.assertFalse(spec.matches({**cfg,'orientation':{'quarter_turns':1,'fine_millidegrees':0}},cfg['reference']['digest']))
            self.assertFalse(spec.matches({**cfg,'calibration_status':'needs_confirmation'},cfg['reference']['digest']))
            self.assertEqual(len(r3.load_artifacts(path,spec)),2)
            # Python files are neither required nor loaded; manifest cannot introduce paths.
            (path/'runtime.py').write_text('raise RuntimeError("never load mounted code")')
            self.assertEqual(len(r3.load_artifacts(path,spec)),2)
            for bad in ({**manifest,'experimental_only':False},{**manifest,'recipe':{**r3.RECIPE,'threshold':0.85}},
                        {**manifest,'quality_threshold_ppm':950000},{**manifest,'artifacts':{**artifacts,'runtime.py':{'size':1,'sha256':'a'*64}}}):
                with self.assertRaises(ValueError):r3.load_spec(path,write(bad))
            write(manifest)
            with self.assertRaises(Exception):r3.load_spec(path,'0'*64)
            (path/'quality_cnn.onnx').write_bytes(b'Y'*r3.ARTIFACTS['quality_cnn.onnx'])
            with self.assertRaises(Exception):r3.load_artifacts(path,spec)

    def probabilities(self):
        p=np.full((8,11),.013,np.float32);p[:,7]=.87
        known=np.full(8,.99,np.float32);known[0]=.96
        return p,known

    def test_frozen_quality_gate_remains_independent(self):
        p,known=self.probabilities()
        a=r3.optical_candidates(p,known,850000);b=r3.optical_candidates(p,known,900000)
        self.assertEqual(a[0]['reason'],'quality_rejected');self.assertIsNone(a[0]['candidate'])
        self.assertEqual(a[1]['candidate'],7);self.assertEqual(b[1]['reason'],'below_threshold')
        self.assertEqual(a[1]['score_ppm'],b[1]['score_ppm']);self.assertEqual(a[1]['quality_known_ppm'],b[1]['quality_known_ppm'])
        p[2,:]=1/11;p[3,:]=0;p[3,10]=1
        values=r3.optical_candidates(p,known,850000)
        self.assertEqual(values[2]['reason'],'tied_class');self.assertEqual(values[3]['reason'],'unknown_class')
        with self.assertRaises(ValueError):r3.optical_candidates(p,known,849999)
        with self.assertRaises(ValueError):r3.optical_candidates(p,np.full(8,np.nan,np.float32),850000)
        raw,chroma,quality=r3.tensors(np.full((8,96,48,3),128,np.uint8))
        self.assertEqual((raw.shape,chroma.shape,quality.shape),((8,1,96,48),(8,1,96,48),(8,3,96,48)))
        self.assertTrue(all(np.isfinite(v).all() for v in (raw,chroma,quality)))

    def test_bound_persisted_r3_rejects_mismatched_target_and_bad_guard(self):
        f=self.fixture;fence,decision,done=f.decision();images=f.burst(fence);diag=DiagnosticPair(images[-1],fixture.JPEG)
        spec=self.spec();p,known=self.probabilities()
        class Worker:
            def infer(self,pixels,deadline):
                assert len(pixels)==r3.RGB_BYTES;return r3.optical_candidates(p,known,850000)
        frames=[frame_evidence(PendingDigitEvidence(im.digest,fence.first_sequence+i,True,'accepted',Image.open(BytesIO(im.data)).convert('RGB'),(),False),
                    f.config,Worker(),time.monotonic()+3,pixel_builder=r3.input_pixels) for i,im in enumerate(images)]
        self.assertTrue(f.commit(fence,decision,done,images=images));accepted=f.readings.last_accepted(fixture.METER)
        def append(candidate,items=frames):return f.readings.append_v3_shadow(fence,diag,items,completed_at_ms=done,
            deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=850000,r3_spec=candidate)
        self.assertFalse(append(replace(spec,reference_digest='0'*64)))
        self.assertFalse(append(replace(spec,geometry_fingerprint='0'*64)))
        bad=json.loads(json.dumps(frames));bad[0]['wheels'][0]['quality_known_ppm']=980000
        self.assertFalse(append(spec,bad));self.assertFalse(append(None))
        self.assertTrue(append(spec));data=f.readings.v3_shadow(fixture.METER,fence.observation_id)
        self.assertEqual(data['schema'],r3.EVIDENCE_SCHEMA);self.assertEqual(data['recipe_id'],r3.RECIPE_ID)
        self.assertEqual(data['quality_threshold_ppm'],970000);self.assertEqual(data['threshold_ppm'],850000)
        self.assertEqual(data['frames'],frames);self.assertEqual(f.readings.last_accepted(fixture.METER),accepted)
        with TestClient(create_app(f.store.path,start_scheduler=False),base_url='http://localhost') as client:
            route=f'/api/v1/meters/{fixture.METER}/attempts/{fence.observation_id}/v3-shadow'
            self.assertEqual(client.get(route).json(),data)
            self.assertEqual(client.get(route.replace(fixture.METER,fixture.SOURCE)).status_code,404)

    def test_mismatching_target_never_loads_onnx_or_changes_v2(self):
        f=self.fixture;fence,decision,done=f.decision();images=f.burst(fence)
        self.assertTrue(f.commit(fence,decision,done,images=images));accepted=f.readings.last_accepted(fixture.METER)
        runtime=AcquisitionRuntime(f.store,f.readings,capture=None,recognize=None,v3_shadow_digest='a'*64,
            v3_shadow_threshold_env='850000',v3_shadow_model_env='r3')
        prepared=SimpleNamespace(config=f.config,fence=fence)
        with patch.object(r3,'load_spec',return_value=replace(self.spec(),geometry_fingerprint='0'*64)),patch.object(r3,'load_artifacts') as artifact:
            runtime._schedule_v3_shadow(prepared,DiagnosticPair(images[-1],fixture.JPEG),[object()],done)
            self.assertTrue(runtime._v3_shadow_idle.wait(3));artifact.assert_not_called()
        self.assertEqual(f.readings.last_accepted(fixture.METER),accepted)
        self.assertIsNone(f.readings.v3_shadow(fixture.METER,fence.observation_id))
        runtime.stop_v3_shadow()


if __name__=='__main__':unittest.main()
