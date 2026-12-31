"""Deterministic optical gates for the explicitly pinned eight-roller V2 policy.

No capture, persistence, accepted event, or phase/carry/rollover inference here.
Raw class scores are model outputs, not calibrated probabilities of accuracy.
"""
from __future__ import annotations

import math
from .consensus import Layout, RegionEvidence
from .physics_context import Digit
from .operational_identity import V2_OPERATIONAL_POLICY, approved_operational_identity, operational_layout_supported
from .window_model import WindowDiagnosticModel, WindowDiagnosticObservation


def operational_model_supported(model):
    """The actual configured loader alone attaches verified manifest/artifact identity."""
    return (type(model) is WindowDiagnosticModel and model.available is True
            and model.model_id==V2_OPERATIONAL_POLICY.model_id
            and approved_operational_identity(model.verified_spec)==V2_OPERATIONAL_POLICY)


def _score(value,minimum):
    return type(value) in (float,int) and math.isfinite(value) and minimum<=value<=1


def observed_digits(observations,configuration,layout):
    """Resolve only the eight actual raw matched digits at confirmed place values.

    Exactly one high-presence center per region and no extra strip centers;
    all eight raw visible majority classes score strictly above .5. The
    unqualified phase head is deliberately not consulted, even when it
    reports a transition: this policy does not infer a mechanical phase.
    This is original evidence only, not a resolved operational reading.
    """
    if not operational_layout_supported(configuration) or not isinstance(layout,Layout):return None
    digits=configuration["digits"]
    expected={r["id"]:r["exponent"] for r in digits}
    if (len(expected)!=8 or tuple((r.id,r.weight_ml,r.kind) for r in layout.regions)!=
            tuple((r["id"],10**(r["exponent"]+6),"roller") for r in digits)):
        return None
    if not isinstance(observations,tuple) or len(observations)!=8:return None
    seen={};centers=set()
    order={r.id:i for i,r in enumerate(layout.regions)}
    for item in observations:
        if (not isinstance(item,WindowDiagnosticObservation) or not isinstance(item.region_id,str)
                or item.region_id not in expected or item.region_id in seen
                or type(item.exponent) is not int or item.exponent!=expected[item.region_id]
                or type(item.raw_candidate) is not int or not 0<=item.raw_candidate<=9
                or not _score(item.raw_confidence,.5) or not _score(item.center_presence,.75)
                or type(item.center_index) is not int or not 0<=item.center_index<96 or item.center_index in centers
                or type(item.center_count) is not int or item.center_count!=8):
            return None
        centers.add(item.center_index)
        ppm=math.floor(item.raw_confidence*1_000_000)
        if ppm<=500_000:return None
        seen[item.region_id]=Digit(order[item.region_id],item.raw_candidate,ppm,math.floor(item.center_presence*1_000_000),item.center_index,item.center_count)
    if set(seen)!=set(expected):return None
    return tuple(seen[r.id] for r in layout.regions)


def operational_regions(observations,configuration,layout):
    """Unchanged strict v1 gate; low scores remain raw evidence only."""
    digits=observed_digits(observations,configuration,layout)
    if digits is None or any(d.raw_score_ppm<900_000 for d in digits):return None
    return tuple(RegionEvidence(r.id,d.raw_class*r.weight_ml,None,"resolved",raw_score_ppm=d.raw_score_ppm)
                 for r,d in zip(layout.regions,digits))
