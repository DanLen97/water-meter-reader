"""Bounded replay-oriented learning metadata, never a measurement input.

The manifest is an immutable record of captured samples and selected policy
limits, not a simulator or an assertion that prior mechanical/clock proofs
are available. Missing context is deliberately marked rather than inferred.
"""
from __future__ import annotations

from dataclasses import fields
import json
import math
import re
from types import SimpleNamespace

from .consensus import Policy
from .operational_identity import R3_PRIMARY_POLICY_IDS
from .learning_store import canonical, integer, HASH, UUID, LEARNING_REASONS, POLICIES, MAX_TIMESTAMP
from .volume import MAX_VOLUME_ML

MAX_BURST_METADATA_BYTES=16384
MAX_RAW_METADATA_BYTES=8192
MAX_SHADOW_METADATA_BYTES=16384
MAX_BURST_COUNT=10
_POLICY_IDS={p.policy_id for p in POLICIES}|set(R3_PRIMARY_POLICY_IDS)
_POLICY_FIELDS={f.name for f in fields(Policy)}
_ML_POLICY_FIELDS={'max_ml_per_hour','substantial_jump_ml','wrap_window_ml'}
_ATTEMPT_STATUSES={'accepted','rejected','provisional','failed'}
_SESSION=re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}:[0-9]{1,19}\Z')
_DECIMAL=re.compile(r'0|[1-9][0-9]{0,18}\Z')


def _matched(pattern,value):return type(value) is str and pattern.fullmatch(value) is not None


def _decimal(value,minimum=0):
    return _matched(_DECIMAL,value) and minimum<=int(value)<=MAX_VOLUME_ML


def _object(value,keys):return type(value) is dict and set(value)==keys


def _clock(value):
    return (_object(value,{'utc_ms','monotonic_ms','verified'}) and integer(value['utc_ms'],0,MAX_TIMESTAMP)
            and integer(value['monotonic_ms'],0,MAX_TIMESTAMP) and type(value['verified']) is bool)


def _sample(sample):
    return {'utc_ms':sample.utc_ms,'monotonic_ms':math.floor(sample.monotonic*1000),'verified':sample.verified}


def _load(encoded,limit,*,require_canonical):
    if type(encoded) is not str or len(encoded)>limit or not encoded.isascii():return None
    def pairs(items):
        value=dict(items)
        if len(value)!=len(items):raise ValueError('Duplicate metadata key')
        return value
    doc=json.loads(encoded,object_pairs_hook=pairs)
    if type(doc) is not dict or (require_canonical and canonical(doc)!=encoded):return None
    return doc


def build_burst(fence,policy,started,completed,observations,*,clock_qualified,attempt_status,attempt_reason,operational_policy_id):
    """Use actual samples from the same prepared attempt, with no interpolation."""
    snapshot=fence.snapshot;prior=snapshot.confirmed
    if prior is None:raise ValueError('Missing pre-attempt snapshot')
    limits={f.name:(str(getattr(policy,f.name)) if f.name in _ML_POLICY_FIELDS else getattr(policy,f.name)) for f in fields(Policy)}
    value={'schema_version':2,'meter_id':snapshot.meter_id,'observation_id':fence.observation_id,
           'expected_count':fence.last_sequence-fence.first_sequence+1,'actual_count':len(observations),
           'calibration_revision':snapshot.calibration_revision,'acquisition_revision':snapshot.acquisition_revision,
           'reference_digest':fence.reference_digest,'geometry_revision':fence.geometry_revision,
           'config_revision':fence.generation,'source_revision':fence.source_revision,
           'started':_sample(started),'completed':_sample(completed),'clock_qualified':clock_qualified,'clock_session':fence.clock_session,
           'attempt_status':attempt_status,'attempt_reason':attempt_reason,'operational_policy_id':operational_policy_id,
           'policy':limits,'prior':{'confirmed':{'raw_ml':str(prior.raw_ml),'total_ml':str(prior.total_ml),'observed_at_ms':prior.observed_at_ms},
                    'watermark':{'sequence':str(snapshot.watermark.sequence),'observed_at_ms':snapshot.watermark.observed_at_ms},
                    'accepted_digests':list(fence.accepted_digests)},
           'layout_capacity_ml':None if fence.layout.capacity_ml is None else str(fence.layout.capacity_ml),
           'context_proofs_retained':False,'replay_complete':False,
           'frames':[{'index':i,'capture_sequence':str(obs.sequence),'capture_digest':obs.image.digest,'clock':_sample(obs.sample)} for i,obs in enumerate(observations)]}
    encoded=canonical(value)
    if parse_burst(encoded) is None:raise ValueError('Invalid burst snapshot')
    return encoded


