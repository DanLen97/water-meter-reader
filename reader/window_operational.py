"""Deterministic optical gates for the explicitly pinned eight-roller V2 policy.

No capture, persistence, accepted event, or phase/carry/rollover inference here.
Raw class scores are model outputs, not calibrated probabilities of accuracy.
"""
from __future__ import annotations

import math
from .consensus import Layout, RegionEvidence
from .operational_identity import V2_OPERATIONAL_POLICY, approved_operational_identity, operational_layout_supported
from .wheel_phase import WheelPhaseEvidence
from .window_model import WindowDiagnosticModel, WindowDiagnosticObservation


def operational_model_supported(model):
    """The actual configured loader alone attaches verified manifest/artifact identity."""
    return (type(model) is WindowDiagnosticModel and model.available is True
            and model.model_id==V2_OPERATIONAL_POLICY.model_id
            and approved_operational_identity(model.verified_spec)==V2_OPERATIONAL_POLICY)


def _score(value,minimum):
    return type(value) in (float,int) and math.isfinite(value) and minimum<=value<=1


def _consistent_phase(raw,evidence):
    """Use affirmative strong conflict/transition as abstention, never infer a digit.

    This independent raw static-burst policy does not require the uncalibrated
    phase head to settle. Diffuse phase mass and uncertain boundary argmaxes
    alone are not a mechanical observation of transition or disagreement.
    """
    if not isinstance(evidence,WheelPhaseEvidence):return False
    if evidence.status=="transition_candidate":return False
    if evidence.status=="settled_candidate":return type(evidence.candidate) is int and evidence.candidate==raw
    if evidence.status!="uncertain" or evidence.reason not in {
            "window_phase_uncertain","low_phase_mass","near_transition_boundary","window_digit_phase_disagree"}:
        return False
    if _score(evidence.group_mass,.95):
        if evidence.reason=="window_digit_phase_disagree" or evidence.experimental_adjacent is not None:return False
        if evidence.experimental_candidate is not None and (type(evidence.experimental_candidate) is not int or evidence.experimental_candidate!=raw):return False
    return True


def operational_regions(observations,configuration,layout):
    """Resolve only the eight actual raw matched digits at confirmed place values.

    Exactly one high-presence center per region and no competing extra strip
    centers; all eight unique visible classes independently score at least .9.
    Return a complete tuple or abstain as a whole; no baseline/flow is known.
    """
    if not operational_layout_supported(configuration) or not isinstance(layout,Layout):return None
    digits=configuration["digits"]
    expected={r["id"]:r["exponent"] for r in digits}
    if (len(expected)!=8 or tuple((r.id,r.weight_ml,r.kind) for r in layout.regions)!=
            tuple((r["id"],10**(r["exponent"]+6),"roller") for r in digits)):
        return None
    if not isinstance(observations,tuple) or len(observations)!=8:return None
    seen={};centers=set()
    for item in observations:
        if (not isinstance(item,WindowDiagnosticObservation) or not isinstance(item.region_id,str)
                or item.region_id not in expected or item.region_id in seen
                or type(item.exponent) is not int or item.exponent!=expected[item.region_id]
                or type(item.raw_candidate) is not int or not 0<=item.raw_candidate<=9
                or not _score(item.raw_confidence,.9) or not _score(item.center_presence,.75)
                or type(item.center_index) is not int or not 0<=item.center_index<96 or item.center_index in centers
                or type(item.center_count) is not int or item.center_count!=8
                or not _consistent_phase(item.raw_candidate,item.evidence)):
            return None
        centers.add(item.center_index)
        ppm=math.floor(item.raw_confidence*1_000_000)
        if ppm<900_000:return None
        seen[item.region_id]=RegionEvidence(item.region_id,item.raw_candidate*10**(item.exponent+6),None,"resolved",raw_score_ppm=ppm)
    if set(seen)!=set(expected):return None
    return tuple(seen[r.id] for r in layout.regions)
