"""Public wheel-phase evidence seam. Synthetic crops, no model downloads."""
import math
from PIL import Image,ImageDraw
from reader.wheel_phase import PhasePolicy, recognize_wheel_phase


class Engine:
    def __init__(self, masses):
        self.log_masses=tuple(math.log(masses.get(i,1e-12)) for i in range(100))
        self.calls=0

    def infer(self,cell,context):
        self.calls+=1
        return self.log_masses


def split_crop():
    cell=Image.new("RGB",(32,48),"white")
    d=ImageDraw.Draw(cell)
    # Visible successive wheel fragments drawn as two arcs.
    d.ellipse((6,-8,26,23),outline="black",width=4)
    d.ellipse((6,26,26,58),outline="black",width=4)
    context=Image.new("RGB",(64,48),"white")
    context.paste(cell,(16,0))
    return cell,context


def test_observed_nine_to_zero_is_finite_adjacent_pair_not_resolved_digit():
    cell,context=split_crop()
    evidence=recognize_wheel_phase(cell,context,Engine({94:.55,95:.31,96:.04}),
                                   PhasePolicy(min_mass=.8),alignment_valid=True)
    assert evidence.status=="transition_candidate"
    assert evidence.candidate is None
    assert evidence.adjacent==(9,0)
    assert evidence.phase_tenth==94
    assert abs(evidence.group_mass-.90)<1e-8
    assert abs(evidence.missing_mass-.10)<1e-8


def complete_crop():
    cell=Image.new("RGB",(32,48),"white")
    ImageDraw.Draw(cell).line([(7,11),(24,11),(13,36)],fill="black",width=5)
    context=Image.new("RGB",(64,48),"white")
    context.paste(cell,(16,0))
    return cell,context


def test_missing_mass_must_not_be_renormalized_into_settled_candidate():
    cell,context=complete_crop()
    result=recognize_wheel_phase(cell,context,Engine({69:.01,70:.59,71:.01}),
                                 PhasePolicy(min_mass=.8),alignment_valid=True)
    assert result.status=="uncertain"
    assert result.reason=="low_phase_mass"
    assert result.candidate is None and result.adjacent is None
    assert result.raw_phase_tenth==70
    assert abs(result.group_mass-.61)<1e-8
    assert result.missing_mass>.38
    assert len(result.masses)==100


def test_settled_zero_is_candidate_but_near_nine_to_zero_boundary_unknown():
    cell,context=complete_crop()
    # Strong centered phase is viable; evidence alone is not a reading.
    centered=recognize_wheel_phase(cell,context,Engine({99:.03,0:.9,1:.03}),
                                  PhasePolicy(),alignment_valid=True)
    assert centered.candidate==0 and centered.adjacent is None
    assert centered.status=="settled_candidate"
    boundary=recognize_wheel_phase(cell,context,Engine({99:.90,0:.07,1:.01}),
                                  PhasePolicy(),alignment_valid=True)
    assert boundary.reason=="near_transition_boundary"
    assert boundary.candidate is None and boundary.adjacent is None


def test_geometry_and_context_mismatch_never_reach_model():
    cell,context=complete_crop();engine=Engine({70:.99})
    bad=context.copy();bad.putpixel((20,20),(123,12,34))
    for image,ctx,aligned in ((cell,context,False),(cell,bad,True),
                              (cell,Image.new("RGB",(63,48)),True)):
        result=recognize_wheel_phase(image,ctx,engine,PhasePolicy(),alignment_valid=aligned)
        assert result.status=="unreadable"
        assert result.candidate is None and result.adjacent is None
    assert engine.calls==0


def test_hard_blank_blur_and_occluded_regions_fail_before_model():
    from PIL import ImageFilter
    cell,_=complete_crop()
    blank=Image.new("RGB",cell.size,"white")
    blur=cell.filter(ImageFilter.GaussianBlur(12))
    occluded=cell.copy();ImageDraw.Draw(occluded).rectangle((7,11,24,36),fill="gray")
    engine=Engine({70:.99})
    for image in (blank,blur,occluded):
        context=Image.new("RGB",(64,48),"white");context.paste(image,(16,0))
        result=recognize_wheel_phase(image,context,engine,PhasePolicy(),alignment_valid=True)
        assert result.status=="unreadable"
        assert result.candidate is None and result.adjacent is None
    assert engine.calls==0


def test_invalid_or_nonfinite_model_distribution_rejected():
    cell,context=complete_crop()
    engine=Engine({})
    for distribution in (tuple([0.0]*100),tuple([-10.0]*99),
                         tuple([-10.0]*99+[float("nan")]),tuple([-10.0]*99+[1.0])):
        engine.log_masses=distribution
        result=recognize_wheel_phase(cell,context,engine,PhasePolicy(),alignment_valid=True)
        assert result.reason=="invalid_phase_distribution"
        assert result.candidate is None


def test_experimental_adjacent_pair_does_not_promote_strict_evidence():
    cell,context=split_crop()
    result=recognize_wheel_phase(cell,context,Engine({94:.55,95:.31,96:.04}),
                                 PhasePolicy(),alignment_valid=True)
    assert result.status=="uncertain"
    assert result.candidate is None and result.adjacent is None
    assert result.experimental_candidate is None
    assert result.experimental_adjacent==(9,0)
    assert result.experimental_phase_tenth==94
    assert result.raw_phase_tenth==94
    assert result.group_mass<PhasePolicy().min_mass


def load_tests(loader, tests, pattern):
    """Include pure phase seams in repository unittest discovery."""
    import unittest
    return unittest.TestSuite(unittest.FunctionTestCase(test) for test in (
        test_observed_nine_to_zero_is_finite_adjacent_pair_not_resolved_digit,
        test_missing_mass_must_not_be_renormalized_into_settled_candidate,
        test_settled_zero_is_candidate_but_near_nine_to_zero_boundary_unknown,
        test_geometry_and_context_mismatch_never_reach_model,
        test_hard_blank_blur_and_occluded_regions_fail_before_model,
        test_invalid_or_nonfinite_model_distribution_rejected,
        test_experimental_adjacent_pair_does_not_promote_strict_evidence,
    ))
