"""Synthetic public-seam fixtures; no model, capture or runtime integration."""
import unittest
from dataclasses import replace
from reader.physics_context import (
    Identity, Prior, Limits, Digit, Capture, Context, context_proof, BASE_POLICY,bound_proof,native_attempt,
)


def fixture(raw=12345678, *, rate=3_600_000, score=600_000):
    identity = Identity("meter", "source", "calibration", "acquisition", "manual-event", "configuration")
    prior = Prior(identity, "accepted-event", raw, raw, 10_000, 10, BASE_POLICY, ("a"*64, "b"*64),10_000)
    limits = Limits(1, rate, 2, 1_000, 120_000, 120_000, 86_400_000, None)
    digits = tuple(Digit(i, n, score if i == 0 else 950_000, 750_000, i, 8)
                   for i, n in enumerate(map(int, f"{raw:08d}")))
    frames = tuple(Capture(identity, f"capture-{i}", 11+i, 11_000+i*1_000,
                           str(i)*64, True, digits,11_000+i*1_000) for i in range(2))
    return Context(identity, prior, prior, 10, 10_000, limits, True, 10_500, 12_500, frames,"synthetic-clock")


class PhysicsContextTests(unittest.TestCase):
    def test_invariant_observed_digit_may_pass_at_lower_floor(self):
        proof = context_proof(fixture())
        self.assertIsNotNone(proof)
        self.assertEqual(proof.raw_ml, 12345678)
        self.assertEqual(proof.frames[0].assisted_places, (0,))
        self.assertEqual(proof.frames[0].raw_scores_ppm[0], 600_000)
        self.assertEqual(proof.frames[0].reachable_ml, (12345678, 12346680))


    def test_exact_carry_boundary_excludes_changing_place(self):
        c = fixture(12999999, rate=1_800, score=950_000)  # .5 mL/s
        # First frame can reach only prior, second reaches the exact next
        # integer and crosses the hundred-thousands place 9 -> 0.
        f0, f1 = c.frames
        digits = list(f1.digits)
        digits[2] = replace(digits[2], raw_score_ppm=600_000)
        self.assertIsNone(context_proof(replace(c, frames=(f0, replace(f1, digits=tuple(digits))))))
        # Just below the boundary in the same interval preserves this place.
        c = replace(c, limits=replace(c.limits, max_ml_per_hour=1_799))
        # Full-resolution margin already crosses the boundary; a weak digit
        # at this place cannot pass even just below the exact native flow edge.
        self.assertIsNone(context_proof(replace(c, frames=(f0, replace(f1, digits=tuple(digits))))))

    def test_endpoint_digit_equality_is_not_invariance(self):
        # Endpoints both display a units digit 8, but interval contains all
        # ten digits and cannot support weak units.
        c = fixture(rate=36_000, score=950_000)
        f0, f1 = c.frames
        digits = list(f0.digits)
        digits[-1] = replace(digits[-1], raw_score_ppm=600_000)
        self.assertIsNone(context_proof(replace(c, frames=(replace(f0, digits=tuple(digits)), f1))))

    def test_thresholds_and_center_identity(self):
        c = fixture()
        f0, f1 = c.frames
        for changes in ({"raw_score_ppm": 500_000}, {"raw_class": 2},
                        {"raw_class": -1}, {"raw_class": None},
                        {"presence_ppm": 749_999}, {"center_index": 1},
                        {"center_count": 7}, {"place": 1}):
            with self.subTest(changes=changes):
                d = (replace(f0.digits[0], **changes), *f0.digits[1:])
                self.assertIsNone(context_proof(replace(c, frames=(replace(f0, digits=d), f1))))
        d = (replace(f0.digits[0], raw_score_ppm=500_001), *f0.digits[1:])
        self.assertIsNotNone(context_proof(replace(c, frames=(replace(f0, digits=d), f1))))
        self.assertIsNone(context_proof(replace(c, frames=(replace(f0, digits=f0.digits[:-1]), f1))))

    def test_whole_burst_disagreement_even_high_confidence(self):
        c = fixture()
        f0, f1 = c.frames
        # Both raw values individually reachable, but whole burst disagrees.
        d = (*f1.digits[:-1], replace(f1.digits[-1], raw_class=9))
        self.assertIsNone(context_proof(replace(c, frames=(f0, replace(f1, digits=d)))))
        # Contradictory independent high-score invariant digit is not overridden.
        d = (replace(f1.digits[0], raw_class=2, raw_score_ppm=950_000), *f1.digits[1:])
        self.assertIsNone(context_proof(replace(c, frames=(f0, replace(f1, digits=d)))))

    def test_prior_identity_and_provenance(self):
        c = fixture()
        for field in ("meter", "source", "calibration", "acquisition", "manual_event", "configuration"):
            with self.subTest(field=field):
                changed = replace(c.identity, **{field: "different"})
                self.assertIsNone(context_proof(replace(c, identity=changed)))
        for prior in (None, replace(c.latest, policy_id="manual"),
                      replace(c.latest, policy_id="unprovenanced"),
                      replace(c.latest, policy_id="own-window-rollover-v2-static-burst-physics-context-v1")):
            self.assertIsNone(context_proof(replace(c, latest=prior, anchor=prior)))

    def test_independent_anchor_is_not_renewed_by_assistance(self):
        c = fixture(rate=3_600_000)
        assisted = replace(c.latest, observation_id="second-accepted", time_ms=10_500,
                           sequence=11, monotonic_ms=10_500, policy_id="own-window-rollover-v2-static-burst-physics-context-v1",
                           digests=("c"*64, "d"*64))
        frames = tuple(replace(f, sequence=f.sequence+1) for f in c.frames)
        p = context_proof(replace(c, latest=assisted, watermark_sequence=11,
                                  watermark_time_ms=10_500, frames=frames))
        self.assertEqual(p.anchor_event_id, c.anchor.observation_id)
        self.assertEqual(p.latest_event_id, assisted.observation_id)
        self.assertEqual(p.frames[0].reachable_ml, (12345678, 12346680))
        self.assertIsNone(context_proof(replace(c, latest=assisted, anchor=assisted,
                                               watermark_sequence=11, watermark_time_ms=10_500, frames=frames)))

    def test_replay_clock_long_gap_and_rollover_fail_closed(self):
        c = fixture()
        f0, f1 = c.frames
        for frames in ((f0, replace(f1, digest=f0.digest)),
                       (f0, replace(f1, capture_id=f0.capture_id)),
                       (replace(f0, digest=c.latest.digests[0]), f1),
                       (replace(f0, sequence=10), f1),
                       (f0, replace(f1, time_ms=f0.time_ms)),
                       (f0, replace(f1, registered=False)),
                       (f0,)):
            self.assertIsNone(context_proof(replace(c, frames=frames)))
        self.assertIsNone(context_proof(replace(c, clock_verified=False)))
        self.assertIsNone(context_proof(replace(c, limits=replace(c.limits, capacity_ml=100_000_000))))
        self.assertIsNone(context_proof(fixture(99_999_999)))
        self.assertIsNone(context_proof(replace(c, limits=replace(c.limits, long_gap_ms=2000))))
        self.assertIsNone(context_proof(replace(c, completed_ms=c.completed_ms+120_001)))

    def test_exact_fixed_point_resolution_and_latest_flow_gate(self):
        c = fixture(12999999, rate=1_799, score=950_000)
        prior = replace(c.latest, raw_ml=c.latest.raw_ml*1000, total_ml=c.latest.total_ml*1000)
        f0, f1 = c.frames
        strong = tuple(replace(d, raw_score_ppm=600_000 if d.place == 7 else 950_000) for d in f0.digits)
        c = replace(c, latest=prior, anchor=prior, limits=replace(c.limits, resolution_ml=1000),
                    frames=(replace(f0, digits=strong), f1))
        self.assertIsNone(context_proof(c))  # quantization margin crosses the units carry
        # Anchor wider bound permits 1,000 mL but latest flow gate does not.
        c = fixture(rate=3_600_000)
        f0, f1 = c.frames
        latest=replace(c.latest, observation_id="assisted", sequence=11, time_ms=10_999,monotonic_ms=10_999,
                       policy_id="own-window-rollover-v2-static-burst-physics-context-v1",
                       digests=("c"*64, "d"*64))
        digits = tuple(Digit(i, n, 600_000 if i==0 else 950_000, 750_000, i, 8)
                       for i,n in enumerate(map(int,"12345680")))
        frames=tuple(replace(f, sequence=f.sequence+1, digits=digits) for f in (f0,f1))
        c=replace(c, latest=latest, watermark_sequence=11, watermark_time_ms=10_999,
                  started_ms=10_999, frames=frames)
        self.assertIsNone(context_proof(c))

    def test_all_high_scores_produce_no_context_exception(self):
        self.assertIsNone(context_proof(fixture(score=900_000)))



    def test_monotonic_elapsed_never_shrinks_utc_bound_and_clock_margin(self):
        c=fixture(12999997,rate=1800,score=950_000)
        f0,f1=c.frames
        digits=list(f1.digits);digits[2]=replace(digits[2],raw_score_ppm=600_000)
        # Native exact UTC flow reaches just one mL, plus guard does not yet
        # cross carry. A longer actual same-session elapsed must widen range.
        f1=replace(f1,digits=tuple(digits))
        self.assertIsNotNone(context_proof(replace(c,frames=(f0,f1))))
        self.assertIsNone(context_proof(replace(c,frames=(f0,replace(f1,monotonic_ms=14_000)))))


    def test_native_bound_proof_requires_exact_descending_roller_layout(self):
        from reader.consensus import Layout,Region,Snapshot,Confirmed,Watermark,Policy
        from reader.operational_identity import V2_CONTEXT_POLICY
        c=fixture()
        snap=Snapshot(c.identity.meter,c.identity.calibration,c.identity.acquisition,
                      Confirmed(c.latest.raw_ml,c.latest.total_ml,c.latest.time_ms),
                      Watermark(c.watermark_sequence,c.watermark_time_ms))
        policy=Policy(c.limits.max_ml_per_hour,c.limits.frame_count,900_000,900_000,
                      c.limits.min_spacing_ms,c.limits.max_span_ms,c.limits.max_age_ms,
                      c.limits.long_gap_ms,10,300_000,2,V2_CONTEXT_POLICY.policy_id)
        regions=tuple(Region(str(i),10**(7-i),"roller") for i in range(8))
        layout=Layout(c.identity.calibration,1,regions)
        self.assertIsNotNone(bound_proof(c,snap,layout,native_attempt(c,layout),policy))
        for bad in (Layout(c.identity.calibration,1,tuple(reversed(regions))),
                    Layout(c.identity.calibration,1,(replace(regions[0],kind="dial"),*regions[1:]))):
            self.assertIsNone(bound_proof(c,snap,bad,native_attempt(c,bad),policy))
