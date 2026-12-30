"""Literal synthetic tests at the complete-burst acceptance seam."""
from dataclasses import replace
import unittest
from reader.consensus import (Region, Layout, RegionEvidence, Frame, Attempt,
                              Confirmed, Watermark, Snapshot, Policy, Status,
                              Reason, evaluate_burst)

LAYOUT = Layout("cal-1", 1, (Region("high", 100, "roller"), Region("low", 10, "roller"), Region("dial", 1, "dial")))
POLICY = Policy(max_ml_per_hour=36_000, frame_count=3, min_confidence_ppm=900_000,
                min_alignment_ppm=900_000, min_spacing_ms=100, max_burst_span_ms=5_000,
                max_capture_age_ms=2_000, long_gap_ms=20_000, substantial_jump_ml=50,
                corroboration_window_ms=15_000, wrap_window_ml=3)
BASE = Snapshot("meter", "cal-1", "source-1", Confirmed(100, 100, 0), Watermark())


def frame(value, at, seq, *, layout=LAYOUT, wrap=None, meter="meter", acquisition="source-1"):
    evidence = tuple(RegionEvidence(region.id, (value // region.weight_ml % 10)*region.weight_ml,
                                    990_000, "resolved") for region in layout.regions)
    return Frame(meter, layout.calibration_revision, acquisition, f"capture-{seq}", seq, at,
                 evidence, 990_000, True, wrap)


def burst(values, times=(1000, 2000, 3000), seq=1, *, layout=LAYOUT, wraps=(None,None,None)):
    return Attempt(tuple(frame(value, at, seq+i, layout=layout, wrap=side)
                         for i,(value,at,side) in enumerate(zip(values,times,wraps))),
                   min(times), max(times), True)


class ConsensusTests(unittest.TestCase):
    def test_exact_complete_progress_produces_accepted_event(self):
        decision=evaluate_burst(BASE,LAYOUT,burst([101,103,109]),POLICY)
        self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertEqual(decision.reason,Reason.COHERENT)
        self.assertEqual((decision.accepted.raw_ml,decision.accepted.total_ml,decision.accepted.observed_at_ms), (109,109,3000))
        self.assertEqual(decision.watermark,Watermark(3,3000))
        self.assertIsNone(decision.provisional)
        self.assertEqual(BASE.confirmed,Confirmed(100,100,0))

    def test_partial_ambiguous_or_incoherent_components_never_assemble(self):
        start=burst([101,102,103]); original=start.frames[1]
        wrong=[(replace(original,regions=original.regions[:2]),Reason.REGIONS),
               (replace(original,regions=(original.regions[0],)*3),Reason.REGIONS),
               (replace(original,regions=(replace(original.regions[0],region_id="foreign"),*original.regions[1:])),Reason.REGIONS),
               (replace(original,regions=(replace(original.regions[0],status="partial_turn",contribution_ml=None),*original.regions[1:])),Reason.REGION_UNRESOLVED),
               (replace(original,regions=(replace(original.regions[0],contribution_ml=150),*original.regions[1:])),Reason.REGION_SIGNIFICANCE),
               (replace(original,regions=(replace(original.regions[0],contribution_ml=True),*original.regions[1:])),Reason.REGION_SIGNIFICANCE),
               (replace(original,regions=(replace(original.regions[0],confidence_ppm=None),*original.regions[1:])),Reason.REGION_CONFIDENCE),
               (replace(original,regions=(replace(original.regions[0],confidence_ppm=899999),*original.regions[1:])),Reason.REGION_CONFIDENCE),
               (replace(original,alignment_ppm=899999),Reason.ALIGNMENT),
               (replace(original,carry_coherent=False),Reason.CARRY)]
        for bad,reason in wrong:
            with self.subTest(reason=reason):
                d=evaluate_burst(BASE,LAYOUT,replace(start,frames=(start.frames[0],bad,start.frames[2])),POLICY)
                self.assertEqual((d.status,d.reason,d.accepted,d.provisional),(Status.REJECTED,reason,None,None))
                self.assertEqual(d.watermark,Watermark(3,3000))

    def test_identity_clock_and_fresh_capture_envelope(self):
        sample=burst([101,102,103]); f1,f2,f3=sample.frames
        cases=[(replace(BASE,confirmed=None),sample,Reason.BASELINE_REQUIRED),
               (replace(BASE,confirmed=Confirmed(1000,1000,0)),sample,Reason.INVALID_BASELINE),
               (replace(BASE,calibration_revision="old"),sample,Reason.CONFIGURATION_CHANGED),
               (BASE,replace(sample,clock_verified=False),Reason.CLOCK_UNVERIFIED),
               (BASE,replace(sample,completed_at_ms=2000),Reason.INVALID_CAPTURE),
               (BASE,replace(sample,frames=(f1,f2)),Reason.INCOMPLETE_BURST),
               (BASE,replace(sample,frames=(f1,replace(f2,meter_id="other"),f3)),Reason.CAPTURE_IDENTITY),
               (BASE,replace(sample,frames=(f1,replace(f2,acquisition_revision="old-source"),f3)),Reason.CAPTURE_IDENTITY),
               (BASE,replace(sample,frames=(f1,replace(f2,capture_sequence=True),f3)),Reason.INVALID_CAPTURE),
               (BASE,replace(sample,frames=(f1,replace(f2,capture_id=f1.capture_id),f3)),Reason.REPLAY),
               (replace(BASE,watermark=Watermark(1,1000)),sample,Reason.REPLAY),
               (BASE,replace(sample,frames=(f1,replace(f2,observed_at_ms=1000),f3)),Reason.NONMONOTONIC_CAPTURE),
               (BASE,burst([101,102,103],times=(1000,1050,3000)),Reason.CAPTURES_TOO_CLOSE),
               (BASE,burst([101,102,103],times=(1000,2000,7000)),Reason.BURST_TOO_LONG),
               (BASE,replace(sample,completed_at_ms=5001),Reason.STALE_CAPTURE)]
        for snapshot,attempt,reason in cases:
            with self.subTest(reason=reason):
                result=evaluate_burst(snapshot,LAYOUT,attempt,POLICY)
                self.assertEqual((result.status,result.reason,result.accepted),(Status.REJECTED,reason,None))
        foreign=evaluate_burst(BASE,LAYOUT,replace(sample,frames=(f1,replace(f2,meter_id="other",capture_sequence=999),f3)),POLICY)
        self.assertEqual(foreign.watermark,Watermark(3,3000),"An unbound sequence must not poison this meter")
        future=evaluate_burst(BASE,LAYOUT,replace(sample,frames=(f1,replace(f2,observed_at_ms=999999),f3)),POLICY)
        self.assertEqual(future.watermark,Watermark(3,3000),"A future timestamp must not poison its watermark")

    def test_rejection_preserves_baseline_and_fresh_retry_recovers(self):
        bad=evaluate_burst(BASE,LAYOUT,burst([101,150,151]),POLICY)
        self.assertEqual((bad.reason,bad.accepted),(Reason.FLOW,None))
        self.assertEqual(bad.watermark,Watermark(3,3000))
        after=replace(BASE,watermark=bad.watermark)
        self.assertEqual(evaluate_burst(after,LAYOUT,burst([101,102,103]),POLICY).reason,Reason.REPLAY)
        recovered=evaluate_burst(after,LAYOUT,burst([120,121,122],times=(4000,5000,6000),seq=4),POLICY)
        self.assertEqual((recovered.status,recovered.accepted.total_ml,recovered.accepted.observed_at_ms),(Status.ACCEPTED,122,6000))
        self.assertEqual(after.confirmed,BASE.confirmed)

    def test_exact_flow_bound_adjacent_and_final_observation_time(self):
        boundary=burst([101,102,103],times=(100,200,300))
        result=evaluate_burst(BASE,LAYOUT,replace(boundary,completed_at_ms=2000),POLICY)
        self.assertEqual((result.accepted.total_ml,result.accepted.observed_at_ms),(103,300))
        for values in ([102,102,103],[101,103,104]):
            with self.subTest(values=values):
                d=evaluate_burst(BASE,LAYOUT,burst(values,times=(100,200,300)),POLICY)
                self.assertEqual((d.reason,d.accepted),(Reason.FLOW,None))
        stationary=evaluate_burst(BASE,LAYOUT,burst([100,100,100]),POLICY)
        self.assertEqual(stationary.accepted.total_ml,100)
        decimal=evaluate_burst(replace(BASE,confirmed=Confirmed(198,198,0)),LAYOUT,burst([199,200,201]),POLICY)
        self.assertEqual(decimal.accepted.total_ml,201)

    def test_true_rollover_requires_witnessed_boundary_and_no_multiple_wrap_ambiguity(self):
        wrap_layout=replace(LAYOUT,capacity_ml=1000)
        prior=replace(BASE,confirmed=Confirmed(997,1997,0))
        good=burst([999,0,1],layout=wrap_layout,wraps=("before","after",None))
        d=evaluate_burst(prior,wrap_layout,good,POLICY)
        self.assertEqual((d.status,d.accepted.raw_ml,d.accepted.total_ml),(Status.ACCEPTED,1,2001))
        cases=[(LAYOUT,burst([999,0,1]),Reason.BACKWARD),
               (wrap_layout,burst([999,0,1],layout=wrap_layout),Reason.ROLLOVER),
               (wrap_layout,burst([0,1,2],layout=wrap_layout,wraps=("after",None,None)),Reason.ROLLOVER),
               (wrap_layout,burst([999,0,1],times=(100000,101000,102000),layout=wrap_layout,wraps=("before","after",None)),Reason.MULTIPLE_WRAPS)]
        for configured,attempt,reason in cases:
            with self.subTest(reason=reason):
                r=evaluate_burst(prior,configured,attempt,POLICY)
                self.assertEqual((r.reason,r.accepted),(reason,None))
        false=evaluate_burst(BASE,wrap_layout,burst([99,100,101],layout=wrap_layout),POLICY)
        self.assertEqual(false.reason,Reason.ROLLOVER)
        overflow=evaluate_burst(replace(BASE,confirmed=Confirmed(100,9_223_372_036_854_775_807,0)),LAYOUT,burst([101,102,103]),POLICY)
        self.assertEqual(overflow.reason,Reason.OVERFLOW)

    def test_long_gap_second_fresh_burst_recovers_but_inconsistent_or_expired_does_not(self):
        first=evaluate_burst(BASE,LAYOUT,burst([300,301,302],times=(20000,21000,22000)),POLICY)
        self.assertEqual((first.status,first.reason,first.accepted),(Status.CORROBORATION_REQUIRED,Reason.LONG_GAP,None))
        self.assertIsNotNone(first.provisional)
        consumed=replace(BASE,watermark=first.watermark)
        next_burst=burst([303,304,305],times=(23000,24000,25000),seq=4)
        # Restart discards unaccepted provisional; second burst alone is insufficient.
        self.assertEqual(evaluate_burst(consumed,LAYOUT,next_burst,POLICY).status,Status.CORROBORATION_REQUIRED)
        accepted=evaluate_burst(consumed,LAYOUT,next_burst,POLICY,first.provisional)
        self.assertEqual((accepted.status,accepted.accepted.total_ml),(Status.ACCEPTED,305))
        for next_attempt in (burst([200,201,202],times=(23000,24000,25000),seq=4),
                             burst([400,401,402],times=(40000,41000,42000),seq=4)):
            with self.subTest(next_attempt=next_attempt):
                self.assertEqual(evaluate_burst(consumed,LAYOUT,next_attempt,POLICY,first.provisional).status,Status.CORROBORATION_REQUIRED)
        changed_policy=replace(POLICY,min_confidence_ppm=950_000)
        self.assertEqual(evaluate_burst(consumed,LAYOUT,next_burst,changed_policy,first.provisional).status,Status.CORROBORATION_REQUIRED)

    def test_explicit_layout_rejects_overlap_and_finer_unproven_dial_contribution(self):
        for regions in ((Region("x",1,"roller"),Region("y",1,"dial")),
                        (Region("x",1,"roller"),Region("y",100,"dial")),
                        (Region("x",True,"roller"),),
                        (Region("x",1,"other"),)):
            with self.subTest(regions=regions), self.assertRaises(ValueError):
                Layout("cal-1",1,regions)
        layout=Layout("cal-1",1000,(Region("roller",10000,"roller"),Region("pointer",1000,"dial")))
        prior=replace(BASE,confirmed=Confirmed(10000,10000,0))
        attempt=burst([11000,12000,13000],layout=layout)
        altered=replace(attempt.frames[1],regions=(attempt.frames[1].regions[0],replace(attempt.frames[1].regions[1],contribution_ml=2500)))
        decision=evaluate_burst(prior,layout,replace(attempt,frames=(attempt.frames[0],altered,attempt.frames[2])),replace(POLICY,max_ml_per_hour=3_600_000))
        self.assertEqual((decision.reason,decision.accepted),(Reason.REGION_SIGNIFICANCE,None))

    def test_owner_numeric_failures_and_rollover_never_emit_false_measurements(self):
        layout=Layout("cal-1",1000,tuple(Region(str(i),1000*10**i,"roller") for i in range(6)))
        policy=replace(POLICY,max_ml_per_hour=3_600_000,wrap_window_ml=3000)
        prior=replace(BASE,confirmed=Confirmed(19_990_000,19_990_000,0))
        sink=[]
        for values,times,seq,expected in (([10_000_000]*3,(10_000,11_000,12_000),1,Reason.BACKWARD),
                                         ([29_003_000]*3,(14_000,15_000,16_000),4,Reason.FLOW)):
            d=evaluate_burst(prior,layout,burst(values,times=times,seq=seq,layout=layout),policy)
            if d.accepted is not None: sink.append(d.accepted.total_ml)
            self.assertEqual((d.reason,d.accepted),(expected,None))
            prior=replace(prior,watermark=d.watermark)
        self.assertEqual(prior.confirmed,Confirmed(19_990_000,19_990_000,0))
        self.assertEqual(sink,[])
        d=evaluate_burst(prior,layout,burst([20_001_000,20_002_000,20_003_000],times=(17_000,18_000,19_000),seq=7,layout=layout),policy)
        if d.accepted: sink.append(d.accepted.total_ml)
        self.assertEqual(sink,[20_003_000])
        wrap_layout=replace(layout,capacity_ml=1_000_000_000)
        wrap_prior=replace(BASE,confirmed=Confirmed(999_990_000,999_990_000,0))
        d=evaluate_burst(wrap_prior,wrap_layout,burst([999_999_000,0,3_000],times=(10_000,11_000,14_000),layout=wrap_layout,wraps=("before","after",None)),policy)
        self.assertEqual((d.accepted.raw_ml,d.accepted.total_ml),(3_000,1_000_003_000))
        sink.append(d.accepted.total_ml)
        self.assertEqual(sink,[20_003_000,1_000_003_000])

    def test_candidate_diagnostics_are_separate_from_accepted_event(self):
        start=burst([101,150,151])
        d=evaluate_burst(BASE,LAYOUT,start,POLICY)
        self.assertEqual(d.reason,Reason.FLOW)
        self.assertIsNone(d.accepted)
        self.assertEqual([c.raw_ml for c in d.candidates],[101,150,151])
        self.assertEqual(d.candidates[0].minimum_confidence_ppm,990000)
        self.assertEqual(d.candidates[0].capture_id,"capture-1")
        malformed=replace(start,frames=(start.frames[0],replace(start.frames[1],regions=()),start.frames[2]))
        d=evaluate_burst(BASE,LAYOUT,malformed,POLICY)
        self.assertEqual(d.reason,Reason.REGIONS)
        self.assertIsNone(d.accepted)
        self.assertEqual([c.raw_ml for c in d.candidates],[101])

    def test_corroboration_cannot_reuse_capture_identity_with_new_sequence(self):
        first=evaluate_burst(BASE,LAYOUT,burst([300,301,302],times=(20000,21000,22000)),POLICY)
        after=replace(BASE,watermark=first.watermark)
        second=burst([303,304,305],times=(23000,24000,25000),seq=4)
        forged=replace(second,frames=(replace(second.frames[0],capture_id="capture-1"),*second.frames[1:]))
        decision=evaluate_burst(after,LAYOUT,forged,POLICY,first.provisional)
        self.assertEqual((decision.reason,decision.accepted,decision.provisional),(Reason.REPLAY,None,None))

    def test_long_gap_wrapping_not_combined_without_separate_proof(self):
        layout=replace(LAYOUT,capacity_ml=1000)
        prior=replace(BASE,confirmed=Confirmed(997,997,0))
        policy=replace(POLICY,long_gap_ms=2000,substantial_jump_ml=1)
        attempt=burst([999,0,1],layout=layout,wraps=("before","after",None))
        decision=evaluate_burst(prior,layout,attempt,policy)
        self.assertEqual((decision.reason,decision.accepted,decision.provisional),(Reason.LONG_GAP_WRAP,None,None))

    def test_bad_clock_future_capture_and_empty_attempt_do_not_advance_confirmed(self):
        start=burst([101,102,103]); invalid=replace(start,clock_verified=False)
        d=evaluate_burst(BASE,LAYOUT,invalid,POLICY)
        self.assertEqual((d.reason,d.watermark,d.accepted),(Reason.CLOCK_UNVERIFIED,Watermark(),None))
        d=evaluate_burst(BASE,LAYOUT,Attempt((),1000,2000,True),POLICY)
        self.assertEqual((d.reason,d.watermark,d.accepted),(Reason.INCOMPLETE_BURST,Watermark(),None))
        f1,f2,f3=start.frames
        d=evaluate_burst(BASE,LAYOUT,replace(start,frames=(f1,replace(f2,capture_sequence=1),f3)),POLICY)
        self.assertEqual((d.reason,d.accepted),(Reason.NONMONOTONIC_CAPTURE,None))
        self.assertEqual(BASE.confirmed,Confirmed(100,100,0))
        for changes in (dict(frame_count=1),dict(min_spacing_ms=3000),dict(max_ml_per_hour=True),dict(min_confidence_ppm=0)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(POLICY,**changes)

    def test_signed_64bit_limit_and_manual_offset_are_exact(self):
        # A distinct cumulative offset (e.g. a future owner-confirmed replacement)
        # must not be reconstructed from raw modulo capacity. Replacement itself
        # is deliberately outside this module.
        prior=replace(BASE,confirmed=Confirmed(100,2_000,0))
        decision=evaluate_burst(prior,LAYOUT,burst([101,102,103]),POLICY)
        self.assertEqual((decision.accepted.raw_ml,decision.accepted.total_ml),(103,2003))
        overflow=replace(BASE,confirmed=Confirmed(100,9_223_372_036_854_775_806,0))
        result=evaluate_burst(overflow,LAYOUT,burst([101,102,103]),POLICY)
        self.assertEqual((result.reason,result.accepted),(Reason.OVERFLOW,None))

    def test_inconsistent_persisted_watermark_fails_closed(self):
        for watermark in (Watermark(0,1000),Watermark(1,-1)):
            with self.subTest(watermark=watermark):
                d=evaluate_burst(replace(BASE,watermark=watermark),LAYOUT,burst([101,102,103]),POLICY)
                self.assertEqual((d.reason,d.accepted),(Reason.INVALID_BASELINE,None))

    def test_ambiguous_full_cycle_rejected_even_without_raw_decrease(self):
        layout=replace(LAYOUT,capacity_ml=1000)
        attempt=burst([101,102,103],times=(100000,101000,102000),layout=layout)
        d=evaluate_burst(BASE,layout,attempt,POLICY)
        self.assertEqual((d.reason,d.accepted),(Reason.MULTIPLE_WRAPS,None))

    def test_forged_incoherent_provisional_cannot_authorize_second_burst(self):
        first=evaluate_burst(BASE,LAYOUT,burst([300,301,302],times=(20000,21000,22000)),POLICY)
        after=replace(BASE,watermark=first.watermark)
        # The previous burst must itself have been within physical flow from
        # the same confirmed baseline. This fabricated evidence exceeds it.
        forged=replace(first.provisional,last=Confirmed(325,325,22000))
        attempt=burst([325,326,327],times=(23000,24000,25000),seq=4)
        decision=evaluate_burst(after,LAYOUT,attempt,POLICY,forged)
        self.assertEqual((decision.status,decision.accepted),(Status.CORROBORATION_REQUIRED,None))

if __name__ == "__main__": unittest.main()
