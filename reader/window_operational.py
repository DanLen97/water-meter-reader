"""Deterministic optical gates for the explicitly pinned eight-roller V2 policy.

No capture, persistence, accepted event, or phase/carry/rollover inference here.
Raw class scores are model outputs, not calibrated probabilities of accuracy.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from .consensus import Layout, RegionEvidence
from .physics_context import Digit
from .last_center import LAST_MIN_PPM,NORMAL_PPM
from .wheel_phase import WheelPhaseEvidence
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



@dataclass(frozen=True)
class LastCenterObservation:
    digits: tuple[Digit,...]
    center_count: int
    absent_last_center: bool
    absence_reason: str | None


def last_center_observations(observations,configuration,layout):
    """Actual exact raw optical evidence; no recognition fallback or digit fill.

    A seven-center result must account for all seven centers in seven
    leading configured regions, leaving genuinely no center for the last.
    Off-center and extra/ambiguous centers cannot be silently discarded.
    """
    if not operational_layout_supported(configuration) or not isinstance(layout,Layout):return None
    configured=configuration["digits"]
    if tuple((r.id,r.weight_ml,r.kind) for r in layout.regions)!=tuple(
            (r["id"],10**(r["exponent"]+6),"roller") for r in configured):return None
    if type(observations) is not tuple or len(observations)!=8:return None
    by_id={}
    for item in observations:
        if type(item) is not WindowDiagnosticObservation or type(item.region_id) is not str or item.region_id in by_id:
            return None
        by_id[item.region_id]=item
    if set(by_id)!={r["id"] for r in configured}:return None
    ordered=tuple(by_id[r["id"]] for r in configured)
    count=ordered[0].center_count
    if type(count) is not int or count not in (7,8):return None
    digits=[];seen=set()
    for i,(item,region) in enumerate(zip(ordered,configured)):
        if type(item.exponent) is not int or item.exponent!=region["exponent"] or type(item.center_count) is not int or item.center_count!=count:
            return None
        if count==7 and i==7:
            if (not isinstance(item.evidence,WheelPhaseEvidence) or item.evidence.status!="unreadable"
                    or item.evidence.reason!="window_center_unmatched"
                    or any(v is not None for v in (item.raw_candidate,item.raw_confidence,item.raw_top_score,item.raw_reason,
                                                    item.center_presence,item.center_index))):
                return None
            continue
        if (type(item.raw_candidate) is not int or not 0<=item.raw_candidate<=9
                or item.raw_reason!="visible_digit" or item.raw_top_score!=item.raw_confidence
                or not _score(item.raw_confidence,.95 if i==7 else .9) or not _score(item.center_presence,.75)
                or type(item.center_index) is not int or not 0<=item.center_index<96 or item.center_index in seen):
            return None
        score=math.floor(item.raw_confidence*1_000_000)
        if score<(LAST_MIN_PPM if i==7 else NORMAL_PPM):return None
        seen.add(item.center_index)
        digits.append(Digit(i,item.raw_candidate,score,math.floor(item.center_presence*1_000_000),item.center_index,count))
    return LastCenterObservation(tuple(digits),count,count==7,ordered[-1].evidence.reason if count==7 else None) if len(digits)==count else None

def roller_bounds(configuration):
    """Reconstruct exact strip horizontal pixel edge bounds from calibration.

    No pixels are needed; formula equals the covering crop in region_crop.
    """
    from .calibration import NORMALIZED
    from .region_crop import confirmed_geometry
    if not operational_layout_supported(configuration):return None
    frame,geometry=confirmed_geometry(configuration)
    edges=tuple((d["rect"]["x"]*frame.width//NORMALIZED,
                 ((d["rect"]["x"]+d["rect"]["width"])*frame.width+NORMALIZED-1)//NORMALIZED)
                for d in geometry["digits"])
    left=edges[0][0];width=edges[-1][1]-left
    if width<=0:return None
    return tuple(((a-left)*384/width,(b-left)*384/width) for a,b in edges)


@dataclass(frozen=True)
class RollerObservation:
    wheels: tuple
    center_count:int


def roller_observations(observations,configuration,layout):
    """Retain actual raw optical observations, never resolve an invalid peak."""
    from .roller_corroboration import Wheel
    from .window_model import InvalidPeak
    if not operational_layout_supported(configuration) or not isinstance(layout,Layout):return None
    configured=configuration["digits"]
    if tuple((r.id,r.weight_ml,r.kind) for r in layout.regions)!=tuple(
            (r["id"],10**(r["exponent"]+6),"roller") for r in configured):return None
    if type(observations) is not tuple or len(observations)!=8:return None
    by_id={}
    for item in observations:
        if type(item) is not WindowDiagnosticObservation or type(item.region_id) is not str or item.region_id in by_id:return None
        by_id[item.region_id]=item
    if set(by_id)!={r["id"] for r in configured}:return None
    ordered=tuple(by_id[r["id"]] for r in configured)
    count=ordered[0].center_count
    if type(count) is not int or count not in (7,8):return None
    wheels=[]
    for i,(item,region) in enumerate(zip(ordered,configured)):
        if (type(item.exponent) is not int or item.exponent!=region["exponent"] or type(item.center_count) is not int
                or item.center_count!=count):return None
        if item.raw_candidate is None:
            if any(v is not None for v in (item.raw_confidence,item.raw_top_score,item.raw_reason,item.center_presence,item.center_index,item.center_offset)):
                return None
            if (not isinstance(item.evidence,WheelPhaseEvidence) or item.evidence.status!="unreadable"):return None
            if item.evidence.reason=="window_center_unmatched" and item.invalid_peak is None and count==7:
                wheels.append(Wheel(i,"absent",None,None,None,None,None))
            elif item.evidence.reason=="window_center_offset_invalid" and type(item.invalid_peak) is InvalidPeak and count==8:
                p=item.invalid_peak
                if (p.raw_reason!="visible_digit" or type(p.raw_class) is not int or not 0<=p.raw_class<=9
                        or not _score(p.raw_score,.5) or not _score(p.presence,.75)):return None
                wheels.append(Wheel(i,"invalid_offset",p.raw_class,math.floor(p.raw_score*1_000_000),
                    math.floor(p.presence*1_000_000),p.index,p.offset))
            else:return None
        elif (item.invalid_peak is not None or type(item.raw_candidate) is not int or not 0<=item.raw_candidate<=9
                or item.raw_reason!="visible_digit" or item.raw_top_score!=item.raw_confidence
                or not _score(item.raw_confidence,.5) or not _score(item.center_presence,.75)):
            return None
        else:
            wheels.append(Wheel(i,"matched",item.raw_candidate,math.floor(item.raw_confidence*1_000_000),
                math.floor(item.center_presence*1_000_000),item.center_index,item.center_offset))
    return RollerObservation(tuple(wheels),count)
