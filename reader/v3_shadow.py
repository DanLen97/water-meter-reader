"""Opt-in V3 calibrated-wheel shadow, strictly optical and never operational."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import time

from PIL import Image
from .model_package import canonical_sha, verified_local_bytes
from .region_crop import confirmed_geometry, crop_region
from .operational_identity import operational_layout_supported
from .window_worker import WindowWorker, _restrict_resources, _read_exact, _write_all

MODEL_SHA = '91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308'
MANIFEST_ENV = 'WMR_V3_SHADOW_MANIFEST_SHA256'
THRESHOLD_ENV = 'WMR_V3_SHADOW_THRESHOLD_PPM'
MODEL_ENV = 'WMR_V3_SHADOW_MODEL'
PROFILE_ENV = 'WMR_V3_SHADOW_PROFILE'
UNIFORM_PROFILE = 'uniform'
TARGET_6_7_PROFILE = 'target-6-7-70'
DEFAULT_THRESHOLD_PPM = 900000
SHADOW_THRESHOLDS_PPM = (850000,900000)
PACKAGE_DIR = Path('/opt/wmr-v3-shadow-package')
MODEL_SIZE = 811508
SCHEMA = 'wmr-v3-calibrated-wheel-shadow-v1'
MANIFEST = {'schema': SCHEMA, 'artifact': 'model.onnx', 'sha256': MODEL_SHA, 'size': MODEL_SIZE,
            'input': ['crop','float32','N',1,96,48], 'output': ['digit_logits','float32','N',11],
            'preprocessing': 'calibrated-crop-raw-min-v1', 'temperature': 1.2, 'threshold': .90,
            'operational': False}
WHEELS = 8
PIXELS = WHEELS * 96 * 48
MAX_METADATA_BYTES = 16384
MAX_TOTAL_BYTES = 2 * 1024 * 1024
SHADOW_BUDGET_SECONDS = 18.0
SHADOW_WRITE_BUDGET_SECONDS = 1.0


def valid_threshold_ppm(value):
    return type(value) is int and value in SHADOW_THRESHOLDS_PPM


def configured_threshold_ppm(raw):
    """Absent is the frozen default; any other unsupported value disables shadow."""
    if raw is None:return DEFAULT_THRESHOLD_PPM
    return {'850000':850000,'900000':900000}.get(raw) if type(raw) is str else None


def configured_model(raw):
    if raw is None:return 'legacy'
    return raw if type(raw) is str and raw in ('legacy','r3') else None


def configured_profile(raw,model,threshold_ppm):
    """Strict operator opt-in; incompatible settings disable shadow only."""
    if raw is None or raw==UNIFORM_PROFILE:return UNIFORM_PROFILE
    if (type(raw) is str and raw==TARGET_6_7_PROFILE and model=='r3' and threshold_ppm==850000):
        return TARGET_6_7_PROFILE
    return None


def wheel_thresholds(threshold_ppm,profile=UNIFORM_PROFILE,*,r3=False):
    if not valid_threshold_ppm(threshold_ppm):raise ValueError('Invalid shadow threshold')
    if profile==UNIFORM_PROFILE:return (threshold_ppm,)*WHEELS
    if profile==TARGET_6_7_PROFILE and r3 is True and threshold_ppm==850000:
        return (850000,850000,850000,850000,850000,700000,700000,850000)
    raise ValueError('Incompatible shadow optical profile')


def load_package(root, digest):
    if not canonical_sha(digest) or not root.is_absolute() or root.is_symlink():
        raise ValueError('Invalid trusted shadow package')
    raw = verified_local_bytes(root / 'manifest.json', digest, size=None, limit=4096)
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError('Duplicate key')
        return result
    manifest = json.loads(raw, object_pairs_hook=pairs)
    # Compare canonical encodings, including JSON number/boolean types.
    if json.dumps(manifest, sort_keys=True) != json.dumps(MANIFEST, sort_keys=True):
        raise ValueError('Unsupported shadow contract')
    return verified_local_bytes(root / 'model.onnx', MODEL_SHA, size=MODEL_SIZE, limit=MODEL_SIZE)


def canonical_crop(cell):
    import numpy as np
    if not isinstance(cell, Image.Image) or cell.mode != 'RGB' or min(cell.size) < 1:
        raise ValueError('RGB wheel crop required')
    rgb = np.asarray(cell.resize((40,76), Image.Resampling.BILINEAR), np.uint8)
    border = np.concatenate((rgb[:5].reshape(-1,3),rgb[-5:].reshape(-1,3),rgb[:,:4].reshape(-1,3),rgb[:,-4:].reshape(-1,3)))
    bg = np.median(border,axis=0).astype(np.uint8)
    arr = np.empty((96,48,3),np.uint8); arr[:] = bg; arr[10:86,4:44] = rgb
    return arr


def input_pixels(aligned, config):
    import numpy as np
    if not operational_layout_supported(config):
        raise ValueError('Unsupported shadow layout')
    frame, geometry = confirmed_geometry(config)
    crops = [canonical_crop(crop_region(aligned, frame, region['rect'])[0]) for region in geometry['digits']]
    return np.stack(crops).min(axis=-1).tobytes()


def optical_candidates(logits,threshold_ppm=DEFAULT_THRESHOLD_PPM):
    import numpy as np
    if (not valid_threshold_ppm(threshold_ppm) or not isinstance(logits,np.ndarray) or logits.dtype != np.float32 or logits.shape != (WHEELS,11)
            or not np.isfinite(logits).all()):
        raise ValueError('Invalid optical output')
    z = logits / 1.2; z = z-z.max(axis=1,keepdims=True)
    p = np.exp(z); p /= p.sum(axis=1,keepdims=True)
    out = []
    for row in p:
        i = int(row.argmax()); score = float(row[i])
        reason = 'unknown_class' if i == 10 else 'tied_class' if int(np.sum(row == score)) > 1 else 'below_threshold' if score < threshold_ppm/1_000_000 else 'visible_digit'
        out.append({'candidate': i if reason == 'visible_digit' else None, 'raw_class': i if reason != 'tied_class' else None, 'score_ppm': math.floor(score*1_000_000), 'reason': reason})
    return out


def worker_main():
    """Fixed eight independent crops, isolated native child with watchdog."""
    try:
        _restrict_resources()
        if hasattr(os,'nice'):
            try:os.nice(10)
            except OSError:pass
        import hashlib
        import struct
        import numpy as np
        from .window_model import _session, _validate_nodes
        inp,out = sys.stdin.buffer,sys.stdout.buffer
        size, = struct.unpack('!I', _read_exact(inp,4))
        if size != MODEL_SIZE:
            raise ValueError('Bad size')
        artifact = _read_exact(inp,size)
        if hashlib.sha256(artifact).hexdigest() != MODEL_SHA:
            raise ValueError('Bad identity')
        session = _session(artifact)
        if session.get_providers() != ['CPUExecutionProvider']:
            raise ValueError('Bad provider')
        _validate_nodes(session.get_inputs(), {'crop':(-1,1,96,48)})
        _validate_nodes(session.get_outputs(), {'digit_logits':(-1,11)})
        def infer(pixels):
            tensor = np.frombuffer(pixels,dtype=np.uint8).reshape(WHEELS,1,96,48).astype(np.float32)/255
            values, = session.run(['digit_logits'], {'crop':tensor})
            optical_candidates(values)
            return values.astype('<f4',copy=False).tobytes()
        infer(bytes(PIXELS))
        _write_all(out,b'R')
        while True:
            command = inp.read(1)
            if not command or command == b'Q': return
            if command != b'I': raise ValueError('Bad command')
            result = infer(_read_exact(inp,PIXELS))
            _write_all(out,b'R'); _write_all(out,result)
    except Exception:
        sys.exit(1)


class ShadowWorker(WindowWorker):
    def __init__(self, artifact, *, threshold_ppm=DEFAULT_THRESHOLD_PPM):
        if not valid_threshold_ppm(threshold_ppm):raise ValueError('Invalid shadow threshold')
        self.threshold_ppm=threshold_ppm
        super().__init__(artifact, _command=[sys.executable,'-B','-c',
            'import sys; sys.path[:]=' + repr(sys.path) + '; from reader.v3_shadow import worker_main; worker_main()'])

    def infer(self, pixels, deadline):
        import numpy as np
        if not isinstance(pixels,bytes) or len(pixels) != PIXELS:
            raise ValueError('Bad shadow input')
        raw = self._exchange((b'I',pixels), WHEELS*11*4, min(deadline,time.monotonic()+3))
        return optical_candidates(np.frombuffer(raw,dtype='<f4').reshape(WHEELS,11),self.threshold_ppm)


def frame_evidence(item, config, worker, deadline, *, pixel_builder=input_pixels):
    from .digit_evidence import PendingDigitEvidence
    if type(item) is not PendingDigitEvidence:
        raise ValueError('Invalid pending frame')
    base = {'sequence':item.sequence,'capture_digest':item.capture_digest}
    if not item.aligned or item.aligned_image is None:
        return {**base,'reason':'alignment_failed' if not item.aligned else 'image_not_retained','wheels':[]}
    pixels = pixel_builder(item.aligned_image,config)
    if time.monotonic() >= deadline: raise TimeoutError()
    results = worker.infer(pixels,deadline)
    _,geometry = confirmed_geometry(config)
    return {**base,'reason':'complete' if all(r['candidate'] is not None for r in results) else 'incomplete',
            'wheels':[{'exponent':r['exponent'],**result} for r,result in zip(geometry['digits'],results)]}


def validate_frames(frames, fence, threshold_ppm=DEFAULT_THRESHOLD_PPM, *, quality_threshold_ppm=None,profile=UNIFORM_PROFILE):
    return validate_frame_list(frames,fence.first_sequence,fence.last_sequence,
        [r.weight_ml for r in fence.layout.regions],threshold_ppm,
        quality_threshold_ppm=quality_threshold_ppm,profile=profile)


def validate_frame_list(frames,first_sequence,last_sequence,weights,threshold_ppm=DEFAULT_THRESHOLD_PPM,*,quality_threshold_ppm=None,profile=UNIFORM_PROFILE):
    if (quality_threshold_ppm is not None and (type(quality_threshold_ppm) is not int or quality_threshold_ppm!=970000)):return False
    try:thresholds=wheel_thresholds(threshold_ppm,profile,r3=quality_threshold_ppm is not None)
    except ValueError:return False
    if not isinstance(frames,list) or not 1<=len(frames)<=10 or len(frames)!=last_sequence-first_sequence+1:
        return False
    exponents=weights
    for i,frame in enumerate(frames):
        if (type(frame) is not dict or set(frame)!={'sequence','capture_digest','reason','wheels'}
                or type(frame['sequence']) is not int or frame['sequence']!=first_sequence+i
                or not canonical_sha(frame['capture_digest']) or type(frame['wheels']) is not list):return False
        reason=frame['reason'];wheels=frame['wheels']
        if reason in ('alignment_failed','image_not_retained'):
            if wheels:return False
            continue
        if reason not in ('complete','incomplete') or len(wheels)!=8 or len(exponents)!=8:return False
        if (reason=='complete')!=all(type(w) is dict and w.get('candidate') is not None for w in wheels):return False
        for weight,w,threshold in zip(exponents,wheels,thresholds):
            keys={'candidate','raw_class','score_ppm','reason','exponent'}
            if quality_threshold_ppm is not None:keys.add('quality_known_ppm')
            if type(w) is not dict or set(w)!=keys:return False
            known=w.get('quality_known_ppm')
            if quality_threshold_ppm is not None and (type(known) is not int or not 0<=known<=1_000_000):return False
            exponent=w['exponent'];score=w['score_ppm'];candidate=w['candidate'];raw=w['raw_class'];r=w['reason']
            if type(exponent) is not int or not -6<=exponent<=12 or 10**(exponent+6)!=weight:return False
            if type(score) is not int or not 0<=score<=1_000_000:return False
            if r=='visible_digit':
                if type(candidate) is not int or not 0<=candidate<=9 or type(raw) is not int or raw!=candidate or score<threshold:return False
                if quality_threshold_ppm is not None and known<quality_threshold_ppm:return False
            elif r=='unknown_class':
                if candidate is not None or type(raw) is not int or raw!=10:return False
            elif r=='tied_class':
                if candidate is not None or raw is not None:return False
            elif r=='below_threshold':
                if candidate is not None or type(raw) is not int or not 0<=raw<=9 or score>=threshold:return False
            elif r=='quality_rejected':
                if quality_threshold_ppm is None or candidate is not None or type(raw) is not int or not 0<=raw<=9 or score<threshold or known>=quality_threshold_ppm:return False
            else:return False
    return True
