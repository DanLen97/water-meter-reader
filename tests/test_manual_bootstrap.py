from dataclasses import replace
import unittest
from reader.manual_bootstrap import BootstrapContext,bootstrap_proof,serialize_context,deserialize_context
from reader.roller_corroboration import Wheel,Capture
from reader.physics_context import Identity,Limits

def fixture():
    identity=Identity("meter","source","calibration","acquisition","manual","config")
    bounds=tuple((48*i,48*(i+1)) for i in range(8))
    frames=tuple(Capture(identity,f"frame-{i}",i+1,11000+i*1000,str(i)*64,True,
        tuple(Wheel(j,"matched",n,(885900 if i==0 else 952100) if j==7 else 900000,750000,j*12+5,0.)
              for j,n in enumerate(map(int,"12345671"))),11000+i*1000,8) for i in range(2))
    return BootstrapContext(identity,12345671,10000,0,-1,Limits(1,3600,2,1000,120000,120000,86400000,None),
        True,10500,10500,12500,frames,"session",bounds)

class BootstrapProofTests(unittest.TestCase):
    def test_exact_weak_and_strong_both_orders(self):
        c=fixture();p=bootstrap_proof(c)
        self.assertEqual((p.raw_ml,p.observation_index,p.weak_score_ppm,p.strong_score_ppm),(12345671,1,885900,952100))
        self.assertEqual(deserialize_context(serialize_context(c)),c)
        a,b=c.frames
        swapped=replace(c,frames=(replace(a,wheels=b.wheels),replace(b,wheels=a.wheels)))
        self.assertEqual(bootstrap_proof(swapped).observation_index,0)

    def test_reject_weak_leading_conflicting_absent_invalid_and_normal_priority(self):
        c=fixture();a,b=c.frames
        for changes in ({"raw_score_ppm":849999},{"raw_score_ppm":900000},{"raw_class":2},{"reason":"absent"},{"offset":.5012},{"presence_ppm":749999}):
            self.assertIsNone(bootstrap_proof(replace(c,frames=(replace(a,wheels=(*a.wheels[:-1],replace(a.wheels[-1],**changes))),b))))
        self.assertIsNone(bootstrap_proof(replace(c,frames=(replace(a,wheels=(replace(a.wheels[0],raw_score_ppm=899999),*a.wheels[1:])),b))))
        self.assertIsNone(bootstrap_proof(replace(c,frames=(a,replace(b,wheels=(*b.wheels[:-1],replace(b.wheels[-1],raw_score_ppm=949999)))))))

    def test_time_rate_replay_and_identity(self):
        c=fixture();a,b=c.frames
        for changes in ({"clock_verified":False},{"baseline_ms":11001},{"baseline_ms":0},{"baseline_ml":12345672},
                        {"baseline_ml":12345670},{"limits":replace(c.limits,long_gap_ms=2000)},
                        {"limits":replace(c.limits,capacity_ml=100000000)},
                        {"frames":(a,replace(b,digest=a.digest))},{"frames":(a,replace(b,identity=replace(c.identity,source="other")))}):
            self.assertIsNone(bootstrap_proof(replace(c,**changes)),changes)
        self.assertIsNone(deserialize_context(serialize_context(c)+" "))

class BootstrapStoreFenceTests(unittest.TestCase):
    def setUp(self):
        import test_operational_provenance as existing
        self.fixture=existing.OperationalStoreTests("test_roller_migration_preserves_existing_events_without_backfill")
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.store=self.fixture.store
        from test_reading_store import METER
        self.meter=METER

    def test_real_manual_edit_invalidates_prepared_bootstrap_and_no_unconfirmed_anchor(self):
        from reader.reading_store import ReadingConflict
        from reader.operational_identity import V2_BOOTSTRAP_POLICY
        from reader.physics_context import operational_limits
        from reader.window_operational import roller_bounds
        from reader.roller_corroboration import native_attempt
        from reader.consensus import Policy,evaluate_burst,Status
        cfg=self.store.get_configuration(self.meter)
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(self.meter,cfg["revision"],"operation",{"operation":{**op,"frames_per_attempt":2},"confirm_baseline":False})
        cfg=self.store.get_configuration(self.meter)
        session="00000000-0000-4000-8000-000000000001:0"
        first=self.fixture.readings.prepare(self.meter,cfg["revision"],2,clock_session=session)
        baseline=first.snapshot.confirmed
        start=baseline.observed_at_ms+500
        fence=self.fixture.readings.prepare(self.meter,cfg["revision"],2,clock_session=session,bootstrap_start=(start,10000))
        self.assertIsNotNone(fence.bootstrap_identity)
        images=self.fixture.burst(fence)
        bounds=roller_bounds(cfg);resolution=fence.layout.resolution_ml
        frames=[]
        for i in range(2):
            wheels=[]
            for j,(left,right) in enumerate(bounds):
                center=int((left+right)/8)
                raw=(baseline.raw_ml//fence.layout.regions[j].weight_ml)%10
                wheels.append(Wheel(j,"matched",raw,885900 if j==7 and i==0 else 952100 if j==7 else 990000,900000,center,0.))
            frames.append(Capture(fence.bootstrap_identity,fence.capture_id(fence.first_sequence+i),fence.first_sequence+i,
                start+1000+i*1000,images[i].digest,True,tuple(wheels),11000+i*1000,8))
        from reader.volume import parse_m3
        limits=operational_limits(fence.layout,2,parse_m3(cfg["operation"]["max_rate_m3_per_hour"]))
        proof=BootstrapContext(fence.bootstrap_identity,baseline.raw_ml,baseline.observed_at_ms,
            fence.snapshot.watermark.sequence,fence.snapshot.watermark.observed_at_ms,limits,True,start,10000,start+2500,tuple(frames),session,bounds)
        self.assertIsNotNone(bootstrap_proof(proof))
        policy=Policy(limits.max_ml_per_hour,2,900000,900000,limits.min_spacing_ms,limits.max_span_ms,limits.max_age_ms,limits.long_gap_ms,
            resolution*10,300000,resolution*2,V2_BOOTSTRAP_POLICY.policy_id)
        decision=evaluate_burst(fence.snapshot,fence.layout,native_attempt(proof,fence.layout),policy,bootstrap_context=proof)
        self.assertEqual(decision.status,Status.ACCEPTED)
        # Actual edit in the durable configuration invalidates the reservation.
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(self.meter,cfg["revision"],"operation",{"operation":{**op,"baseline_m3":"1.235","enabled":False},"confirm_baseline":False})
        self.assertFalse(self.fixture.commit(fence,decision,proof.completed_ms,provenance=V2_BOOTSTRAP_POLICY,images=images,
            clock_session=session,clock_monotonic_ms=frames[-1].monotonic_ms,bootstrap_context=proof))
        self.assertIsNone(self.fixture.readings.last_accepted(self.meter))
        current=self.store.get_configuration(self.meter)
        self.assertFalse(current["operation"]["baseline_confirmed"])
        with self.assertRaises(ReadingConflict):self.fixture.readings.prepare(self.meter,current["revision"],2,clock_session=session)
