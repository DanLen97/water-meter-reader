"""Synthetic V2 local invalid peak recovery; no physical captures or weights."""
import time
import unittest
from PIL import Image
from reader.window_model import _localized_invalid_peak, WindowRegion
from reader.window_operational import operational_regions
from reader.region_crop import confirmed_geometry
import test_v2_optical_gate as optical
from test_v2_operational_runtime import EightDigitSession
from test_window_model import model

class OffsetSession(EightDigitSession):
    def __init__(self, offset, extra=False):
        super().__init__()
        self.offset=offset
        self.extra=extra

    def run(self,names,inputs):
        tensors=dict(zip(names,super().run(names,inputs)))
        tensors["center_offset"][0,29]=self.offset
        if self.extra:
            tensors["presence"][0,32]=20
        return [tensors[name] for name in names]

class LocalPeakTests(unittest.TestCase):
    setUp=optical.OpticalGateTests.setUp
    def recognize(self, offset, extra=False):
        frame,_=confirmed_geometry(self.configuration)
        session=model(OffsetSession(offset,extra))
        self.addCleanup(session.close)
        return session.recognize_reference(Image.new("RGB",(frame.width,frame.height)),self.configuration,time.monotonic()+3)

    def test_slight_invalid_offset_preserves_only_other_actual_regions(self):
        observations=self.recognize(.5012)
        self.assertEqual(len(observations),8)
        bad=observations[2]
        self.assertEqual(bad.evidence.reason,"window_center_offset_invalid")
        self.assertIsNone(bad.raw_candidate)
        self.assertIsNone(bad.raw_confidence)
        self.assertIsNone(bad.center_index)
        self.assertEqual(bad.center_count,8)
        self.assertTrue(all(o.raw_candidate is not None and o.center_count==8 for i,o in enumerate(observations) if i!=2))
        self.assertIsNone(operational_regions(observations,self.configuration,self.layout))

    def test_large_invalid_or_extra_remains_globally_rejected(self):
        for observations in (self.recognize(.7),self.recognize(.5012,extra=True)):
            self.assertTrue(all(o.raw_candidate is None and o.evidence.reason=="window_center_ambiguous" for o in observations))

    def test_nominal_and_actual_cross_region_or_off_center_cannot_localize(self):
        regions=(WindowRegion("a",0,0,20),WindowRegion("b",-1,20,40))
        self.assertIsNone(_localized_invalid_peak(regions,4,.5012))
        self.assertIsNone(_localized_invalid_peak(regions,0,-.5012))

from dataclasses import replace
from reader.roller_corroboration import Capture,Wheel,RollerContext,roller_proof,serialize_context,deserialize_context
from reader.physics_context import Identity,Prior,Limits,BASE_POLICY

def fixture(last_index=1):
    identity=Identity("meter","source","calibration","acquisition","manual","config")
    prior=Prior(identity,"anchor",12345670,12345670,10000,10,BASE_POLICY,("a"*64,"b"*64),10000)
    limits=Limits(1,3600,2,1000,120000,120000,86400000,None)
    bounds=tuple((48*i,48*(i+1)) for i in range(8))
    # Last actually observed at selected index, high-order place absent in
    # that same image; other frame supplies high-order class.
    frames=[]
    for i in range(2):
        missing=0 if i==last_index else 7
        wheels=tuple(Wheel(j,"absent",None,None,None,None,None) if j==missing else
                     Wheel(j,"matched",n,950000,750000,j*12+5,0.)
                     for j,n in enumerate(map(int,"12345671")))
        frames.append(Capture(identity,f"frame-{i}",11+i,11000+i*1000,str(i)*64,True,wheels,11000+i*1000,7))
    return RollerContext(identity,prior,10,10000,limits,True,10500,12500,tuple(frames),"session",bounds)

