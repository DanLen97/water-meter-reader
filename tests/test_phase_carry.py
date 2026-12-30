"""Independent integer carry fixtures; no model, camera or real samples."""
from dataclasses import replace
import unittest

from reader.consensus import Confirmed,Layout,Policy,Reason,Region,RegionEvidence,Snapshot,Status
from reader.wheel_phase import WheelPhaseEvidence

POLICY=Policy(360_000_000,3,950_000,900_000,1000,20_000,5000,
              24*3600*1000,1_000_000,30_000,200_000)
FULL=Layout("cal",10_000,(Region("hundreds",100_000_000,"roller"),Region("tens",10_000_000,"roller"),
          Region("ones",1_000_000,"roller"),Region("tenths",100_000,"dial"),Region("hundredths",10_000,"dial")))

def settled(digit):
    masses=[0.0]*100
    masses[digit*10]=.98
    return WheelPhaseEvidence("settled_candidate","observed_settled",candidate=digit,phase_tenth=digit*10,
                              raw_phase_tenth=digit*10,group_mass=.98,missing_mass=.02,masses=tuple(masses))

def transition(digit,phase,mass=.98,extra=None):
    idx=10*digit+phase
    masses=[0.0]*100; masses[idx]=mass
    if extra:
        masses[extra[0]]=extra[1]
    total=sum(masses)
    return WheelPhaseEvidence("transition_candidate","observed_adjacent_transition",
        adjacent=(digit,(digit+1)%10),phase_tenth=idx,raw_phase_tenth=idx,
        group_mass=total,missing_mass=1-total,masses=tuple(masses))

def frame(seq,phase,lower,*,capture_id=None):
    from reader.phase_carry import PhaseFrame,WheelObservation
    return PhaseFrame("meter","cal","acq",capture_id or f"capture-{seq}",seq,1000+1000*seq,(
        WheelObservation("hundreds",settled(5)),WheelObservation("tens",settled(3)),
        WheelObservation("ones",phase)),(
        RegionEvidence("tenths",lower[0]*100_000,990_000,"resolved"),
        RegionEvidence("hundredths",lower[1]*10_000,990_000,"resolved")),990_000)

def attempt(frames,prior=530_980_000,layout=FULL,policy=POLICY,total=None):
    from reader.phase_carry import PhaseAttempt,resolve_phase_burst
    snap=Snapshot("meter","cal","acq",Confirmed(prior,prior if total is None else total,1000))
    return resolve_phase_burst(snap,layout,PhaseAttempt(tuple(frames),2000,4500,True),policy)

