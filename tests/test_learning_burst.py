"""Synthetic grouped storage and retained shadow race tests."""
from dataclasses import replace
import json
import time
from io import BytesIO
from PIL import Image,ImageDraw
from reader.images import verify_jpeg
from reader.digit_evidence import PendingDigitEvidence
import unittest
from unittest.mock import patch

from reader.learning_store import LearningStore,create_learning_tables,migrate_learning_visual_signature
from reader.learning_burst import parse_burst,parse_burst_shadow
from reader.scheduler_runtime import ClockSample,_Observation
from reader.reading_store import DiagnosticPair,ReadingStore,Retention
from reader.v3_shadow_r3 import R3Spec,geometry_fingerprint,optical_candidates
from reader.operational_identity import V2_OPERATIONAL_POLICY
import numpy as np
import test_operational_provenance as fixture
from test_reading_store import POLICY


class BurstStoreTests(unittest.TestCase):
    def setUp(self):
        # This suite exercises the independent optional storage seam, not cron.
        sampling=patch('reader.learning_store.LearningStore._available_slot',new=staticmethod(lambda cron,zone,watermark,start,**kwargs:max(start,0 if watermark is None else watermark+1)))
        sampling.start();self.addCleanup(sampling.stop)
        f=fixture.OperationalStoreTests('runTest');f.setUp();self.addCleanup(f.doCleanups)
        self.f=f;self.serial=0;self.learning=LearningStore(f.store);self.token=self.learning.configure(fixture.METER,0,True)['revision']

    def recorded(self,**kwargs):
        f=self.f;fence,decision,done=f.decision(**kwargs);images=f.burst(fence)
        self.assertTrue(f.commit(fence,decision,done,images=images));config=f.store.get_configuration(fixture.METER)
        observations=tuple(_Observation(image,ClockSample(done-(len(images)-i)*1000,100+i,True),fence.first_sequence+i) for i,image in enumerate(images))
        return fence,config,decision,done,images,observations

    def collect(self,row,token=None,pending=()):
        fence,config,decision,done,images,observations=row
        policy=replace(POLICY,frame_count=fence.last_sequence-fence.first_sequence+1,adapter_policy_id=V2_OPERATIONAL_POLICY.policy_id)
        return self.learning.collect_burst(fence,config,self.token if token is None else token,observations,
                started=ClockSample(observations[0].sample.utc_ms-1,99.999,True),completed=ClockSample(done,100+len(images),True),
                policy=policy,clock_qualified=True if decision is not None else None,deadline=time.monotonic()+3,pending=pending)

    def shadow(self,row):
        fence,config,_,done,images,_=row
        spec=R3Spec('a'*64,config['reference']['digest'],geometry_fingerprint(config),'b'*64,'c'*64)
        raw=np.full((8,11),.013,np.float32);raw[:,7]=.87;known=np.full(8,.99,np.float32);known[7]=.96
        wheels=[{'exponent':r['exponent'],**v} for r,v in zip(config['digits'],optical_candidates(raw,known,850000))]
        frames=[{'sequence':fence.first_sequence+i,'capture_digest':im.digest,'reason':'incomplete','wheels':wheels} for i,im in enumerate(images)]
        return self.f.readings.append_v3_shadow(fence,DiagnosticPair(images[-1],fixture.JPEG),frames,completed_at_ms=done,
            deadline=time.monotonic()+3,allowed=lambda:True,threshold_ppm=850000,r3_spec=spec)

    def test_r3_is_pinned_in_both_commit_orders_and_survives_pruning(self):
        f=self.f
        first=self.recorded();self.assertTrue(self.shadow(first));self.assertTrue(self.collect(first))
        second=self.recorded();self.assertTrue(self.collect(second));self.assertTrue(self.shadow(second))
        for item in (first,second):
            with f.store.connect() as db:
                row=db.execute('SELECT metadata,shadow_metadata FROM learning_bursts WHERE observation_id=?',(item[0].observation_id,)).fetchone()
                self.assertIsNotNone(row['shadow_metadata']);doc=parse_burst(row['metadata'])
                self.assertEqual(doc['frames'][0]['capture_digest'],item[4][0].digest)
                self.assertEqual(json.loads(row['shadow_metadata']),f.readings.v3_shadow(fixture.METER,item[0].observation_id))
        ReadingStore(f.store,Retention(diagnostic_count=0)).apply_retention()
        for item in (first,second):self.assertIsNone(f.readings.v3_shadow(fixture.METER,item[0].observation_id))
        with f.store.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM learning_bursts WHERE shadow_metadata IS NOT NULL').fetchone()[0],2)
        # Single-frame deletion does not erase the group's immutable replay
        # capture identities. All explicit photos deleted removes all metadata.
        ex=self.learning.snapshot(fixture.METER)['examples'];self.assertTrue(self.learning.delete(fixture.METER,ex[0]['id'],0))
        with f.store.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM learning_bursts').fetchone()[0],2)
        ex=self.learning.snapshot(fixture.METER)['examples']
        self.learning.delete_all(fixture.METER,[{'id':x['id'],'expected_revision':x['revision']} for x in ex])
        with f.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM learning_bursts').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples').fetchone()[0],0)

    def test_insufficient_budget_and_stale_opt_in_leave_no_partial_group(self):
        row=self.recorded();count=len(row[4]);accepted=self.f.readings.last_accepted(fixture.METER)
        with patch('reader.learning_store.MAX_METER_COUNT',count-1):self.assertFalse(self.collect(row))
        with patch('reader.learning_store.MAX_TOTAL_BYTES',sum(len(x.data) for x in row[4])-1):self.assertFalse(self.collect(row))
        self.learning.configure(fixture.METER,self.token,False)
        self.assertFalse(self.collect(row))
        with self.f.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM learning_bursts').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples').fetchone()[0],0)
        self.assertEqual(self.f.readings.last_accepted(fixture.METER),accepted)

    def test_backward_and_flow_rejections_keep_actual_prior_and_limits_not_a_replay_proof(self):
        from reader.consensus import Reason
        first=self.recorded(raw=1_000_000);self.assertEqual(first[2].reason,Reason.BACKWARD);self.assertTrue(self.collect(first))
        second=self.recorded(raw=999_999_999);self.assertEqual(second[2].reason,Reason.FLOW);self.assertTrue(self.collect(second))
        for item,reason in ((first,Reason.BACKWARD),(second,Reason.FLOW)):
            with self.f.store.connect() as db:
                parent=parse_burst(db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(item[0].observation_id,)).fetchone()[0])
                self.assertEqual(parent['attempt_reason'],reason.value);self.assertEqual(parent['prior']['confirmed']['raw_ml'],'1234000')
                self.assertEqual(parent['policy']['max_ml_per_hour'],str(POLICY.max_ml_per_hour));self.assertFalse(parent['replay_complete'])
        self.assertIsNone(self.f.readings.last_accepted(fixture.METER))

    def test_malformed_clock_qualification_policy_and_watermark_are_rejected(self):
        from reader.learning_store import canonical
        row=self.recorded();self.assertTrue(self.collect(row))
        with self.f.store.connect() as db:doc=parse_burst(db.execute('SELECT metadata FROM learning_bursts').fetchone()[0])
        self.assertIsNotNone(doc)
        variants=[]
        for change in ('verified','utc','monotonic','drift','watermark','policy'):
            bad=json.loads(json.dumps(doc))
            if change=='verified':bad['frames'][0]['clock']['verified']=False
            if change=='utc':bad['frames'][0]['clock']['utc_ms']=bad['started']['utc_ms']-1
            if change=='monotonic':bad['frames'][0]['clock']['monotonic_ms']=bad['started']['monotonic_ms']-1
            if change=='drift':bad['completed']['utc_ms']+=1000
            if change=='watermark':bad['prior']['watermark']={'sequence':'0','observed_at_ms':1}
            if change=='policy':bad['policy']['adapter_policy_id']=None
            self.assertIsNone(parse_burst(canonical(bad)),change)
        bad=json.loads(json.dumps(doc));bad['clock_qualified']=False;bad['frames'][0]['clock']['utc_ms']-=2000
        self.assertIsNotNone(parse_burst(canonical(bad))) # real failed clock evidence is not rewritten

    def visual_record(self,*,first_change=False,actual=None,failed=False):
        f=self.f;fence,decision,done=f.decision(miss=True);config=f.store.get_configuration(fixture.METER)
        n=fence.last_sequence-fence.first_sequence+1 if actual is None else actual
        images=[];pending=[]
        for i in range(n):
            self.serial+=1
            image=Image.new('RGB',(384,96),(200,200,200));draw=ImageDraw.Draw(image)
            for j in range(8):
                x=25+j*43;draw.rectangle((x,30,x+9,52),fill=(40,40,40))
            if first_change and i==0:draw.rectangle((25,30,34,52),fill=(200,200,200))
            # Different exact JPEGs but same roller pixels; outside all ROIs.
            draw.rectangle((0,0,5,5),fill=(self.serial*13%256,15,30))
            out=BytesIO();image.save(out,format='JPEG',quality=96);original=verify_jpeg(out.getvalue());images.append(original)
            pending.append(PendingDigitEvidence(original.digest,fence.first_sequence+i,True,'aligned',Image.open(BytesIO(original.data)).convert('RGB'),(),False))
        images=tuple(images)
        if failed:
            decision=None
            self.assertTrue(f.readings.record(fence,None,failed_reason='evaluation_timeout',completed_at_ms=done,
                diagnostic=DiagnosticPair(images[-1],fixture.JPEG),lease_check=lambda:True))
        else:self.assertTrue(f.commit(fence,decision,done,images=images))
        observations=tuple(_Observation(im,ClockSample(done-(len(images)-i)*1000,100+i,True),fence.first_sequence+i) for i,im in enumerate(images))
        return (fence,config,decision,done,images,observations),tuple(pending)

    def test_visual_dedup_requires_all_ordered_capture_positions(self):
        first,pending=self.visual_record();self.assertTrue(self.collect(first,pending=pending))
        near,near_pending=self.visual_record();self.assertFalse(self.collect(near,pending=near_pending))
        changed,changed_pending=self.visual_record(first_change=True)
        self.assertTrue(self.collect(changed,pending=changed_pending)) # last image looks unchanged
        missing,missing_pending=self.visual_record();self.assertTrue(self.collect(missing,pending=missing_pending[:-1]))
        with self.f.store.connect() as db:
            rows=db.execute('SELECT observation_id,count(visual_signature_v1) FROM learning_examples GROUP BY observation_id').fetchall()
            self.assertEqual({r[0]:r[1] for r in rows},{first[0].observation_id:len(first[4]),changed[0].observation_id:len(changed[4]),missing[0].observation_id:0})

    def test_visual_group_count_and_signature_cap_keep_complete_or_partial_set(self):
        partial,p=self.visual_record(actual=2,failed=True);self.assertTrue(self.collect(partial,pending=p))
        full,q=self.visual_record(failed=True);self.assertTrue(self.collect(full,pending=q))
        with patch('reader.learning_store.MAX_VISUAL_SIGNATURES',0):
            changed,r=self.visual_record(first_change=True,failed=True);self.assertTrue(self.collect(changed,pending=r))
        with self.f.store.connect() as db:
            scores={r[0]:r[1] for r in db.execute('SELECT observation_id,count(visual_signature_v1) FROM learning_examples GROUP BY observation_id')}
            self.assertEqual(scores[partial[0].observation_id],2);self.assertEqual(scores[full[0].observation_id],len(full[4]));self.assertEqual(scores[changed[0].observation_id],0)

    def test_v18_rebuild_preserves_human_legacy_labels_and_no_fake_burst(self):
        f=self.f;fence,config,_,done,images,_=self.recorded()
        self.assertTrue(self.learning.collect(fence,config,self.token,images[-1],sequence=fence.last_sequence,
            captured_at_ms=done-500,clock_verified=True,completed_at_ms=done,deadline=time.monotonic()+3))
        eid=self.learning.snapshot(fixture.METER)['examples'][0]['id'];self.learning.label(fixture.METER,eid,0,'confirmed','1.235')
        before=self.learning.snapshot(fixture.METER)
        with f.store.connect() as db:
            saved=dict(db.execute('SELECT * FROM learning_examples').fetchone())
            db.execute('DROP TABLE learning_examples');db.execute('DROP TABLE learning_bursts')
            create_learning_tables(db);migrate_learning_visual_signature(db)
            keys=[k for k in saved if k not in ('burst_index','burst_expected_count','burst_actual_count','raw_metadata')]
            db.execute(f'INSERT INTO learning_examples({",".join(keys)}) VALUES({",".join("?" for _ in keys)})',tuple(saved[k] for k in keys))
            db.execute('PRAGMA user_version=18')
        f.store.initialize();self.assertEqual(self.learning.snapshot(fixture.METER),before)
        self.assertEqual(self.learning.image(fixture.METER,eid),images[-1])
        with f.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],23)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_bursts').fetchone()[0],0)
            self.assertIsNone(db.execute('SELECT burst_index FROM learning_examples').fetchone()[0])


if __name__=='__main__':unittest.main()