class RollerProofTests(unittest.TestCase):
    def test_complementary_actual_captures_both_orders(self):
        for index in (0,1):
            c=fixture(index); proof=roller_proof(c)
            self.assertIsNotNone(proof)
            self.assertEqual(proof.observation_index,index)
            self.assertEqual(proof.raw_ml,12345671)
            self.assertEqual(proof.sources[0],2 if index==0 else 1)
            self.assertEqual(proof.sources[-1],1 if index==0 else 2)
            self.assertEqual(proof.sources.count(3),6)
            self.assertEqual(deserialize_context(serialize_context(c)),c)

    def test_slight_invalid_local_peak_is_not_selected_and_conflict_rejected(self):
        c=fixture();f=c.frames[1]
        invalid=Wheel(0,"invalid_offset",1,970000,800000,5,.5012)
        f=replace(f,wheels=(invalid,*f.wheels[1:]),center_count=8)
        self.assertIsNotNone(roller_proof(replace(c,frames=(c.frames[0],f))))
        for bad in (replace(invalid,offset=.7),replace(invalid,center_index=11),replace(invalid,raw_class=2),
                    replace(invalid,center_index=f.wheels[1].center_index)):
            self.assertIsNone(roller_proof(replace(c,frames=(c.frames[0],replace(f,wheels=(bad,*f.wheels[1:]))))))

    def test_weak_visible_conflict_absent_both_and_carry_fail(self):
        c=fixture();a,b=c.frames
        weak=Wheel(0,"matched",1,750000,750000,5,0.)
        b=replace(b,wheels=(weak,*b.wheels[1:]),center_count=8)
        self.assertIsNotNone(roller_proof(replace(c,frames=(a,b))))
        self.assertIsNone(roller_proof(replace(c,frames=(a,replace(b,wheels=(replace(weak,raw_class=2),*b.wheels[1:]))))))
        self.assertIsNone(roller_proof(replace(c,frames=(replace(a,wheels=(c.frames[1].wheels[0],*a.wheels[1:]),center_count=6),c.frames[1]))))
        p=replace(c.prior,raw_ml=19999999,total_ml=19999999)
        self.assertIsNone(roller_proof(replace(c,prior=p)))

    def test_clock_replay_anchor_or_long_gap_rejected(self):
        c=fixture();a,b=c.frames
        for changes in ({"clock_verified":False},{"prior":replace(c.prior,policy_id="assisted")},
                        {"frames":(a,replace(b,digest=a.digest))},{"limits":replace(c.limits,long_gap_ms=2000)},
                        {"limits":replace(c.limits,capacity_ml=100000000)},
                        {"frames":(a,replace(b,identity=replace(c.identity,source="foreign")))},
                        {"frames":(a,replace(b,time_ms=a.time_ms))}):
            self.assertIsNone(roller_proof(replace(c,**changes)))

    def test_exact_carry_quantization_margin_even_when_selected_raw_does_not_change(self):
        c=fixture(1);a,b=c.frames
        # Both secure last wheels see 9. Missing tens at second capture.
        # The raw value is still the exact prior, but possible carry into the
        # missing higher position disables corroboration independently of flow.
        prior=replace(c.prior,raw_ml=12345679,total_ml=12345679)
        aa=list(a.wheels);bb=list(b.wheels)
        aa[-1]=Wheel(7,"matched",9,950000,750000,89,0.)
        bb[-1]=replace(bb[-1],raw_class=9)
        bb[0]=replace(aa[0])
        bb[6]=Wheel(6,"absent",None,None,None,None,None)
        a=replace(a,wheels=tuple(aa),center_count=8);b=replace(b,wheels=tuple(bb))
        modified=replace(c,prior=prior,frames=(a,b))
        self.assertIsNone(roller_proof(modified))
        # Moving the last digits away from the boundary proves invariance,
        # without requiring the same raw value as the independent prior.
        prior=replace(prior,raw_ml=12345671,total_ml=12345671)
        a=replace(a,wheels=(*a.wheels[:-1],replace(a.wheels[-1],raw_class=1)))
        b=replace(b,wheels=(*b.wheels[:-1],replace(b.wheels[-1],raw_class=1)))
        self.assertIsNotNone(roller_proof(replace(c,prior=prior,frames=(a,b))))

    def test_sole_secure_source_threshold_layout_and_malformed_serialization(self):
        c=fixture();a,b=c.frames
        for changes in ({"raw_score_ppm":949999},{"presence_ppm":749999},{"center_index":True},
                        {"raw_class":True},{"offset":float("nan")},{"reason":"unknown"}):
            self.assertIsNone(roller_proof(replace(c,frames=(a,replace(b,wheels=(*b.wheels[:-1],replace(b.wheels[-1],**changes)))))))
        self.assertIsNone(roller_proof(replace(c,bounds=((0.,50.),*c.bounds[1:]))))
        self.assertIsNone(roller_proof(replace(c,bounds=(("invalid",48),*c.bounds[1:]))))
        self.assertIsNone(deserialize_context(serialize_context(c)+" "))
        self.assertIsNone(deserialize_context("x"*32769))

    def test_native_fused_acceptance_is_not_complete_candidate(self):
        from reader.consensus import Layout,Region,Snapshot,Confirmed,Watermark,Policy,Status,Reason,evaluate_burst
        from reader.roller_corroboration import ROLLER_POLICY,native_attempt
        c=fixture(0)
        layout=Layout(c.identity.calibration,1,tuple(Region(str(i),10**(7-i),"roller") for i in range(8)))
        snapshot=Snapshot(c.identity.meter,c.identity.calibration,c.identity.acquisition,
            Confirmed(c.prior.raw_ml,c.prior.total_ml,c.prior.time_ms),Watermark(10,10000))
        policy=Policy(3600,2,900000,900000,1000,120000,120000,86400000,10,300000,2,ROLLER_POLICY)
        attempt=native_attempt(c,layout)
        accepted=evaluate_burst(snapshot,layout,attempt,policy,roller_context=c)
        self.assertEqual((accepted.status,accepted.reason),(Status.ACCEPTED,Reason.ROLLER_CORROBORATED))
        self.assertEqual(accepted.candidates,())
        self.assertEqual(accepted.watermark,Watermark(12,12000))
        self.assertEqual(accepted.accepted.capture_sequence,11)
        self.assertEqual(evaluate_burst(snapshot,layout,attempt,policy).status,Status.REJECTED)
        self.assertEqual(evaluate_burst(snapshot,layout,attempt,replace(policy,adapter_policy_id=BASE_POLICY),roller_context=c).status,Status.REJECTED)

    def test_existing_context_and_last_center_policy_priority_even_at_direct_proof(self):
        c=fixture(1);a,b=c.frames
        # Both raw frames complete, only higher-place weak actual match:
        # this belongs to #35 if invariant, not a fused proof.
        a=replace(a,wheels=(*a.wheels[:-1],b.wheels[-1]),center_count=8)
        b=replace(b,wheels=(replace(a.wheels[0],raw_score_ppm=700000),*b.wheels[1:]),center_count=8)
        self.assertIsNone(roller_proof(replace(c,frames=(a,b))))
        # One complete strong frame + peer with only absent last is #42.
        a=c.frames[0];b=replace(c.frames[1],wheels=(a.wheels[0],*c.frames[1].wheels[1:]),center_count=8)
        self.assertIsNone(roller_proof(replace(c,frames=(a,b))))
