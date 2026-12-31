"""Bounded local geometry suggestions, not recognition or saved calibration.

Repetitive bright windows and pointer-like rings are structural hints only.
A glare-hidden window or a dial-shaped screw may fool this heuristic. Every
result is provisional; the caller must support full manual configuration.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import struct
from typing import Literal

from PIL import Image, ImageChops, ImageFilter

_NORMAL = 1_000_000
_MAX_PIXELS = 8_000_000  # expanded upright canvas; input decoder is separately bounded
_MAX_SIDE = 5800
_MAX_RUNS = 24_000
_MAX_CANDIDATES = 96
_RUN = re.compile(b"\x01+")
Box = tuple[int, int, int, int]
Candidate = tuple[int, int, int, int, float]

@dataclass(frozen=True)
class ProposalReference:
    upright_digest: str
    orientation: tuple[int, int]  # quarter turns, fine millidegrees; already applied
    revision: int                # caller's immutable config revision
    raw_digest: str              # original JPEG SHA256, checked by caller
    geometry_revision: int       # caller's immutable geometry revision

@dataclass(frozen=True)
class RegionProposal:
    kind: Literal["digit", "dial"]
    rect: Box                     # x,y,width,height in normalized millionths
    center: tuple[int, int] | None
    structure_score: int          # basis points, NOT a calibrated probability
    confirmed: Literal[False] = False

@dataclass(frozen=True)
class ProposalBatch:
    reference: ProposalReference
    regions: tuple[RegionProposal, ...]
    status: Literal["provisional", "partial_or_unknown", "manual"]
    reasons: tuple[str, ...]

class _ComplexityLimit(Exception):
    pass

def _validate_image(image: Image.Image) -> None:
    if (not isinstance(image, Image.Image) or image.mode != "RGB" or
        min(image.size)<1 or max(image.size)>_MAX_SIDE or
        image.width*image.height>_MAX_PIXELS):
        raise ValueError("Invalid/unsupported upright RGB image")

def upright_digest(image: Image.Image) -> str:
    """Identity of the actual expanded upright RGB pixels including geometry."""
    _validate_image(image)
    h=hashlib.sha256(b"WMR upright RGB v1\0")
    h.update(struct.pack(">II",*image.size))
    h.update(image.tobytes())
    return h.hexdigest()

def _components(mask: bytes, width: int, height: int) -> list[tuple[int,int,int,int,int]]:
    """4-connected component bounding boxes and area by bounded row runs."""
    parent: list[int]=[]
    stats: list[tuple[int,int,int,int,int]]=[]
    prev: list[tuple[int,int,int]]=[]
    def find(i: int) -> int:
        while parent[i]!=i:
            parent[i]=parent[parent[i]]
            i=parent[i]
        return i
    for y in range(height):
        now=[]; j=0
        for match in _RUN.finditer(mask,y*width,(y+1)*width):
            a,b=match.start()-y*width,match.end()-y*width
            i=len(parent)
            if i>=_MAX_RUNS:
                raise _ComplexityLimit
            parent.append(i)
            stats.append((a,y,b,y+1,b-a))
            while j<len(prev) and prev[j][1]<=a:
                j+=1
            k=j
            while k<len(prev) and prev[k][0]<b:
                p=find(prev[k][2]);q=find(i)
                if p!=q:
                    parent[p]=q
                k+=1
            now.append((a,b,i))
        prev=now
    out: dict[int,tuple[int,int,int,int,int]]={}
    for i,(a,y,b,z,n) in enumerate(stats):
        p=find(i)
        if p in out:
            x0,y0,x1,y1,m=out[p]
            out[p]=(min(a,x0),min(y,y0),max(b,x1),max(z,y1),m+n)
        else:
            out[p]=(a,y,b,z,n)
    return list(out.values())

def _iou(a: tuple, b: tuple) -> float:
    w=max(0,min(a[2],b[2])-max(a[0],b[0]))
    h=max(0,min(a[3],b[3])-max(a[1],b[1]))
    inter=w*h
    return inter/max(1,(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-inter)

def _percentile(hist: list[int], fraction: float) -> int:
    rank=sum(hist)*fraction
    count=0
    for i,v in enumerate(hist):
        count+=v
        if count>=rank:
            return i
    return 255

def _dedup(candidates: list[Candidate]) -> list[Candidate]:
    if len(candidates)>_MAX_CANDIDATES:
        raise _ComplexityLimit
    result=[]
    for c in sorted(candidates,key=lambda v:v[4],reverse=True):
        if all(_iou(c,d)<.45 for d in result):
            result.append(c)
    return result

def _extract(gray: Image.Image, *, fine_digits=False) -> tuple[list[Candidate],list[Candidate],list[str]]:
    w,h=gray.size
    hist=gray.histogram()
    lo,hi=_percentile(hist,.01),_percentile(hist,.99)
    if hi-lo<12:
        return [],[],["low_contrast"]
    pixels=gray.tobytes()
    windows: list[Candidate]=[]
    circles: list[Candidate]=[]
    thresholds = (.30,.48,.65,.78,.85) if fine_digits else (.30,.48,.65)
    for t in sorted(set(int(lo+(hi-lo)*f) for f in thresholds)):
        dark=pixels.translate(bytes(int(v<t) for v in range(256)))
        bright=dark.translate(b"\x01\x00"+bytes(range(2,256)))
        for x,y,r,b,n in _components(bright,w,h):
            ww,hh=r-x,b-y
            if (x==0 or y==0 or r==w or b==h or not (.018 if fine_digits else .022)*w<=ww<=.19*w or
                not .035*h<=hh<=.32*h or not (.28 if fine_digits else .38)<=ww/hh<=1.55 or n/(ww*hh)<.47):
                continue
            # A row of round dial interiors must never become roller
            # cells. Support at three rectangular corners is required, not
            # just a bright bounding-box fill fraction. Partial corner
            # support allows a modest residual rotation.
            bx,by=max(2,round(ww*.18)),max(2,round(hh*.18))
            corners=[sum(sum(bright[yy*w+xx:yy*w+xx+bx])
                         for yy in range(y0,y0+by))/(bx*by)
                     for xx in (x,r-bx) for y0 in (y,b-by)]
            if sum(c>=.35 for c in corners)<3:
                continue
            # Narrow separator evidence is lost when the normal wider border
            # samples adjacent bright wheels. Require an actual one-pixel
            # boundary on the higher-resolution, unfiltered pass.
            pad=1 if fine_digits else max(1,round(min(ww,hh)*.08))
            if x<pad or y<pad or r+pad>w or b+pad>h:
                continue
            score=(sum(sum(dark[yy*w+x:yy*w+r]) for yy in (*range(y-pad,y),*range(b,b+pad)))+
                   sum(sum(dark[yy*w+x-pad:yy*w+x])+sum(dark[yy*w+r:yy*w+r+pad]) for yy in range(y,b)))/(2*pad*(ww+hh))
            if score>=.62:
                windows.append((x,y,r,b,score))
        if fine_digits:
            if len(windows)>_MAX_CANDIDATES:
                raise _ComplexityLimit
            continue
        for x,y,r,b,n in _components(dark,w,h):
            ww,hh=r-x,b-y
            if (x==0 or y==0 or r==w or b==h or not .045*w<=ww<=.3*w or
                not .68<=ww/hh<=1.35 or not .06<=n/(ww*hh)<=.48):
                continue
            # Radial band support and central mark; no inferred zero direction.
            annulus=black_annulus=inner=black_inner=0
            central=False
            for yy in range(y,b):
                ry=((yy-(y+b-1)/2)/(hh/2))**2
                for xx in range(x,r):
                    rr=((xx-(x+r-1)/2)/(ww/2))**2+ry
                    v=dark[yy*w+xx]
                    if .73**2<rr<1.02**2:
                        annulus+=1;black_annulus+=v
                    if rr<.55**2:
                        inner+=1;black_inner+=v
                    if rr<.18**2 and v:
                        central=True
            if not annulus or not inner:
                continue
            support=black_annulus/annulus;inside=black_inner/inner
            if support>=.27 and .018<=inside<=.35 and central:
                circles.append((x,y,r,b,support*(1-inside)))
        if len(windows)>_MAX_CANDIDATES or len(circles)>_MAX_CANDIDATES:
            raise _ComplexityLimit
    windows=_dedup(windows)
    circles=_dedup(circles)
    rows=[]
    for c in windows:
        cw,ch=c[2]-c[0],c[3]-c[1];cy=(c[1]+c[3])/2
        peers=sorted((d for d in windows if .7*cw<=d[2]-d[0]<=1.4*cw
                      and .72*ch<=d[3]-d[1]<=1.35*ch and abs((d[1]+d[3])/2-cy)<.25*ch),
                     key=lambda d:d[0])
        cluster=[]
        for d in peers:
            if cluster and d[0]-cluster[-1][2]>cw:
                if len(cluster)>=3:
                    rows.append(cluster)
                cluster=[]
            cluster.append(d)
        if len(cluster)>=3:
            rows.append(cluster)
    def row_box(rr: list[Candidate]) -> tuple:
        return rr[0][0],min(c[1] for c in rr),rr[-1][2],max(c[3] for c in rr)
    rows.sort(key=lambda rr:(len(rr),sum(c[4] for c in rr)),reverse=True)
    reasons=[]
    digits=[]
    if rows:
        first=rows[0]
        if len(first)>12 or any(_iou(row_box(first),row_box(rr))<=.55 and len(rr)>=len(first)-1 for rr in rows[1:]):
            reasons.append("ambiguous_digit_rows")
        else:
            digits=first
    if fine_digits and digits:
        # A recovered row must be supported by several separately observed
        # cells with consistent pitch. Never invent missing cells or divide a
        # contiguous band by an assumed wheel count.
        centers=[(c[0]+c[2])/2 for c in digits]
        gaps=[b-a for a,b in zip(centers,centers[1:])]
        widths=[c[2]-c[0] for c in digits]
        pitch=sorted(gaps)[len(gaps)//2] if gaps else 0
        if (len(digits)<4 or not pitch or any(not .65*pitch<=g<=1.35*pitch for g in gaps)
                or any(a[2]-b[0]>.12*min(wa,wb)
                       for a,b,wa,wb in zip(digits,digits[1:],widths,widths[1:]))):
            digits=[]
        else:
            # Even a slight residual roll can make the axis-aligned component
            # boxes overlap. Clip only tiny overlaps between observed neighbors.
            clipped=list(digits)
            for i,(a,b) in enumerate(zip(digits,digits[1:])):
                if a[2]>b[0]:
                    edge=round((a[2]+b[0])/2)
                    c=clipped[i];d=clipped[i+1]
                    clipped[i]=(c[0],c[1],edge,c[3],c[4])
                    clipped[i+1]=(edge,d[1],d[2],d[3],d[4])
            digits=clipped
    circles=[c for c in circles if all(_iou(c,d)<.15 for d in digits)]
    if len(circles)>4:
        reasons.append("ambiguous_dial_count")
        circles=[]
    return digits,sorted(circles,key=lambda c:(c[1],c[0])),reasons

def propose_regions(image: Image.Image, reference: ProposalReference) -> ProposalBatch:
    """Propose on exactly the bound upright image, without modifying calibration.

    The caller must apply the saved orientation before calling and check the
    revision against current state before displaying/reviewing the batch.
    """
    _validate_image(image)
    o=reference.orientation
    if (type(reference.revision) is not int or reference.revision<0 or
        type(reference.geometry_revision) is not int or reference.geometry_revision<0 or
        not isinstance(reference.raw_digest,str) or not re.fullmatch(r"[a-f0-9]{64}",reference.raw_digest) or
        len(o)!=2 or any(type(v) is not int for v in o) or not 0<=o[0]<=3 or abs(o[1])>45000):
        raise ValueError("Invalid reference orientation/revision")
    if upright_digest(image)!=reference.upright_digest:
        raise ValueError("Reference image identity mismatch")
    base_reasons=["layout_not_verified","dial_count_unverified"]
    if min(image.size)<80:
        return ProposalBatch(reference,(),"manual",tuple(base_reasons+["too_small"]))
    ratio=min(1,640/max(image.size))
    w,h=max(1,round(image.width*ratio)),max(1,round(image.height*ratio))
    gray=image.resize((w,h),Image.Resampling.BILINEAR).convert("L").filter(ImageFilter.MedianFilter(3))
    try:
        digits,dials,reasons=_extract(gray)
    except _ComplexityLimit:
        return ProposalBatch(reference,(),"manual",tuple(base_reasons+["too_many_components"]))
    digit_w,digit_h=w,h
    # The normal 640px luminance/median pass runs first. For narrow
    # separators and colored roller backgrounds, a bounded 960px unfiltered
    # brightest-channel pass can recover additional *observed* cell borders.
    # It must preserve every original cell and may not override ambiguity.
    if not {"ambiguous_digit_rows", "ambiguous_dial_count", "low_contrast"}.intersection(reasons):
        ratio=min(1,960/max(image.size))
        fw,fh=max(1,round(image.width*ratio)),max(1,round(image.height*ratio))
        red,green,blue=image.resize((fw,fh),Image.Resampling.BILINEAR).split()
        fine=ImageChops.lighter(ImageChops.lighter(red,green),blue)
        try:
            fine_digits,_,fine_reasons=_extract(fine,fine_digits=True)
        except _ComplexityLimit:
            fine_digits,fine_reasons=[],[]
        if "ambiguous_digit_rows" in fine_reasons:
            # Fine evidence can expose a competing row invisible at coarse
            # resolution. Do not retain the coarse winner in that case.
            digits=[]
            reasons.append("fine_digit_rows_ambiguous")
        elif len(fine_digits)>len(digits):
            def scaled(c,ww,hh):
                return (c[0]/ww*_NORMAL,c[1]/hh*_NORMAL,c[2]/ww*_NORMAL,c[3]/hh*_NORMAL)
            base=[scaled(c,w,h) for c in digits]
            recovered=[scaled(c,fw,fh) for c in fine_digits]
            # No unrelated larger row may replace already observed evidence.
            matches=[{i for i,c in enumerate(recovered) if _iou(old,c)>.55} for old in base]
            if all(len(m)==1 for m in matches) and len({i for choices in matches for i in choices})==len(base):
                digits,digit_w,digit_h=fine_digits,fw,fh
                dials=[c for c in dials if all(_iou(scaled(c,w,h),d)<.15 for d in recovered)]
                reasons.append("fine_digit_boundaries")
    regions=[]
    for kind,items,rw,rh in (("digit",digits,digit_w,digit_h),("dial",dials,w,h)):
        for x,y,r,b,score in items:
            xx,yy=round(x/rw*_NORMAL),round(y/rh*_NORMAL)
            right,bottom=round(r/rw*_NORMAL),round(b/rh*_NORMAL)
            rect=(xx,yy,right-xx,bottom-yy)
            center=(round((x+r)/2/w*_NORMAL),round((y+b)/2/h*_NORMAL)) if kind=="dial" else None
            regions.append(RegionProposal(kind,rect,center,round(score*10000)))
    if not digits:
        reasons.append("digit_row_unknown")
    status="manual" if not regions else ("partial_or_unknown" if reasons else "provisional")
    return ProposalBatch(reference,tuple(regions),status,tuple(base_reasons+reasons))
