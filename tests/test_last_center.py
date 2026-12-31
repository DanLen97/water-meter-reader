"""Synthetic last-center exception seam; no model weights, captures or services."""
from dataclasses import replace
import unittest

from reader.physics_context import Identity, Prior, Limits, Digit, BASE_POLICY
from reader.last_center import Capture, LastCenterContext, last_center_proof


def fixture(complete_index=0):
    identity=Identity("meter","source","calibration","acquisition","manual","config")
    prior=Prior(identity,"independent",12345670,12345670,10000,10,BASE_POLICY,("a"*64,"b"*64),10000)
    limits=Limits(1,3_600_000,2,1000,120000,120000,86400000,None)
    captures=[]
    for i in range(2):
        complete=i==complete_index
        count=8 if complete else 7
        digits=tuple(Digit(j,n,950000 if j==7 else 900000,750000,j,count)
                     for j,n in enumerate(map(int,"12345678"[:count])))
        captures.append(Capture(identity,f"capture-{i}",11+i,11000+i*1000,str(i)*64,
                                True,digits,11000+i*1000,count,not complete,None if complete else "window_center_unmatched"))
    return LastCenterContext(identity,prior,10,10000,limits,True,10500,12500,tuple(captures),"synthetic-session")


class LastCenterProofTests(unittest.TestCase):
    def test_complete_frame_can_be_first_or_second_without_inventing_digit(self):
        for index in (0,1):
            with self.subTest(index=index):
                evidence=fixture(index)
                proof=last_center_proof(evidence)
                self.assertIsNotNone(proof)
                self.assertEqual(proof.complete_index,index)
                self.assertEqual(proof.raw_ml,12345678)
                self.assertEqual(proof.minimum_raw_score_ppm,900000)
                self.assertEqual(proof.complete_last_score_ppm,950000)
                self.assertEqual(len(evidence.frames[1-index].digits),7)

    def test_native_accepts_only_actual_complete_capture_and_consumes_both(self):
        from reader.consensus import Layout,Region,Snapshot,Confirmed,Watermark,Policy,Status,evaluate_burst
        from reader.last_center import LAST_CENTER_POLICY,native_attempt
        for index in (0,1):
            evidence=fixture(index)
            layout=Layout(evidence.identity.calibration,1,tuple(Region(str(i),10**(7-i),"roller") for i in range(8)))
            snapshot=Snapshot(evidence.identity.meter,evidence.identity.calibration,evidence.identity.acquisition,
                Confirmed(evidence.prior.raw_ml,evidence.prior.total_ml,evidence.prior.time_ms),Watermark(10,10000))
            policy=Policy(3600000,2,900000,900000,1000,120000,120000,86400000,10,300000,2,LAST_CENTER_POLICY)
            attempt=native_attempt(evidence,layout)
            decision=evaluate_burst(snapshot,layout,attempt,policy,last_center_context=evidence)
            self.assertEqual(decision.status,Status.ACCEPTED,decision)
            self.assertEqual(len(decision.candidates),1)
            self.assertEqual(decision.accepted.raw_ml,12345678)
            self.assertEqual(decision.accepted.capture_sequence,11+index)
            self.assertEqual(decision.accepted.observed_at_ms,11000+index*1000)
            self.assertEqual(decision.watermark,Watermark(12,12000))
            self.assertEqual(evaluate_burst(snapshot,layout,attempt,replace(policy,adapter_policy_id=BASE_POLICY)).status,Status.REJECTED)
            self.assertEqual(evaluate_burst(snapshot,layout,attempt,policy).status,Status.REJECTED)

    def test_incomplete_or_conflicting_raw_evidence_never_qualifies(self):
        c=fixture()
        full,partial=c.frames
        d=partial.digits[0]
        for modified in (replace(partial,center_count=8),replace(partial,absent_last_center=False),replace(partial,absence_reason="window_center_ambiguous"),
                         replace(partial,digits=partial.digits[1:]),
                         replace(partial,digits=(replace(d,place=7),*partial.digits[1:])),
                         replace(partial,digits=(replace(d,center_index=partial.digits[1].center_index),*partial.digits[1:])),
                         replace(partial,digits=(replace(d,raw_score_ppm=899999),*partial.digits[1:])),
                         replace(partial,digits=(replace(d,raw_class=2),*partial.digits[1:])),
                         replace(partial,registered=False)):
            self.assertIsNone(last_center_proof(replace(c,frames=(full,modified))),modified)
        for last in (replace(full.digits[-1],raw_score_ppm=949999),replace(full.digits[-1],presence_ppm=749999)):
            self.assertIsNone(last_center_proof(replace(c,frames=(replace(full,digits=(*full.digits[:-1],last)),partial))))
        self.assertIsNone(last_center_proof(replace(c,frames=(partial,replace(partial,capture_id="other",sequence=13,time_ms=13000,monotonic_ms=13000)))))
        self.assertIsNone(last_center_proof(replace(c,frames=(full,replace(full,capture_id="other",sequence=12,time_ms=12000,monotonic_ms=12000,digest="2"*64)))))

    def test_prior_identity_clock_replay_rollover_and_age_fail_closed(self):
        c=fixture()
        f0,f1=c.frames
        for prior in (None,replace(c.prior,policy_id="manual"),replace(c.prior,policy_id="own-window-rollover-v2-static-burst-physics-context-v1"),
                      replace(c.prior,policy_id="own-window-rollover-v2-static-burst-last-center-absent-v1"),
                      replace(c.prior,identity=replace(c.identity,source="other"))):
            self.assertIsNone(last_center_proof(replace(c,prior=prior)))
        for frame in (replace(f1,digest=f0.digest),replace(f1,capture_id=f0.capture_id),
                      replace(f1,digest=c.prior.digests[0]),replace(f1,sequence=f0.sequence),
                      replace(f1,time_ms=f0.time_ms),replace(f1,monotonic_ms=f0.monotonic_ms),
                      replace(f1,identity=replace(c.identity,calibration="other"))):
            self.assertIsNone(last_center_proof(replace(c,frames=(f0,frame))))
        for change in ({"clock_verified":False},{"completed_ms":c.completed_ms+120001},
                       {"limits":replace(c.limits,capacity_ml=100000000)},
                       {"limits":replace(c.limits,long_gap_ms=2000)},
                       {"watermark_sequence":11},{"watermark_time_ms":11000},
                       {"prior":replace(c.prior,raw_ml=99999999)}):
            self.assertIsNone(last_center_proof(replace(c,**change)))

    def test_partial_prefix_before_complete_must_be_physically_reachable(self):
        c=fixture(1)
        # Prior at 12345669; rate .5 unit/s, first 1 second cannot
        # reach prefix 12345670 even though later complete raw 12345670 at
        # 2 seconds is exactly flow-plausible.
        prior=replace(c.prior,raw_ml=12345669,total_ml=12345669)
        complete=c.frames[1]
        complete=replace(complete,digits=(*complete.digits[:-1],replace(complete.digits[-1],raw_class=0)))
        c=replace(c,prior=prior,limits=replace(c.limits,max_ml_per_hour=1800),frames=(c.frames[0],complete))
        self.assertIsNone(last_center_proof(c))
        c=replace(c,limits=replace(c.limits,max_ml_per_hour=3600))
        self.assertIsNotNone(last_center_proof(c))
        self.assertIsNone(last_center_proof(replace(c,prior=replace(prior,raw_ml=12345668),limits=replace(c.limits,max_ml_per_hour=1800))))

    def test_complete_frame_exact_flow_and_no_future_timestamp_borrow(self):
        c=fixture(0)
        # Full is 8 raw units above prior, one second after. Rate 28800
        # units/hour permits exactly 8; one smaller rejects even though
        # final incomplete frame occurs a second later.
        c=replace(c,limits=replace(c.limits,max_ml_per_hour=28800))
        self.assertIsNotNone(last_center_proof(c))
        self.assertIsNone(last_center_proof(replace(c,limits=replace(c.limits,max_ml_per_hour=28799))))