class PhaseCarryTests(unittest.TestCase):
    def test_integer_wheel_carry_530_99_to_531_00_without_fractional_overlap(self):
        result=attempt([frame(1,transition(0,3),(9,9)),frame(2,transition(0,7),(0,0)),
                        frame(3,settled(1),(0,1))])
        self.assertEqual(result.decision.status,Status.ACCEPTED,result)
        self.assertEqual([c.raw_ml for c in result.decision.candidates],[530_990_000,531_000_000,531_010_000])
        self.assertEqual(result.decision.accepted.total_ml,531_010_000)
        self.assertEqual([next(p.contribution_ml for p in f.regions if p.region_id=="ones")
                          for f in result.frames],[0,1_000_000,1_000_000])

    def test_chained_integer_carry_599_99_to_600_00(self):
        from reader.phase_carry import WheelObservation
        before=replace(frame(1,transition(9,3),(9,9)),wheels=(
            WheelObservation("hundreds",transition(5,3)),WheelObservation("tens",transition(9,3)),
            WheelObservation("ones",transition(9,3))))
        after=replace(frame(2,transition(9,7),(0,0)),wheels=(
            WheelObservation("hundreds",transition(5,7)),WheelObservation("tens",transition(9,7)),
            WheelObservation("ones",transition(9,7))))
        settled_after=replace(frame(3,settled(0),(0,1)),wheels=(
            WheelObservation("hundreds",settled(6)),WheelObservation("tens",settled(0)),
            WheelObservation("ones",settled(0))))
        result=attempt([before,after,settled_after],prior=599_980_000)
        self.assertEqual(result.decision.status,Status.ACCEPTED,result)
        self.assertEqual([c.raw_ml for c in result.decision.candidates],[599_990_000,600_000_000,600_010_000])
        # A carry chain must agree at every place; one mismatching upper
        # phase cannot be repaired using lower evidence or prior value.
        wrong=replace(after,wheels=(WheelObservation("hundreds",transition(5,3)),*after.wheels[1:]))
        self.assertEqual(attempt([before,wrong,settled_after],prior=599_980_000).reason,"phase_carry_mismatch")

    def test_phase_carry_mismatch_and_midpoint_abstain_no_prior_guess(self):
        for evidence,lower in ((transition(0,7),(9,9)),(transition(0,3),(0,0)),
                              (transition(0,5),(9,9))):
            result=attempt([frame(1,evidence,lower),frame(2,settled(1),(0,0)),frame(3,settled(1),(0,1))])
            self.assertEqual(result.decision.status,Status.REJECTED)
            self.assertIsNone(result.decision.accepted)
            self.assertIn(result.reason,{"phase_carry_mismatch","phase_side_uncertain"})

    def test_missing_mass_split_side_distribution_and_experimental_never_promoted(self):
        low=transition(0,3,.8)
        split=transition(0,3,.50,(7,.48))
        forged=replace(low,group_mass=.99,missing_mass=.01)
        experimental=replace(low,status="uncertain",experimental_adjacent=(0,1),experimental_phase_tenth=3,
                             adjacent=None,phase_tenth=None)
        for evidence in (low,split,forged,experimental):
            result=attempt([frame(1,evidence,(9,9)),frame(2,transition(0,7),(0,0)),frame(3,settled(1),(0,1))])
            self.assertEqual(result.decision.status,Status.REJECTED)
            self.assertIsNone(result.decision.accepted)

    def test_missing_lower_place_and_foreign_region_not_filled(self):
        first=frame(1,transition(0,3),(9,9))
        for bad in (replace(first,settled=first.settled[:1]),
                    replace(first,settled=(replace(first.settled[0],region_id="foreign"),first.settled[1]))):
            result=attempt([bad,frame(2,transition(0,7),(0,0)),frame(3,settled(1),(0,1))])
            self.assertEqual(result.decision.status,Status.REJECTED)
            self.assertIsNone(result.decision.accepted)

    def test_requires_independent_frames_and_observed_physical_flow(self):
        good=[frame(1,transition(0,3),(9,9)),frame(2,transition(0,7),(0,0)),frame(3,settled(1),(0,1))]
        reused=replace(good[1],capture_id=good[0].capture_id)
        result=attempt([good[0],reused,good[2]])
        self.assertEqual(result.decision.reason,Reason.REPLAY)
        result=attempt(good,policy=replace(POLICY,max_ml_per_hour=1))
        self.assertEqual(result.decision.reason,Reason.FLOW)
        result=attempt(good,prior=531_500_000)
        self.assertEqual(result.decision.status,Status.REJECTED)

    def test_phase_regression_and_single_unwitnessed_transition_abstain(self):
        result=attempt([frame(1,transition(0,4),(9,9)),frame(2,transition(0,2),(9,9)),frame(3,settled(1),(0,0))])
        self.assertEqual(result.reason,"phase_sequence_regressed")
        # A transition without independently observed same pair or selected
        # side must not be used, even if prior and elapsed could permit it.
        wide=replace(POLICY,max_ml_per_hour=36_000_000_000)
        result=attempt([frame(1,transition(0,3),(9,9)),frame(2,settled(2),(0,0)),frame(3,settled(2),(0,1))],policy=wide)
        self.assertEqual(result.reason,"phase_transition_unwitnessed")

    def test_full_display_9_to_0_rollover_requires_explicit_capacity_and_optical_witness(self):
        from reader.phase_carry import PhaseFrame,WheelObservation
        def small(seq,evidence,lower):
            return PhaseFrame("meter","cal","acq",f"small-{seq}",seq,1000+seq*1000,
              (WheelObservation("wheel",evidence),),(RegionEvidence("dial",lower*100_000,990_000,"resolved"),),990_000)
        layout=Layout("cal",100_000,(Region("wheel",1_000_000,"roller"),Region("dial",100_000,"dial")),10_000_000)
        frames=[small(1,transition(9,3),9),small(2,transition(9,7),0),small(3,settled(0),1)]
        result=attempt(frames,prior=9_800_000,layout=layout,total=19_800_000)
        self.assertEqual(result.decision.status,Status.ACCEPTED,result)
        self.assertEqual(result.decision.accepted.raw_ml,100_000)
        self.assertEqual(result.decision.accepted.total_ml,20_100_000)
        self.assertEqual([f.wrap_side for f in result.frames],["before","after",None])
        disabled=attempt(frames,prior=9_800_000,layout=replace(layout,capacity_ml=None))
        self.assertEqual(disabled.decision.reason,Reason.BACKWARD)
        no_witness=[small(1,settled(9),9),small(2,settled(0),0),small(3,settled(0),1)]
        self.assertEqual(attempt(no_witness,prior=9_800_000,layout=layout).decision.reason,Reason.ROLLOVER)

    def test_lowest_wheel_transition_has_no_lower_evidence(self):
        from reader.phase_carry import PhaseFrame,WheelObservation
        layout=Layout("cal",1_000_000,(Region("wheel",1_000_000,"roller"),))
        frames=[PhaseFrame("meter","cal","acq",f"x{seq}",seq,1000+1000*seq,
                (WheelObservation("wheel",evidence),),(),990_000)
                for seq,evidence in enumerate((transition(0,3),transition(0,7),settled(1)),1)]
        self.assertEqual(attempt(frames,prior=0,layout=layout).reason,"phase_lower_place_missing")

if __name__=="__main__":
    unittest.main()