def parse_burst(encoded):
    try:
        d=_load(encoded,MAX_BURST_METADATA_BYTES,require_canonical=True)
        keys={'schema_version','meter_id','observation_id','expected_count','actual_count','calibration_revision',
              'acquisition_revision','reference_digest','geometry_revision','config_revision','source_revision','started',
              'completed','clock_qualified','clock_session','attempt_status','attempt_reason','operational_policy_id','policy',
              'prior','layout_capacity_ml','context_proofs_retained','replay_complete','frames'}
        if (not _object(d,keys) or type(d['schema_version']) is not int or d['schema_version']!=2
                or not all(_matched(UUID,d[k]) for k in ('meter_id','observation_id'))
                or not all(_matched(HASH,d[k]) for k in ('calibration_revision','acquisition_revision','reference_digest'))
                or not all(integer(d[k],0,MAX_TIMESTAMP) for k in ('geometry_revision','config_revision','source_revision'))
                or not integer(d['expected_count'],2,MAX_BURST_COUNT) or not integer(d['actual_count'],1,d['expected_count'])
                or not _clock(d['started']) or not _clock(d['completed'])
                or (d['clock_qualified'] is not None and type(d['clock_qualified']) is not bool)
                or (d['clock_session'] is not None and not _matched(_SESSION,d['clock_session']))
                or d['attempt_status'] not in _ATTEMPT_STATUSES or d['attempt_reason'] not in LEARNING_REASONS
                or (d['operational_policy_id'] is not None and d['operational_policy_id'] not in _POLICY_IDS)
                or (d['layout_capacity_ml'] is not None and not _decimal(d['layout_capacity_ml'],1))
                or d['context_proofs_retained'] is not False or d['replay_complete'] is not False):return None
        if d['actual_count']<d['expected_count'] and d['attempt_status']!='failed':return None
        if d['attempt_status']=='failed' and d['clock_qualified'] is not None:return None
        limits=d['policy']
        if not _object(limits,_POLICY_FIELDS) or any(not _decimal(limits[k],1) for k in _ML_POLICY_FIELDS):return None
        policy=Policy(**{k:int(v) if k in _ML_POLICY_FIELDS else v for k,v in limits.items()})
        if (policy.frame_count!=d['expected_count'] or d['operational_policy_id'] is not None and
                (d['attempt_status']!='accepted' or policy.adapter_policy_id!=d['operational_policy_id'])):return None
        if not _object(d['prior'],{'confirmed','watermark','accepted_digests'}):return None
        c,w,digests=(d['prior'][k] for k in ('confirmed','watermark','accepted_digests'))
        if (not _object(c,{'raw_ml','total_ml','observed_at_ms'}) or not _decimal(c['raw_ml']) or not _decimal(c['total_ml'])
                or not integer(c['observed_at_ms'],0,MAX_TIMESTAMP) or not _object(w,{'sequence','observed_at_ms'})
                or not _decimal(w['sequence']) or not integer(w['observed_at_ms'],-1,MAX_TIMESTAMP)
                or type(digests) is not list or len(digests)>MAX_BURST_COUNT or any(not _matched(HASH,x) for x in digests)):return None
        if (int(w['sequence'])==0)!=(w['observed_at_ms']==-1):return None
        frames=d['frames'];previous=None
        if type(frames) is not list or len(frames)!=d['actual_count']:return None
        for i,f in enumerate(frames):
            if (not _object(f,{'index','capture_sequence','capture_digest','clock'}) or type(f['index']) is not int or f['index']!=i
                    or not _decimal(f['capture_sequence'],1) or not _matched(HASH,f['capture_digest']) or not _clock(f['clock'])):return None
            sequence=int(f['capture_sequence'])
            if previous is not None and sequence!=previous+1:return None
            previous=sequence
        if d['clock_qualified'] is True:
            samples=(d['started'],*(f['clock'] for f in frames),d['completed']);start=samples[0]
            # Native continuity uses monotonic seconds; metadata records the
            # actual floored millisecond samples (<=1ms quantization error).
            if not all(s['verified'] for s in samples):return None
            if any(b['utc_ms']<a['utc_ms'] or b['monotonic_ms']<a['monotonic_ms'] or
                   abs((b['utc_ms']-start['utc_ms'])-(b['monotonic_ms']-start['monotonic_ms']))>251
                   for a,b in zip(samples,samples[1:])):return None
        return d
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None


