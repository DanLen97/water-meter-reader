"""Independent target-only R3 optical shadow. No qualification or reading path.

The local package contains JSON and two bounded ONNX byte artifacts only.
This reviewed module implements the frozen preprocessing/quality recipe; no
mounted source code, dynamic imports, model downloads, or request paths.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
import struct
import sys
import time

from PIL import Image
from .model_package import canonical_sha, verified_local_bytes
from .operational_identity import operational_layout_supported
from .region_crop import confirmed_geometry, crop_region
from .v3_shadow import canonical_crop, wheel_thresholds, UNIFORM_PROFILE, DEFAULT_THRESHOLD_PPM, WHEELS
from .window_worker import WindowWorker, _restrict_resources, _read_exact, _write_all

PACKAGE_SCHEMA='wmr-v3-target-r3-shadow-package-v1'
EVIDENCE_SCHEMA='wmr-v3-target-r3-shadow-v1'
MODEL_ID='own-target-wheel-v3-r3-experimental'
RECIPE_ID='reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1'
RECIPE={'model':'reduce-target','view':'mean','temp':1.5,'threshold':0.9,'quality_guard':True}
QUALITY_THRESHOLD_PPM=970000
ARTIFACTS={'digit_model.onnx':812462,'quality_cnn.onnx':279221}
RGB_BYTES=WHEELS*96*48*3
RESULT_FLOATS=WHEELS*12


def geometry_fingerprint(config):
    if not operational_layout_supported(config):
        raise ValueError('Unsupported target geometry')
    identity={key:config[key] for key in ('reference','orientation','digits','dials')}
    return hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class R3Spec:
    manifest_sha256: str
    reference_digest: str
    geometry_fingerprint: str
    digit_sha256: str
    quality_sha256: str

    def __post_init__(self):
        if not all(canonical_sha(value) for value in (self.manifest_sha256,self.reference_digest,self.geometry_fingerprint,self.digit_sha256,self.quality_sha256)):
            raise ValueError('Invalid R3 specification identity')

    def matches(self,config,reference_digest):
        try:
            return (reference_digest==self.reference_digest==config['reference']['digest']
                    and geometry_fingerprint(config)==self.geometry_fingerprint)
        except (ValueError,TypeError,KeyError):return False

    def metadata(self):
        return {'schema':EVIDENCE_SCHEMA,'model_id':MODEL_ID,'recipe_id':RECIPE_ID,
                'model_sha256':self.digit_sha256,'quality_model_sha256':self.quality_sha256,
                'manifest_sha256':self.manifest_sha256,'quality_threshold_ppm':QUALITY_THRESHOLD_PPM}


def load_spec(root,digest):
    if not canonical_sha(digest) or not root.is_absolute() or root.is_symlink():
        raise ValueError('Invalid trusted shadow package')
    raw=verified_local_bytes(root/'manifest.json',digest,size=None,limit=4096)
    def pairs(items):
        result=dict(items)
        if len(result)!=len(items):raise ValueError('Duplicate manifest key')
        return result
    m=json.loads(raw,object_pairs_hook=pairs)
    required={'schema','model_id','experimental_only','reference_digest','geometry_fingerprint','recipe',
              'quality_threshold_ppm','artifacts','source_manifest_sha256'}
    if (type(m) is not dict or set(m)!=required or m['schema']!=PACKAGE_SCHEMA or m['model_id']!=MODEL_ID
            or m['experimental_only'] is not True or json.dumps(m['recipe'],sort_keys=True)!=json.dumps(RECIPE,sort_keys=True)
            or type(m['quality_threshold_ppm']) is not int or m['quality_threshold_ppm']!=QUALITY_THRESHOLD_PPM
            or not all(canonical_sha(m[k]) for k in ('reference_digest','geometry_fingerprint','source_manifest_sha256'))
            or type(m['artifacts']) is not dict or set(m['artifacts'])!=set(ARTIFACTS)):
        raise ValueError('Unsupported R3 shadow manifest')
    for name,size in ARTIFACTS.items():
        a=m['artifacts'][name]
        if type(a) is not dict or set(a)!={'sha256','size'} or not canonical_sha(a['sha256']) or type(a['size']) is not int or a['size']!=size:
            raise ValueError('Unsupported R3 artifact contract')
    return R3Spec(digest,m['reference_digest'],m['geometry_fingerprint'],m['artifacts']['digit_model.onnx']['sha256'],m['artifacts']['quality_cnn.onnx']['sha256'])


def load_artifacts(root,spec):
    if type(spec) is not R3Spec or not root.is_absolute() or root.is_symlink():raise ValueError('Invalid R3 package specification')
    return tuple(verified_local_bytes(root/name,digest,size=ARTIFACTS[name],limit=ARTIFACTS[name])
                 for name,digest in zip(ARTIFACTS,(spec.digit_sha256,spec.quality_sha256)))


def input_pixels(aligned,config):
    import numpy as np
    frame,geometry=confirmed_geometry(config)
    if not operational_layout_supported(config):raise ValueError('Unsupported target layout')
    return np.stack([canonical_crop(crop_region(aligned,frame,r['rect'])[0]) for r in geometry['digits']]).tobytes()


def _resize_chroma_view(rgb):
    import numpy as np
    out=[]
    for image in rgb:
        a=np.asarray(Image.fromarray(image[10:86,4:44]).resize((40,88),Image.Resampling.BILINEAR),np.uint8)
        edge=np.concatenate((a[:3].reshape(-1,3),a[-3:].reshape(-1,3),a[:,:3].reshape(-1,3),a[:,-3:].reshape(-1,3)))
        z=np.empty((96,48,3),np.uint8);z[:]=np.median(edge,axis=0).astype(np.uint8)
        z[4:92,4:44]=a;out.append(z)
    return np.stack(out)


def _normalized_gray(rgb,mode):
    import numpy as np
    if mode=='raw_min':return rgb.min(axis=-1)[:,None].astype(np.float32)/255
    a=rgb.astype(np.float32)
    g=.299*a[...,0]+.587*a[...,1]+.114*a[...,2]
    inner=g[:,10:86,4:44];lo,hi=np.percentile(inner.reshape(len(a),-1),(5,95),axis=1)
    gnorm=np.clip((g-lo[:,None,None])/np.maximum(28,hi-lo)[:,None,None]*210+24,0,255)
    border=np.concatenate((inner[:,:4].reshape(len(a),-1),inner[:,-4:].reshape(len(a),-1),inner[:,:,:3].reshape(len(a),-1),inner[:,:,-3:].reshape(len(a),-1)),axis=1)
    gnorm=np.where((np.median(border,axis=1)<(lo+hi)*.5)[:,None,None],255-gnorm,gnorm)
    if mode=='local_gray':return (gnorm/255)[:,None].astype(np.float32)
    if mode!='chroma_soft':raise ValueError('Unsupported R3 view')
    c=np.maximum(0,a[...,0]-.5*(a[...,1]+a[...,2]));inner=c[:,10:86,4:44]
    q=np.percentile(inner.reshape(len(a),-1),(30,70,95,99),axis=1)
    colored=(q[3]-q[0]>25)&(q[2]>20)&(q[3]>28)
    ink=np.clip((c-q[0][:,None,None])/np.maximum(16.,q[3]-q[0])[:,None,None],0,1)
    isolated=.8*(235-205*(ink**.80))+.2*gnorm
    return (np.where(colored[:,None,None],isolated,gnorm)/255)[:,None].astype(np.float32)


def tensors(rgb):
    import numpy as np
    if not isinstance(rgb,np.ndarray) or rgb.dtype!=np.uint8 or rgb.shape!=(WHEELS,96,48,3):
        raise ValueError('Expected exactly eight canonical RGB crops')
    raw=_normalized_gray(rgb,'raw_min')
    chroma=_normalized_gray(_resize_chroma_view(rgb),'chroma_soft')
    features=np.concatenate([raw,_normalized_gray(rgb,'local_gray'),_normalized_gray(rgb,'chroma_soft')],axis=1).astype(np.float32)
    return raw,chroma,features


def _softmax(z):
    import numpy as np
    if not isinstance(z,np.ndarray) or z.dtype!=np.float32 or z.shape!=(WHEELS,11) or not np.isfinite(z).all():
        raise ValueError('Invalid R3 logits')
    z=z/1.5;z=z-z.max(axis=1,keepdims=True);q=np.exp(z);return q/q.sum(axis=1,keepdims=True)


def infer_sessions(digit,guard,rgb):
    import numpy as np
    raw,chroma,features=tensors(rgb)
    a,=digit.run(['digit_logits'],{'crop':raw});b,=digit.run(['digit_logits'],{'crop':chroma})
    p=np.mean([_softmax(a),_softmax(b)],axis=0).astype(np.float32)
    l,=guard.run(['known_logit'],{'features':features})
    if not isinstance(l,np.ndarray) or l.dtype!=np.float32 or l.shape!=(WHEELS,) or not np.isfinite(l).all():
        raise ValueError('Invalid R3 quality outputs')
    known=1/(1+np.exp(-np.clip(l,-80,80)))
    return p,known.astype(np.float32)


def optical_candidates(p,known,threshold_ppm=DEFAULT_THRESHOLD_PPM,*,profile=UNIFORM_PROFILE):
    import numpy as np
    thresholds=wheel_thresholds(threshold_ppm,profile,r3=True)
    if (not isinstance(p,np.ndarray) or p.shape!=(WHEELS,11) or p.dtype!=np.float32
            or not isinstance(known,np.ndarray) or known.shape!=(WHEELS,) or known.dtype!=np.float32
            or not np.isfinite(p).all() or not np.isfinite(known).all() or np.any(p<0) or np.any(p>1)
            or np.any(known<0) or np.any(known>1) or not np.allclose(p.sum(axis=1),1,rtol=0,atol=1e-5)):
        raise ValueError('Invalid R3 optical probabilities')
    out=[]
    for row,k,threshold in zip(p,known,thresholds):
        i=int(row.argmax());score=math.floor(float(row[i])*1_000_000);quality=math.floor(float(k)*1_000_000)
        reason=('unknown_class' if i==10 else 'tied_class' if int(np.sum(row==row[i]))>1 else
                'below_threshold' if score<threshold else 'quality_rejected' if quality<QUALITY_THRESHOLD_PPM else 'visible_digit')
        out.append({'candidate':i if reason=='visible_digit' else None,'raw_class':i if reason!='tied_class' else None,
                    'score_ppm':score,'quality_known_ppm':quality,'reason':reason})
    return out



BURST_DIAGNOSTIC_POLICY='local-r3-burst-optical-v1'


def burst_diagnostic(evidence):
    """Read-only summary of one retained R3 burst; never an operational reading.

    Derives only from the same bounded, verified R3 frame evidence. It does
    not consult V2 classes/centres, anchor, clock, carry or pilot outcome.
    Distinct JPEGs do not imply independent errors or a qualified capture.
    """
    from .v3_shadow import validate_frame_list
    try:
        if (type(evidence) is not dict or evidence.get('schema')!=EVIDENCE_SCHEMA
                or evidence.get('model_id')!=MODEL_ID or evidence.get('recipe_id')!=RECIPE_ID
                or evidence.get('quality_threshold_ppm')!=QUALITY_THRESHOLD_PPM
                or not all(canonical_sha(evidence.get(key)) for key in
                           ('manifest_sha256','model_sha256','quality_model_sha256','reference_digest',
                            'calibration_revision','acquisition_revision'))):
            return None
        threshold=evidence['threshold_ppm']
        profile=evidence.get('threshold_profile',UNIFORM_PROFILE)
        thresholds=wheel_thresholds(threshold,profile,r3=True)
        if ('threshold_profile' in evidence)!=('wheel_thresholds_ppm' in evidence):return None
        if 'wheel_thresholds_ppm' in evidence and evidence['wheel_thresholds_ppm']!=list(thresholds):return None
        frames=evidence['frames']
        if type(frames) is not list or not 1<=len(frames)<=10:return None
        first=frames[0]['sequence'];last=frames[-1]['sequence']
        if type(first) is not int or type(last) is not int or first<1:return None
        wheels=next((f['wheels'] for f in frames if f['wheels']),[])
        exponents=[w['exponent'] for w in wheels]
        if exponents and (len(exponents)!=8 or not all(type(e) is int and -6<=e<=12 for e in exponents)
                          or any(a-b!=1 for a,b in zip(exponents,exponents[1:]))):return None
        if not validate_frame_list(frames,first,last,[10**(e+6) for e in exponents],threshold,
                                   quality_threshold_ppm=QUALITY_THRESHOLD_PPM,profile=profile):return None
        base={'policy':BURST_DIAGNOSTIC_POLICY,'local_only':True,'frame_count':len(frames)}
        if len({f['capture_digest'] for f in frames})!=len(frames):return {**base,'status':'repeated_capture'}
        if len(frames)<2 or any(len(f['wheels'])!=8 or any(type(w['raw_class']) is not int
                      or not 0<=w['raw_class']<=9 for w in f['wheels']) for f in frames):
            return {**base,'status':'insufficient_evidence'}
        digits=[''.join(str(w['raw_class']) for w in f['wheels']) for f in frames]
        if len(set(digits))!=1:return {**base,'status':'disagreement'}
        low_score=sorted({i+1 for f in frames for i,w in enumerate(f['wheels']) if w['score_ppm']<thresholds[i]})
        low_quality=sorted({i+1 for f in frames for i,w in enumerate(f['wheels']) if w['quality_known_ppm']<QUALITY_THRESHOLD_PPM})
        return {**base,'status':'raw_agreement_only' if low_score or low_quality else 'profile_agreement',
                'raw_digits':digits[0],'min_score_ppm':min(w['score_ppm'] for f in frames for w in f['wheels']),
                'min_quality_ppm':min(w['quality_known_ppm'] for f in frames for w in f['wheels']),
                'below_score_wheels':low_score,'below_quality_wheels':low_quality}
    except (TypeError,ValueError,KeyError,AttributeError,OverflowError):
        return None


def worker_main():
    try:
        _restrict_resources()
        if hasattr(os,'nice'):
            try:os.nice(10)
            except OSError:pass
        import numpy as np
        from .window_model import _session,_validate_nodes
        inp,out=sys.stdin.buffer,sys.stdout.buffer
        n,=struct.unpack('!I',_read_exact(inp,4))
        if n!=64+sum(ARTIFACTS.values()):raise ValueError('Bad R3 envelope size')
        hashes=_read_exact(inp,64)
        digit_data=_read_exact(inp,ARTIFACTS['digit_model.onnx']);quality_data=_read_exact(inp,ARTIFACTS['quality_cnn.onnx'])
        if hashlib.sha256(digit_data).digest()!=hashes[:32] or hashlib.sha256(quality_data).digest()!=hashes[32:]:
            raise ValueError('Bad R3 artifact identity')
        digit=_session(digit_data);guard=_session(quality_data)
        if digit.get_providers()!=['CPUExecutionProvider'] or guard.get_providers()!=['CPUExecutionProvider']:
            raise ValueError('Bad provider')
        _validate_nodes(digit.get_inputs(),{'crop':(-1,1,96,48)})
        _validate_nodes(digit.get_outputs(),{'digit_logits':(-1,11)})
        _validate_nodes(guard.get_inputs(),{'features':(-1,3,96,48)})
        _validate_nodes(guard.get_outputs(),{'known_logit':(-1,)})
        def infer(data):
            p,k=infer_sessions(digit,guard,np.frombuffer(data,dtype=np.uint8).reshape(WHEELS,96,48,3))
            optical_candidates(p,k)
            return p.astype('<f4',copy=False).tobytes()+k.astype('<f4',copy=False).tobytes()
        infer(bytes(RGB_BYTES));_write_all(out,b'R')
        while True:
            command=inp.read(1)
            if not command or command==b'Q':return
            if command!=b'I':raise ValueError('Bad command')
            result=infer(_read_exact(inp,RGB_BYTES));_write_all(out,b'R');_write_all(out,result)
    except Exception:
        sys.exit(1)


class R3Worker(WindowWorker):
    def __init__(self,spec,artifacts,*,threshold_ppm=DEFAULT_THRESHOLD_PPM,profile=UNIFORM_PROFILE):
        if type(spec) is not R3Spec:raise ValueError('Invalid R3 model settings')
        wheel_thresholds(threshold_ppm,profile,r3=True)
        self.threshold_ppm=threshold_ppm
        self.profile=profile
        digit,quality=artifacts
        if (type(digit) is not bytes or type(quality) is not bytes or len(digit)!=ARTIFACTS['digit_model.onnx']
                or len(quality)!=ARTIFACTS['quality_cnn.onnx'] or hashlib.sha256(digit).hexdigest()!=spec.digit_sha256
                or hashlib.sha256(quality).hexdigest()!=spec.quality_sha256):raise ValueError('Invalid R3 artifacts')
        envelope=bytes.fromhex(spec.digit_sha256+spec.quality_sha256)+digit+quality
        super().__init__(envelope,_command=[sys.executable,'-B','-c','import sys; sys.path[:]=' + repr(sys.path)
            + '; from reader.v3_shadow_r3 import worker_main; worker_main()'])

    def infer(self,pixels,deadline):
        import numpy as np
        if type(pixels) is not bytes or len(pixels)!=RGB_BYTES:raise ValueError('Bad R3 pixels')
        raw=self._exchange((b'I',pixels),RESULT_FLOATS*4,min(deadline,time.monotonic()+3))
        values=np.frombuffer(raw,dtype='<f4')
        return optical_candidates(values[:WHEELS*11].reshape(WHEELS,11),values[WHEELS*11:],self.threshold_ppm,profile=self.profile)
