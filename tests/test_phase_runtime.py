"""Actual local optical/alignment -> phase observations -> consensus -> SQLite.

Synthetic meter faces and a deterministic injected phase engine only; not a
model-accuracy test, network access, real image, camera or publication.
"""
import io
import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PIL import Image,ImageDraw

from reader.consensus import Policy,Reason,Status
from reader.images import verify_jpeg
from reader.reading_store import DiagnosticPair,ReadingStore
from reader.store import Store
from reader.alignment import AlignmentResult
from test_alignment import frame as static_fixture,moved

METER="12345678-1000-4000-8000-000000000001"
SOURCE="12345678-1000-4000-8000-000000000002"
DIGITS=[{"id":"wheel","rect":{"x":400000,"y":200000,"width":100000,"height":200000},"exponent":0}]
DIALS=[{"id":"dial","rect":{"x":387500,"y":600000,"width":225000,"height":300000},
        "center":{"x":500000,"y":750000},"zero":{"x":500000,"y":600000},"direction":"cw","exponent":-1}]
OP={"interval_seconds":300,"frames_per_attempt":3,"retry_count":2,"ha_included":False,
    "baseline_m3":"0.8","max_rate_m3_per_hour":"360","enabled":True}
POLICY=Policy(360_000_000,3,950_000,900_000,1000,20_000,5000,
              24*3600*1000,1_000_000,30_000,200_000)

def image_for(marker,value,*,cell_left=256):
    image=static_fixture()
    draw=ImageDraw.Draw(image)
    # The entire doubled context differs only through actual observed
    # cell and adjacent artwork; static registration must mask it all.
    draw.rectangle((cell_left-32,96,cell_left+95,191),fill=(234,234,234))
    draw.line([(cell_left+12,109),(cell_left+50,109),(cell_left+18,158),
               (cell_left+48,158),(cell_left+15,180)],fill=(16,16,16),width=7)
    draw.rectangle((cell_left+25,110,cell_left+40,128),fill=marker)
    draw.rectangle((248,288,391,431),fill=(212,212,212))
    draw.ellipse((257,297,383,423),outline=(55,55,55),width=3)
    angle=math.radians((value+.5)*36)
    x,y=320+58*math.sin(angle),360-58*math.cos(angle)
    draw.line((320,360,x,y),fill=(25,25,25),width=5)
    draw.ellipse((316,356,324,364),fill=(25,25,25))
    return image

def jpeg(image):
    file=io.BytesIO();image.save(file,"JPEG",quality=96)
    return verify_jpeg(file.getvalue())

class FixtureEngine:
    """Reads actual colored synthetic marker, not prior value or expected sequence."""
    def __init__(self):self.calls=[]
    def infer(self,cell,context):
        self.calls.append((cell.size,context.size))
        left=cell.width//2
        assert context.crop((left,0,left+cell.width,cell.height)).tobytes()==cell.tobytes()
        r,g,b=cell.getpixel((32,20))
        phase={0:3,1:7,2:10}[max(range(3),key=(r,g,b).__getitem__)]
        return tuple(math.log(.99 if i==phase else 1e-12) for i in range(100))

class PhaseRuntimeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
        self.reference=jpeg(image_for((240,15,15),9))
        self.config=self.store.create_setup(METER,"Synthetic",SOURCE,0,self.reference,
                {"quarter_turns":0,"fine_millidegrees":0},DIGITS,DIALS,OP)
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",
                       ("2025-01-01T00:00:00+00:00",METER))
        self.readings=ReadingStore(self.store)
        self.fence=self.readings.prepare(METER,self.config["revision"],3)
        self.engine=FixtureEngine()

    def vision(self,qualified=True):
        from reader.phase_runtime import PhaseVision,PhaseQualification
        qualification=PhaseQualification(self.engine,self.fence.snapshot.calibration_revision,
            self.fence.snapshot.acquisition_revision,
            lambda alignment:990_000 if alignment.accepted else None,
            lambda dial:990_000 if dial.status=="candidate" else None) if qualified else None
        return PhaseVision(self.engine,qualification)

    def evaluate(self,vision,images=None):
        images=images or (self.reference,jpeg(image_for((15,240,15),0)),jpeg(image_for((15,15,240),1)))
        started=self.fence.snapshot.confirmed.observed_at_ms+1000
        observed=tuple(vision.observe(self.reference,img,self.config,self.fence,
                      sequence=self.fence.first_sequence+i,observed_at_ms=started+i*1000)
                      for i,img in enumerate(images))
        result=vision.resolve(self.fence,observed,POLICY,started_at_ms=started,
                    completed_at_ms=started+2500,clock_verified=True)
        return result,observed,started+2500

    def test_real_optical_context_and_dial_to_consensus_and_durable_reading(self):
        from reader import phase_runtime
        vision=self.vision()
        # Real alignment masks full extended wheel cell, not original box.
        with patch("reader.phase_runtime.align_reference",wraps=phase_runtime.align_reference) as spy:
            result,observed,done=self.evaluate(vision)
        self.assertEqual(result.decision.status,Status.ACCEPTED,(result,observed))
        self.assertEqual(len(self.engine.calls),3)
        self.assertTrue(all(call==((64,96),(128,96)) for call in self.engine.calls))
        self.assertTrue(all(any(box[2]>=200000 for box in call.kwargs["variable_rects"])
                            for call in spy.call_args_list))
        self.assertEqual([o.frame.settled[0].contribution_ml for o in observed],[900_000,0,100_000])
        self.assertEqual([c.raw_ml for c in result.decision.candidates],[900_000,1_000_000,1_100_000])
        self.assertTrue(all(o.overlay is not None for o in observed))
        self.assertTrue(self.readings.record(self.fence,result.decision,completed_at_ms=done,
                                           lease_check=vision.qualification_lease(self.fence,observed)))
        self.assertEqual(self.readings.last_accepted(METER).total_ml,1_100_000)
        self.assertEqual(self.readings.last_accepted(METER).raw_ml,1_100_000)
        self.assertEqual(self.store.get_configuration(METER)["operation"]["baseline_m3"],"0.8")

    def test_unqualified_and_duplicate_image_bursts_never_accepted(self):
        result,observed,done=self.evaluate(self.vision(False))
        self.assertEqual(result.decision.status,Status.REJECTED)
        self.assertTrue(all(o.frame.alignment_ppm is None for o in observed))
        self.assertTrue(self.readings.record(self.fence,result.decision,completed_at_ms=done,
                lease_check=lambda:True,diagnostic=DiagnosticPair(self.reference,observed[-1].overlay)))
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.attempts(METER)[0].status,"rejected")
        self.fence=self.readings.prepare(METER,self.config["revision"],3)
        result,_,_=self.evaluate(self.vision(),(self.reference,self.reference,self.reference))
        self.assertEqual(result.decision.reason,Reason.REPLAY)
        self.assertIsNone(result.decision.accepted)

    def test_qualification_engine_and_generation_binding(self):
        from reader.phase_runtime import PhaseVision,PhaseQualification
        foreign=PhaseQualification(FixtureEngine(),self.fence.snapshot.calibration_revision,
            self.fence.snapshot.acquisition_revision,lambda _:990_000,lambda _:990_000)
        stale=PhaseQualification(self.engine,self.fence.snapshot.calibration_revision,
            "a"*64,lambda _:990_000,lambda _:990_000)
        for qualification in (foreign,stale):
            result,_,_=self.evaluate(PhaseVision(self.engine,qualification))
            self.assertEqual(result.decision.status,Status.REJECTED)

    def test_live_context_must_fit_actual_reference_and_transformed_observation(self):
        from reader.phase_runtime import align_phase_observation
        # The confirmed original wheel cell is fully valid, but its half-cell
        # context extends beyond reference. No padding or reference fallback.
        cfg={**self.config,"digits":[{**DIGITS[0],"rect":{**DIGITS[0]["rect"],"x":20_000}}]}
        result,aligned,plan=align_phase_observation(self.reference,self.reference,cfg)
        self.assertFalse(result.accepted)
        self.assertIsNone(aligned)
        self.assertEqual(result.reason,"context_outside_reference")
        # Cell starts x=36, context starts x=4, still valid reference. A
        # verified small negative translation would make extended context
        # sample outside observation, even though the original cell fits.
        cfg={**self.config,"digits":[{**DIGITS[0],"rect":{**DIGITS[0]["rect"],"x":56_250}}]}
        with patch("reader.phase_runtime.align_reference",return_value=AlignmentResult(True,"aligned",-5,0,0,.99,.5,.95,250)):
            result,aligned,plan=align_phase_observation(self.reference,self.reference,cfg)
        self.assertFalse(result.accepted)
        self.assertIsNone(aligned)
        self.assertEqual(result.reason,"context_outside_observation")

    def test_rotated_padding_and_changed_qualification_cannot_be_used(self):
        from reader.phase_runtime import align_phase_observation,PhaseQualification
        # Literal rotated canvas 753x647. Original cell x~140..204,
        # y~30..126 lies in decoded source; doubled context crosses padding.
        cfg={**self.config,"orientation":{"quarter_turns":0,"fine_millidegrees":17000},
             "dials":[],"resolution_ml":"1000000",
             "digits":[{**DIGITS[0],"rect":{"x":185923,"y":46368,"width":84993,"height":148377}}]}
        result,aligned,_=align_phase_observation(self.reference,self.reference,cfg)
        self.assertEqual(result.reason,"context_outside_reference")
        self.assertIsNone(aligned)
        vision=self.vision()
        result,observed,done=self.evaluate(vision)
        self.assertEqual(result.decision.status,Status.ACCEPTED)
        # Another object with same scope is not the qualification that was
        # applied to these observations; old scores must not be re-used.
        original=vision.qualification
        vision.qualification=None
        vision.qualification=original  # revoke/reacquire ABA still invalidates old frames
        rejected=vision.resolve(self.fence,observed,POLICY,
            started_at_ms=self.fence.snapshot.confirmed.observed_at_ms+1000,completed_at_ms=done,clock_verified=True)
        self.assertEqual(rejected.decision.status,Status.REJECTED)
        self.assertIsNone(rejected.decision.accepted)

    def test_qualification_revoked_inside_observation_never_reuses_mixed_scores(self):
        from reader.phase_runtime import PhaseVision,PhaseQualification
        vision=PhaseVision(self.engine)
        def revoke(alignment):
            vision.qualification=None
            return 990_000
        vision.qualification=PhaseQualification(self.engine,self.fence.snapshot.calibration_revision,
            self.fence.snapshot.acquisition_revision,revoke,lambda _:990_000)
        observation=vision.observe(self.reference,self.reference,self.config,self.fence,
            sequence=self.fence.first_sequence,observed_at_ms=self.fence.snapshot.confirmed.observed_at_ms+1000)
        self.assertIsNone(observation.frame.alignment_ppm)
        self.assertTrue(all(r.confidence_ppm is None and r.status=="unknown" for r in observation.frame.settled))
        self.assertEqual(observation.reason,"phase_unqualified")

    def test_revocation_after_acceptance_before_record_blocks_transaction(self):
        vision=self.vision()
        result,observed,done=self.evaluate(vision)
        self.assertEqual(result.decision.status,Status.ACCEPTED)
        lease=vision.qualification_lease(self.fence,observed)
        self.assertTrue(lease())
        previous=vision.qualification
        vision.qualification=None
        vision.qualification=previous
        self.assertFalse(lease())
        self.assertFalse(self.readings.record(self.fence,result.decision,completed_at_ms=done,
                                             lease_check=lease))
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_phase_revocation_serializes_with_actual_sqlite_commit(self):
        import threading
        from contextlib import contextmanager
        vision=self.vision()
        result,observed,done=self.evaluate(vision)
        self.assertEqual(result.decision.status,Status.ACCEPTED)
        lease=vision.qualification_lease(self.fence,observed)
        self.assertTrue(lease())
        entered=threading.Event()
        attempted=threading.Event()
        revoked=threading.Event()
        ordering=[]
        def revoke():
            if not entered.wait(3):
                return
            attempted.set()
            vision.qualification=None
            revoked.set()
        worker=threading.Thread(target=revoke,daemon=True)
        worker.start()
        connection=self.store.connect
        @contextmanager
        def traced():
            with connection() as db:
                def trace(statement):
                    if statement.strip().upper()=="COMMIT":
                        entered.set()
                        ordering.append(attempted.wait(2))
                        ordering.append(revoked.wait(.10))
                db.set_trace_callback(trace)
                yield db
        try:
            with patch.object(self.store,"connect",traced):
                self.assertTrue(self.readings.record(self.fence,result.decision,completed_at_ms=done,
                                                    lease_check=lease))
        finally:
            entered.set()
            worker.join(3)
        self.assertEqual(ordering,[True,False])
        self.assertTrue(revoked.is_set())
        self.assertFalse(lease())
        self.assertEqual(self.readings.last_accepted(METER).total_ml,1_100_000)

    def test_unconfirmed_or_stale_fence_and_expired_deadline_fail_closed(self):
        from reader.phase_runtime import PhaseAdapterConflict
        import time
        vision=self.vision()
        with self.assertRaises(PhaseAdapterConflict):
            vision.observe(self.reference,self.reference,{**self.config,"revision":self.config["revision"]+1},
                 self.fence,sequence=self.fence.first_sequence,observed_at_ms=1_000)
        with self.assertRaises(TimeoutError):
            vision.observe(self.reference,self.reference,self.config,self.fence,
                sequence=self.fence.first_sequence,observed_at_ms=1_000,deadline=time.monotonic()-1)

if __name__=="__main__":
    unittest.main()
