import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {canonicalLearningValue,parseLearningExample,parseLearningStatus,previewSha256Fallback,partialMaskComplete,learningPrefill,learningCandidates} from '../web/learning.mjs';
const meter='11111111-1111-4111-8111-111111111111',id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const example={id,status:'pending',revision:0,attempt_status:'rejected',attempt_reason:'unresolved_region',attempt_completed_at_ms:1798636800000,sha256:'a'.repeat(64),width:640,height:96,suggested_raw_m3:'12.3',label_m3:null,resolution_m3:'0.001'};
const snapshot={meter_id:meter,enabled:false,revision:0,pending_count:1,usage:{meter_count:1,max_meter_count:200,total_image_bytes:12000,max_total_image_bytes:67108864,full:false},examples:[example]};
test('learning values use exact fixed-point raw display and meter resolution',()=>{
  for(const [input,resolution,result] of [['0012,3450','0.001','12.345'],['12.34','0.05',null],['12,35','0.05','12.35'],['0','0.000001','0'],['9223372036854.775807','0.000001','9223372036854.775807'],['9223372036854.775808','0.000001',null],['1e3','1',null],['-1','1',null],['1,000.1','0.1',null],['0.0000001','0.000001',null],['1','0',null]])assert.equal(canonicalLearningValue(input,resolution),result,input);
});
test('exact meter and example metadata, null suggestion, label status and bounded counts',()=>{
  assert.deepEqual(parseLearningStatus(snapshot,meter,{examples:true}),snapshot);
  assert.equal(parseLearningExample({...example,suggested_raw_m3:null}).suggested_raw_m3,null);
  assert.equal(parseLearningExample({...example,status:'confirmed',label_m3:'12.345'}).label_m3,'12.345');
  assert.equal(parseLearningExample({...example,status:'uncertain',suggested_raw_m3:null}).label_m3,null);
  const variants=[
    {...example,id:'other'}, {...example,status:'unknown'}, {...example,status:'confirmed'}, {...example,status:'uncertain',label_m3:'12.3'},
    {...example,sha256:'x'.repeat(64)}, {...example,width:4097}, {...example,width:4096,height:4096},
    {...example,suggested_raw_m3:'12.0001'}, {...example,label_m3:'12.3'}, {...example,resolution_m3:'0'},
    {...example,attempt_completed_at_ms:253402300800000},{...example,attempt_reason:'https://example.test'},
    {...example,revision:-1},{...example,resolution_m3:'0.0000001'}
  ];
  for(const invalid of variants)assert.throws(()=>parseLearningExample(invalid));
  for(const invalid of [
    {...snapshot,meter_id:id},{...snapshot,pending_count:0},{...snapshot,pending_count:2},{...snapshot,enabled:'false'},
    {...snapshot,usage:{...snapshot.usage,meter_count:2}},{...snapshot,usage:{...snapshot.usage,max_meter_count:201}},
    {...snapshot,usage:{...snapshot.usage,total_image_bytes:67108865}},{...snapshot,examples:[example,example]},
    {...snapshot,examples:Array(201).fill(example)}
  ])assert.throws(()=>parseLearningStatus(invalid,meter,{examples:true}));
  assert.equal(parseLearningStatus({...snapshot,usage:{...snapshot.usage,max_meter_count:1,full:true}},meter,{examples:true}).usage.full,true);
});

