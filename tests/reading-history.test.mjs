import {test} from 'node:test';
import assert from 'node:assert/strict';
import {volumeText,timestampText,readingSnapshot,historySnapshot,reasonText} from '../web/reading-history.mjs';
const meter='11111111-1111-4111-8111-111111111111';
const observation='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const accepted={observation_id:observation,raw_m3:'0.000035',total_m3:'1000.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
const rejected={observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',status:'rejected',reason:'max_flow_exceeded',candidate_raw_m3:'0.000002',quality_ppm:842100,consecutive_failures:2,completed_at_ms:1798636805000,has_diagnostic:true};
const snapshot={meter_id:meter,last_accepted:accepted,latest_attempt:rejected,manual_baseline_m3:'0',manual_baseline_confirmed:true,manual_event_id:1,resume_required:false};
test('fixed-point raw and cumulative decimal volume never use binary floating point',()=>{
  assert.equal(volumeText('9223372036854.775807'),'9223372036854.775807 m³');
  assert.equal(volumeText('0.000035','de'),'0,000035 m³');
  assert.equal(volumeText('0'),'0 m³');
  for(const x of [1.5,35,'-1','1e6','0002','1.20','9223372036854.775808',null])assert.equal(volumeText(x),'—');
});
test('valid timestamp must be actual safe integer epoch milliseconds',()=>{
  assert.notEqual(timestampText(1798636800000),'—');
  for(const x of [null,'1798636800000',NaN,-1,1.2,Number.MAX_SAFE_INTEGER])assert.equal(timestampText(x),'—');
});
test('reading identity and raw/cumulative fields must all be exact; manual is never accepted',()=>{
  assert.equal(readingSnapshot(snapshot,meter).last_accepted.raw_m3,'0.000035');
  assert.equal(readingSnapshot(snapshot,meter).last_accepted.total_m3,'1000.000035');
  assert.equal(readingSnapshot({...snapshot,last_accepted:null},meter).last_accepted,null);
  assert.throws(()=>readingSnapshot({...snapshot,meter_id:'wrong'},meter));
  assert.throws(()=>readingSnapshot({...snapshot,last_accepted:{...accepted,total_m3:9007199254740992}},meter));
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
