import {test} from 'node:test';
import assert from 'node:assert/strict';
import {parseAttemptEvidence,validatedSheet} from '../web/attempt-evidence.mjs';
import fixture from './attempt-evidence-fixture.cjs';
const {meter,observation,other,calibration,acquisition,evidence,sheet,contextPolicy,partialPolicy}=fixture;
const context={meterId:meter,observationId:observation,calibrationRevision:calibration,acquisitionRevision:acquisition};

test('exact retained V2 identity, ordered frames and eight distinct regions',()=>{
  const parsed=parseAttemptEvidence(evidence(),context);
  assert.equal(parsed.frames.length,2);
  assert.equal(parsed.frames[0].digits[3].candidate,3);
  assert.equal(parsed.frames[1].digits[3].candidate,7);
  assert.equal(parseAttemptEvidence(evidence('incomplete'),context).frames[1].digits[4].candidate,null);
});

test('wrong meter, attempt, model, policy or captured revision fails closed',()=>{
  for(const [key,value] of [['meter_id',other],['observation_id',other],['model_id','other'],['policy_id','unknown'],['model_sha256','a'.repeat(64)],['manifest_sha256','a'.repeat(64)],['calibration_revision','a'.repeat(64)],['acquisition_revision','a'.repeat(64)]]){
    assert.throws(()=>parseAttemptEvidence({...evidence(),[key]:value},context),key);
  }
});

test('malformed, incomplete or unbounded metadata cannot present invented evidence',()=>{
  const cases=[
    x=>x.frames.push(...Array(9).fill(x.frames[0])),
    x=>x.frames[1].capture_sequence=x.frames[0].capture_sequence,
    x=>x.frames[1].frame_index=0,
    x=>x.frames[1].capture_digest='not a digest',
    x=>x.frames[0].digits.pop(),
    x=>x.frames[0].digits[1].region_id=x.frames[0].digits[0].region_id,
    x=>x.frames[1].digits[0].region_id='foreign',
    x=>x.frames[0].digits[0].exponent=99,
    x=>x.frames[0].digits[0].candidate=10,
    x=>x.frames[0].digits[0].raw_score_ppm=1000001,
    x=>x.frames[0].digits[0].center_presence_ppm=-1,
    x=>x.frames[0].digits[0].reason='phase_head_disagreement',
    x=>x.frames[0].digits[1].center_index=x.frames[0].digits[0].center_index,
    x=>x.frames[0].digits[0].raw_score_ppm=899999,
    x=>x.frames[0].aligned=false
  ];
  for(const mutate of cases){const data=evidence();mutate(data);assert.throws(()=>parseAttemptEvidence(data,context));}
});

test('only bounded actual 640x96 JPEG contact sheets become visual data URLs',()=>{
  assert.equal(validatedSheet(new Uint8Array(sheet)), 'data:image/jpeg;base64,'+sheet.toString('base64'));
  assert.throws(()=>validatedSheet(new Uint8Array(64*1024+1)));
  assert.throws(()=>validatedSheet(new Uint8Array([0xff,0xd8,0xff,0xd9])));
  const wrong=new Uint8Array(sheet);let offset=2;
  while(offset<wrong.length){const marker=wrong[offset+1];if(marker===0xc0){wrong[offset+6]=1;wrong[offset+7]=0;break;}offset+=2+wrong[offset+2]*256+wrong[offset+3];}
  assert.throws(()=>validatedSheet(wrong));
});

test('contextual retained evidence must match the accepted policy and actual raw score',()=>{
  const ctx={...context,expectedPolicy:contextPolicy,contextRawScore:731058};
  const data=evidence('context');
  assert.equal(parseAttemptEvidence(data,ctx).frames[1].digits[2].reason,'context_supported');
  assert.throws(()=>parseAttemptEvidence(data,context));
  assert.throws(()=>parseAttemptEvidence(data,{...ctx,contextRawScore:731059}));
  assert.throws(()=>parseAttemptEvidence({...data,policy_id:fixture.policy},ctx));
  for(const mutation of [
    d=>d.frames[1].digits[2].raw_score_ppm=500000,
    d=>d.frames[1].digits[2].raw_score_ppm=900000,
    d=>d.frames[1].digits[2].center_presence_ppm=749999,
    d=>d.frames[1].digits[2].candidate=null,
    d=>d.frames[1].digits[2].center_index=null,
    d=>d.frames[1].digits[2].reason='low_raw_score',
    d=>d.frames[1].frame_reason='incomplete'
  ]){const copy=evidence('context');mutation(copy);assert.throws(()=>parseAttemptEvidence(copy,{...ctx,contextRawScore:null}));}
});