test('optical suggested display accepts only bounded positional digits and question marks, never canonicalizes unknowns',()=>{
  const partial={...example,suggested_raw_m3:null,suggested_display:'00123.4?5'};
  assert.deepEqual(parseLearningExample(partial),partial);
  assert.equal(parseLearningExample({...partial,suggested_display:'00123.485'}).suggested_raw_m3,null);
  assert.equal(parseLearningExample({...partial,suggested_display:null}).suggested_display,null);
  assert.equal(parseLearningExample(example).suggested_display,undefined);
  assert.equal(canonicalLearningValue(partial.suggested_display,partial.resolution_m3),null);
  for(const display of ['????????','12,3',' 12.3','12.3 ','1e3','1.2.3','-1.2','1.'.concat('0'.repeat(7)),'0'.repeat(14),'abc','<img>',{},123])assert.throws(()=>parseLearningExample({...partial,suggested_display:display}));
});
test('bounded preview SHA-256 fallback matches known vectors and platform across padding and multi-block boundaries',()=>{
  const utf8=new TextEncoder();
  assert.equal(previewSha256Fallback(utf8.encode('')),'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  assert.equal(previewSha256Fallback(utf8.encode('abc')),'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  const million=new Uint8Array(1000000).fill(97);
  assert.equal(previewSha256Fallback(million),'cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0');
  for(const size of [1,55,56,57,63,64,65,119,120,127,128,129,1024,1048576]){
    const bytes=Uint8Array.from({length:size+2},(_,i)=>(i*31+size)&255).subarray(1,size+1);
    assert.equal(previewSha256Fallback(bytes),createHash('sha256').update(bytes).digest('hex'),String(size));
  }
  assert.throws(()=>previewSha256Fallback(new Uint8Array(1048577)));
});

test('partial mask requires explicit position count, including trailing and unknown leading zeros',()=>{
  for(const [input,mask,valid] of [
    ['00288.85','00288.85?',false],['288.850','00288.85?',true],['00288,857','00288.85?',true],
    ['28.857','00288.85?',false],['00288.8570','00288.85?',false],['00288.85?','00288.85?',false],
    ['88.123','00?88.123',false],['088.123','00?88.123',true],['988.123','00?88.123',true],
    ['123.4','?123.4',false],['0123.4','?123.4',true],['9123,4','?123.4',true],
    ['0','000?',true],['1.0','000?',false],['0.1','000.1?',false],['0.10','000.1?',true],
    ['123.456','123.456',false],['1','?',false]
  ])assert.equal(partialMaskComplete(input,mask),valid,input+' / '+mask);
});


test('previous raw fallback is separate from optical evidence and preserves known roller positions',()=>{
  const base={...example,suggested_raw_m3:null,previous_raw_m3:'288.835',previous_reading_at_ms:1798636799000};
  assert.deepEqual(parseLearningExample(base),base);
  assert.deepEqual(learningPrefill(base),{value:'288.835',source:'previous'});
  assert.deepEqual(learningPrefill({...base,suggested_display:'00288.85?'}),{value:'00288.855',source:'combined'});
  assert.deepEqual(learningPrefill({...base,suggested_display:'00288.857'}),{value:'00288.857',source:'optical'});
  assert.deepEqual(learningPrefill({...base,suggested_raw_m3:'288.851'}),{value:'288.851',source:'optical'});
  assert.deepEqual(learningPrefill({...base,status:'confirmed',label_m3:'288.85'}),{value:'288.85',source:'label'});
  assert.deepEqual(learningPrefill({...base,previous_raw_m3:null,previous_reading_at_ms:null,suggested_display:'00288.85?'}),{value:'00288.85?',source:'optical'});
  assert.throws(()=>parseLearningExample({...base,previous_raw_m3:'288.8351'}));
  assert.throws(()=>parseLearningExample({...base,previous_reading_at_ms:base.attempt_completed_at_ms+1}));
});

test('complete capture group fields are additive, bounded and exact decimal sequences',()=>{
  const metadata={observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',capture_sequence:'9223372036854775806',burst_index:0,burst_actual_count:2,burst_expected_count:3};
  const first={...example,...metadata,attempt_status:'failed',attempt_reason:'capture_timeout'};
  assert.deepEqual(parseLearningExample(first),first);
  assert.equal(parseLearningExample(example).burst_index,undefined);
  for(const invalid of [{...first,observation_id:'bad'},{...first,capture_sequence:1},{...first,capture_sequence:'0'},{...first,capture_sequence:'01'},{...first,capture_sequence:'9223372036854775808'},{...first,capture_sequence:'1e2'},{...first,burst_index:-1},{...first,burst_index:2},{...first,burst_actual_count:0},{...first,burst_actual_count:4},{...first,burst_expected_count:11},{...first,burst_expected_count:0},{...first,burst_expected_count:1},{...first,attempt_status:'accepted'}])assert.throws(()=>parseLearningExample(invalid));
  const {burst_actual_count,...partial}=first;
  assert.throws(()=>parseLearningExample(partial));
  const second={...first,id:'cccccccc-cccc-4ccc-8ccc-cccccccccccc',capture_sequence:'9223372036854775807',burst_index:1};
  const group={...snapshot,pending_count:2,usage:{...snapshot.usage,meter_count:2},examples:[first,second]};
  // Identical JPEG bytes are legitimate distinct captures in the same burst.
  assert.deepEqual(parseLearningStatus(group,meter,{examples:true}),group);
  for(const bad of [{...second,burst_index:0},{...second,capture_sequence:first.capture_sequence},{...second,capture_sequence:'9223372036854775805'},{...second,burst_expected_count:4},{...second,attempt_completed_at_ms:first.attempt_completed_at_ms+1}])assert.throws(()=>parseLearningStatus({...group,examples:[first,bad]},meter,{examples:true}));
  // Deletion need not retain the first position of a historical group.
  const retained={...snapshot,examples:[second]};assert.deepEqual(parseLearningStatus(retained,meter,{examples:true}),retained);
});

test('learning status schedule is bounded and complete',()=>{
  const schedule={schedule_cron:'*/30 4-21 * * *',schedule_timezone:'Europe/Vienna',schedule_next_local:'2027-01-02T04:00+01:00'};
  assert.deepEqual(parseLearningStatus({...snapshot,...schedule},meter,{examples:true}),{...snapshot,...schedule});
  for(const bad of [{schedule_cron:'0 6 * * *'},{...schedule,schedule_timezone:'../etc/passwd'},{...schedule,schedule_next_local:'junk'},{...schedule,schedule_cron:'<script>'}])assert.throws(()=>parseLearningStatus({...snapshot,...bad},meter));
});

test('possible optical completions preserve known places and meter resolution, bound suggestions',()=>{
  const ex={...example,suggested_raw_m3:null,suggested_display:'00123.4?5',previous_raw_m3:'123.415'};
  assert.deepEqual(learningCandidates(ex),['00123.415','00123.405','00123.425','00123.435','00123.445']);
  assert.deepEqual(learningCandidates({...ex,suggested_display:'012.3?',previous_raw_m3:null,resolution_m3:'0.05'}),['012.30','012.35']);
  assert.deepEqual(learningCandidates({...ex,suggested_display:'012.??',previous_raw_m3:null}),[]);
  assert.equal(learningCandidates({...ex,suggested_display:'012.??',previous_raw_m3:'12.15'}).length,5);
  assert.deepEqual(learningCandidates({...ex,suggested_display:'012.???'}),[]);
  assert.deepEqual(learningCandidates({...ex,suggested_raw_m3:'123.415'}),[]);
  assert.deepEqual(learningCandidates({...ex,label_m3:'123.415'}),[]);
});
