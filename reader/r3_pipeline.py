"""Bounded visual snapshots of actual R3 acquisition inputs and deterministic views.

Optional diagnostic only. Images are never used for optical decisions. The
float32 previews repeat only the versioned deterministic preprocessing of the
exact live RGB bytes; they are not another inference or a historical replay.
"""
from dataclasses import dataclass
import hashlib
import io
import re
import time
from PIL import Image,ImageOps
from .images import VerifiedJpeg,verify_jpeg,ImageError

SCHEMA="wmr-r3-pipeline-montage-v1"
WIDTH,HEIGHT=768,864
MAX_BYTES=256*1024
MAX_METADATA_BYTES=4096
BUDGET_SECONDS=2.0
STAGES={
    "original":((0,0,256,192),"jpeg_capture"),
    "oriented":((256,0,256,192),"rgb8"),
    "aligned":((512,0,256,192),"rgb8"),
    "aligned_regions":((0,192,768,96),"jpeg_contact_sheet"),
    "canonical_rgb":((0,288,768,96),"rgb8_8x96x48x3"),
    "raw_min":((0,384,768,96),"replayed_float32_8x1x96x48"),
    "chroma_soft":((0,480,768,96),"replayed_float32_8x1x96x48"),
    "quality_channels":((0,576,768,288),"replayed_float32_8x3x96x48"),
}

@dataclass(frozen=True)
class PipelineInput:
    index:int
    sequence:int
    original:VerifiedJpeg
    oriented:Image.Image|None
    aligned:Image.Image|None
    rgb:bytes|None


def _hash(data):return hashlib.sha256(data).hexdigest()


def _image_hash(image):
    # Hash actual live row-major RGB bytes without an additional full-canvas copy.
    digest=hashlib.sha256()
    for top in range(0,image.height,64):
        digest.update(image.crop((0,top,image.width,min(top+64,image.height))).tobytes())
    return digest.hexdigest()


