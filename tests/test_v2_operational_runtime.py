"""Synthetic exact-V2 runtime seam, including commit revocation; no actual weights/camera."""
import io
import asyncio
import threading
from pathlib import Path
import tempfile
import time
import unittest
from contextlib import nullcontext
from dataclasses import dataclass,replace
from unittest.mock import patch

import numpy as np
from PIL import ImageDraw
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.consensus import Reason,Status
from reader.host_clock import HostClockSampler
from reader.images import verify_jpeg
from reader.model_package import OUTPUT_SHAPES,WindowModelSpec
from reader.operational_identity import V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY
from reader.reading_store import AttemptFence,ReadingStore
from reader.scheduler_runtime import AcquisitionRuntime,WindowOperationalVision
from reader.scheduler import SchedulerLimits
from reader.store import Store
from reader.window_model import WindowDiagnosticModel
from test_alignment import frame
from test_scheduler_runtime import VirtualUtcClock
from test_v2_optical_gate import DIGITS as BASE_DIGITS,METER,SOURCE,OP
from test_window_model import SyntheticSession,digest,manifest
import json

DIGITS=[{**r,"rect":{**r["rect"],"y":420000,"height":140000}} for r in BASE_DIGITS]


def synthetic(n):
    im=frame();d=ImageDraw.Draw(im)
    d.rectangle((76,201,557,268),fill=(160+n,170,180))
    for i in range(8):d.text((80+i*60,222),str(i),fill="black")
    out=io.BytesIO();im.save(out,"JPEG",quality=95)
    return verify_jpeg(out.getvalue())


class EightDigitSession(SyntheticSession):
    def __init__(self,*,disagree=False,transition=False,low=False,unknown=False,missing=False,ambiguous=False,weak_place=7,missing_call=3,missing_place=7,disagree_place=7,roller_faults=()):
        super().__init__();self.disagree,self.transition,self.low=disagree,transition,low
        self.unknown,self.missing,self.ambiguous=unknown,missing,ambiguous
        self.roller_faults=roller_faults;self.weak_place=weak_place;self.missing_call=missing_call;self.missing_place=missing_place;self.disagree_place=disagree_place
    def run(self,names,inputs):
        self.calls+=1
        outputs={name:np.full((1,*shape[1:]),-20,dtype=np.float32) for name,shape in OUTPUT_SHAPES.items()}
        outputs['center_offset'].fill(0)
        for i,center in enumerate((5,17,29,41,54,66,78,90)):
            digit=2 if self.disagree and self.calls==3 and i==self.disagree_place else 0 if i<7 else 1
            outputs['presence'][0,center]=20
            outputs['digit'][0,digit,center]=20
            if self.low and self.calls==3 and i==self.weak_place:
                outputs['digit'][0,digit,center]=1
                outputs['digit'][0,2,center]=0
            if self.calls==3 and i==7:
                if self.unknown:
                    outputs['digit'][0,digit,center]=-20
                    outputs['digit'][0,10,center]=20
                if self.ambiguous:outputs['presence'][0,center+2]=20
            if self.missing and self.calls==self.missing_call and i==self.missing_place:outputs['presence'][0,center]=-20
            for call,place,fault in self.roller_faults:
                if self.calls!=call or i!=place:continue
                if fault=="absent":outputs['presence'][0,center]=-20
                elif fault=="invalid":outputs['center_offset'][0,center]=.5012
                elif fault=="unknown":
                    outputs['digit'][0,digit,center]=-20;outputs['digit'][0,10,center]=20
                elif fault=="conflict":
                    outputs['digit'][0,digit,center]=0;outputs['digit'][0,3,center]=1
                elif fault in ("bootstrap_weak","bootstrap_strong"):
                    import math
                    probability=.8859 if fault=="bootstrap_weak" else .9521
                    outputs['digit'][0,digit,center]=math.log(probability/(1-probability))
                    outputs['digit'][0,3,center]=0
                elif fault=="weak":
                    outputs['digit'][0,digit,center]=1;outputs['digit'][0,3,center]=0
            # Phase head deliberately diffuse; raw class alone can be used by
            # the reviewed exact static burst policy only, not phase carry.
            if self.transition and self.calls==3 and i==7:
                outputs['phase'][0,15,center]=20
        return [outputs[name] for name in names]


@dataclass(frozen=True)
class ObservedFence(AttemptFence):
    accepted_digests: tuple[str,...] = ()


class ObservedStore(ReadingStore):
    """Record native decision+lease arguments without persisting simulated optical accuracy."""
    def __init__(self,store):
        super().__init__(store);self.records=[];self.on_commit=None;self.accepted_digests=()
    def prepare(self,*args,**kwargs):
        fence=super().prepare(*args,**kwargs)
        return ObservedFence(**{**vars(fence),"accepted_digests":self.accepted_digests})
    def record(self,fence,decision,*,lease_check,**kwargs):
        if self.on_commit:self.on_commit()
        guard=getattr(lease_check,'guard',None)
        with guard() if callable(guard) else nullcontext():
            allowed=lease_check()
            self.records.append((fence,decision,allowed,kwargs))
            if allowed and decision is not None and decision.status==Status.ACCEPTED:
                self.accepted_digests=kwargs["accepted_digests"]
            return allowed

    def append_digit_evidence(self,fence,diagnostic,accepted_digests,**kwargs):
        # Observe the separate optional seam after the simulated mandatory
        # commit; tests below then exercise the actual writer transaction.
        for saved,_,allowed,record in reversed(self.records):
            if saved.observation_id==fence.observation_id and allowed:
                record["diagnostic"]=diagnostic
                return True
        return False


class CommittingStore(ObservedStore):
    """Test-only bridge to the actual durable writer; no live camera/model."""
    def __init__(self,store):
        ReadingStore.__init__(self,store,operational_identity=V2_OPERATIONAL_POLICY)
        self.records=[];self.on_commit=None
    def prepare(self,*args,**kwargs):
        return ReadingStore.prepare(self,*args,**kwargs)
    def record(self,fence,decision,*,lease_check,**kwargs):
        allowed=ReadingStore.record(self,fence,decision,lease_check=lease_check,**kwargs)
        self.records.append((fence,decision,allowed,kwargs))
        return allowed
    def append_digit_evidence(self,fence,diagnostic,accepted_digests,**kwargs):
        return ReadingStore.append_digit_evidence(self,fence,diagnostic,accepted_digests,**kwargs)


class OperationalRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # This suite exercises the independent optional storage seam, not cron.
        sampling=patch('reader.learning_store.LearningStore._available_slot',new=staticmethod(lambda cron,zone,watermark,start,**kwargs:max(start,0 if watermark is None else watermark+1)))
        sampling.start();self.addCleanup(sampling.stop)
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'synthetic.sqlite3');self.store.initialize()
        self.store.create_source(SOURCE,'Synthetic','http://192.168.10.2/image',None,None)
        self.images=[synthetic(i) for i in range(7)]
        self.config=self.store.create_setup(METER,'Synthetic',SOURCE,0,self.images[0],
                        {'quarter_turns':0,'fine_millidegrees':0},DIGITS,[],OP)
        self.readings=ObservedStore(self.store);self.readings.initialize()
        self.clock=VirtualUtcClock();self.wall_adjust=0
        self.sampler=HostClockSampler(assume_synchronized=True,wall_ns=lambda:(self.clock.utc0+round((self.clock.monotonic-100)*1000))*1_000_000+self.wall_adjust,
                                     monotonic_ns=lambda:round(self.clock.monotonic*1_000_000_000))
        self.sampler();self.clock.advance(1);self.sampler();self.clock.advance(1);self.assertTrue(self.sampler().verified)

    async def execute(self,*,duplicate=False,untrusted_clock=False,disagree=False,transition=False,low=False,unknown=False,missing=False,ambiguous=False,revoke=False,close_model=False,frame_indexes=(1,2,3),weak_place=7,wait_optional=True,record_timeout=10,missing_call=3,missing_place=7,disagree_place=7,roller_faults=(),on_capture=None,wait_digit_only=False,failure_on=None):
        session=EightDigitSession(disagree=disagree,transition=transition,low=low,unknown=unknown,missing=missing,ambiguous=ambiguous,weak_place=weak_place,missing_call=missing_call,missing_place=missing_place,disagree_place=disagree_place,roller_faults=roller_faults)
        artifact=b'synthetic-test-no-real-weights';spec=WindowModelSpec.from_manifest(json.dumps(manifest(artifact)).encode())
        model=WindowDiagnosticModel(spec,artifact,session_factory=lambda _:session)
        with self.assertRaises(ValueError):WindowOperationalVision(model)
        calls=[]
        async def capture(source):
            self.assertEqual(source['id'],SOURCE);calls.append(source['id'])
            if on_capture is not None:on_capture(len(calls))
            if failure_on==len(calls):raise RuntimeError('synthetic capture failure')
            return self.images[1 if duplicate else frame_indexes[len(calls)-1]]
        # Only the test temporarily substitutes the verified model identity
        # capability. Production never enables the injected model/session.
        with patch('reader.scheduler_runtime.operational_model_supported',side_effect=lambda m:m is model and m.available):
            vision=WindowOperationalVision(model)
            if revoke:
                def invalidate_clock():
                    self.wall_adjust+=1_000_000_000
                    self.assertFalse(self.sampler().verified)
                self.readings.on_commit=invalidate_clock
            elif close_model:self.readings.on_commit=model.close
            runtime=AcquisitionRuntime(self.store,self.readings,capture=capture,recognize=vision,
                                       clock=self.clock,sample=self.clock.sample if untrusted_clock else self.sampler,grid_wall_ns=None,
                                       limits=SchedulerLimits(record_timeout_seconds=record_timeout))
            try:
                before=len(self.readings.records)
                await runtime.refresh();runtime.scheduler.dispatch_due();await runtime.scheduler.wait_idle()
                self.assertEqual(len(calls),failure_on if failure_on is not None else self.store.get_configuration(METER)['operation']['frames_per_attempt']);self.assertEqual(len(self.readings.records),before+1)
                if wait_optional or wait_digit_only:
                    self.assertTrue(await asyncio.to_thread(runtime._digit_detail_idle.wait,3))
                if wait_optional:
                    self.assertTrue(await asyncio.to_thread(runtime._learning_idle.wait,3))
                return self.readings.records[-1]
            finally:
                if wait_optional:
                    runtime.stop_digit_evidence();runtime.stop_learning()
                await runtime.scheduler.close();model.close()

    async def test_learning_and_digit_details_survive_overlapping_optional_writes(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store);learning.configure(METER,0,True)
        learning_inside=threading.Event()
        details_attempting=threading.Event()
        real_usage=LearningStore._usage
        real_append=CommittingStore.append_digit_evidence

        def hold_learning_transaction(db,meter):
            # Real collection has already obtained its SQLite write lock.
            if threading.current_thread().name=="wmr-learning":
                learning_inside.set()
                if not details_attempting.wait(.5):
                    raise RuntimeError("synthetic details did not approach writer")
                time.sleep(.15)
            return real_usage(db,meter)

        def append_after_learning_locked(store,*args,**kwargs):
            if not learning_inside.wait(.5):
                raise RuntimeError("synthetic learning did not obtain writer")
            details_attempting.set()
            return real_append(store,*args,**kwargs)

        with patch.object(LearningStore,"_usage",staticmethod(hold_learning_transaction)), \
             patch.object(CommittingStore,"append_digit_evidence",append_after_learning_locked):
            fence,decision,allowed,_=await self.execute()
        self.assertTrue(learning_inside.is_set() and details_attempting.is_set())
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(len(learning.snapshot(METER)["examples"]),3)
        history=self.readings.history_snapshot(METER,10)
        attempt=next(a for a in history["attempts"] if a["observation_id"]==fence.observation_id)
        self.assertTrue(attempt["has_diagnostic"])
        self.assertTrue(attempt["has_digit_evidence"],"learning transaction must not discard digit details")
        self.assertIsNotNone(self.readings.digit_evidence(METER,fence.observation_id))


    async def test_learning_actual_postcommit_native_capture_and_distinct_normal_totals(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store)
        self.assertFalse(learning.snapshot(METER)["enabled"])
        learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        examples=learning.snapshot(METER)["examples"];self.assertEqual(len(examples),3);example=examples[0]
        self.assertEqual([x['sha256'] for x in examples],[self.images[i].digest for i in (3,2,1)])
        self.assertEqual([x['burst_index'] for x in examples],[2,1,0])
        self.assertTrue(all(x['burst_expected_count']==3 and x['burst_actual_count']==3 for x in examples))
        self.assertEqual([x['capture_sequence'] for x in examples],[str(fence.first_sequence+i) for i in (2,1,0)])
        self.assertEqual(learning.image(METER,example["id"]),self.images[3])
        from reader.learning_burst import parse_burst
        with self.store.connect() as db:
            parent=parse_burst(db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(fence.observation_id,)).fetchone()[0]);self.assertIsNotNone(parent)
            self.assertTrue(parent['clock_qualified']);self.assertIsNotNone(parent['clock_session'])
            self.assertFalse(parent['replay_complete']);self.assertEqual(parent['prior']['confirmed']['raw_ml'],'0')
            self.assertEqual([x['capture_digest'] for x in parent['frames']],[self.images[i].digest for i in (1,2,3)])
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples WHERE raw_metadata IS NOT NULL').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples WHERE normal_total_ml IS NOT NULL').fetchone()[0],1)
        self.assertEqual(example["status"],"pending");self.assertIsNone(example["label_m3"])
        self.assertEqual(example["suggested_raw_m3"],"0.001")
        self.assertEqual(example["suggested_display"],"00000.001")
        self.clock.advance(5);self.sampler()
        fence,decision,allowed,_=await self.execute(frame_indexes=(4,5,6))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        # Identical confirmed cumulative total, distinct JPEGs: no repeated
        # normal sample; neither mandatory acceptance nor prior sample changed.
        self.assertEqual(learning.snapshot(METER)["examples"],examples)
        self.assertEqual(self.readings.last_accepted(METER).observation_id,fence.observation_id)

    async def test_learning_replay_keeps_duplicate_capture_sequences_without_qualification(self):
        from reader.learning_store import LearningStore
        from reader.learning_burst import parse_burst
        self.readings=CommittingStore(self.store);learning=LearningStore(self.store);learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(duplicate=True)
        self.assertTrue(allowed);self.assertEqual(decision.reason,Reason.REPLAY)
        self.assertIsNone(self.readings.last_accepted(METER))
        examples=learning.snapshot(METER)['examples'];self.assertEqual(len(examples),3)
        self.assertEqual(len({x['sha256'] for x in examples}),1);self.assertEqual(len({x['id'] for x in examples}),3)
        self.assertEqual([x['capture_sequence'] for x in examples],[str(fence.first_sequence+i) for i in (2,1,0)])
        with self.store.connect() as db:
            parent=parse_burst(db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(fence.observation_id,)).fetchone()[0])
            self.assertIsNone(parent['clock_qualified']);self.assertEqual(parent['actual_count'],3)
            self.assertEqual(len({x['capture_digest'] for x in parent['frames']}),1)
        learning.label(METER,examples[0]['id'],0,'confirmed','0.001')
        self.assertEqual(learning.snapshot(METER)['pending_count'],2)
        ids=[{'id':e['id'],'expected_revision':e['revision']} for e in learning.snapshot(METER)['examples']]
        self.assertEqual(learning.delete_all(METER,ids)['pending_count'],0)
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM learning_bursts').fetchone()[0],0)

    async def test_learning_failed_capture_records_only_actual_prefix(self):
        from reader.learning_store import LearningStore
        from reader.learning_burst import parse_burst
        self.readings=CommittingStore(self.store);learning=LearningStore(self.store);learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(failure_on=3)
        self.assertTrue(allowed);self.assertIsNone(decision)
        examples=learning.snapshot(METER)['examples'];self.assertEqual(len(examples),2)
        self.assertEqual([x['burst_index'] for x in examples],[1,0])
        self.assertTrue(all(x['burst_actual_count']==2 and x['burst_expected_count']==3 and x['attempt_status']=='failed' for x in examples))
        with self.store.connect() as db:
            parent=parse_burst(db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(fence.observation_id,)).fetchone()[0])
            self.assertEqual((parent['expected_count'],parent['actual_count']),(3,2));self.assertIsNone(parent['clock_qualified'])
            self.assertEqual([x['capture_sequence'] for x in parent['frames']],[str(fence.first_sequence+i) for i in (0,1)])
            self.assertEqual(db.execute('SELECT count(*) FROM learning_examples WHERE raw_metadata IS NOT NULL').fetchone()[0],0)
        self.assertIsNone(self.readings.last_accepted(METER))

    async def test_learning_distinguishes_clock_gate_and_conflicting_observations(self):
        from reader.learning_store import LearningStore
        from reader.learning_burst import parse_burst
        self.readings=CommittingStore(self.store);learning=LearningStore(self.store);learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(untrusted_clock=True)
        self.assertTrue(allowed);self.assertEqual(decision.reason,Reason.CLOCK_UNVERIFIED)
        with self.store.connect() as db:
            parent=parse_burst(db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(fence.observation_id,)).fetchone()[0])
            self.assertFalse(parent['clock_qualified']);self.assertIsNone(parent['clock_session'])
        self.clock.advance(5);self.sampler()
        fence,decision,allowed,_=await self.execute(frame_indexes=(4,5,6),disagree=True)
        self.assertTrue(allowed);self.assertEqual(decision.reason,Reason.BURST_DISAGREEMENT)
        with self.store.connect() as db:
            parent=parse_burst(db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(fence.observation_id,)).fetchone()[0])
            self.assertTrue(parent['clock_qualified']);self.assertEqual(parent['attempt_reason'],Reason.BURST_DISAGREEMENT.value)
        examples=[x for x in learning.snapshot(METER)['examples'] if x.get('observation_id')==fence.observation_id]
        self.assertEqual(len(examples),3);self.assertEqual([x['suggested_display'] for x in examples],['00000.001','00000.002','00000.001'])
        self.assertTrue(all(x['label_m3'] is None for x in examples));self.assertIsNone(self.readings.last_accepted(METER))

    async def test_learning_partial_display_is_exact_last_frame_and_survives_pruning(self):
        from reader.learning_store import LearningStore
        from reader.reading_store import Retention
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store)
        learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(roller_faults=((4,7,"unknown"),))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        example=learning.snapshot(METER)["examples"][0]
        self.assertEqual(example["sha256"],self.images[3].digest)
        self.assertEqual(example["suggested_display"],"00000.00?")
        self.assertIsNone(example["suggested_raw_m3"]);self.assertIsNone(example["label_m3"])
        with self.assertRaises(ValueError):
            learning.label(METER,example["id"],0,"confirmed",example["suggested_display"])
        ReadingStore(self.store,Retention(diagnostic_count=0)).apply_retention()
        self.assertEqual(learning.snapshot(METER)["examples"][0]["suggested_display"],"00000.00?")
        self.assertIsNone(self.readings.last_accepted(METER))

    async def test_learning_weak_visible_class_remains_unconfirmed_mask(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store);learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(roller_faults=((4,7,"weak"),))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        example=learning.snapshot(METER)["examples"][0]
        self.assertEqual(example["suggested_display"],"00000.001")
        self.assertIsNone(example["label_m3"]);self.assertIsNone(example["suggested_raw_m3"])

    async def test_learning_invalid_offset_does_not_fill_digit_from_other_frames(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store);learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(roller_faults=((4,2,"invalid"),))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        example=learning.snapshot(METER)["examples"][0]
        self.assertEqual(example["suggested_display"],"00?00.001")
        self.assertIsNone(example["label_m3"])

    async def test_learning_previous_unknown_does_not_mask_actual_last_visible_frame(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store);learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(unknown=True)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        self.assertEqual(learning.snapshot(METER)["examples"][0]["suggested_display"],"00000.001")

    async def test_learning_mask_strict_current_frame_identity_majority_and_assignment(self):
        from reader.learning_store import _captured_mask,geometry_snapshot,parse_geometry
        from reader.digit_evidence import PendingDigitEvidence
        from reader.window_model import WindowDiagnosticObservation
        from reader.wheel_phase import WheelPhaseEvidence
        fence=self.readings.prepare(METER,self.config["revision"],3)
        document=parse_geometry(geometry_snapshot(self.config))
        observations=tuple(WindowDiagnosticObservation(
            region["id"],region["exponent"],WheelPhaseEvidence("uncertain","window_phase_uncertain"),
            raw_candidate=i,raw_confidence=.96,center_presence=.9,center_index=i*10,
            center_count=8,raw_top_score=.96,raw_reason="visible_digit",center_offset=0.)
            for i,region in enumerate(DIGITS))
        image=self.images[3]
        pending=PendingDigitEvidence(image.digest,fence.last_sequence,True,"aligned",None,observations,True)
        def mask(value=pending):return _captured_mask(document,fence,value,image,fence.last_sequence)
        self.assertEqual(mask(),"01234.567")
        self.assertIsNone(mask(replace(pending,capture_digest=self.images[2].digest)))
        self.assertIsNone(mask(replace(pending,sequence=fence.first_sequence)))
        self.assertIsNone(mask(replace(pending,aligned=False,alignment_reason="alignment_failed")))
        def changed(i,**kwargs):
            items=list(observations);items[i]=replace(items[i],**kwargs)
            return replace(pending,observed=tuple(items))
        self.assertIsNone(mask(changed(1,exponent=12)))
        self.assertEqual(mask(changed(1,raw_confidence=.5,raw_top_score=.5)),"0?234.567")
        self.assertEqual(mask(changed(1,center_presence=.7499)),"0?234.567")
        self.assertEqual(mask(changed(1,center_offset=.501)),"0?234.567")
        self.assertEqual(mask(changed(1,center_index=0)),"??234.567")
        self.assertEqual(mask(changed(1,raw_reason="tied_class")),"0?234.567")
        self.assertEqual(mask(changed(1,evidence=WheelPhaseEvidence("unreadable","window_center_ambiguous"))),"0?234.567")

    async def test_learning_v13_migration_only_exact_retained_last_frame(self):
        from reader.learning_store import LearningStore
        import copy
        # Actual synthetic V2 outputs and the real mandatory/optional writer,
        # serialized here to avoid races between independent optional workers.
        learning=LearningStore(self.store);token=learning.configure(METER,0,True)["revision"]
        fence,decision,allowed,record=await self.execute(roller_faults=((4,7,"unknown"),))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertTrue(self.append(real,fence,record))
        self.assertTrue(learning.collect(fence,self.config,token,self.images[3],
            sequence=fence.last_sequence,captured_at_ms=record["completed_at_ms"]-500,clock_verified=True,
            completed_at_ms=record["completed_at_ms"],deadline=time.monotonic()+2))
        example=learning.snapshot(METER)["examples"][0];eid=example["id"]
        self.assertIsNone(example["suggested_display"])
        with self.store.connect() as db:
            row=db.execute("SELECT frame_index,metadata FROM reading_digit_evidence WHERE observation_id=? ORDER BY frame_index DESC LIMIT 1",(fence.observation_id,)).fetchone()
            original=json.loads(row["metadata"]);idx=row["frame_index"]
            db.execute("ALTER TABLE learning_examples DROP COLUMN suggested_display")
            db.execute("PRAGMA user_version=13")
        self.store.initialize()
        self.assertEqual(learning.snapshot(METER)["examples"][0]["suggested_display"],"00000.00?")
        self.assertEqual(learning.image(METER,eid),self.images[3])
        # Exact identity/placement failures abstain, never pick another frame.
        cases=[("frame","capture_digest","f"*64),("frame","capture_sequence",str(fence.first_sequence)),
               ("frame","alignment_reason","alignment_failed"),
               ("root","calibration_revision","c"*64),("root","acquisition_revision","d"*64),
               ("root","meter_id","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),("root","observation_id","bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
               ("digit","region_id","unassigned")]
        for scope,key,value in cases:
            doc=copy.deepcopy(original)
            target=doc["frame"] if scope=="frame" else doc["frame"]["digits"][0] if scope=="digit" else doc
            target[key]=value
            text=json.dumps(doc,sort_keys=True,separators=(",",":"))
            with self.store.connect() as db:
                db.execute("UPDATE reading_digit_evidence SET metadata=?,size_bytes=length(CAST(? AS BLOB))+coalesce(length(sheet),0) WHERE observation_id=? AND frame_index=?",(text,text,fence.observation_id,idx))
                db.execute("UPDATE learning_examples SET suggested_display=NULL WHERE id=?",(eid,))
                db.execute("PRAGMA user_version=13")
            self.store.initialize()
            self.assertIsNone(learning.snapshot(METER)["examples"][0]["suggested_display"],scope+":"+key)
        # Confirmed human label remains authoritative even if exact old
        # optical evidence can be restored.
        learning.label(METER,eid,0,"confirmed","0.002")
        text=json.dumps(original,sort_keys=True,separators=(",",":"))
        with self.store.connect() as db:
            db.execute("UPDATE reading_digit_evidence SET metadata=?,size_bytes=length(CAST(? AS BLOB))+coalesce(length(sheet),0) WHERE observation_id=? AND frame_index=?",(text,text,fence.observation_id,idx))
            db.execute("PRAGMA user_version=13")
        self.store.initialize()
        final=learning.snapshot(METER)["examples"][0]
        self.assertEqual(final["label_m3"],"0.002");self.assertEqual(final["revision"],1)
        self.assertIsNone(final["suggested_display"])

    async def test_learning_opt_in_token_prevents_mid_attempt_enable_and_aba(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        learning=LearningStore(self.store)
        def enable(index):
            if index==1:learning.configure(METER,0,True)
        fence,decision,allowed,_=await self.execute(on_capture=enable)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(learning.snapshot(METER)["examples"],[])
        self.clock.advance(5);self.sampler()
        def toggle(index):
            if index==1:
                learning.configure(METER,1,False);learning.configure(METER,2,True)
        fence,decision,allowed,_=await self.execute(frame_indexes=(4,5,6),on_capture=toggle)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(learning.snapshot(METER)["examples"],[])

    async def test_learning_slow_worker_does_not_block_next_durable_attempt(self):
        from reader.learning_store import LearningStore
        self.readings=CommittingStore(self.store)
        LearningStore(self.store).configure(METER,0,True)
        entered=threading.Event();release=threading.Event();finished=threading.Event()
        calls=[]
        def slow(*args,**kwargs):
            calls.append(1);entered.set()
            try:release.wait(5);raise RuntimeError("synthetic learning failure")
            finally:finished.set()
        try:
            with patch("reader.scheduler_runtime.LearningStore.collect_burst",side_effect=slow):
                fence,decision,allowed,_=await self.execute(wait_optional=False,wait_digit_only=True,record_timeout=1)
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
                self.assertTrue(await asyncio.to_thread(entered.wait,2))
                self.clock.advance(5);self.sampler()
                fence,decision,allowed,_=await self.execute(frame_indexes=(4,5,6),wait_optional=False,wait_digit_only=True,record_timeout=1)
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
                self.assertEqual(self.readings.last_accepted(METER).observation_id,fence.observation_id)
                self.assertEqual(calls,[1])
        finally:
            release.set();await asyncio.to_thread(finished.wait,3)
        self.assertEqual(LearningStore(self.store).snapshot(METER)["examples"],[])

    def append(self,real,fence,record):
        return real.append_digit_evidence(fence,record["diagnostic"],record.get("accepted_digests",()),
                                           completed_at_ms=record["completed_at_ms"],deadline=time.monotonic()+2)

    async def rotated_reference_sheet_case(self,frame_count,expected_sheets):
        # The input JPEG is bounded to 1600x1200; applying the configured
        # orientation expands its registered reference to 1530x1829. No
        # physical camera, model weights, or private capture is involved.
        from reader.vision import oriented_image
        from reader.digit_evidence import MAX_PENDING_ALIGNED_BYTES
        orientation={"quarter_turns":1,"fine_millidegrees":-13000}
        self.images=[]
        for i in range(frame_count+1):
            im=frame().resize((1600,1200))
            ImageDraw.Draw(im).rectangle((795,595,805,605),fill=(160+i*15,170,180))
            out=io.BytesIO();im.save(out,"JPEG",quality=95)
            self.images.append(verify_jpeg(out.getvalue()))
        upright=oriented_image(self.images[0],orientation)
        self.assertEqual(upright.size,(1530,1829))
        # Both frames previously exceeded the per-attempt 8 MiB limit
        # individually. Keep the exact aligned reference, not a thumbnail.
        self.assertGreater(upright.width*upright.height*4,8*1024*1024)
        digits=[{**r,"rect":{"x":200000+i*76000,"y":445000,"width":68000,"height":110000}}
                for i,r in enumerate(DIGITS)]
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"rotated.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
        self.config=self.store.create_setup(METER,"Synthetic",SOURCE,0,self.images[0],orientation,
                                            digits,[],{**OP,"frames_per_attempt":frame_count,"retry_count":1})
        self.readings=CommittingStore(self.store);self.readings.initialize()
        fence,decision,allowed,_=await self.execute(frame_indexes=tuple(range(1,frame_count+1)))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        detail=self.readings.digit_evidence(METER,fence.observation_id)
        self.assertIsNotNone(detail)
        self.assertEqual([f["has_sheet"] for f in detail["frames"]],expected_sheets)
        self.assertLessEqual(2*upright.width*upright.height*4,MAX_PENDING_ALIGNED_BYTES)
        self.assertGreater(3*upright.width*upright.height*4,MAX_PENDING_ALIGNED_BYTES)
        path=f"/api/v1/meters/{METER}/attempts/{fence.observation_id}/digit-evidence"
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(path);self.assertEqual(response.status_code,200)
            self.assertEqual(response.json(),detail)
            for i,expected in enumerate(expected_sheets):
                self.assertEqual(detail["frames"][i]["capture_digest"],self.images[i+1].digest)
                sheet=client.get(path+f"/{i}/sheet")
                self.assertEqual(sheet.status_code,200 if expected else 404)
                if expected:
                    self.assertEqual(sheet.headers["cache-control"],"no-store")
                    image=verify_jpeg(sheet.content);self.assertEqual((image.width,image.height),(640,96))

    async def test_two_default_frames_keep_sheets_on_large_rotated_reference(self):
        await self.rotated_reference_sheet_case(2,[True,True])

    async def test_large_rotated_reference_over_cap_keeps_metadata_and_acceptance(self):
        await self.rotated_reference_sheet_case(3,[True,True,False])

    async def test_manual_bootstrap_actual_model_and_restart_no_chaining(self):
        await self._bootstrap_actual(1)

    async def test_manual_bootstrap_strong_first_actual_timestamp(self):
        await self._bootstrap_actual(0)

    async def _bootstrap_actual(self,strong_index):
        from reader.operational_identity import V2_BOOTSTRAP_POLICY
        from reader.mqtt_settings import MqttSettingsStore
        from reader.mqtt_runtime import publication_snapshot
        owner=self
        class CheckedStore(CommittingStore):
            def record(self,fence,decision,*,lease_check,**kwargs):
                proof=kwargs.get("bootstrap_context")
                if proof is not None:
                    for invalid in (None,replace(proof,baseline_ms=proof.baseline_ms-1),
                        replace(proof,started_mono_ms=proof.started_mono_ms-1),
                        replace(proof,identity=replace(proof.identity,manual_event="old")),
                        replace(proof,clock_verified=False),
                        replace(proof,frames=(replace(proof.frames[0],digest="a"*64),proof.frames[1]))):
                        owner.assertFalse(ReadingStore.record(self,fence,decision,lease_check=lease_check,**{**kwargs,"bootstrap_context":invalid}))
                return super().record(fence,decision,lease_check=lease_check,**kwargs)
        self.readings=CheckedStore(self.store)
        cfg=self.store.get_configuration(METER)
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**op,"frames_per_attempt":2,"baseline_m3":"0.001","ha_included":True},"confirm_baseline":True})
        self.clock.advance(5)
        faults=((2+strong_index,7,"bootstrap_strong"),(3-strong_index,7,"bootstrap_weak"))
        fence,decision,allowed,record=await self.execute(frame_indexes=(1,2),roller_faults=faults,duplicate=True)
        self.assertTrue(allowed);self.assertEqual(decision.reason,Reason.REPLAY)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.clock.advance(5)
        fence,decision,allowed,record=await self.execute(frame_indexes=(1,2),roller_faults=faults)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        self.assertEqual(decision.reason,Reason.MANUAL_BOOTSTRAP)
        self.assertEqual(decision.candidates,())
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.provenance,V2_BOOTSTRAP_POLICY.serialized)
        self.assertEqual(event.raw_ml,1000)
        self.assertEqual(event.capture_sequence,fence.first_sequence+strong_index)
        self.assertEqual(event.observed_at_ms,record["bootstrap_context"].frames[strong_index].time_ms)
        self.assertEqual(decision.watermark.sequence,fence.last_sequence)
        dto=self.readings.overview(METER)
        self.assertTrue(dto["last_accepted"]["manual_bootstrap"])
        self.assertTrue(dto["latest_attempt"]["manual_bootstrap"])
        timings=dto["latest_attempt"]["stage_timings_ms"]
        self.assertEqual(sum(timings.values()),dto["latest_attempt"]["duration_ms"])
        self.assertIn("recognition",timings)
        self.assertTrue(885890<=dto["latest_attempt"]["bootstrap_weak_score_ppm"]<=885910)
        detail=self.readings.digit_evidence(METER,event.observation_id)
        self.assertIsNotNone(detail);self.assertEqual(detail["policy_id"],V2_BOOTSTRAP_POLICY.policy_id)
        self.assertEqual(detail["frames"][1-strong_index]["digits"][-1]["reason"],"low_raw_score")
        settings=MqttSettingsStore(self.store.path);settings.initialize()
        settings.patch(settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})
        output=lambda:next(m for m in publication_snapshot(settings,lambda _:True,operational_identity=V2_OPERATIONAL_POLICY)[1].meters if m.meter_id==METER)
        self.assertFalse(output().publication_allowed)
        with self.store.connect() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM reading_bootstrap_evidence").fetchone()[0],1)
        self.clock.advance(5)
        fence,decision,allowed,record=await self.execute(frame_indexes=(3,4),roller_faults=faults)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        self.assertIsNone(fence.bootstrap_identity);self.assertIsNone(fence.context_latest)
        self.assertEqual(self.readings.last_accepted(METER),event)
        self.clock.advance(5)
        _,decision,allowed,_=await self.execute(frame_indexes=(5,6))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(self.readings.last_accepted(METER).provenance,V2_OPERATIONAL_POLICY.serialized)
        self.assertTrue(output().publication_allowed)

    async def test_last_center_actual_model_rejects_initial_and_nonqualifying_partial(self):
        self.readings=CommittingStore(self.store)
        cfg=self.store.get_configuration(METER)
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**op,"frames_per_attempt":2},"confirm_baseline":False})
        self.images.extend([synthetic(i) for i in range(7,21)])
        fence,decision,allowed,record=await self.execute(missing=True,frame_indexes=(1,2))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED,decision)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.clock.advance(5)
        fence,decision,allowed,_=await self.execute(frame_indexes=(3,4))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        anchor=self.readings.last_accepted(METER)
        variants=({"missing":True,"missing_place":0,"disagree":True,"disagree_place":1},  # missing significant place + conflicting observation
                  {"missing":True,"ambiguous":True},  # extra/ambiguous detection
                  {"missing":True,"disagree":True,"disagree_place":0},  # conflicting leading raw digit
                  {"missing":True,"low":True,"weak_place":0},  # partially observed leading low score
                  {"missing":True,"missing_call":2,"low":True},  # complete last score below .95
                  {"missing":True,"missing_call":2,"unknown":True},  # unknown complete last
                  {"missing":True,"duplicate":True})
        for i,changes in enumerate(variants):
            self.clock.advance(5)
            fence,decision,allowed,record=await self.execute(frame_indexes=(5+2*i,6+2*i),**changes)
            self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED,(changes,decision))
            self.assertNotIn("last_center_context",record)
            self.assertEqual(self.readings.last_accepted(METER),anchor)

    async def test_roller_both_orders_durable_actual_selected_time_and_no_chaining(self):
        from reader.reading_store import _context,roller_event_valid
        from reader.mqtt_settings import MqttSettingsStore
        from reader.mqtt_runtime import publication_snapshot,MqttRuntime
        from reader.scheduler import GuardedLease
        from reader.scheduler_runtime import ClockSample
        from test_operational_provenance import MockTransport
        owner=self
        class CheckedStore(CommittingStore):
            def record(self,fence,decision,*,lease_check,**kwargs):
                proof=kwargs.get("roller_context")
                if proof is not None:
                    # Actual writer must reject independently even under same
                    # valid lease and reservation, before the genuine write.
                    f=proof.frames[0]
                    variants=(None,replace(proof,clock_verified=False),
                        replace(proof,prior=replace(proof.prior,observation_id="wrong")),
                        replace(proof,bounds=((1.,proof.bounds[0][1]),*proof.bounds[1:])),
                        replace(proof,frames=(replace(f,digest="0"*64),proof.frames[1])),
                        replace(proof,identity=replace(proof.identity,source="other")))
                    for forged in variants:
                        owner.assertFalse(ReadingStore.record(self,fence,decision,lease_check=lease_check,**{**kwargs,"roller_context":forged}))
                    owner.assertFalse(ReadingStore.record(self,fence,replace(decision,accepted=replace(decision.accepted,observed_at_ms=decision.accepted.observed_at_ms+1)),lease_check=lease_check,**kwargs))
                return super().record(fence,decision,lease_check=lease_check,**kwargs)
        self.readings=CheckedStore(self.store)
        cfg=self.store.get_configuration(METER)
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**op,"frames_per_attempt":2,"ha_included":True},"confirm_baseline":False})
        settings=MqttSettingsStore(self.store.path);settings.initialize()
        settings.patch(settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})
        transport=MockTransport()
        runtime=MqttRuntime(settings,qualified=lambda _:True,operational_identity=V2_OPERATIONAL_POLICY,
            qualification_lease=lambda:GuardedLease(lambda:True,threading.RLock()),
            qualification_sample=lambda:ClockSample(0,0,True))
        def fake_reconcile(settings,reconciler,load,**kwargs):
            snapshot=load();transport.broker_key=snapshot.authorized_broker
            transport.gate=lambda:kwargs["send_gate"](snapshot)
            return reconciler.reconcile(transport,load)
        def mqtt_snapshot():
            return next(m for m in publication_snapshot(settings,lambda _:True,operational_identity=V2_OPERATIONAL_POLICY)[1].meters if m.meter_id==METER)
        self.images.extend([synthetic(i) for i in range(7,15)])
        _,decision,allowed,_=await self.execute(frame_indexes=(1,2))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        from reader.learning_store import LearningStore
        learning=LearningStore(self.store);learning_token=learning.configure(METER,0,True)['revision']
        for index,frames in ((0,(3,4)),(1,(9,10))):
            self.clock.advance(5)
            # One locally invalid upper wheel, other independently absent
            # last wheel. These actual model outputs are complementary.
            faults=((2+index,0,"invalid"),(3-index,7,"absent"))
            # Exercise each best-effort child writer serially in this exact
            # seam test; their production nonwaiting SQLite workers can
            # legitimately skip on contention. #47 tests actual worker opt-in.
            with patch.object(AcquisitionRuntime,"_schedule_learning"):
                fence,decision,allowed,record=await self.execute(frame_indexes=frames,roller_faults=faults)
            self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
            proof=record["roller_context"]
            self.assertTrue(learning.collect(fence,self.store.get_configuration(METER),learning_token,self.images[frames[-1]],
                sequence=fence.last_sequence,captured_at_ms=proof.frames[-1].time_ms,clock_verified=True,
                completed_at_ms=record["completed_at_ms"],deadline=time.monotonic()+3))
            self.assertEqual(decision.candidates,())
            event=self.readings.last_accepted(METER)
            self.assertEqual(event.provenance,V2_ROLLER_POLICY.serialized)
            self.assertEqual(event.capture_sequence,fence.first_sequence+index)
            self.assertEqual(event.observed_at_ms,record["roller_context"].frames[index].time_ms)
            self.assertEqual(decision.watermark.sequence,fence.last_sequence)
            self.assertEqual(event.accepted_digests,tuple(self.images[i].digest for i in frames))
            with self.store.connect() as db:
                example=db.execute("SELECT provenance,attempt_reason,suggested_ml,normal_total_ml,sha256 FROM learning_examples WHERE observation_id=?",(event.observation_id,)).fetchone()
                self.assertIsNotNone(example)
                self.assertEqual(tuple(example),(V2_ROLLER_POLICY.policy_id,Reason.ROLLER_CORROBORATED.value,None,None,self.images[frames[-1]].digest))
            dto=self.readings.overview(METER)
            self.assertTrue(dto["last_accepted"]["roller_corroboration"])
            self.assertIsNone(dto["latest_attempt"]["candidate_raw_m3"])
            self.assertIsNone(dto["latest_attempt"]["model_score_ppm"])
            self.assertEqual(dto["latest_attempt"]["roller_observation_index"],index)
            self.assertEqual(dto["latest_attempt"]["roller_sources"].count(3),6)
            detail=self.readings.digit_evidence(METER,event.observation_id)
            self.assertIsNotNone(detail)
            self.assertEqual(detail["policy_id"],V2_ROLLER_POLICY.policy_id)
            self.assertTrue(all(f["frame_reason"]=="incomplete" for f in detail["frames"]))
            invalid=detail["frames"][index]["digits"][0]
            self.assertEqual(invalid["reason"],"center_offset_invalid")
            self.assertIsNone(invalid["candidate"]);self.assertIsNone(invalid["raw_score_ppm"])
            self.assertEqual(detail["frames"][index]["digits"][-1]["reason"],"roller_single_source")
            self.assertTrue(mqtt_snapshot().publication_allowed)
            msg=mqtt_snapshot().latest_accepted
            self.assertEqual(msg.event_sequence,event.capture_sequence)
            self.assertEqual(int(msg.observed_at.timestamp()*1000),event.observed_at_ms)
            with patch("reader.mqtt_runtime.reconcile_local",side_effect=fake_reconcile):
                runtime.tick()
                self.assertTrue(transport.messages)
            with self.store.connect() as db:
                context=_context(db,METER,self.store.get_configuration(METER)["revision"])
                self.assertTrue(roller_event_valid(db,event,context))
                db.execute("UPDATE reading_roller_evidence SET proof_sha256=? WHERE observation_id=?",("0"*64,event.observation_id))
                self.assertFalse(roller_event_valid(db,event,context))
            self.assertFalse(mqtt_snapshot().publication_allowed)
            before=len(transport.messages)
            with patch("reader.mqtt_runtime.reconcile_local",side_effect=fake_reconcile):
                runtime.tick()
            self.assertEqual(len(transport.messages),before)
            if index==0:
                self.clock.advance(5)
                fence,decision,allowed,record=await self.execute(frame_indexes=(5,6),roller_faults=faults)
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
                self.assertIsNone(fence.context_latest);self.assertNotIn("roller_context",record)
                self.clock.advance(5)
                _,decision,allowed,_=await self.execute(frame_indexes=(7,8))
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)

    async def test_last_center_both_orders_actual_model_and_durable_no_chaining(self):
        self.readings=CommittingStore(self.store)
        cfg=self.store.get_configuration(METER)
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**op,"frames_per_attempt":2},"confirm_baseline":False})
        self.images.extend([synthetic(i) for i in range(7,13)])
        fence,decision,allowed,_=await self.execute(frame_indexes=(1,2))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        anchor=self.readings.last_accepted(METER);self.assertEqual(anchor.provenance,V2_OPERATIONAL_POLICY.serialized)
        for complete_index,missing_call,frames in ((0,3,(3,4)),(1,2,(11,12))):
            self.clock.advance(10)
            fence,decision,allowed,record=await self.execute(missing=True,missing_call=missing_call,frame_indexes=frames)
            self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
            event=self.readings.last_accepted(METER)
            self.assertEqual(event.provenance,V2_LAST_CENTER_POLICY.serialized)
            self.assertEqual(event.capture_sequence,fence.first_sequence+complete_index)
            self.assertEqual(event.observed_at_ms,record["last_center_context"].frames[complete_index].time_ms)
            self.assertEqual(decision.watermark.sequence,fence.last_sequence)
            self.assertEqual(len(decision.candidates),1)
            dto=self.readings.overview(METER)
            self.assertTrue(dto["last_accepted"]["partial_corroboration"])
            self.assertEqual(dto["latest_attempt"]["complete_capture_index"],complete_index)
            detail=self.readings.digit_evidence(METER,event.observation_id)
            self.assertIsNotNone(detail)
            self.assertEqual(detail["policy_id"],V2_LAST_CENTER_POLICY.policy_id)
            full,partial=detail["frames"][complete_index],detail["frames"][1-complete_index]
            self.assertEqual(full["frame_reason"],"complete")
            self.assertEqual(partial["frame_reason"],"incomplete")
            self.assertEqual(partial["center_count"],7)
            missing=partial["digits"][-1]
            self.assertEqual(missing["reason"],"center_unmatched")
            self.assertTrue(all(missing[k] is None for k in ("candidate","raw_score_ppm","center_presence_ppm","center_index")))
            if complete_index==0:
                self.clock.advance(10)
                fence,decision,allowed,record=await self.execute(missing=True,frame_indexes=(5,6))
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED,decision)
                self.assertIsNone(fence.context_latest);self.assertIsNone(fence.context_anchor)
                self.assertNotIn("last_center_context",record)
                self.clock.advance(10)
                # Even a complete burst with a physically invariant weak leading
                # raw digit cannot use a partial corroboration event as context.
                fence,decision,allowed,record=await self.execute(low=True,weak_place=0,frame_indexes=(7,8))
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED,decision)
                self.assertIsNone(fence.context_latest);self.assertIsNone(fence.context_anchor)
                self.assertNotIn("physics_context",record)
                self.clock.advance(10)
                fence,decision,allowed,record=await self.execute(frame_indexes=(9,10))
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
                self.assertEqual(self.readings.last_accepted(METER).provenance,V2_OPERATIONAL_POLICY.serialized)

    async def test_context_assisted_runtime_durable_evidence_and_no_anchor_renewal(self):
        self.readings=CommittingStore(self.store)
        # Three independent images qualify a v1 raw optical anchor.
        first,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        anchor=self.readings.last_accepted(METER)
        self.assertEqual(anchor.provenance,V2_OPERATIONAL_POLICY.serialized)
        self.clock.advance(10)
        fence,decision,allowed,record=await self.execute(low=True,weak_place=0,frame_indexes=(4,5,6))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.provenance,V2_CONTEXT_POLICY.serialized)
        context=record["physics_context"]
        self.assertEqual(context.anchor.observation_id,anchor.observation_id)
        self.assertEqual(context.latest.observation_id,anchor.observation_id)
        self.assertEqual(event.raw_ml,anchor.raw_ml)
        dto=self.readings.overview(METER)
        self.assertTrue(dto["last_accepted"]["context_assisted"])
        self.assertEqual(dto["last_accepted"]["operational_policy_id"],V2_CONTEXT_POLICY.policy_id)
        self.assertIsNone(dto["latest_attempt"]["model_score_ppm"])
        self.assertTrue(dto["latest_attempt"]["context_assisted"])
        self.assertTrue(730_000<=dto["latest_attempt"]["context_raw_score_ppm"]<=732_000)
        details=self.readings.digit_evidence(METER,event.observation_id)
        self.assertEqual(details["policy_id"],V2_CONTEXT_POLICY.policy_id)
        self.assertTrue(all(f["frame_reason"]=="complete" for f in details["frames"]))
        self.assertEqual(details["frames"][1]["digits"][0]["reason"],"context_supported")
        # A third fresh read may use the old independent anchor, not assisted event.
        self.images.extend([synthetic(i) for i in range(7,10)])
        self.clock.advance(10)
        with self.store.connect() as db:
            db.execute("""CREATE TRIGGER reject_context_detail BEFORE INSERT ON reading_digit_evidence
                          BEGIN SELECT RAISE(ABORT,'synthetic optional detail failure'); END""")
        fence,decision,allowed,record=await self.execute(low=True,weak_place=0,frame_indexes=(7,8,9))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        self.assertEqual(record["physics_context"].anchor.observation_id,anchor.observation_id)
        self.assertEqual(record["physics_context"].latest.observation_id,event.observation_id)
        self.assertEqual(self.readings.last_accepted(METER).provenance,V2_CONTEXT_POLICY.serialized)
        self.assertIsNone(self.readings.digit_evidence(METER,fence.observation_id))
        self.assertTrue(self.readings.overview(METER)["latest_attempt"]["context_assisted"])
        with self.store.connect() as db:
            self.assertIsNotNone(db.execute("SELECT proof FROM reading_context_evidence WHERE observation_id=?",(fence.observation_id,)).fetchone())
            db.execute("DROP TRIGGER reject_context_detail")
        # A new sampler session cannot borrow a previous session anchor.
        self.sampler=HostClockSampler(assume_synchronized=True,
            wall_ns=lambda:(self.clock.utc0+round((self.clock.monotonic-100)*1000))*1_000_000,
            monotonic_ns=lambda:round(self.clock.monotonic*1_000_000_000))
        self.sampler();self.clock.advance(1);self.sampler();self.clock.advance(1);self.assertTrue(self.sampler().verified)
        self.images.extend([synthetic(i) for i in range(10,13)])
        fence,decision,allowed,record=await self.execute(low=True,weak_place=0,frame_indexes=(10,11,12))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED,decision)
        self.assertIsNone(fence.context_anchor)
        self.assertNotIn("physics_context",record)

    async def test_retained_attempt_explains_actual_low_digit_in_second_frame_without_acceptance(self):
        # Actual synthetic inference, reference-space registration and runtime
        # decision, then the real atomic storage and public HTTP read seam.
        config=self.store.get_configuration(METER)
        op={k:v for k,v in config["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(METER,config["revision"],"operation",{"operation":{**op,"frames_per_attempt":2},"confirm_baseline":False})
        fence,decision,allowed,record=await self.execute(low=True,transition=True,frame_indexes=(1,2))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertTrue(self.append(real,fence,record))
        self.assertIsNone(real.last_accepted(METER))
        path=f"/api/v1/meters/{METER}/attempts/{fence.observation_id}/digit-evidence"
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(path);self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["cache-control"],"no-store")
            doc=response.json()
            self.assertEqual((doc["meter_id"],doc["observation_id"],doc["model_id"]),(METER,fence.observation_id,V2_OPERATIONAL_POLICY.model_id))
            self.assertEqual(doc["model_sha256"],V2_OPERATIONAL_POLICY.model_sha256)
            self.assertEqual(doc["calibration_revision"],fence.snapshot.calibration_revision)
            frames=doc["frames"];self.assertEqual(len(frames),2)
            for i,frame_record in enumerate(frames):
                self.assertEqual(frame_record["frame_index"],i)
                self.assertEqual(frame_record["capture_digest"],self.images[i+1].digest)
                self.assertEqual(frame_record["capture_sequence"],str(fence.first_sequence+i))
                self.assertTrue(frame_record["aligned"]);self.assertEqual(frame_record["center_count"],8)
                self.assertEqual(len(frame_record["digits"]),8)
                sheet=client.get(path+f"/{i}/sheet");self.assertEqual(sheet.status_code,200)
                self.assertEqual(sheet.headers["cache-control"],"no-store")
                image=verify_jpeg(sheet.content);self.assertEqual((image.width,image.height),(640,96))
            self.assertEqual(frames[0]["digits"][-1]["reason"],"raw_digit")
            failed=frames[1]["digits"][-1]
            self.assertEqual((failed["candidate"],failed["reason"]),(1,"low_raw_score"))
            self.assertTrue(730_000<=failed["raw_score_ppm"]<=732_000)
            self.assertGreaterEqual(failed["center_presence_ppm"],750_000)
            self.assertEqual(frames[1]["frame_reason"],"incomplete")
            other=next(m["id"] for m in self.store.meters() if m["id"]!=METER)
            self.assertEqual(client.get(path.replace(METER,other)).status_code,404)
            self.assertEqual(client.get(path.replace(METER,other)+"/0/sheet").status_code,404)
            self.assertTrue(client.get(f"/api/v1/meters/{METER}/history").json()["attempts"][0]["has_digit_evidence"])
            cfg=self.store.get_configuration(METER)
            revised=[{**r,"rect":{**r["rect"],"y":r["rect"]["y"]+1000}} for r in cfg["digits"]]
            self.store.patch_configuration(METER,cfg["revision"],"digits",{"digits":revised})
            # History is the exact stored original observation, not a crop
            # reconstructed with later geometry or an additional model call.
            self.assertEqual(client.get(path).json(),doc)
        from reader.reading_store import Retention
        ReadingStore(self.store,Retention(diagnostic_count=0)).apply_retention()
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            self.assertEqual(client.get(path).status_code,404)
            self.assertEqual(client.get(path+"/0/sheet").status_code,404)
            self.assertFalse(client.get(f"/api/v1/meters/{METER}/history").json()["attempts"][0]["has_digit_evidence"])

    async def test_unknown_and_missing_or_ambiguous_center_keep_distinct_actual_reasons(self):
        for option,reason,count in (("unknown","unknown_class",8),("missing","center_unmatched",7),("ambiguous","center_ambiguous",9)):
            self.clock.advance(5);self.sampler()
            fence,decision,allowed,record=await self.execute(**{option:True})
            self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
            real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
            self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
            self.assertTrue(self.append(real,fence,record))
            self.assertIsNone(real.last_accepted(METER))
            record=real.digit_evidence(METER,fence.observation_id)["frames"][1]
            self.assertEqual(record["center_count"],count)
            digit=record["digits"][-1]
            self.assertEqual(digit["reason"],reason)
            self.assertIsNone(digit["candidate"])
            if option=="unknown":
                self.assertGreaterEqual(digit["raw_score_ppm"],999_000)
                self.assertGreaterEqual(digit["center_presence_ppm"],750_000)
            else:
                self.assertIsNone(digit["raw_score_ppm"])
                self.assertIsNone(digit["center_presence_ppm"])

    async def test_invalid_optional_evidence_and_budget_cannot_veto_accepted_reading(self):
        fence,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        diagnostic=record["diagnostic"];details=diagnostic.digit_evidence
        self.assertEqual(len(details),3)
        forged=json.loads(details[0].metadata)
        forged["frame"]["capture_digest"]="0"*64
        forged_detail=replace(details[0],metadata=json.dumps(forged,sort_keys=True,separators=(",",":")))
        record["diagnostic"]=replace(diagnostic,digit_evidence=(forged_detail,*details[1:]))
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertFalse(self.append(real,fence,record))
        self.assertIsNone(real.digit_evidence(METER,fence.observation_id))
        self.assertEqual(real.last_accepted(METER).provenance,V2_OPERATIONAL_POLICY.serialized)
        self.clock.advance(5);self.sampler()
        fence,decision,allowed,record=await self.execute(frame_indexes=(4,5,6))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        pair=record["diagnostic"];self.assertTrue(pair.digit_evidence)
        from reader.reading_store import Retention
        budget=len(pair.original.data)+len(pair.overlay.data)
        small=ReadingStore(self.store,Retention(diagnostic_total_bytes=budget),operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(small.record(fence,decision,lease_check=lambda:True,**record))
        self.assertFalse(self.append(small,fence,record))
        self.assertEqual(small.last_accepted(METER).observation_id,fence.observation_id)
        self.assertIsNotNone(small.diagnostic(METER,fence.observation_id))
        self.assertIsNone(small.digit_evidence(METER,fence.observation_id))

    async def test_digit_sheets_count_toward_existing_global_retention_bytes(self):
        def total(pair):
            return len(pair.original.data)+len(pair.overlay.data)+sum(len(d.metadata)+(len(d.sheet.data) if d.sheet else 0) for d in pair.digit_evidence)
        fence,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        first_pair=record["diagnostic"];self.assertTrue(first_pair.digit_evidence)
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertTrue(self.append(real,fence,record))
        first=fence.observation_id
        self.assertIsNotNone(real.digit_evidence(METER,first))
        self.clock.advance(5);self.sampler()
        fence,decision,allowed,record=await self.execute(frame_indexes=(4,5,6))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        second_pair=record["diagnostic"];self.assertTrue(second_pair.digit_evidence)
        from reader.reading_store import Retention
        # Both ordinary pairs fit together; the first retained child is
        # what makes mandatory retention prune the old parent. Late optional
        # appends may use only leftover shared budget, never evict a parent.
        cap=len(first_pair.original.data)+len(first_pair.overlay.data)+len(second_pair.original.data)+len(second_pair.overlay.data)
        self.assertLess(cap,total(first_pair)+total(second_pair))
        small=ReadingStore(self.store,Retention(diagnostic_total_bytes=cap),operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(small.record(fence,decision,lease_check=lambda:True,**record))
        self.assertIsNone(small.digit_evidence(METER,first))
        self.assertIsNone(small.diagnostic(METER,first))
        self.assertEqual(self.append(small,fence,record),total(second_pair)<=cap)
        self.assertIsNotNone(small.diagnostic(METER,fence.observation_id))
        self.assertEqual(len(small.history(METER)),2)

    async def test_alignment_failure_has_no_crops_and_v8_migration_never_backfills(self):
        from PIL import Image
        output=io.BytesIO();Image.new("RGB",(640,480),"white").save(output,"JPEG")
        self.images[2]=verify_jpeg(output.getvalue())
        fence,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.REJECTED)
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertTrue(self.append(real,fence,record))
        doc=real.digit_evidence(METER,fence.observation_id)
        frame_record=doc["frames"][1]
        self.assertFalse(frame_record["aligned"])
        self.assertEqual(frame_record["frame_reason"],"alignment_failed")
        self.assertFalse(frame_record["has_sheet"])
        self.assertTrue(all(d["reason"]=="alignment_failed" and d["candidate"] is None for d in frame_record["digits"]))
        self.assertIsNone(real.digit_evidence_sheet(METER,fence.observation_id,1))
        old=real.diagnostic(METER,fence.observation_id)
        with self.store.connect() as db:
            db.execute("DROP TABLE reading_digit_evidence")
            db.execute("PRAGMA user_version=8")
        self.store.initialize()
        self.assertEqual(real.diagnostic(METER,fence.observation_id),old)
        self.assertIsNone(real.digit_evidence(METER,fence.observation_id))
        self.assertFalse(real.history_snapshot(METER)["attempts"][0]["has_digit_evidence"])

    async def test_slow_optional_render_runs_only_after_native_evaluation_and_cannot_veto(self):
        from reader import scheduler_runtime as runtime_module
        order=[];evaluate=runtime_module.evaluate_burst
        def native(*args,**kwargs):
            result=evaluate(*args,**kwargs)
            order.append("decision")
            return result
        def optional(*args,**kwargs):
            # Simulate expensive/unavailable optional display rendering. It
            # must never execute before native decision/mandatory inference.
            order.append("optional")
            time.sleep(.08)
            raise TimeoutError("synthetic optional crop deadline")
        with patch("reader.scheduler_runtime.evaluate_burst",side_effect=native),patch("reader.scheduler_runtime.capture_digit_evidence",side_effect=optional):
            fence,decision,allowed,record=await self.execute()
        self.assertEqual(order[0],"decision")
        self.assertIn("optional",order)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(record["diagnostic"].digit_evidence,())
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertEqual(real.last_accepted(METER).observation_id,fence.observation_id)

    async def test_slow_sheet_worker_cannot_exhaust_mandatory_record_budget(self):
        self.readings=CommittingStore(self.store)
        started=threading.Event();release=threading.Event();finished=threading.Event();calls=[]
        def optional(*args,**kwargs):
            calls.append(1);started.set();release.wait(10);finished.set()
            return None
        try:
            with patch("reader.scheduler_runtime.capture_digit_evidence",side_effect=optional):
                fence,decision,allowed,record=await self.execute(wait_optional=False,record_timeout=1.6)
                self.assertTrue(await asyncio.to_thread(started.wait,1))
                self.assertFalse(finished.is_set(),"scheduler must not wait for blocked optional render")
                self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
                self.assertEqual(self.readings.last_accepted(METER).observation_id,fence.observation_id)
                self.assertIsNone(self.readings.digit_evidence(METER,fence.observation_id))
                # A second mandatory attempt can finish while the same
                # optional worker is still blocked; no backlog or new worker.
                self.clock.advance(5)
                second,second_decision,second_allowed,_=await self.execute(wait_optional=False,record_timeout=1.6,frame_indexes=(4,5,6))
                self.assertTrue(second_allowed);self.assertEqual(second_decision.status,Status.ACCEPTED)
                self.assertEqual(self.readings.last_accepted(METER).observation_id,second.observation_id)
                self.assertFalse(finished.is_set())
                self.assertEqual(calls,[1])
        finally:
            release.set()
            if started.is_set():await asyncio.to_thread(finished.wait,3)

    async def test_failed_optional_insert_cannot_rollback_durable_acceptance(self):
        fence,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertTrue(record["diagnostic"].digit_evidence)
        real=ReadingStore(self.store,operational_identity=V2_OPERATIONAL_POLICY)
        with self.store.connect() as db:
            db.execute("""CREATE TRIGGER reject_optional_detail BEFORE INSERT ON reading_digit_evidence
                          BEGIN SELECT RAISE(ABORT,'synthetic detail failure'); END""")
        self.assertTrue(real.record(fence,decision,lease_check=lambda:True,**record))
        self.assertEqual(real.last_accepted(METER).observation_id,fence.observation_id)
        self.assertFalse(real.append_digit_evidence(fence,record["diagnostic"],record["accepted_digests"],
                                                   completed_at_ms=record["completed_at_ms"],deadline=time.monotonic()+1))
        self.assertEqual(real.last_accepted(METER).observation_id,fence.observation_id)
        self.assertIsNone(real.digit_evidence(METER,fence.observation_id))
        self.assertIsNotNone(real.diagnostic(METER,fence.observation_id))
        with self.store.connect() as db:db.execute("DROP TRIGGER reject_optional_detail")
        from reader.reading_store import Retention
        ReadingStore(self.store,Retention(diagnostic_count=0)).apply_retention()
        self.assertFalse(self.append(real,fence,record))
        self.assertEqual(real.last_accepted(METER).observation_id,fence.observation_id)


    async def test_real_v2_stage_spans_aggregate_actual_alignment_and_recognition(self):
        from reader import scheduler_runtime
        self.readings=CommittingStore(self.store)
        align=scheduler_runtime.align_window_observation
        recognize=WindowDiagnosticModel.recognize_reference
        def timed_alignment(*args,**kwargs):
            self.clock.advance(.25)
            return align(*args,**kwargs)
        def timed_recognition(model,*args,**kwargs):
            self.clock.advance(.5)
            return recognize(model,*args,**kwargs)
        with patch("reader.scheduler_runtime.align_window_observation",side_effect=timed_alignment), \
             patch.object(WindowDiagnosticModel,"recognize_reference",timed_recognition):
            _,decision,allowed,_=await self.execute(on_capture=lambda _:self.clock.advance(.125))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        event=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(event["duration_ms"],4665)
        self.assertEqual(event["stage_timings_ms"],{"camera":375,"preparation":750,"recognition":1500,"unmeasured":2040})

    async def test_recognition_timeout_retains_elapsed_stage_without_acceptance(self):
        from reader.scheduler import AttemptFailure
        self.readings=CommittingStore(self.store)
        def interrupted(*args,**kwargs):
            self.clock.advance(.5)
            raise AttemptFailure("evaluation_timeout")
        with patch.object(WindowDiagnosticModel,"recognize_reference",interrupted):
            _,decision,allowed,_=await self.execute(on_capture=lambda _:self.clock.advance(.125))
        self.assertTrue(allowed);self.assertIsNone(decision)
        event=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(event["reason"],"evaluation_timeout")
        self.assertEqual(event["duration_ms"],2915)
        self.assertEqual(event["stage_timings_ms"],{"camera":375,"preparation":0,"recognition":500,"unmeasured":2040})
        self.assertIsNone(self.readings.last_accepted(METER))

    async def test_complete_static_burst_retains_actual_last_observation_and_provenance(self):
        fence,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual((decision.accepted.raw_ml,decision.accepted.total_ml),(1000,1000))
        self.assertEqual(record['provenance'],V2_OPERATIONAL_POLICY)
        self.assertEqual(record['diagnostic'].original,self.images[3]);self.assertIsNone(record['diagnostic'].optical_hint)
        self.assertTrue(all(c.registration_gate and c.minimum_confidence_ppm is None and c.alignment_ppm is None for c in decision.candidates))

    async def test_new_complete_id_cannot_turn_duplicate_jpeg_into_independent_evidence(self):
        _,decision,_,record=await self.execute(duplicate=True)
        self.assertEqual((decision.status,decision.reason),(Status.REJECTED,Reason.REPLAY))
        self.assertNotIn('provenance',record);self.assertIsNone(record['diagnostic'].optical_hint)

    async def test_prior_accepted_jpeg_overlap_survives_runtime_reconstruction(self):
        _,decision,allowed,record=await self.execute()
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(record["accepted_digests"],tuple(self.images[i].digest for i in (1,2,3)))
        # Every execute constructs a fresh runtime and adapter; only the
        # store-provided last accepted digest tuple survives. One exact
        # overlap among otherwise independent frames must reject.
        self.clock.advance(5);self.sampler()
        _,decision,allowed,record=await self.execute(frame_indexes=(3,4,5))
        self.assertTrue(allowed);self.assertEqual((decision.status,decision.reason),(Status.REJECTED,Reason.REPLAY))
        self.assertNotIn("provenance",record);self.assertNotIn("accepted_digests",record)
        self.assertIsNone(record["diagnostic"].optical_hint)
        self.clock.advance(5);self.sampler()
        _,decision,allowed,record=await self.execute(frame_indexes=(4,5,6))
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(record["accepted_digests"],tuple(self.images[i].digest for i in (4,5,6)))

    async def test_injected_verified_sample_is_not_operational_host_qualification(self):
        _,decision,_,record=await self.execute(untrusted_clock=True)
        self.assertEqual((decision.status,decision.reason),(Status.REJECTED,Reason.CLOCK_UNVERIFIED))
        self.assertNotIn('provenance',record);self.assertIsNotNone(record['diagnostic'].optical_hint)

    async def test_physically_possible_raw_change_is_not_static_agreement(self):
        _,decision,_,record=await self.execute(disagree=True)
        self.assertEqual((decision.status,decision.reason),(Status.REJECTED,Reason.BURST_DISAGREEMENT))
        self.assertEqual(record['provenance'],V2_OPERATIONAL_POLICY);self.assertIsNone(decision.accepted)

    async def test_unqualified_phase_transition_does_not_override_consistent_raw_burst(self):
        _,decision,allowed,record=await self.execute(transition=True)
        self.assertTrue(allowed);self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(decision.accepted.raw_ml,1000);self.assertEqual(record['provenance'],V2_OPERATIONAL_POLICY)
        self.assertTrue(all(c.registration_gate and c.minimum_confidence_ppm is None and c.alignment_ppm is None for c in decision.candidates))

    async def test_post_evaluation_clock_discontinuity_revokes_operational_commit(self):
        _,decision,allowed,record=await self.execute(revoke=True)
        self.assertEqual(decision.status,Status.ACCEPTED);self.assertFalse(allowed)
        self.assertEqual(record['provenance'],V2_OPERATIONAL_POLICY)

    async def test_post_evaluation_model_close_revokes_operational_commit(self):
        _,decision,allowed,record=await self.execute(close_model=True)
        self.assertEqual(decision.status,Status.ACCEPTED);self.assertFalse(allowed)
