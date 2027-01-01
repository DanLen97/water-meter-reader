import {test} from 'node:test';
import pilotFixture from './fallback-pilot-fixture.cjs';
const {pilotShadow}=pilotFixture;
import assert from 'node:assert/strict';
import {operationalMetadata,R3_PRIMARY_POLICY,R3_SINGLE_POLICY,V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_PARTIAL_POLICY} from '../web/recognition-diagnostic.mjs';
import {volumeText,timestampText,readingSnapshot,historySnapshot,reasonText,scheduleSnapshot,attemptEvent,scheduleTimeText,shadowEvidence,shadowDigitText,shadowThreshold,shadowThresholds,fallbackPilot,pilotReasonText,r3BurstDiagnostic} from '../web/reading-history.mjs';
const meter='11111111-1111-4111-8111-111111111111';
const observation='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const accepted={observation_id:observation,raw_m3:'0.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
const rejected={observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',status:'rejected',reason:'max_flow_exceeded',candidate_raw_m3:'0.000002',quality_ppm:842100,consecutive_failures:2,completed_at_ms:1798636805000,has_diagnostic:true};
const snapshot={meter_id:meter,last_accepted:accepted,latest_attempt:rejected,manual_baseline_m3:'0',manual_baseline_confirmed:true,manual_event_id:1,resume_required:false};
test('fixed-point physical decimal volume never use binary floating point',()=>{
  assert.equal(volumeText('9223372036854.775807'),'9223372036854.775807 m³');
  assert.equal(volumeText('0.000035','de'),'0,000035 m³');
  assert.equal(volumeText('0'),'0 m³');
  for(const x of [1.5,35,'-1','1e6','0002','1.20','9223372036854.775808',null])assert.equal(volumeText(x),'—');
});
test('valid timestamp must be actual safe integer epoch milliseconds',()=>{
  assert.notEqual(timestampText(1798636800000),'—');
  for(const x of [null,'1798636800000',NaN,-1,1.2,Number.MAX_SAFE_INTEGER])assert.equal(timestampText(x),'—');
});
test('reading identity and physical fields must all be exact; manual is never accepted',()=>{
  assert.equal(readingSnapshot(snapshot,meter).last_accepted.raw_m3,'0.000035');
  assert.equal('total_m3' in readingSnapshot({...snapshot,last_accepted:{...accepted,total_m3:'1000.000035'}},meter).last_accepted,false);
  assert.equal(readingSnapshot({...snapshot,last_accepted:null},meter).last_accepted,null);
  assert.throws(()=>readingSnapshot({...snapshot,meter_id:'wrong'},meter));
  assert.throws(()=>readingSnapshot({...snapshot,last_accepted:{...accepted,raw_m3:9007199254740992}},meter));
  assert.throws(()=>readingSnapshot({...snapshot,last_accepted:{...accepted,observed_at_ms:null}},meter));
  assert.throws(()=>readingSnapshot({...snapshot,last_accepted:{...accepted,observation_id:'../other'}},meter));
});
test('rejected attempts are not accepted measurements, even with numeric candidate',()=>{
  const history={meter_id:meter,readings:[accepted],attempts:[rejected]};
  assert.equal(historySnapshot(history,meter).attempts[0].status,'rejected');
  assert.equal(historySnapshot(history,meter).attempts[0].candidate_raw_m3,'0.000002');
  assert.throws(()=>historySnapshot({...history,meter_id:'wrong'},meter));
  assert.throws(()=>historySnapshot({...history,attempts:[{...rejected,quality_ppm:1000001}]},meter));
  assert.throws(()=>historySnapshot({...history,attempts:[{...rejected,reason:'https://example.test/secret'}]},meter));
  assert.throws(()=>historySnapshot({...history,attempts:[{...rejected,has_diagnostic:'true'}]},meter));
  assert.throws(()=>historySnapshot({...history,attempts:[rejected,rejected]},meter));
  assert.throws(()=>historySnapshot({...history,readings:Array(101).fill(accepted)},meter));
  assert.notEqual(reasonText('max_flow_exceeded','de'),reasonText('max_flow_exceeded','en'));
  assert.equal(reasonText('unknown_future_reason'),'Unknown reason');
});

test('optical hints are optional exact diagnostic values and never accepted readings',()=>{
  const hinted={...rejected,optical_hint_m3:'12.345678',candidate_raw_m3:null,quality_ppm:null,reason:'clock_unverified'};
  const reading=readingSnapshot({...snapshot,last_accepted:null,latest_attempt:hinted},meter);
  assert.equal(reading.last_accepted,null);
  assert.equal(reading.manual_baseline_m3,'0');
  assert.equal(reading.latest_attempt.optical_hint_m3,'12.345678');
  assert.equal(reading.latest_attempt.candidate_raw_m3,null);
  const history=historySnapshot({meter_id:meter,readings:[accepted],attempts:[hinted]},meter);
  assert.deepEqual(history.readings,[accepted]);
  assert.equal(history.attempts[0].optical_hint_m3,'12.345678');
  assert.equal(readingSnapshot(snapshot,meter).latest_attempt.optical_hint_m3,null);
  assert.equal(readingSnapshot({...snapshot,latest_attempt:{...rejected,optical_hint_m3:null}},meter).latest_attempt.optical_hint_m3,null);
  for(const status of ['accepted','provisional','failed'])assert.throws(()=>readingSnapshot({...snapshot,latest_attempt:{...hinted,status}},meter));
  assert.throws(()=>readingSnapshot({...snapshot,latest_attempt:{...hinted,has_diagnostic:false}},meter));
  assert.equal(readingSnapshot({...snapshot,latest_attempt:{...hinted,reason:'uncertain_alignment'}},meter).latest_attempt.optical_hint_m3,'12.345678');
  for(const conflict of [{candidate_raw_m3:'500'},{quality_ppm:0},{reason:'max_flow_exceeded'},{reason:'replayed_capture'}]){
    assert.throws(()=>readingSnapshot({...snapshot,latest_attempt:{...hinted,...conflict}},meter));
    assert.throws(()=>historySnapshot({meter_id:meter,readings:[],attempts:[{...hinted,...conflict}]},meter));
  }
  for(const optical_hint_m3 of ['01','1.200','1e3','1.0000001','-1','9223372036854.775808',12.34,true,{},'https://example.test/secret']){
    assert.throws(()=>readingSnapshot({...snapshot,latest_attempt:{...hinted,optical_hint_m3}},meter));
    assert.throws(()=>historySnapshot({meter_id:meter,readings:[],attempts:[{...hinted,optical_hint_m3}]},meter));
  }
});


test('scheduler readback validates future/nonfuture states without invalidating evidence',()=>{
  const unavailable={state:'unavailable',next_attempt_at_ms:null,next_attempt_in_ms:null};
  for(const state of ['scheduled','retry_wait','corroboration_wait']){
    for(const next_attempt_at_ms of [null,1798636800000]){
      const valid={state,next_attempt_at_ms,next_attempt_in_ms:1};
      assert.deepEqual(scheduleSnapshot(valid),valid);
    }
  }
  for(const state of ['paused','unavailable','running','due']){
    const valid={state,next_attempt_at_ms:null,next_attempt_in_ms:null};
    assert.deepEqual(scheduleSnapshot(valid),valid);
    assert.deepEqual(scheduleSnapshot({...valid,next_attempt_in_ms:1}),unavailable);
  }
  const future={state:'scheduled',next_attempt_at_ms:null,next_attempt_in_ms:5};
  for(const value of [undefined,null,{},'scheduled',{...future,state:'__proto__'},{...future,next_attempt_in_ms:0},{...future,next_attempt_in_ms:1.5},{...future,next_attempt_in_ms:Number.MAX_SAFE_INTEGER+1},{...future,next_attempt_in_ms:'5'},{...future,next_attempt_at_ms:-1},{...future,next_attempt_at_ms:253402300800000}]){
    assert.deepEqual(scheduleSnapshot(value),unavailable);
    const parsed=readingSnapshot({...snapshot,schedule:value},meter);
    assert.equal(parsed.last_accepted.raw_m3,accepted.raw_m3);
    assert.deepEqual(parsed.schedule,unavailable);
  }
});

test('operational metadata accepts only the exact capability and never fabricates historical provenance',()=>{
  const policy=V2_OPERATIONAL_POLICY;
  const meta={phase:{available:true,model_id:'own-window-rollover-v2',diagnostic_only:true},
    stock:{available:true,diagnostic_only:true},
    operational:{available:true,model_id:'own-window-rollover-v2',policy_id:policy,clock_policy:'local-clock-continuity-v1',clock_ready:false,scope:'eight_confirmed_rollers'}};
  assert.deepEqual(operationalMetadata(meta),meta.operational);
  assert.equal(operationalMetadata({...meta,operational:{...meta.operational,clock_ready:true}}).clock_ready,true);
  assert.equal(operationalMetadata({...meta,phase:{available:false,model_id:null,diagnostic_only:true},operational:{...meta.operational,available:false}}).available,false);
  for(const entry of [undefined,null,{}, {...meta.operational,policy_id:'other'},{...meta.operational,scope:'all_meters'},
      {...meta.operational,clock_ready:'true'},{...meta.operational,available:false},{...meta.operational,model_id:'wrong'}]){
    assert.equal(operationalMetadata({...meta,operational:entry}),null);
  }
  assert.deepEqual(readingSnapshot(snapshot,meter).last_accepted,accepted);
  const proven={...accepted,operational_policy_id:policy};
  assert.deepEqual(readingSnapshot({...snapshot,last_accepted:proven},meter).last_accepted,proven);
  assert.deepEqual(historySnapshot({meter_id:meter,readings:[proven],attempts:[rejected]},meter).readings,[proven]);
  assert.deepEqual(readingSnapshot({...snapshot,last_accepted:{...accepted,operational_policy_id:'wrong'}},meter).last_accepted,accepted);
  assert.equal(reasonText('burst_reading_disagreement','en'),'Burst shows different meter readings');
});


test('optional actual duration and native model score never manufacture evidence',()=>{
  const successful={...rejected,status:'accepted',reason:'coherent_complete_burst',quality_ppm:null,duration_ms:1437,model_score_ppm:934567};
  assert.equal(attemptEvent(successful).duration_ms,1437);
  assert.equal(attemptEvent(successful).model_score_ppm,934567);
  assert.equal(attemptEvent(rejected).duration_ms,null);assert.equal(attemptEvent(rejected).model_score_ppm,null);
  assert.equal(attemptEvent({...rejected,duration_ms:0,model_score_ppm:999999}).duration_ms,0);
  assert.equal(attemptEvent({...rejected,duration_ms:0,model_score_ppm:999999}).model_score_ppm,null);
  for(const invalid of [-1,1.25,'1000',Number.MAX_SAFE_INTEGER+1,null,{}])assert.equal(attemptEvent({...successful,duration_ms:invalid}).duration_ms,null);
  for(const invalid of [899999,1000001,'950000',null,{}])assert.equal(attemptEvent({...successful,model_score_ppm:invalid}).model_score_ppm,null);
  assert.equal(readingSnapshot({...snapshot,latest_attempt:successful},meter).last_accepted.raw_m3,accepted.raw_m3);
});
test('next reading time shows local clock today and local date plus time on another day',()=>{
  const now=new Date(2040,0,1,9,0).getTime(),today=new Date(2040,0,1,15,20).getTime(),tomorrow=new Date(2040,0,2,15,20).getTime();
  for(const language of ['de','en']){
    const locale=language==='de'?'de-AT':'en-GB';
    assert.equal(scheduleTimeText(today,language,now),new Intl.DateTimeFormat(locale,{timeStyle:'short'}).format(today));
    assert.equal(scheduleTimeText(tomorrow,language,now),new Intl.DateTimeFormat(locale,{dateStyle:'medium',timeStyle:'short'}).format(tomorrow));
    assert.equal(scheduleTimeText(null,language,now),null);
  }
});

test('context provenance and lower actual scores require explicit matching policy metadata',()=>{
  const proven={...accepted,operational_policy_id:V2_CONTEXT_POLICY,context_assisted:true};
  const attempt={...rejected,observation_id:observation,status:'accepted',reason:'coherent_complete_burst',quality_ppm:null,model_score_ppm:null,context_assisted:true,context_raw_score_ppm:731058};
  const v=readingSnapshot({...snapshot,last_accepted:proven,latest_attempt:attempt},meter);
  assert.deepEqual(v.last_accepted,proven);
  assert.equal(v.latest_attempt.context_raw_score_ppm,731058);
  assert.equal(v.latest_attempt.model_score_ppm,null);
  for(const score of [500000,900000,1000001,'731058',null])assert.equal(attemptEvent({...attempt,context_raw_score_ppm:score}).context_raw_score_ppm,null);
  assert.equal(attemptEvent({...attempt,model_score_ppm:990000}).context_raw_score_ppm,null);
  assert.equal(attemptEvent({...attempt,model_score_ppm:990000}).model_score_ppm,null);
  assert.equal(attemptEvent({...attempt,status:'rejected'}).context_assisted,undefined);
  assert.equal(attemptEvent({...attempt,context_assisted:false}).context_raw_score_ppm,undefined);
  for(const event of [{...proven,context_assisted:false},{...proven,operational_policy_id:'unknown'},{...proven,operational_policy_id:V2_OPERATIONAL_POLICY}])
    assert.deepEqual(readingSnapshot({...snapshot,last_accepted:event},meter).last_accepted,accepted);
});

test('partial provenance is exact and actual observed scores stay distinct from full-burst model score',()=>{
  const proven={...accepted,operational_policy_id:V2_PARTIAL_POLICY,partial_corroboration:true};
  const attempt={...rejected,observation_id:observation,status:'accepted',reason:'coherent_complete_burst',quality_ppm:null,model_score_ppm:null,partial_corroboration:true,partial_raw_score_ppm:921234,complete_last_score_ppm:970001,complete_capture_index:1};
  const result=readingSnapshot({...snapshot,last_accepted:proven,latest_attempt:attempt},meter);
  assert.deepEqual(result.last_accepted,proven);
  assert.equal(result.latest_attempt.partial_raw_score_ppm,921234);
  assert.equal(result.latest_attempt.complete_last_score_ppm,970001);
  assert.equal(result.latest_attempt.complete_capture_index,1);
  assert.equal(result.latest_attempt.model_score_ppm,null);
  assert.equal(attemptEvent({...attempt,complete_capture_index:0}).complete_capture_index,0);
  for(const [key,value] of [['partial_raw_score_ppm',899999],['partial_raw_score_ppm',990001],['complete_last_score_ppm',949999],['complete_last_score_ppm',1000001],['complete_capture_index',2],['complete_capture_index','1'],['model_score_ppm',990000],['context_raw_score_ppm',731058]]){
    const parsed=attemptEvent({...attempt,[key]:value});
    assert.equal(parsed.partial_raw_score_ppm,undefined);
    assert.equal(parsed.complete_last_score_ppm,undefined);
    assert.equal(parsed.complete_capture_index,undefined);
    assert.equal(parsed.model_score_ppm,null);
  }
  for(const v of [{...proven,partial_corroboration:false},{...proven,operational_policy_id:'unknown'},{...proven,operational_policy_id:V2_OPERATIONAL_POLICY},{...proven,context_assisted:true}])
    assert.deepEqual(readingSnapshot({...snapshot,last_accepted:v},meter).last_accepted,accepted);
  for(const v of [{...attempt,status:'rejected'},{...attempt,reason:'invalid_attempt'},{...attempt,context_assisted:true},{...attempt,partial_corroboration:false}])
    assert.equal(attemptEvent(v).partial_corroboration,undefined);
});

test('roller marker and true raw scores require exact accepted provenance, source masks and selected last frame',()=>{
  const policy='own-window-rollover-v2-static-burst-roller-corroboration-v1';
  const event={...accepted,operational_policy_id:policy,roller_corroboration:true};
  const attempt={...rejected,observation_id:observation,status:'accepted',reason:'roller_corroborated_burst',candidate_raw_m3:null,quality_ppm:null,roller_corroboration:true,roller_raw_score_ppm:731058,roller_last_score_ppm:970001,roller_observation_index:0,roller_sources:[2,3,3,3,3,3,3,1]};
  const parsed=readingSnapshot({...snapshot,last_accepted:event,latest_attempt:attempt},meter);
  assert.equal(parsed.last_accepted.roller_corroboration,true);
  assert.equal(parsed.latest_attempt.roller_raw_score_ppm,731058);
  assert.equal(parsed.latest_attempt.model_score_ppm,null);
  for(const changes of [{roller_observation_index:1},{roller_sources:Array(8).fill(3)},{roller_last_score_ppm:949999},{model_score_ppm:990000},{roller_raw_score_ppm:500000}])
    assert.equal(attemptEvent({...attempt,...changes}).roller_raw_score_ppm,undefined);
  assert.equal(attemptEvent({...attempt,status:'rejected'}).roller_corroboration,undefined);
  assert.equal(readingSnapshot({...snapshot,last_accepted:{...event,operational_policy_id:V2_PARTIAL_POLICY}},meter).last_accepted.roller_corroboration,undefined);
});

test('duration breakdown is optional bounded and cannot disagree with total',()=>{
  const partial={...rejected,duration_ms:1000,stage_timings_ms:{camera:100,preparation:200,unmeasured:700}};
  assert.deepEqual(attemptEvent(partial).stage_timings_ms,partial.stage_timings_ms);
  assert.equal(attemptEvent(rejected).stage_timings_ms,null);
  assert.equal(attemptEvent({...partial,stage_timings_ms:null}).stage_timings_ms,null);
  for(const invalid of [{camera:null,unmeasured:1000},{camera:true,unmeasured:999},{camera:-1,unmeasured:1001},{camera:999,recognition:2,unmeasured:0},{camera:100,unmeasured:800},{unmeasured:1000},{camera:100,unmeasured:900,other:0}]){
    assert.equal(attemptEvent({...partial,stage_timings_ms:invalid}).stage_timings_ms,null);
  }
  assert.equal(attemptEvent({...partial,duration_ms:null}).stage_timings_ms,null);
});

test('manual bootstrap is exact local-only provenance, scores require matching accepted proof',()=>{
  const policy='own-window-rollover-v2-static-burst-manual-bootstrap-v1';
  const event={...accepted,operational_policy_id:policy,manual_bootstrap:true};
  const attempt={...rejected,observation_id:observation,status:'accepted',reason:'manual_bootstrap_burst',candidate_raw_m3:null,quality_ppm:null,manual_bootstrap:true,bootstrap_weak_score_ppm:885900,bootstrap_strong_score_ppm:952100,bootstrap_capture_index:1,duration_ms:1000,stage_timings_ms:{camera:100,recognition:300,unmeasured:600}};
  const parsed=readingSnapshot({...snapshot,last_accepted:event,latest_attempt:attempt},meter);
  assert.equal(parsed.last_accepted.manual_bootstrap,true);
  assert.equal(parsed.latest_attempt.bootstrap_weak_score_ppm,885900);
  assert.deepEqual(parsed.latest_attempt.stage_timings_ms,attempt.stage_timings_ms);
  assert.equal(attemptEvent({...attempt,bootstrap_weak_score_ppm:849999}).manual_bootstrap,undefined);
  assert.equal(attemptEvent({...attempt,status:'rejected'}).manual_bootstrap,undefined);
  assert.equal(readingSnapshot({...snapshot,last_accepted:{...event,operational_policy_id:V2_OPERATIONAL_POLICY}},meter).last_accepted.operational_policy_id,undefined);
});


test('V3 shadow flag can only expose independent retained diagnostics',()=>{
  const a=attemptEvent({...rejected,has_v3_shadow:true});
  assert.equal(a.has_v3_shadow,true);assert.equal(a.status,'rejected');
  assert.equal(attemptEvent({...rejected,has_v3_shadow:true,has_diagnostic:false}).has_v3_shadow,undefined);
  assert.equal(attemptEvent({...rejected,has_v3_shadow:'true'}).has_v3_shadow,undefined);
});


test('V3 shadow exact identity, candidate threshold, sequence, and fixed geometry',()=>{
 const wheels=Array.from({length:8},(_,i)=>({candidate:2,raw_class:2,score_ppm:950000,reason:'visible_digit',exponent:4-i}));
 const f={sequence:5,capture_digest:'a'.repeat(64),reason:'complete',wheels};
 const v={schema:'wmr-v3-calibrated-wheel-shadow-v1',model_sha256:'91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308',meter_id:meter,observation_id:observation,reference_digest:'c'.repeat(64),calibration_revision:'b'.repeat(64),acquisition_revision:'d'.repeat(64),geometry_revision:3,frames:[f]};
 assert.equal(shadowEvidence(v,meter,observation),v);
 assert.equal(shadowThreshold(v),900000);
 const low={...f,wheels:[{...wheels[0],score_ppm:870000},...wheels.slice(1)]};
 assert.throws(()=>shadowEvidence({...v,frames:[low]},meter,observation));
 assert.throws(()=>shadowEvidence({...v,threshold_ppm:900000,frames:[low]},meter,observation));
 assert.equal(shadowThreshold(shadowEvidence({...v,threshold_ppm:850000,frames:[low]},meter,observation)),850000);
 for(const malformed of [850000.1,849999,900001,'850000',null,true])assert.throws(()=>shadowEvidence({...v,threshold_ppm:malformed},meter,observation));
 const below={...low,reason:'incomplete',wheels:[{...low.wheels[0],candidate:null,reason:'below_threshold'},...low.wheels.slice(1)]};
 assert.throws(()=>shadowEvidence({...v,threshold_ppm:850000,frames:[below]},meter,observation));
 assert.equal(shadowEvidence({...v,frames:[below]},meter,observation).frames[0].reason,'incomplete');
 assert.throws(()=>shadowEvidence({...v,model_sha256:'0'.repeat(64)},meter,observation));
 assert.throws(()=>shadowEvidence({...v,frames:[f,f]},meter,observation));
 assert.throws(()=>shadowEvidence({...v,frames:[{...f,wheels:[{...wheels[0],score_ppm:850000},...wheels.slice(1)]}]},meter,observation));
 assert.throws(()=>shadowEvidence({...v,frames:[{...f,reason:'alignment_failed'}]},meter,observation));
});


test('V3 optical and raw strings retain uncertain positions and exact decimal layout',()=>{
 const wheels=Array.from({length:8},(_,i)=>({candidate:i===7?null:Number('00288857'[i]),raw_class:Number('00288857'[i]),exponent:4-i}));
 assert.equal(shadowDigitText(wheels,'candidate','de'),'00288,85? m³');
 assert.equal(shadowDigitText(wheels,'raw_class','de'),'00288,857 m³');
 assert.equal(shadowDigitText(wheels,'raw_class','en'),'00288.857 m³');
});


test('R3 shadow validates both independent thresholds and exact recipe identity',()=>{
 const wheels=Array.from({length:8},(_,i)=>({candidate:i===7?null:7,raw_class:7,score_ppm:870000,quality_known_ppm:i===7?960000:990000,reason:i===7?'quality_rejected':'visible_digit',exponent:4-i}));
 const f={sequence:5,capture_digest:'a'.repeat(64),reason:'incomplete',wheels};
 const v={schema:'wmr-v3-target-r3-shadow-v1',model_id:'own-target-wheel-v3-r3-experimental',recipe_id:'reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1',model_sha256:'a'.repeat(64),quality_model_sha256:'b'.repeat(64),manifest_sha256:'c'.repeat(64),quality_threshold_ppm:970000,threshold_ppm:850000,meter_id:meter,observation_id:observation,reference_digest:'d'.repeat(64),calibration_revision:'e'.repeat(64),acquisition_revision:'f'.repeat(64),geometry_revision:3,frames:[f]};
 assert.equal(shadowEvidence(v,meter,observation),v);
 for(const invalid of [{...v,quality_threshold_ppm:960000},{...v,threshold_ppm:900000},{...v,recipe_id:'other'},{...v,quality_model_sha256:'wrong'}, {...v,threshold_ppm:undefined}])assert.throws(()=>shadowEvidence(invalid,meter,observation));
 assert.throws(()=>shadowEvidence({...v,frames:[{...f,wheels:[{...wheels[0],quality_known_ppm:960000},...wheels.slice(1)]}]},meter,observation));
 assert.throws(()=>shadowEvidence({...v,frames:[{...f,wheels:[...wheels.slice(0,7),{...wheels[7],quality_known_ppm:980000}]}]},meter,observation));
});


test('R3 targeted threshold profile is exact, old uniform evidence remains uniform',()=>{
 const profile='target-6-7-70',thresholds=[850000,850000,850000,850000,850000,700000,700000,850000];
 const wheels=Array.from({length:8},(_,i)=>({candidate:7,raw_class:7,score_ppm:i===5||i===6?730000:870000,quality_known_ppm:990000,reason:'visible_digit',exponent:4-i}));
 const f={sequence:5,capture_digest:'a'.repeat(64),reason:'complete',wheels};
 const v={schema:'wmr-v3-target-r3-shadow-v1',model_id:'own-target-wheel-v3-r3-experimental',recipe_id:'reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1',model_sha256:'a'.repeat(64),quality_model_sha256:'b'.repeat(64),manifest_sha256:'c'.repeat(64),quality_threshold_ppm:970000,threshold_ppm:850000,meter_id:meter,observation_id:observation,reference_digest:'d'.repeat(64),calibration_revision:'e'.repeat(64),acquisition_revision:'f'.repeat(64),geometry_revision:3,frames:[f]};
 assert.deepEqual(shadowThresholds(v),Array(8).fill(850000));assert.throws(()=>shadowEvidence(v,meter,observation));
 const profiled={...v,threshold_profile:profile,wheel_thresholds_ppm:thresholds};
 assert.equal(shadowEvidence(profiled,meter,observation),profiled);assert.deepEqual(shadowThresholds(profiled),thresholds);
 for(const invalid of [{...profiled,threshold_profile:'unknown'},{...profiled,wheel_thresholds_ppm:Array(8).fill(700000)},{...profiled,threshold_ppm:900000},{...v,threshold_profile:profile},{...v,wheel_thresholds_ppm:thresholds},{...profiled,schema:'wmr-v3-calibrated-wheel-shadow-v1'}])assert.throws(()=>shadowEvidence(invalid,meter,observation));
 const bad=wheels.map((w,i)=>i===4?{...w,score_ppm:730000}:w);assert.throws(()=>shadowEvidence({...profiled,frames:[{...f,wheels:bad}]},meter,observation));
});

test('fallback pilot is separate local-only evidence, cross-bound and never an accepted reading',()=>{
 const v=pilotShadow(meter,observation,rejected.observation_id);
 assert.equal(fallbackPilot(shadowEvidence(v,meter,observation)).status,'qualified');
 assert.equal(fallbackPilot(pilotShadow(meter,observation,rejected.observation_id,'provisional')).status,'provisional');
 assert.equal(fallbackPilot(pilotShadow(meter,observation,rejected.observation_id,'optical_only')).status,'optical_only');
 const cross=pilotShadow(meter,observation,rejected.observation_id,'optical_only');cross.fallback_pilot.status='qualified';cross.fallback_pilot.reason='two_bursts';assert.throws(()=>fallbackPilot(cross));
 assert.equal(fallbackPilot(pilotShadow(meter,observation,rejected.observation_id,'rejected')).status,'rejected');
 assert.equal(fallbackPilot({...v,fallback_pilot:undefined}),null);
 for(const modify of [
   p=>p.local_only=false,p=>p.raw_ml='1',p=>p.captures[1].digest=p.captures[0].digest,
   p=>p.captures[2].monotonic_ms=p.captures[1].monotonic_ms+1000,
   p=>p.captures[2].utc_ms=p.captures[1].utc_ms+119999,p=>p.captures[0].clock_verified=false,
   p=>p.captures[0].v2_scores_ppm[5]=900000,p=>p.captures[0].r3_quality_ppm[0]=960000,
   p=>p.provenance.r3.manifest_sha256='0'.repeat(64),p=>p.provenance.anchor_clock_qualified=false,p=>p.reason='first_burst',
 ]){
   const bad=structuredClone(v);modify(bad.fallback_pilot);assert.throws(()=>fallbackPilot(bad));
 }
 const event=attemptEvent({...rejected,reason:'unresolved_region',has_v3_shadow:true,has_fallback_pilot:true});
 assert.equal(event.has_fallback_pilot,true);assert.equal(event.status,'rejected');
 assert.equal(attemptEvent({...event,has_v3_shadow:false}).has_fallback_pilot,undefined);
 assert.equal(pilotReasonText('model_conflict','de'),'Modelle widersprechen sich');
});

test('R3 burst summary independently reports raw agreement, profile, and failures',()=>{
 const make=()=>pilotShadow(meter,observation,rejected.observation_id,'rejected');
 const run=v=>r3BurstDiagnostic(v,meter,observation);
 const v=make();v.fallback_pilot.reason='v2_missing_regions';
 const low=run(v);assert.equal(low.status,'raw_agreement_only');assert.deepEqual(low.below_score_wheels,[7,8]);
 assert.equal(low.raw_digits,'00001234');assert.equal(low.local_only,true);assert.equal(low.min_score_ppm,600000);
 const high=make();for(const f of high.frames){f.reason='complete';for(const w of f.wheels)Object.assign(w,{score_ppm:950000,candidate:w.raw_class,reason:'visible_digit'});}
 assert.equal(run(high).status,'profile_agreement');
 high.r3_burst_diagnostic=run(high);assert.equal(run(high).status,'profile_agreement');
 high.r3_burst_diagnostic.raw_digits='99999999';assert.throws(()=>run(high));
 const mismatch=make();mismatch.frames[1].wheels[0].raw_class=1;mismatch.frames[1].wheels[0].candidate=1;assert.equal(run(mismatch).status,'disagreement');
 const dup=make();dup.frames[1].capture_digest=dup.frames[0].capture_digest;assert.equal(run(dup).status,'repeated_capture');
 const short=make();short.frames.pop();assert.equal(run(short).status,'insufficient_evidence');
 const absent=make();absent.frames[1].reason='alignment_failed';absent.frames[1].wheels=[];assert.equal(run(absent).status,'insufficient_evidence');
 const unknown=make();Object.assign(unknown.frames[1].wheels[7],{raw_class:10,reason:'unknown_class'});assert.equal(run(unknown).status,'insufficient_evidence');
 const poor=make();poor.frames[0].wheels[7].quality_known_ppm=960000;assert.deepEqual(run(poor).below_quality_wheels,[8]);
 const invalid=make();delete invalid.frames[0].wheels[7].quality_known_ppm;assert.throws(()=>run(invalid));
});

test('R3 primary is separate from V2 and never promotes provisional evidence',()=>{
  const operational={available:true,model_id:'own-target-wheel-v3-r3-experimental',policy_id:R3_PRIMARY_POLICY,clock_policy:'local-clock-continuity-v1',clock_ready:true,scope:'eight_confirmed_rollers'};
  const metadata={phase:{available:false,model_id:null,diagnostic_only:true},stock:{available:true,diagnostic_only:true},operational};
  assert.deepEqual(operationalMetadata(metadata),operational);
  assert.equal(operationalMetadata({...metadata,operational:{...operational,model_id:'own-window-rollover-v2'}}),null);
  const event={...accepted,operational_policy_id:R3_PRIMARY_POLICY};
  const history=historySnapshot({meter_id:meter,readings:[event],attempts:[{...rejected,status:'provisional',reason:'r3_requires_second_burst'}]},meter);
  assert.equal(history.readings[0].operational_policy_id,R3_PRIMARY_POLICY);
  assert.equal(history.attempts[0].status,'provisional');
  assert.match(reasonText('r3_requires_second_burst','en'),/second independent/);
});

test('single-burst R3 policy is distinct, parsed in engine metadata and history',()=>{
 const metadata={phase:{available:false,model_id:null,diagnostic_only:true},stock:{available:true,diagnostic_only:true},operational:{available:true,model_id:'own-target-wheel-v3-r3-experimental',policy_id:R3_SINGLE_POLICY,clock_policy:'local-clock-continuity-v1',clock_ready:true,scope:'eight_confirmed_rollers'}};
 assert.equal(operationalMetadata(metadata).policy_id,R3_SINGLE_POLICY);assert.notEqual(R3_SINGLE_POLICY,R3_PRIMARY_POLICY);
 const event={...accepted,operational_policy_id:R3_SINGLE_POLICY};
 const result=historySnapshot({meter_id:meter,readings:[event],attempts:[]},meter);
 assert.equal(result.readings[0].operational_policy_id,R3_SINGLE_POLICY);
});
