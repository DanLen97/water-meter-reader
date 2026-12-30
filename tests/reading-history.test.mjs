import {test} from 'node:test';
import assert from 'node:assert/strict';
import {volumeText, timestampText, acceptedEvent, attemptEvent, reasonText} from '../web/reading-history.mjs';
const meter='11111111-1111-4111-8111-111111111111';
const observation='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const accepted={meter_id:meter,observation_id:observation,raw_ml:'35',total_ml:'1000000035',observed_at_ms:1798636800000};
const rejected={meter_id:meter,observation_id:observation,status:'rejected',reason:'max_flow_exceeded',candidate_raw_ml:'2',quality_ppm:842100,consecutive_failures:2,completed_at_ms:1798636805000,has_diagnostic:true};
test('fixed-point raw and cumulative volume never use binary floating point',()=>{
  assert.equal(volumeText('9223372036854775807'),'9223372036854.775807 m³');
  assert.equal(volumeText('35','de'),'0,000035 m³');
  assert.equal(volumeText('0'),'0 m³');
  for(const x of [1.5,35,'-1','1e6','0002','9223372036854775808',null])assert.equal(volumeText(x),'—');
});
test('valid timestamp must be actual safe integer epoch milliseconds',()=>{
  assert.notEqual(timestampText(1798636800000),'—');
  for(const x of [null,'1798636800000',NaN,-1,1.2,Number.MAX_SAFE_INTEGER])assert.equal(timestampText(x),'—');
});
test('reading identity and raw/cumulative fields must all be exact',()=>{
  assert.equal(acceptedEvent(accepted,meter).raw_ml,'35');
  assert.equal(acceptedEvent(accepted,meter).total_ml,'1000000035');
  assert.throws(()=>acceptedEvent({...accepted,meter_id:'wrong'},meter));
  assert.throws(()=>acceptedEvent({...accepted,total_ml:9007199254740992},meter));
  assert.throws(()=>acceptedEvent({...accepted,observed_at_ms:null},meter));
  assert.throws(()=>acceptedEvent({...accepted,observation_id:'../other'},meter));
});
test('rejected attempts are not accepted measurements, even with numeric candidate',()=>{
  assert.equal(attemptEvent(rejected,meter).status,'rejected');
  assert.equal(attemptEvent(rejected,meter).candidate_raw_ml,'2');
  assert.throws(()=>attemptEvent({...rejected,meter_id:'wrong'},meter));
  assert.throws(()=>attemptEvent({...rejected,quality_ppm:1000001},meter));
  assert.throws(()=>attemptEvent({...rejected,reason:'https://example.test/secret'},meter));
  assert.throws(()=>attemptEvent({...rejected,has_diagnostic:'true'},meter));
  assert.notEqual(reasonText('max_flow_exceeded','de'),reasonText('max_flow_exceeded','en'));
  assert.equal(reasonText('unknown_future_reason'),'Unknown reason');
});