def _place(canvas,source,slot):
    x,y,w,h=slot
    preview=ImageOps.contain(source,(w,h),Image.Resampling.LANCZOS)
    canvas.paste(preview,(x+(w-preview.width)//2,y+(h-preview.height)//2))


def _wheel_row(canvas,images,slot,row=0):
    x,y,w,h=slot
    if len(images)!=8:raise ValueError("Invalid visual wheel count")
    for i,image in enumerate(images):
        _place(canvas,image,(x+i*(w//8),y+row*96,w//8,96))


def build_pipeline(item,region_sheet,deadline):
    """Produce one bounded visual montage tied to a single actual frame."""
    if type(item) is not PipelineInput or time.monotonic()>=deadline or type(item.original) is not VerifiedJpeg:return None
    try:
        import numpy as np
        from .v3_shadow_r3 import tensors,RGB_BYTES
        canvas=Image.new("RGB",(WIDTH,HEIGHT),(28,33,36));stages=[]
        def current():return time.monotonic()<deadline-.05
        def add(stage,digest,shape):
            slot,format_id=STAGES[stage]
            stages.append({"stage":stage,"source_sha256":digest,"source_format":format_id,
                           "source_shape":list(shape),"rect":list(slot)})
        if current():
            with Image.open(io.BytesIO(item.original.data),formats=["JPEG"]) as raw:
                _place(canvas,ImageOps.exif_transpose(raw).convert("RGB"),STAGES['original'][0])
            add('original',item.original.digest,(item.original.height,item.original.width))
        for stage,source in (('oriented',item.oriented),('aligned',item.aligned)):
            if not current():break
            if source is not None and source.mode=='RGB':
                _place(canvas,source,STAGES[stage][0]);add(stage,_image_hash(source),(source.height,source.width,3))
        if current() and type(region_sheet) is VerifiedJpeg and item.aligned is not None:
            with Image.open(io.BytesIO(region_sheet.data),formats=["JPEG"]) as image:
                if image.size!=(640,96):return None
                # The exact retained contact-sheet tiles are shown individually
                # with visible gutters, in the same left-to-right wheel order.
                _wheel_row(canvas,[image.crop((i*80,0,(i+1)*80,96)) for i in range(8)],STAGES['aligned_regions'][0])
            add('aligned_regions',region_sheet.digest,(region_sheet.height,region_sheet.width))
        if current() and item.aligned is not None and type(item.rgb) is bytes and len(item.rgb)==RGB_BYTES:
            rgb=np.frombuffer(item.rgb,dtype=np.uint8).reshape(8,96,48,3)
            _wheel_row(canvas,[Image.fromarray(i) for i in rgb],STAGES['canonical_rgb'][0]);add('canonical_rgb',_hash(item.rgb),rgb.shape)
            # Same frozen, pure preprocessing as the worker, from EXACT bytes
            # submitted during the live inference. No current geometry or model
            # calls are consulted, and scores are the original retained scores.
            if current():
                raw,chroma,quality=tensors(rgb)
                for name,features in (('raw_min',raw),('chroma_soft',chroma),('quality_channels',quality)):
                    if not current():break
                    for row in range(features.shape[1]):
                        gray=np.rint(np.clip(features[:,row],0,1)*255).astype(np.uint8)
                        _wheel_row(canvas,[Image.fromarray(x).convert('RGB') for x in gray],STAGES[name][0],row)
                    add(name,_hash(features.astype('<f4',copy=False).tobytes()),features.shape)
        if not stages or not current():return None
        data=None
        for quality in (76,58):
            output=io.BytesIO();canvas.save(output,"JPEG",quality=quality,exif=b"")
            data=output.getvalue()
            if len(data)<=MAX_BYTES:break
        if len(data)>MAX_BYTES:return None
        image=verify_jpeg(data)
        metadata={"schema":SCHEMA,"frame_index":item.index,"sequence":item.sequence,"capture_digest":item.original.digest,
                  "width":WIDTH,"height":HEIGHT,"media_type":"image/jpeg","image_sha256":image.digest,"stages":stages}
        return (metadata,image) if valid_metadata(metadata) else None
    except (ValueError,TypeError,AttributeError,OSError,ImageError,ImportError):return None


def _int(value,low,high):return type(value) is int and low<=value<=high

def _sha(value):return type(value) is str and bool(re.fullmatch(r"[a-f0-9]{64}",value))


def valid_metadata(m):
    """Strict schema/slot/shape validation independent of mutable configuration."""
    try:
        if (type(m) is not dict or set(m)!={'schema','frame_index','sequence','capture_digest','width','height','media_type','image_sha256','stages'}
                or m['schema']!=SCHEMA or not _int(m['frame_index'],0,1) or not _int(m['sequence'],1,2**63-1)
                or (m['width'],m['height'],m['media_type'])!=(WIDTH,HEIGHT,'image/jpeg') or not _sha(m['capture_digest'])
                or not _sha(m['image_sha256']) or type(m['stages']) is not list or not 1<=len(m['stages'])<=len(STAGES)):return False
        positions=[]
        for stage in m['stages']:
            if type(stage) is not dict or set(stage)!={'stage','source_sha256','source_format','source_shape','rect'}:return False
            name=stage['stage'];slot,format_id=STAGES[name]
            if name in positions or not _sha(stage['source_sha256']) or stage['source_format']!=format_id or stage['rect']!=list(slot):return False
            shape=stage['source_shape']
            if type(shape) is not list or not all(type(v) is int for v in shape):return False
            if name=='original':
                if len(shape)!=2 or not all(_int(x,1,4096) for x in shape) or stage['source_sha256']!=m['capture_digest']:return False
            elif name in ('oriented','aligned'):
                if len(shape)!=3 or shape[-1]!=3 or not all(_int(x,1,8192) for x in shape[:2]):return False
            else:
                expected={'aligned_regions':[96,640],'canonical_rgb':[8,96,48,3],
                          'raw_min':[8,1,96,48],'chroma_soft':[8,1,96,48],'quality_channels':[8,3,96,48]}[name]
                if shape!=expected:return False
            positions.append(name)
        if positions!=[s for s in STAGES if s in positions]:return False
        if any(s in positions for s in ('aligned_regions','canonical_rgb','raw_min','chroma_soft','quality_channels')) and 'aligned' not in positions:return False
        if any(s in positions for s in ('raw_min','chroma_soft','quality_channels')) and 'canonical_rgb' not in positions:return False
        return True
    except (TypeError,KeyError,AttributeError):return False


def verified_montage(data,metadata):
    try:
        if not valid_metadata(metadata) or type(data) is not bytes or len(data)>MAX_BYTES:return None
        with Image.open(io.BytesIO(data),formats=["JPEG"]) as raw:
            if raw.size!=(WIDTH,HEIGHT) or raw.getexif().get(274,1)!=1:return None
        im=verify_jpeg(data)
        return im if (im.width,im.height,im.digest)==(WIDTH,HEIGHT,metadata['image_sha256']) else None
    except (ValueError,ImageError,TypeError,AttributeError,OSError):return None
