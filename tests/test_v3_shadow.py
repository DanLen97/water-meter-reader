"""Synthetic V3 shadow checks; no private data/model package in public tests."""
import asyncio
import hashlib
import json
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.consensus import Status
from reader.digit_evidence import PendingDigitEvidence
from reader.reading_store import DiagnosticPair
from reader.scheduler_runtime import AcquisitionRuntime
from reader.v3_shadow import (canonical_crop, optical_candidates, load_package, MANIFEST,
                             MODEL_SHA, SCHEMA, input_pixels, frame_evidence,
                             configured_threshold_ppm, validate_frames)
import test_operational_provenance as fixture


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture.OperationalStoreTests('runTest')
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)

    def test_exact_canonical_input_and_frozen_optical_threshold(self):
        rng=np.random.default_rng(42)
        cell=Image.fromarray(rng.integers(0,256,(53,21,3),dtype=np.uint8))
        rgb=np.asarray(cell.resize((40,76),Image.Resampling.BILINEAR))
        expected=np.empty((96,48,3),np.uint8)
        edge=np.concatenate((rgb[:5].reshape(-1,3),rgb[-5:].reshape(-1,3),rgb[:,:4].reshape(-1,3),rgb[:,-4:].reshape(-1,3)))
        expected[:]=np.median(edge,axis=0).astype(np.uint8)
        expected[10:86,4:44]=rgb
        self.assertTrue(np.array_equal(canonical_crop(cell),expected))
        logits=np.full((8,11),-5,np.float32);logits[:,4]=10
        logits[1,:]=0;logits[2,10]=20;logits[3,:]=0;logits[3,4]=2
        values=optical_candidates(logits)
        self.assertEqual([x['reason'] for x in values[:4]],['visible_digit','tied_class','unknown_class','below_threshold'])
        self.assertEqual([x['candidate'] for x in values[:4]],[4,None,None,None])
        self.assertEqual(values[3]['raw_class'],4)
        with self.assertRaises(ValueError):optical_candidates(np.full((8,11),np.nan,np.float32))
        with self.assertRaises(ValueError):canonical_crop(cell.convert('L'))

    def test_optical_threshold_is_strictly_optional_and_does_not_change_raw_scores(self):
        logits=np.zeros((8,11),np.float32)
        logits[:,7]=1.2*np.log(10*.87/.13)
        logits[1,:]=0 # tie remains unknown at both thresholds
        logits[2,10]=20
        a=optical_candidates(logits);b=optical_candidates(logits,850000)
        self.assertEqual(MANIFEST['threshold'],.90)
        self.assertEqual(a[0]['reason'],'below_threshold');self.assertEqual(a[0]['candidate'],None)
        self.assertEqual(b[0]['reason'],'visible_digit');self.assertEqual(b[0]['candidate'],7)
        self.assertEqual(a[0]['score_ppm'],b[0]['score_ppm'])
        self.assertEqual(a[1:3],b[1:3])
        self.assertEqual(configured_threshold_ppm(None),900000)
        self.assertEqual(configured_threshold_ppm('900000'),900000)
        self.assertEqual(configured_threshold_ppm('850000'),850000)
        for malformed in ('','85','0.85','850001',' 850000','850000 ','0900000',True,850000):
            self.assertIsNone(configured_threshold_ppm(malformed))
        for malformed in (True,850000.0,'850000',850001,None):
            with self.assertRaises(ValueError):optical_candidates(logits,malformed)

    def test_invalid_threshold_disables_only_optional_worker(self):
        f=self.fixture
        runtime=AcquisitionRuntime(f.store,f.readings,capture=None,recognize=None,
                                   v3_shadow_digest='a'*64,v3_shadow_threshold_env='0.85')
        self.assertIsNone(runtime._v3_shadow_digest)
        with patch('reader.v3_shadow.load_package') as load:
            runtime._schedule_v3_shadow(None,None,[object()],0)
            load.assert_not_called()
        self.assertTrue(runtime._v3_shadow_idle.is_set())
        fence,decision,done=f.decision();self.assertTrue(f.commit(fence,decision,done))
        self.assertEqual(f.readings.last_accepted(fixture.METER).observation_id,fence.observation_id)

    def test_package_rejects_bad_manifest_and_untrusted_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);raw=json.dumps(MANIFEST).encode()
            (path/'manifest.json').write_bytes(raw);(path/'model.onnx').write_bytes(b'untrusted')
            with self.assertRaises(Exception):load_package(path,'0'*64)
            with self.assertRaises(Exception):load_package(path,hashlib.sha256(raw).hexdigest())
            raw=json.dumps({**MANIFEST,'operational':True}).encode();(path/'manifest.json').write_bytes(raw)
            with self.assertRaises(Exception):load_package(path,hashlib.sha256(raw).hexdigest())

    def evidence(self,fence,images):
        class FakeWorker:
            def infer(self,pixels,deadline):
                assert len(pixels)==8*96*48
                logits=np.zeros((8,11),np.float32);logits[:,7]=10 # disagrees with V2 on purpose
                return optical_candidates(logits)
        return [frame_evidence(PendingDigitEvidence(image.digest,fence.first_sequence+i,True,'accepted',
                    Image.open(BytesIO(image.data)).convert('RGB'),(),False),self.fixture.config,FakeWorker(),time.monotonic()+2)
                for i,image in enumerate(images)]

    def test_only_exact_already_recorded_attempt_can_get_shadow_and_cascade(self):
        f=self.fixture;fence,decision,done=f.decision();self.assertEqual(decision.status,Status.ACCEPTED)
        images=f.burst(fence);diag=DiagnosticPair(images[-1],fixture.JPEG);frames=self.evidence(fence,images)
        def append(items=frames,diagnostic=diag):return f.readings.append_v3_shadow(fence,diagnostic,items,
            completed_at_ms=done,deadline=time.monotonic()+2,allowed=lambda:True)
        self.assertFalse(append()) # no mandatory commit yet
        self.assertTrue(f.commit(fence,decision,done,images=images));before=f.readings.history_snapshot(fixture.METER)
        accepted=f.readings.last_accepted(fixture.METER);series=f.readings.reading_series(fixture.METER)
        self.assertFalse(append([{**frames[0],'sequence':0},*frames[1:]]))
        self.assertFalse(append(diagnostic=DiagnosticPair(images[0],fixture.JPEG)))
        with patch.object(f.store,"optional_write",wraps=f.store.optional_write) as writer:
            started=time.monotonic();self.assertTrue(append())
            self.assertLessEqual(writer.call_args.args[0]-started,1.05)
        self.assertFalse(append())
        after=f.readings.history_snapshot(fixture.METER);self.assertEqual(after['readings'],before['readings'])
        self.assertTrue(after['attempts'][0].pop('has_v3_shadow'));self.assertEqual(after,before)
        self.assertEqual(f.readings.last_accepted(fixture.METER),accepted)
        self.assertEqual(f.readings.reading_series(fixture.METER),series)
        data=f.readings.v3_shadow(fixture.METER,fence.observation_id)
        self.assertEqual(data['schema'],SCHEMA);self.assertEqual(data['model_sha256'],MODEL_SHA)
        self.assertEqual(data['threshold_ppm'],900000)
        self.assertEqual(data['frames'],frames)
        self.assertIsNone(f.readings.v3_shadow(fixture.SOURCE,fence.observation_id))
        with TestClient(create_app(f.store.path,start_scheduler=False),base_url='http://localhost') as client:
            route=f'/api/v1/meters/{fixture.METER}/attempts/{fence.observation_id}/v3-shadow'
            self.assertEqual(client.get(route).json(),data)
            self.assertEqual(client.get(route.replace(fixture.METER,fixture.SOURCE)).status_code,404)
            overview=client.get(f'/api/v1/meters/{fixture.METER}/reading')
            self.assertEqual(overview.status_code,200)
            snapshot=overview.json()
            self.assertTrue(snapshot['latest_attempt']['has_v3_shadow'])
            self.assertEqual(snapshot['latest_attempt'],snapshot['latest_diagnostic'])
            # Preserve a legacy row byte-for-byte, including the absent field.
            legacy=dict(data);legacy.pop('threshold_ppm');raw=json.dumps(legacy,separators=(',',':'))
            with f.store.connect() as db:db.execute('UPDATE reading_v3_shadow SET metadata=? WHERE observation_id=?',(raw,fence.observation_id))
            self.assertEqual(client.get(route).json(),legacy)
            with f.store.connect() as db:self.assertEqual(db.execute('SELECT metadata FROM reading_v3_shadow WHERE observation_id=?',(fence.observation_id,)).fetchone()[0],raw)
        with f.store.connect() as db:db.execute('DELETE FROM reading_diagnostics WHERE observation_id=?',(fence.observation_id,))
        self.assertIsNone(f.readings.v3_shadow(fixture.METER,fence.observation_id))
        self.assertEqual(f.readings.last_accepted(fixture.METER),accepted)
        self.assertFalse(append())

    def test_stored_threshold_must_match_optical_evidence(self):
        f=self.fixture;fence,decision,done=f.decision();images=f.burst(fence)
        diag=DiagnosticPair(images[-1],fixture.JPEG);frames=self.evidence(fence,images)
        frames[0]['wheels'][-1].update(score_ppm=870000,candidate=7,raw_class=7,reason='visible_digit')
        self.assertTrue(f.commit(fence,decision,done,images=images));accepted=f.readings.last_accepted(fixture.METER)
        def append(threshold):return f.readings.append_v3_shadow(fence,diag,frames,completed_at_ms=done,
            deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=threshold)
        self.assertFalse(append(900000));self.assertFalse(append(849999));self.assertFalse(append('850000'))
        self.assertTrue(append(850000))
        data=f.readings.v3_shadow(fixture.METER,fence.observation_id)
        self.assertEqual(data['threshold_ppm'],850000);self.assertEqual(data['frames'],frames)
        self.assertEqual(f.readings.last_accepted(fixture.METER),accepted)
        with TestClient(create_app(f.store.path,start_scheduler=False),base_url='http://localhost') as client:
            route=f'/api/v1/meters/{fixture.METER}/attempts/{fence.observation_id}/v3-shadow'
            self.assertEqual(client.get(route).json(),data)
            self.assertEqual(client.get(route.replace(fixture.METER,fixture.SOURCE)).status_code,404)

    def test_v16_to_v17_has_no_backfilled_shadow(self):
        f=self.fixture;fence,decision,done=f.decision();self.assertTrue(f.commit(fence,decision,done))
        before=f.readings.history_snapshot(fixture.METER)
        with f.store.connect() as db:
            db.execute('DROP TABLE reading_v3_shadow');db.execute('PRAGMA user_version=16')
        f.store.initialize();self.assertEqual(before,f.readings.history_snapshot(fixture.METER))
        self.assertIsNone(f.readings.v3_shadow(fixture.METER,fence.observation_id))

    def test_failed_alignment_never_infers(self):
        f=self.fixture;fence,_,_=f.decision()
        class NeverWorker:
            def infer(self,*a):raise AssertionError('must not infer')
        bad=PendingDigitEvidence('a'*64,fence.first_sequence,False,'weak',None,(),False)
        self.assertEqual(frame_evidence(bad,f.config,NeverWorker(),time.monotonic()+1)['reason'],'alignment_failed')


if __name__=='__main__':unittest.main()
