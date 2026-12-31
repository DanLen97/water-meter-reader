import {test} from 'node:test';
import assert from 'node:assert/strict';
import {canonicalLearningValue,parseLearningExample,parseLearningStatus} from '../web/learning.mjs';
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