def parse_burst_raw(encoded,parent,index,geometry):
    """Validate exact raw per-frame V2 evidence; no sheet or fused class."""
    try:
        from .digit_evidence import parse_frame
        raw=parse_frame(encoded)
        if raw is None or raw['policy_id']!=POLICIES[0].policy_id or not integer(index,0,parent['actual_count']-1):return None
        if any(raw[k]!=parent[k] for k in ('meter_id','observation_id','calibration_revision','acquisition_revision')):return None
        f=raw['frame'];expected=parent['frames'][index]
        if (geometry['reference']['digest']!=parent['reference_digest'] or geometry['dials'] or
                f['frame_index']!=index or f['capture_sequence']!=expected['capture_sequence'] or f['capture_digest']!=expected['capture_digest']
                or f['has_sheet'] is not False or tuple((x['region_id'],x['exponent']) for x in f['digits'])!=tuple((x['id'],x['exponent']) for x in geometry['digits'])):return None
        return raw
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None


def parse_burst_shadow(encoded,parent,geometry):
    """Match validated retained V3 evidence to this exact captured burst."""
    try:
        from .v3_shadow import SCHEMA, MODEL_SHA, validate_frames, wheel_thresholds, UNIFORM_PROFILE
        from .v3_shadow_r3 import EVIDENCE_SCHEMA, MODEL_ID, RECIPE_ID, QUALITY_THRESHOLD_PPM
        d=_load(encoded,MAX_SHADOW_METADATA_BYTES,require_canonical=False)
        if d is None or geometry['dials'] or parent['actual_count']!=parent['expected_count']:return None
        if any(d[k]!=parent[k] for k in ('meter_id','observation_id','calibration_revision','acquisition_revision','reference_digest','geometry_revision')):return None
        if geometry['reference']['digest']!=parent['reference_digest']:return None
        common={'schema','model_sha256','meter_id','observation_id','calibration_revision','acquisition_revision','reference_digest','geometry_revision','frames'}
        threshold=d.get('threshold_ppm',900000);profile=d.get('threshold_profile',UNIFORM_PROFILE);quality=None
        if 'threshold_ppm' in d:common.add('threshold_ppm')
        if d['schema']==EVIDENCE_SCHEMA:
            common|={'model_id','recipe_id','quality_model_sha256','manifest_sha256','quality_threshold_ppm'}
            if (d['model_id']!=MODEL_ID or d['recipe_id']!=RECIPE_ID or type(d['quality_threshold_ppm']) is not int or d['quality_threshold_ppm']!=QUALITY_THRESHOLD_PPM
                    or 'threshold_ppm' not in d or not all(_matched(HASH,d[k]) for k in ('model_sha256','quality_model_sha256','manifest_sha256'))):return None
            quality=QUALITY_THRESHOLD_PPM
        elif d['schema']!=SCHEMA or d['model_sha256']!=MODEL_SHA:return None
        if 'threshold_profile' in d or 'wheel_thresholds_ppm' in d:
            common|={'threshold_profile','wheel_thresholds_ppm'}
            if (type(d['wheel_thresholds_ppm']) is not list or any(type(x) is not int for x in d['wheel_thresholds_ppm'])
                    or d['wheel_thresholds_ppm']!=list(wheel_thresholds(threshold,profile,r3=quality is not None))):return None
        if set(d)!=common:return None
        expected=parent['frames'];first=int(expected[0]['capture_sequence']);last=int(expected[-1]['capture_sequence'])
        fence=SimpleNamespace(first_sequence=first,last_sequence=last,layout=SimpleNamespace(regions=tuple(
            SimpleNamespace(weight_ml=10**(x['exponent']+6)) for x in geometry['digits'])))
        if not validate_frames(d['frames'],fence,threshold,quality_threshold_ppm=quality,profile=profile):return None
        if any(str(f['sequence'])!=x['capture_sequence'] or f['capture_digest']!=x['capture_digest'] for f,x in zip(d['frames'],expected)):return None
        return d
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None


def pin_burst_shadow(db,meter_id,observation_id,encoded):
    """Called in the same optional shadow transaction, if learning exists first."""
    from .learning_store import parse_geometry
    row=db.execute("""SELECT b.metadata,e.geometry FROM learning_bursts b JOIN learning_examples e
        ON e.meter_id=b.meter_id AND e.observation_id=b.observation_id AND e.burst_index IS NOT NULL
        WHERE b.meter_id=? AND b.observation_id=? AND b.shadow_metadata IS NULL LIMIT 1""",(meter_id,observation_id)).fetchone()
    if row is None:return False
    parent=parse_burst(row['metadata']);geometry=parse_geometry(row['geometry'])
    if parent is None or geometry is None or parse_burst_shadow(encoded,parent,geometry) is None:return False
    db.execute("UPDATE learning_bursts SET shadow_metadata=? WHERE meter_id=? AND observation_id=? AND shadow_metadata IS NULL",(encoded,meter_id,observation_id))
    return True
