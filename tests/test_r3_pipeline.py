"""Synthetic exact-input R3 diagnostic image pipeline (no camera/model calls)."""
import copy
import hashlib
import time
import unittest
import numpy as np
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.digit_evidence import capture_aligned_sheet
from reader.r3_pipeline import PipelineInput,build_pipeline,valid_metadata,verified_montage,STAGES,WIDTH,HEIGHT,MAX_BYTES
from reader.vision import oriented_image
from reader.v3_shadow_r3 import input_pixels,tensors
from reader.reading_store import ReadingStore,Retention
import test_r3_primary as fixture_module
from test_r3_primary import METER,JPEG


class R3PipelineTests(unittest.TestCase):
    def setUp(self):
        fixture=fixture_module.R3PrimaryTests();fixture.setUp();self.addCleanup(fixture.doCleanups);self.fixture=fixture
        self.aligned=oriented_image(JPEG,fixture.cfg['orientation'])
        self.rgb=input_pixels(self.aligned,fixture.cfg)
        self.sheet=capture_aligned_sheet(self.aligned,fixture.cfg,time.monotonic()+3)

    def _render(self,index=0,sequence=1,original=JPEG,aligned=True):
        # Synthetic frame uses an explicit identity transform; never label a
        # separate reference image as this capture's oriented/aligned pixels.
        oriented=oriented_image(original,self.fixture.cfg['orientation'])
        rgb=input_pixels(oriented,self.fixture.cfg) if aligned else None
        sheet=capture_aligned_sheet(oriented,self.fixture.cfg,time.monotonic()+3) if aligned else None
        pending=PipelineInput(index,sequence,original,oriented,oriented if aligned else None,rgb)
        result=build_pipeline(pending,sheet,time.monotonic()+3)
        self.assertIsNotNone(result);return result

    def test_exact_canonical_and_preprocessing_fingerprints_and_slots(self):
        m,im=self._render();self.assertTrue(valid_metadata(m));self.assertEqual((im.width,im.height),(WIDTH,HEIGHT))
        self.assertLessEqual(len(im.data),MAX_BYTES);self.assertEqual(verified_montage(im.data,m),im)
        stages={s['stage']:s for s in m['stages']};self.assertEqual(list(stages),list(STAGES))
        self.assertEqual(stages['original']['source_sha256'],JPEG.digest)
        self.assertEqual(stages['aligned_regions']['source_sha256'],self.sheet.digest)
        self.assertEqual(stages['oriented']['source_sha256'],hashlib.sha256(self.aligned.tobytes()).hexdigest())
        self.assertEqual(stages['canonical_rgb']['source_sha256'],hashlib.sha256(self.rgb).hexdigest())
        raw,chroma,quality=tensors(np.frombuffer(self.rgb,dtype=np.uint8).reshape(8,96,48,3))
        for name,value in (('raw_min',raw),('chroma_soft',chroma),('quality_channels',quality)):
            self.assertEqual(stages[name]['source_sha256'],hashlib.sha256(value.astype('<f4').tobytes()).hexdigest())
        for field,value in (('rect',[0,0,1,1]),('source_shape',[1,1]),('source_sha256','bad')):
            bad=copy.deepcopy(m);bad['stages'][-1][field]=value;self.assertFalse(valid_metadata(bad))
        bad=copy.deepcopy(m);bad['image_sha256']='a'*64;self.assertIsNone(verified_montage(im.data,bad))

    def test_failed_alignment_stops_before_crop_preprocessing_and_scores(self):
        m,image=self._render(aligned=False)
        self.assertEqual([s['stage'] for s in m['stages']],['original','oriented'])
        self.assertIsNotNone(verified_montage(image.data,m))

    def test_store_api_exact_frame_and_retention_no_historical_backfill(self):
        fixture=self.fixture;f,b,t,d=fixture.prepared(100000);self.assertTrue(fixture.commit(f,b,t,d)[0])
        frames=[x['optical'] for x in b['frames']];reads=fixture.readings
        self.assertTrue(reads.append_v3_shadow(f,d,frames,completed_at_ms=t.utc_ms,deadline=time.monotonic()+2,
            allowed=lambda:True,threshold_ppm=850000,r3_spec=fixture.spec,profile='target-6-7-70'))
        # The exact final original is from this capture, not today's reference.
        m,im=self._render(1,frames[1]['sequence'],d.original)
        bad=copy.deepcopy(m);bad['sequence']+=1
        def insert(store,metadata=m,image=im):return store.append_r3_pipeline(f,d,((metadata,image),),completed_at_ms=t.utc_ms,deadline=time.monotonic()+2)
        self.assertFalse(insert(reads,bad));self.assertFalse(insert(ReadingStore(fixture.store,Retention(diagnostic_total_bytes=1),operational_identity=fixture.identity,r3_spec=fixture.spec)))
        self.assertTrue(insert(reads));self.assertFalse(insert(reads))
        shadow=reads.v3_shadow(METER,f.observation_id);self.assertEqual(shadow['pipeline_artifacts'],[m])
        self.assertEqual(reads.r3_pipeline_image(METER,f.observation_id,1),im)
        self.assertIsNone(reads.r3_pipeline_image(METER,f.observation_id,0))
        other='cccccccc-cccc-4ccc-8ccc-cccccccccccc'
        self.assertIsNone(reads.r3_pipeline_image(other,f.observation_id,1))
        fixture.settings.patch(fixture.settings.public()['revision'],{'enabled':False})
        with TestClient(create_app(fixture.store.path,start_scheduler=False),base_url='http://localhost') as client:
            url=f'/api/v1/meters/{METER}/attempts/{f.observation_id}/v3-shadow'
            self.assertEqual(client.get(url).json()['pipeline_artifacts'],[m]);res=client.get(url+'/1/pipeline')
            self.assertEqual(res.status_code,200);self.assertEqual(res.content,im.data);self.assertEqual(res.headers['etag'],'"'+im.digest+'"')
            self.assertEqual(client.get(url+'/0/pipeline').status_code,404)
            self.assertEqual(client.get(url.replace(METER,other)+'/1/pipeline').status_code,404)
        # Upgrading from a copy of v22 leaves existing shadow/crop data intact,
        # and cannot synthesize the missing historical pipeline stages.
        with fixture.store.connect() as db:
            db.execute('DROP TABLE reading_r3_pipeline');db.execute('PRAGMA user_version=22')
        fixture.store.initialize();self.assertNotIn('pipeline_artifacts',reads.v3_shadow(METER,f.observation_id))
        self.assertTrue(insert(reads));ReadingStore(fixture.store,Retention(diagnostic_total_bytes=1)).apply_retention()
        self.assertIsNone(reads.v3_shadow(METER,f.observation_id));self.assertEqual(reads.history_snapshot(METER)['attempts'][0]['status'],'provisional')
