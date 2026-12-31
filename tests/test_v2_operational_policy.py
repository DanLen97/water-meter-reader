"""Synthetic deterministic V2 evidence policy, never a physical model accuracy test."""
from dataclasses import replace
import unittest

from reader.consensus import (Region, Layout, RegionEvidence, Frame, Attempt,
                              Confirmed, Watermark, Snapshot, Policy, Status,
                              Reason, evaluate_burst)
from reader.operational_identity import V2_OPERATIONAL_POLICY

REGIONS=tuple(Region(f"digit-{i}",10**(7-i),"roller") for i in range(8))
LAYOUT=Layout("cal-1",1,REGIONS)
BASE=Snapshot("meter","cal-1","source-1",Confirmed(100,100,0),Watermark())
POLICY=Policy(36_000,3,900_000,900_000,100,5000,2000,20000,50,15000,3,
              adapter_policy_id=V2_OPERATIONAL_POLICY.policy_id)


def frame(value,at,seq,*,layout=LAYOUT):
    resolved=tuple(RegionEvidence(r.id,(value//r.weight_ml%10)*r.weight_ml,None,"resolved",raw_score_ppm=950_000)
                   for r in layout.regions)
    # No calibrated confidence or fabricated alignment/carry/phase score.
    return Frame("meter",layout.calibration_revision,"source-1",f"capture-{seq}",seq,at,resolved,None,False,
                 registration_gate=True)


def burst(values,times=(1000,2000,3000),seq=1,*,layout=LAYOUT):
    return Attempt(tuple(frame(value,t,seq+i,layout=layout) for i,(value,t) in enumerate(zip(values,times))),
                   min(times),max(times),True)


class OperationalPolicyTests(unittest.TestCase):
    def test_exact_static_raw_burst_preserves_native_event_and_no_calibrated_quality(self):
        d=evaluate_burst(BASE,LAYOUT,burst([101]*3),POLICY)
        self.assertEqual(d.status,Status.ACCEPTED)
        self.assertEqual((d.accepted.raw_ml,d.accepted.total_ml,d.accepted.observed_at_ms),(101,101,3000))
        self.assertEqual(d.watermark,Watermark(3,3000))
        self.assertTrue(all(c.minimum_confidence_ppm is None and c.alignment_ppm is None and
                            c.minimum_raw_score_ppm==950_000 and c.registration_gate is True for c in d.candidates))

    def test_complete_raw_gate_cannot_be_bypassed_or_used_as_legacy_confidence(self):
        original=burst([101]*3);a,b,c=original.frames
        variants=(replace(b,registration_gate=False),replace(b,alignment_ppm=1_000_000),
                  replace(b,carry_coherent=True),replace(b,wrap_side="before"),
                  replace(b,regions=(replace(b.regions[0],raw_score_ppm=899_999),*b.regions[1:])),
                  replace(b,regions=(replace(b.regions[0],confidence_ppm=999_999),*b.regions[1:])),
                  replace(b,regions=(replace(b.regions[0],status="unknown",contribution_ml=None),*b.regions[1:])),
                  replace(b,regions=(replace(b.regions[0],raw_score_ppm=True),*b.regions[1:])),
                  replace(b,regions=(b.regions[0],)*8))
        for invalid in variants:
            with self.subTest(invalid=invalid):
                d=evaluate_burst(BASE,LAYOUT,replace(original,frames=(a,invalid,c)),POLICY)
                self.assertIs(d.status,Status.REJECTED);self.assertIsNone(d.accepted)
        lower=replace(POLICY,min_confidence_ppm=1)
        d=evaluate_burst(BASE,LAYOUT,replace(original,frames=(a,variants[4],c)),lower)
        self.assertEqual(d.reason,Reason.REGION_CONFIDENCE)
        self.assertEqual(evaluate_burst(BASE,LAYOUT,original,replace(POLICY,adapter_policy_id=None)).status,Status.REJECTED)
        with self.assertRaises(ValueError):replace(POLICY,adapter_policy_id="unapproved")
        for unsupported in (replace(LAYOUT,regions=REGIONS[1:]),replace(LAYOUT,regions=(*REGIONS[:-1],replace(REGIONS[-1],kind="dial")))):
            self.assertEqual(evaluate_burst(BASE,unsupported,burst([101]*3,layout=unsupported),POLICY).status,Status.REJECTED)

    def test_exact_agreement_and_native_clock_replay_flow_backward_gap(self):
        d=evaluate_burst(BASE,LAYOUT,burst([101,102,102]),POLICY)
        self.assertEqual((d.status,d.reason,d.accepted),(Status.REJECTED,Reason.BURST_DISAGREEMENT,None))
        self.assertEqual(d.watermark,Watermark(3,3000))
        self.assertEqual(evaluate_burst(BASE,LAYOUT,burst([200]*3),POLICY).reason,Reason.FLOW)
        self.assertEqual(evaluate_burst(BASE,LAYOUT,burst([99]*3),POLICY).reason,Reason.BACKWARD)
        d=evaluate_burst(BASE,LAYOUT,replace(burst([101]*3),clock_verified=False),POLICY)
        self.assertEqual((d.reason,d.watermark),(Reason.CLOCK_UNVERIFIED,BASE.watermark))
        original=burst([101]*3);a,b,c=original.frames
        self.assertEqual(evaluate_burst(BASE,LAYOUT,replace(original,frames=(a,replace(b,capture_id=a.capture_id),c)),POLICY).reason,Reason.REPLAY)
        self.assertEqual(evaluate_burst(BASE,LAYOUT,burst([101]*3,times=(1000,1050,3000)),POLICY).reason,Reason.CAPTURES_TOO_CLOSE)
        d=evaluate_burst(BASE,LAYOUT,burst([300]*3,times=(20000,21000,22000)),POLICY)
        self.assertEqual((d.status,d.reason),(Status.CORROBORATION_REQUIRED,Reason.LONG_GAP))
        confirmed=evaluate_burst(replace(BASE,watermark=d.watermark),LAYOUT,
                                 burst([300]*3,times=(23000,24000,25000),seq=4),POLICY,d.provisional)
        self.assertEqual((confirmed.status,confirmed.accepted.raw_ml),(Status.ACCEPTED,300))