test('partial corroboration requires exact two-capture provenance and never fills the missing last class',()=>{
  for(const [mode,completeIndex] of [['partial-first',1],['partial-second',0]]){
    const data=evidence(mode),proof={partial_raw_score_ppm:921234,complete_last_score_ppm:970001,complete_capture_index:completeIndex};
    const ctx={...context,expectedPolicy:partialPolicy,partialProof:proof};
    const parsed=parseAttemptEvidence(data,ctx);
    assert.equal(parsed.frames[completeIndex].digits[7].candidate,7);
    assert.deepEqual(parsed.frames[1-completeIndex].digits[7],{position:7,region_id:'digit-7',exponent:-3,candidate:null,raw_score_ppm:null,center_presence_ppm:null,center_index:null,reason:'center_unmatched'});
    assert.throws(()=>parseAttemptEvidence(data,context));
    for(const [key,value] of [['partial_raw_score_ppm',921235],['complete_last_score_ppm',970000],['complete_capture_index',1-completeIndex]])assert.throws(()=>parseAttemptEvidence(data,{...ctx,partialProof:{...proof,[key]:value}}));
    const mutations=[
      d=>d.frames.pop(),
      d=>d.frames[1].frame_index=2,
      d=>d.frames[1].capture_digest=d.frames[0].capture_digest,
      d=>d.frames[1-completeIndex].center_count=8,
      d=>d.frames[1-completeIndex].digits[7].raw_score_ppm=950000,
      d=>d.frames[1-completeIndex].digits[7].candidate=7,
      d=>d.frames[1-completeIndex].digits[7].center_index=74,
      d=>d.frames[1-completeIndex].digits[7].reason='center_ambiguous',
      d=>d.frames[1-completeIndex].digits[2].candidate=8,
      d=>d.frames[1-completeIndex].digits[2].center_presence_ppm=749999,
      d=>d.frames[1-completeIndex].digits[2].raw_score_ppm=899999,
      d=>d.frames[completeIndex].digits[7].raw_score_ppm=949999,
      d=>d.frames[1-completeIndex].digits[2].center_index=d.frames[1-completeIndex].digits[0].center_index,
      d=>d.model_sha256='0'.repeat(64)
    ];
    for(const mutate of mutations){const wrong=evidence(mode);mutate(wrong);assert.throws(()=>parseAttemptEvidence(wrong,{...ctx,partialProof:null}));}
  }
});

test('per-roller evidence remains incomplete, preserves raw local gaps and validates exact source masks',()=>{
  for(const [mode,index] of [['roller-first',0],['roller-second',1]]){
    const data=evidence(mode),proof={roller_raw_score_ppm:921234,roller_last_score_ppm:970001,roller_observation_index:index,roller_sources:[index===0?2:1,3,3,3,3,3,3,index===0?1:2]};
    const ctx={...context,expectedPolicy:fixture.rollerPolicy,rollerProof:proof};
    const parsed=parseAttemptEvidence(data,ctx);
    assert.equal(parsed.frames[index].digits[0].reason,'center_offset_invalid');
    assert.equal(parsed.frames[index].digits[0].candidate,null);
    assert.equal(parsed.frames[1-index].digits[7].raw_score_ppm,null);
    assert.equal(parsed.frames[index].digits[7].reason,'roller_single_source');
    assert.throws(()=>parseAttemptEvidence(data,context));
    for(const mutate of [
      x=>x.frames[index].digits[0].candidate=0,
      x=>x.frames[index].digits[0].raw_score_ppm=990000,
      x=>x.frames[index].frame_reason='complete',
      x=>x.frames[1-index].digits[0].raw_score_ppm=949999,
      x=>x.frames[1-index].digits[1].candidate=4,
      x=>x.frames[1-index].center_count=8,
      x=>x.frames[1-index].digits[1].center_index=x.frames[1-index].digits[2].center_index,
      x=>x.frames[0].capture_digest=x.frames[1].capture_digest,
    ]){const wrong=evidence(mode);mutate(wrong);assert.throws(()=>parseAttemptEvidence(wrong,ctx));}
    assert.throws(()=>parseAttemptEvidence(data,{...ctx,rollerProof:{...proof,roller_observation_index:1-index}}));
  }
});

test('bootstrap retains two actual matching optical frames, one below normal tail threshold',()=>{
  const policy='own-window-rollover-v2-static-burst-manual-bootstrap-v1';
  const data=evidence('complete');data.policy_id=policy;
  const weak=data.frames[0];weak.frame_reason='incomplete';weak.digits[7].reason='low_raw_score';weak.digits[7].raw_score_ppm=885900;
  data.frames[1].digits[7].raw_score_ppm=952100;
  const ctx={...context,expectedPolicy:policy,bootstrapProof:{bootstrap_weak_score_ppm:885900,bootstrap_strong_score_ppm:952100,bootstrap_capture_index:1}};
  assert.equal(parseAttemptEvidence(data,ctx).frames[0].digits[7].raw_score_ppm,885900);
  assert.throws(()=>parseAttemptEvidence(data,{...ctx,bootstrapProof:{...ctx.bootstrapProof,bootstrap_capture_index:0}}));
  assert.throws(()=>parseAttemptEvidence(data,context));
  const wrong=structuredClone(data);wrong.frames[1].digits[7].candidate=0;
  assert.throws(()=>parseAttemptEvidence(wrong,ctx));
});
