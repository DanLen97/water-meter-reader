"""Synthetic tests for the conservative, optional training-image comparator."""
from dataclasses import replace
from io import BytesIO
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
from reader.digit_evidence import PendingDigitEvidence
from reader.images import verify_jpeg
from reader.learning_store import (LearningStore, VISUAL_SIGNATURE_BYTES, visually_near_duplicate,
                                   learning_visual_signature, geometry_snapshot, parse_geometry)
import test_operational_provenance as fixture
METER=fixture.METER


class LearningVisualTests(unittest.TestCase):
    def setUp(self):
        # This suite exercises the independent optional storage seam, not cron.
        sampling=patch('reader.learning_store.LearningStore._available_slot',new=staticmethod(lambda cron,zone,watermark,start,**kwargs:max(start,0 if watermark is None else watermark+1)))
        sampling.start();self.addCleanup(sampling.stop)
        self.fixture=fixture.OperationalStoreTests('runTest');self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.learning=LearningStore(self.fixture.store)
        self.token=self.learning.configure(METER,0,True)['revision']
        self.serial=0

    def recorded(self, *, change=0, light=0, aligned=True, miss=True):
        f=self.fixture;fence,decision,done=f.decision(miss=miss)
        image=Image.new('RGB',(384,96),(200+light,200+light,200+light));draw=ImageDraw.Draw(image)
        for i in range(8):
            x=25+i*43
            draw.rectangle((x,30,x+9,52), fill=(40+light,40+light,40+light) if i<5 else (165+light,30+light,30+light))
        if change:draw.rectangle((25+7*43,30,25+7*43+9,30+change),fill=(200+light,200+light,200+light))
        self.serial+=1
        draw.rectangle((0,0,5,5),fill=(self.serial*13%256,15,30))
        buf=BytesIO();image.save(buf,format='JPEG',quality=96)
        orig=verify_jpeg(buf.getvalue());images=(*f.burst(fence)[:-1],orig)
        self.assertTrue(f.commit(fence,decision,done,images=images));config=f.store.get_configuration(METER)
        pending=PendingDigitEvidence(orig.digest,fence.last_sequence,aligned,'aligned' if aligned else 'weak',
                                     Image.open(BytesIO(orig.data)).convert('RGB') if aligned else None,(),False)
        return fence,config,orig,done,pending

    def append(self,record):
        fence,config,orig,done,pending=record
        return self.learning.collect(fence,config,self.token,orig,sequence=fence.last_sequence,
             captured_at_ms=done-500,clock_verified=True,completed_at_ms=done,
             deadline=time.monotonic()+3,pending=pending)

    def test_exact_and_small_noise_match_but_one_wheel_and_light_do_not(self):
        a=np.full((8,32,16,3),170,np.uint8);b=a.copy();b[:,:,:,1]+=2
        self.assertTrue(visually_near_duplicate(a.tobytes(),b.tobytes()))
        b=a.copy();b[7,10:14,4:8,0]=110
        self.assertFalse(visually_near_duplicate(a.tobytes(),b.tobytes()))
        # Even a tiny localized transition cannot be hidden by seven stable wheels.
        b=a.copy();b[7,0:4,0:4,:]-=12
        self.assertFalse(visually_near_duplicate(a.tobytes(),b.tobytes()))
        b=a.copy();b+=10
        self.assertFalse(visually_near_duplicate(a.tobytes(),b.tobytes()))
        self.assertFalse(visually_near_duplicate(a.tobytes(),None))
        self.assertFalse(visually_near_duplicate(a.tobytes()[:-1],a.tobytes()[:-1]))

    def test_mean_tolerance_boundary_keeps_local_and_pixel_guards(self):
        base=np.full((8,32,16,3),170,np.uint8)
        near=base+3
        near[:,::2,::2,:]+=1  # exactly 3.25 per roller/channel
        self.assertTrue(visually_near_duplicate(base.tobytes(),near.tobytes()))
        near[7,0,1,1]+=1  # a single channel of one roller exceeds 3.25
        self.assertFalse(visually_near_duplicate(base.tobytes(),near.tobytes()))
        local=base.copy();local[7,:4,:4,0]+=9
        self.assertFalse(visually_near_duplicate(base.tobytes(),local.tobytes()))
        pixel=base.copy();pixel[7,0,0,0]+=36
        self.assertFalse(visually_near_duplicate(base.tobytes(),pixel.tobytes()))

    def test_same_wheels_new_jpeg_collapses_review_queue_not_measurement_history(self):
        first=self.recorded();self.assertTrue(self.append(first));second=self.recorded()
        self.assertNotEqual(first[2].digest,second[2].digest)
        self.assertFalse(self.append(second))
        self.assertEqual(self.learning.snapshot(METER)['pending_count'],1)
        # Last roller moves; this is a genuinely new image even when OCR still fails.
        third=self.recorded(change=7);self.assertTrue(self.append(third))
        self.assertTrue(self.append(self.recorded(change=7,light=12)))
        self.assertEqual(self.learning.snapshot(METER)['pending_count'],3)
        self.assertTrue(self.append(self.recorded(aligned=False)))
        self.assertEqual(self.learning.snapshot(METER)['pending_count'],4)
        with self.fixture.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM reading_attempts WHERE meter_id=?',(METER,)).fetchone()[0],5)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples WHERE visual_signature_v1 IS NOT NULL').fetchone()[0],3)
        dto=self.learning.snapshot(METER)['examples']
        self.assertTrue(all('visual_signature_v1' not in e and e['label_m3'] is None for e in dto))

    def test_exact_binding_and_no_transfer_of_labels(self):
        first=self.recorded();self.assertTrue(self.append(first))
        f,config,orig,done,pending=first
        doc=parse_geometry(geometry_snapshot(config))
        signature=learning_visual_signature(doc,config,f,pending,orig,f.last_sequence)
        self.assertEqual(len(signature),VISUAL_SIGNATURE_BYTES)
        self.assertIsNone(learning_visual_signature(doc,config,f,replace(pending,capture_digest='0'*64),orig,f.last_sequence))
        self.assertIsNone(learning_visual_signature(doc,config,f,replace(pending,sequence=f.last_sequence-1),orig,f.last_sequence))
        e=self.learning.snapshot(METER)['examples'][0]
        self.learning.label(METER,e['id'],e['revision'],'confirmed','1.235')
        # Same pixels still suppressed after confirmation, but no label synthesis.
        self.assertFalse(self.append(self.recorded()))
        self.assertTrue(self.append(self.recorded(change=7)))
        snapshot=self.learning.snapshot(METER)
        self.assertEqual(snapshot['pending_count'],1)
        self.assertEqual(self.learning.image(METER,e['id']),first[2])

    def test_comparator_failure_and_different_outcome_keep_samples(self):
        self.assertTrue(self.append(self.recorded()))
        # Same pixels, different mandatory outcome, retains a normal image.
        self.assertTrue(self.append(self.recorded(miss=False)))
        with patch('reader.learning_store.visually_near_duplicate',side_effect=RuntimeError('synthetic unavailable')):
            self.assertTrue(self.append(self.recorded()))
        snapshot=self.learning.snapshot(METER)
        self.assertEqual(snapshot['pending_count'],3)
        self.assertEqual({e['attempt_status'] for e in snapshot['examples']},{'accepted','rejected'})

    def test_signature_limit_does_not_stop_normal_collection(self):
        with patch('reader.learning_store.MAX_VISUAL_SIGNATURES',1):
            self.assertTrue(self.append(self.recorded()))
            self.assertTrue(self.append(self.recorded(change=10)))
        with self.fixture.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples WHERE visual_signature_v1 IS NOT NULL').fetchone()[0],1)
        self.assertEqual(self.learning.snapshot(METER)['pending_count'],2)

    def test_v17_upgrade_preserves_existing_images_and_labels_without_backfill(self):
        record=self.recorded(aligned=False);self.assertTrue(self.append(record))
        e=self.learning.snapshot(METER)['examples'][0]
        self.learning.label(METER,e['id'],e['revision'],'confirmed','1.235')
        before=self.learning.snapshot(METER)
        with self.fixture.store.connect() as db:
            db.execute('DROP INDEX learning_visual_v1')
            db.execute('ALTER TABLE learning_examples DROP COLUMN visual_signature_v1')
            db.execute('PRAGMA user_version=17')
        self.fixture.store.initialize()
        self.assertEqual(self.learning.snapshot(METER),before)
        self.assertEqual(self.learning.image(METER,e['id']),record[2])
        with self.fixture.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],23)
            self.assertIsNone(db.execute('SELECT visual_signature_v1 FROM learning_examples').fetchone()[0])
