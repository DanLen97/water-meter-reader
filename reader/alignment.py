"""Conservative bounded similarity-free Euclidean registration, CPU only.

The reference and observation must be identically oriented expanded canvases.
Only static texture, away from confirmed variable digit/dial rects, is used.
Result is provisional registration evidence; never overwrites reference,
calibration or reading. Ambiguous, unsupported or out-of-bound => reject.

Synthetic-only evidence. Repeated patterns outside the searched motion range,
partial occlusion of unsampled texture, static-looking impostors and
perspective/scale changes may invalidate the estimate. Never treat a strong
score as physical proof of a camera position or reading, and do not widen
the bounds to recover uncertain layouts.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median
from PIL import Image,ImageFilter
import numpy as np

_NORMAL=1_000_000

@dataclass(frozen=True)
class AlignmentResult:
    accepted: bool
    reason: str
    dx: float | None = None  # full-resolution pixel displacement reference -> observation
    dy: float | None = None
    clockwise_degrees: float | None = None   # rotate about common canvas center then translate
    correlation: float | None = None
    runner_up: float | None = None
    overlap_lower_bound: float | None = None
    static_samples: int = 0

def _reject(reason: str, samples: int=0) -> AlignmentResult:
    return AlignmentResult(False,reason,static_samples=samples)

def _bilinear_samples(b: np.ndarray, w: int, h: int, coordinates: np.ndarray,
                      dx: float, dy: float) -> list[float] | None:
    """Vectorize the bounded scalar sampler without changing its arithmetic.

    Keep float64 and the original operation order. Return Python floats so the
    downstream correlation/glare reductions and tie-breaking remain unchanged.
    """
    xs,ys=coordinates
    x=xs+dx;y=ys+dy
    if not (np.all((0<=x)&(x<w-1)) and np.all((0<=y)&(y<h-1))):
        return None
    xx=x.astype(np.intp); yy=y.astype(np.intp);fx=x-xx;fy=y-yy;j=yy*w+xx
    return ((1-fy)*((1-fx)*b[j]+fx*b[j+1])+fy*((1-fx)*b[j+w]+fx*b[j+w+1])).tolist()


@dataclass(frozen=True)
class _PreparedAlignmentReference:
    """Immutable bounded static samples, never the source JPEG or upright pixels."""
    size: tuple[int,int]
    variable_rects: tuple[tuple[int,int,int,int],...]
    w: int
    h: int
    sx: float
    sy: float
    span: int
    max_rot: int
    samples: tuple
    values: tuple[float,...]
    energy: float
    identity_patches: tuple = ()
    static_anchors: tuple = ()


def _validate_mask(variable_rects):
    if not variable_rects or len(variable_rects)>32:
        return _reject("static_mask_required")
    for box in variable_rects:
        if not isinstance(box,(tuple,list)) or len(box)!=4 or any(type(v) is not int for v in box):
            return _reject("invalid_mask")
        x,y,w,h=box
        if not (0<=x<x+w<=_NORMAL and 0<=y<y+h<=_NORMAL):
            return _reject("invalid_mask")
    return None


def _valid_size(size):
    return min(size)>=100 and max(size)<=5800 and size[0]*size[1]<=8_000_000


def _prepare_alignment_reference(reference: Image.Image, variable_rects, source_contains=None, *, static_anchors=()):
    """Prepare static evidence only, after validating reference and mask."""
    if not isinstance(reference,Image.Image) or reference.mode!="RGB":
        return _reject("unsupported_image")
    if not _valid_size(reference.size):
        return _reject("unsupported_canvas")
    rejected=_validate_mask(variable_rects)
    if rejected is not None:
        return rejected
    if (type(static_anchors) not in (tuple,list) or len(static_anchors)>4
            or (static_anchors and _validate_mask(static_anchors) is not None)):
        return _reject("invalid_static_anchors")
    w0,h0=reference.size
    ratio=min(1.,320/max(w0,h0))
    w,h=round(w0*ratio),round(h0*ratio)
    if min(w,h)<72:
        return _reject("unsupported_canvas")
    sx,sy=w0/w,h0/h
    ref=reference.resize((w,h),Image.Resampling.BILINEAR).convert("L").filter(ImageFilter.GaussianBlur(.35))
    a=ref.tobytes()
    # Broad sentinel search has greater bounds than the actual accepted motion.
    # Margin excludes variable patches even for every search candidate.
    span=max(4,math.ceil(min(w,h)*.04/2)*2)
    max_rot=4
    margin=math.ceil(span+math.hypot(w,h)/2*math.radians(max_rot)+3)
    boxes=[(x*w/_NORMAL-margin,y*h/_NORMAL-margin,
            (x+ww)*w/_NORMAL+margin,(y+hh)*h/_NORMAL+margin)
           for x,y,ww,hh in variable_rects]
    # Spread static samples across 4 quadrants, with a sufficient spatial
    # footprint. High-gradient sample bias alone cannot establish identity.
    quadrant=[[] for _ in range(4)]
    includes=[(x*w/_NORMAL,y*h/_NORMAL,(x+ww)*w/_NORMAL,(y+hh)*h/_NORMAL)
              for x,y,ww,hh in static_anchors]
    # An explicit anchor may exclude reflections in a whole side of the image.
    # Its own bounding box still has to support distributed 2-D texture.
    mx=(min(c[0] for c in includes)+max(c[2] for c in includes))/2 if includes else w/2
    my=(min(c[1] for c in includes)+max(c[3] for c in includes))/2 if includes else h/2
    for y in range(margin,h-margin,3):
        for x in range(margin,w-margin,3):
            if ((includes and not any(l<=x<=r and t<=y<=z for l,t,r,z in includes))
                    or any(l<=x<=r and t<=y<=z for l,t,r,z in boxes)
                    or (source_contains is not None and not source_contains((x+.5)*sx,(y+.5)*sy,math.sqrt(2)*margin*max(sx,sy)))):
                continue
            j=y*w+x
            gradient=abs(a[j+1]-a[j-1])+abs(a[j+w]-a[j-w])
            if gradient<14:
                continue
            q=int(x>=mx)+2*int(y>=my)
            quadrant[q].append((gradient,x,y,a[j]))
    if sum(len(items)>=24 for items in quadrant)<3:
        return _reject("insufficient_static_texture")
    # Deterministic rank, capped per quadrant; coverage check further below.
    samples=[]
    for q,items in enumerate(quadrant):
        # Uniformly sample spatially distributed eligible pixels rather than
        # letting a single logo dominate by contrast.
        count=min(112,len(items))
        if count:
            samples.extend((x,y,v,q) for _,x,y,v in (items[i*len(items)//count] for i in range(count)))
    n=len(samples)
    if includes and samples:
        # Do not qualify a tiny printed logo as rigid registration evidence.
        xs=[s[0] for s in samples];ys=[s[1] for s in samples]
        if max(xs)-min(xs)<.25*w or max(ys)-min(ys)<.20*h:
            return _reject("insufficient_static_texture",n)
    if n<96:
        return _reject("insufficient_static_texture",n)
    mean=sum(v for _,_,v,_ in samples)/n
    values=[v-mean for _,_,v,_ in samples]
    energy=sum(v*v for v in values)
    if energy/n<64:
        return _reject("insufficient_static_texture",n)
    # Separate high-resolution texture is only used to corroborate rigid
    # identity when the downsampled runner-up is marginally ambiguous.
    identity_patches=_prepare_identity_patches(reference,samples,sx,sy)
    return _PreparedAlignmentReference(reference.size,tuple(tuple(box) for box in variable_rects),
                                       w,h,sx,sy,span,max_rot,tuple(samples),tuple(values),energy,identity_patches,tuple(tuple(a) for a in static_anchors))


_PATCH_RADIUS=8
_PATCH_SEARCH=3

def _prepare_identity_patches(reference,samples,sx,sy):
    # Existing static samples already exclude the full changing-region and
    # search margin. Take small actual source patches, never wheel pixels.
    gray=np.asarray(reference.convert("L"),dtype=np.float32)
    groups=[[] for _ in range(4)]
    radius=_PATCH_RADIUS
    for x,y,_,q in samples:
        X=round((x+.5)*sx-.5);Y=round((y+.5)*sy-.5)
        if not (radius+_PATCH_SEARCH<=X<gray.shape[1]-radius-_PATCH_SEARCH
                and radius+_PATCH_SEARCH<=Y<gray.shape[0]-radius-_PATCH_SEARCH):continue
        tile=gray[Y-radius:Y+radius+1,X-radius:X+radius+1]
        if float(tile.var())<80:continue
        gy,gx=np.gradient(tile)
        # Exclude flat and one-dimensional edges: the smaller structure
        # tensor eigenvalue must establish texture in both directions.
        a=float(np.mean(gx*gx));d=float(np.mean(gy*gy));b=float(np.mean(gx*gy))
        eig=(a+d-math.sqrt((a-d)**2+4*b*b))/2
        if eig<2:continue
        if any((X-xx)**2+(Y-yy)**2<(2*radius+1)**2 for xx,yy,_ in groups[q]):continue
        if len(groups[q])>=16:continue
        centered=np.asarray(tile-tile.mean(),dtype=np.float32)
        centered.setflags(write=False)
        groups[q].append((X,Y,centered))
    return tuple(tuple(group) for group in groups)


def _patch_corrob_identity(prepared,observation,downsampled,best,ncc,second):
    # Keep global photometric/geometry qualification and distinct-basin
    # bound. Independent native-resolution patch votes replace only the
    # brittle absolute-pixel residual test, never a nonzero transform.
    if (best!=(0,0,0) or not .99<=ncc<=1.000000000001
            or not .84<=second<=.96 or ncc-second<.04):
        return False
    # A small reflective area may alter a few sampled intensities, but
    # the static brightness change overall must still be common, bounded,
    # and broadly consistent. No value is changed or fit per quadrant.
    diffs=[[] for _ in range(4)]
    for x,y,v,q in prepared.samples:diffs[q].append(float(downsampled[y*prepared.w+x])-v)
    offset=median(d for group in diffs for d in group)
    if abs(offset)>12:return False
    # Corroborate the shared offset in at least three quadrants. A local
    # reflection in one region may affect reduced-canvas intensity, but
    # never discard it from the independently measured native-patch motion
    # votes below. Opposed illumination in a majority still rejects.
    photometric=0
    for group in diffs:
        if not group:continue
        residuals=[abs(d-offset) for d in group]
        if sum(residuals)>8*len(group) or abs(median(group)-offset)>6:return False
        if (len(group)>=24 and abs(median(group)-offset)<=4
                and sum(residuals)<=5*len(group) and sum(r<=6 for r in residuals)*5>=4*len(group)):
            photometric+=1
    if photometric<3 or sum(len(g)>=3 for g in prepared.identity_patches)<3:return False
    gray=np.asarray(observation.convert("L"),dtype=np.float32)
    radius=_PATCH_RADIUS
    supported=0
    for group in prepared.identity_patches:
        if len(group)<3:continue
        near=strong=0
        for X,Y,p in group:
            norm=float(np.sum(p*p))
            scores=[]
            for dx in range(-_PATCH_SEARCH,_PATCH_SEARCH+1):
                for dy in range(-_PATCH_SEARCH,_PATCH_SEARCH+1):
                    tile=gray[Y+dy-radius:Y+dy+radius+1,X+dx-radius:X+dx+radius+1]
                    if tile.shape!=p.shape:return False
                    z=tile-tile.mean()
                    denom=math.sqrt(norm*float(np.sum(z*z)))
                    score=float(np.sum(p*z))/denom if denom>0 else -1.
                    scores.append((score,dx,dy))
            winner=max(scores)
            zero=next(score for score,dx,dy in scores if dx==dy==0)
            alternate=max(score for score,dx,dy in scores if abs(dx)>=2 or abs(dy)>=2)
            if zero>=.95 and abs(winner[1])<=1 and abs(winner[2])<=1:
                near+=1
                if zero-alternate>=.01:strong+=1
        # All available sufficiently textured quadrants must agree; no
        # ignoring an inconsistent quadrant with independently useful patches.
        if near*5<4*len(group):return False
        if strong>=2:supported+=1
    return supported>=3


def _corroborated_identity(prepared,b,best,ncc,second):
    """Exception only for near-identical static pixels at the literal identity.

    NCC alone ignores brightness offsets and can be high for repetitive
    texture. The normal distinct-basin margin is NOT changed. A narrowly
    bounded alternative margin is considered only when absolute grayscale
    residuals and independently textured spatial quadrants corroborate the
    exact unwarped observation. A missing/ambiguous alternative is no proof.
    """
    if (best!=(0,0,0) or not .999<=ncc<=1.000000000001
            or not .84<=second<=.96 or ncc-second<.04):
        return False
    pairs=[[] for _ in range(4)]
    for x,y,v,q in prepared.samples:
        # These are actual reference samples, not interpolated/padded pixels.
        pairs[q].append((float(v),float(b[y*prepared.w+x])))
    supported=0
    for group in pairs:
        if len(group)<24:continue
        # Independently corroborate the nearly identical static structure
        # throughout all adequately sampled quadrants; never use digit pixels.
        mean_v=sum(v for v,_ in group)/len(group)
        mean_r=sum(r for _,r in group)/len(group)
        energy_v=sum((v-mean_v)**2 for v,_ in group)
        energy_r=sum((r-mean_r)**2 for _,r in group)
        if min(energy_v,energy_r)<64*len(group):return False
        cross=sum((v-mean_v)*(r-mean_r) for v,r in group)
        if cross/math.sqrt(energy_v*energy_r)<.995:return False
        supported+=1
    if supported<3:return False

    differences=[[r-v for v,r in group] for group in pairs if group]
    def residuals_ok(offset,max_error,mean_error):
        return all(max(abs(d-offset) for d in group)<=max_error
                   and sum(abs(d-offset) for d in group)<=mean_error*len(group)
                   for group in differences)

    # Preserve the original absolute-pixel corroboration path. A common
    # exposure/LED drift can offset the same stationary scene by a handful
    # of gray levels; do not make a per-area fit that could erase a defect.
    if residuals_ok(0,10,6):return True
    offset=median(d for group in differences for d in group)
    # One bounded additive term, used ONLY for verification, never applied
    # to the observation, model input, or registration search. Tighter
    # residual tolerances and all local structural gates remain mandatory.
    if abs(offset)>12:return False
    medians=[median(group) for group in differences if len(group)>=24]
    if max(medians)-min(medians)>3:return False
    # Reject nearby strong residuals even across quadrant boundaries. A
    # compact cluster is more likely a local obstruction than codec noise.
    tail=[]
    for x,y,v,_ in prepared.samples:
        if abs(float(b[y*prepared.w+x])-v-offset)>6:
            if any((x-xx)**2+(y-yy)**2<=36 for xx,yy in tail):return False
            tail.append((x,y))
    for group in differences:
        residuals=[abs(d-offset) for d in group]
        # JPEG/quantization noise can perturb isolated static samples. Keep
        # their absolute magnitude bounded and bound the sparse tail per
        # quadrant, not just a global mean which could conceal a local defect.
        if (max(abs(d) for d in group)>18 or max(residuals)>16
                or sum(residuals)>3*len(group)):
            return False
        tail_limit=max(1,len(group)//50) if len(group)>=24 else 0
        if sum(r>6 for r in residuals)>tail_limit:return False
    return True


def align_reference(reference: Image.Image | _PreparedAlignmentReference, observation: Image.Image, *,
                    variable_rects: tuple[tuple[int,int,int,int],...],
                    source_contains=None, static_anchors=()) -> AlignmentResult:
    """Bounded Euclidean matching against known static areas.

    Reference/observation have same upright canvas. Variable rects are exact
    normalized millionths in reference frame, including every roller/dial and
    other known changing areas. No affine/scale correction. Rejects no-mask
    input; caller must use confirmed geometry, not proposed geometry.

    The private prepared-reference type is for the verified configuration
    adapter only. It must bind the same immutable pixel and footprint identity;
    no HTTP input can supply prepared evidence.
    """
    if not isinstance(observation,Image.Image) or observation.mode!="RGB":
        return _reject("unsupported_image")
    if type(reference) is not _PreparedAlignmentReference and (
            not isinstance(reference,Image.Image) or reference.mode!="RGB"):
        return _reject("unsupported_image")
    if reference.size!=observation.size or not _valid_size(reference.size):
        return _reject("unsupported_canvas")
    rejected=_validate_mask(variable_rects)
    if rejected is not None:
        return rejected
    if (type(static_anchors) not in (tuple,list) or len(static_anchors)>4
            or (static_anchors and _validate_mask(static_anchors) is not None)):
        return _reject("invalid_static_anchors")
    if type(reference) is _PreparedAlignmentReference:
        if (reference.variable_rects!=tuple(tuple(box) for box in variable_rects)
                or reference.static_anchors!=tuple(tuple(box) for box in static_anchors)):
            return _reject("invalid_mask")
        prepared=reference
    else:
        prepared=(_prepare_alignment_reference(reference,variable_rects,source_contains,static_anchors=static_anchors)
                  if static_anchors else _prepare_alignment_reference(reference,variable_rects,source_contains))
    if isinstance(prepared,AlignmentResult):
        return prepared
    w0,h0=prepared.size
    w,h,sx,sy=prepared.w,prepared.h,prepared.sx,prepared.sy
    span,max_rot=prepared.span,prepared.max_rot
    samples,values,energy=prepared.samples,prepared.values,prepared.energy
    n=len(samples)
    obs=observation.resize((w,h),Image.Resampling.BILINEAR).convert("L").filter(ImageFilter.GaussianBlur(.35))
    b=np.frombuffer(obs.tobytes(),dtype=np.uint8)
    # Pixel-edge center, equivalent pixel-center index coordinates.
    cx,cy=(w-1)/2,(h-1)/2
    cache={}
    rotated={}
    def coords(angle: float):
        if angle not in rotated:
            c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
            # Euclidean in full-resolution pixel axes despite rounded resize.
            rotated[angle]=np.asarray([(cx+c*(x-cx)-s*(y-cy)*sy/sx,
                             cy+s*(x-cx)*sx/sy+c*(y-cy)) for x,y,_,_ in samples],dtype=np.float64).T
        return rotated[angle]
    def score(dx: float,dy: float,angle: float):
        key=(dx,dy,angle)
        if key in cache:
            return cache[key]
        readings=_bilinear_samples(b,w,h,coords(angle),dx,dy)
        if readings is None:
            cache[key]=(-1.,0.);return cache[key]
        av=sum(readings)/n
        denom=sum((v-av)**2 for v in readings)
        ncc=sum(v*(r-av) for v,r in zip(values,readings))/math.sqrt(energy*denom) if denom/n>=64 else -1.
        glare=sum(r>=248 and v<225 for r,(_,_,v,_) in zip(readings,samples))/n
        cache[key]=(ncc,glare)
        return cache[key]
    # Coarse broad search, then refine distinct basins using a bounded budget.
    for angle in range(-max_rot,max_rot+1,2):
        for dx in range(-span,span+1,2):
            for dy in range(-span,span+1,2):
                score(dx,dy,angle)
    basins=[]
    for key in sorted(cache,key=lambda k:cache[k][0],reverse=True):
        if all(math.hypot(key[0]-p[0],key[1]-p[1])>=3 or abs(key[2]-p[2])>=3 for p in basins):
            basins.append(key)
        if len(basins)>=5:
            break
    for dx,dy,angle in basins:
        for xx in (dx-1,dx,dx+1):
            for yy in (dy-1,dy,dy+1):
                for aa in (angle-1,angle,angle+1):
                    if abs(xx)<=span and abs(yy)<=span and abs(aa)<=max_rot:
                        score(xx,yy,aa)
    best=max(cache,key=lambda k:cache[k][0])
    dx,dy,angle=best
    # Half-pixel and half-degree local refinement.
    for xx in (dx-.5,dx,dx+.5):
        for yy in (dy-.5,dy,dy+.5):
            for aa in (angle-.5,angle,angle+.5):
                if abs(xx)<=span and abs(yy)<=span and abs(aa)<=max_rot:
                    score(xx,yy,aa)
    best=max(cache,key=lambda k:cache[k][0])
    dx,dy,angle=best
    ncc,glare=cache[best]
    alternatives=[v[0] for k,v in cache.items() if math.hypot(k[0]-dx,k[1]-dy)>=3 or abs(k[2]-angle)>=2.5]
    second=max(alternatives,default=-1.)
    full_dx,full_dy=dx*sx,dy*sy
    # Conservative common overlap: inner rectangle eroded by maximum corner motion.
    displacement=math.hypot(full_dx,full_dy)+math.hypot(w0,h0)*math.sin(abs(math.radians(angle))/2)
    overlap=max(0.,w0-2*displacement)*max(0.,h0-2*displacement)/(w0*h0)
    reason="aligned"
    if ncc<.90:
        reason="weak_static_match"
    elif glare>.025:
        reason="possible_glare"
    elif (second>=.84 and ncc-second<.055 and not _corroborated_identity(prepared,b,best,ncc,second)
          and not _patch_corrob_identity(prepared,observation,b,best,ncc,second)):
        reason="ambiguous_static_match"
    elif math.hypot(full_dx,full_dy)>.025*min(w0,h0) or abs(angle)>2.0:
        reason="excessive_motion"
    elif overlap<.80:
        reason="insufficient_overlap"
    else:
        # All configured variable patches must remain on canvas with room for
        # resampling (no clipping / silently missing region).
        c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
        for x,y,ww,hh in variable_rects:
            for xx in (x*w0/_NORMAL,(x+ww)*w0/_NORMAL):
                for yy in (y*h0/_NORMAL,(y+hh)*h0/_NORMAL):
                    rx=xx-w0/2;ry=yy-h0/2
                    xx2=w0/2+c*rx-s*ry+full_dx
                    yy2=h0/2+s*rx+c*ry+full_dy
                    if not (1<=xx2<=w0-1 and 1<=yy2<=h0-1):
                        reason="region_outside_overlap"
    return AlignmentResult(reason=="aligned",reason,full_dx,full_dy,angle,ncc,second,overlap,n)
