"""Synthetic exact-V2 runtime seam, including commit revocation; no actual weights/camera."""
import io
from pathlib import Path
import tempfile
import time
import unittest
from contextlib import nullcontext
from dataclasses import dataclass
from unittest.mock import patch

import numpy as np
from PIL import ImageDraw
from reader.consensus import Reason,Status
from reader.host_clock import HostClockSampler
from reader.images import verify_jpeg
from reader.model_package import OUTPUT_SHAPES,WindowModelSpec
from reader.operational_identity import V2_OPERATIONAL_POLICY
from reader.reading_store import AttemptFence,ReadingStore
from reader.scheduler_runtime import AcquisitionRuntime,WindowOperationalVision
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
    def __init__(self,*,disagree=False,transition=False):
        super().__init__();self.disagree,self.transition=disagree,transition
    def run(self,names,inputs):
        self.calls+=1
        outputs={name:np.full((1,*shape[1:]),-20,dtype=np.float32) for name,shape in OUTPUT_SHAPES.items()}
        outputs['center_offset'].fill(0)
        for i,center in enumerate((5,17,29,41,54,66,78,90)):
            digit=0 if i<7 else 2 if self.disagree and self.calls==3 else 1
            outputs['presence'][0,center]=20
            outputs['digit'][0,digit,center]=20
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


class OperationalRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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

    async def execute(self,*,duplicate=False,untrusted_clock=False,disagree=False,transition=False,revoke=False,close_model=False,frame_indexes=(1,2,3)):
        session=EightDigitSession(disagree=disagree,transition=transition)
        artifact=b'synthetic-test-no-real-weights';spec=WindowModelSpec.from_manifest(json.dumps(manifest(artifact)).encode())
        model=WindowDiagnosticModel(spec,artifact,session_factory=lambda _:session)
        with self.assertRaises(ValueError):WindowOperationalVision(model)
        calls=[]
        async def capture(source):
            self.assertEqual(source['id'],SOURCE);calls.append(source['id']);return self.images[1 if duplicate else frame_indexes[len(calls)-1]]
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
                                       clock=self.clock,sample=self.clock.sample if untrusted_clock else self.sampler,grid_wall_ns=None)
            try:
                before=len(self.readings.records)
                await runtime.refresh();runtime.scheduler.dispatch_due();await runtime.scheduler.wait_idle()
                self.assertEqual(len(calls),3);self.assertEqual(len(self.readings.records),before+1)
                return self.readings.records[-1]
            finally:await runtime.scheduler.close();model.close()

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
