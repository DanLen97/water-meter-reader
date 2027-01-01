import {test} from 'node:test';
import assert from 'node:assert/strict';
import {parseSeries,seriesRange,chartGeometry,nearestPoint,pointNear,formatMl} from '../web/reading-chart.mjs';
const meter='11111111-1111-4111-8111-111111111111',now=2208988800000;
const point=(time,raw_m3,break_before=false)=>({observed_at_ms:time,raw_m3,break_before});
const series=points=>({meter_id:meter,points});
test('series is bounded, chronological, exact and meter-scoped, not candidate data',()=>{
  const values=[point(now-1000,'9223372036854.775806'),point(now,'9223372036854.775807')];
  const parsed=parseSeries(series(values),meter);assert.equal(parsed[1].ml,9223372036854775807n);assert.equal(parsed[1].raw_m3,values[1].raw_m3);
  assert.deepEqual(parseSeries(series([]),meter),[]);
  assert.equal(parseSeries(series([point(now,'0'),point(now,'0.000001')]),meter).length,2);
  for(const envelope of [null,{}, {meter_id:'wrong',points:values},series([values[1],values[0]]),series(Array(10001).fill(values[0])),series([{...values[0],candidate_raw_m3:'0'}]),series([point(now,'01')]),series([point(now,'1.200')]),series([point(now,1)]),series([point(now,'9223372036854.775808')]),series([point(-1,'1')]),series([point(1.2,'1')]),series([point(253402300800000,'1')])])assert.throws(()=>parseSeries(envelope,meter));
});
test('range windows select only actual retained timestamps, including exact boundary; all preserves full extent',()=>{
  const raw=[point(now-8*86400000,'1'),point(now-7*86400000,'2'),point(now-86400000,'3'),point(now-6*3600000,'4'),point(now,'5'),point(now+1,'6')];
  const points=parseSeries(series(raw),meter);
  assert.deepEqual(seriesRange(points,'6h',now).map(p=>p.raw_m3),['4','5']);
  assert.deepEqual(seriesRange(points,'24h',now).map(p=>p.raw_m3),['3','4','5']);
  assert.deepEqual(seriesRange(points,'7d',now).map(p=>p.raw_m3),['2','3','4','5']);
  assert.equal(seriesRange(points,'all',now).length,6);
  assert.deepEqual(seriesRange(points,'6h',now+10*86400000),[]);
});
test('coordinates preserve tiny exact increments atop huge totals, actual endpoints and long-gap discontinuity',()=>{
  const data=parseSeries(series([point(now-3*3600000,'9223372036854.775804'),point(now-3*3600000+300000,'9223372036854.775805'),point(now-300000,'9223372036854.775806'),point(now,'9223372036854.775807')]),meter);
  const g=chartGeometry(data,400);assert.equal(g.points.length,4);
  assert.equal(g.points[0].point.raw_m3,data[0].raw_m3);assert.equal(g.points[3].point.raw_m3,data[3].raw_m3);
  assert(g.points[0].y>g.points[1].y&&g.points[1].y>g.points[2].y&&g.points[2].y>g.points[3].y);
  assert.equal(g.line.match(/M/g).length,2,'a long gap starts a new actual segment');
  assert.equal(g.line.match(/L/g).length,2,'only close adjacent observations join');
  assert(g.minMl>0n,'do not force physical reading axis to zero');
  assert.equal(formatMl(9223372036854775807n,'de'),'9223372036854,775807');
  assert.equal(nearestPoint(g,g.points[2].x,g.points[2].y),2);
});
test('empty, flat, same-time and one-point states never fabricate trends or zero',()=>{
  assert.equal(chartGeometry([],320).points.length,0);
  const single=chartGeometry(parseSeries(series([point(now,'17.42')]),meter),320);assert.equal(single.points.length,1);assert.equal(single.line,'');assert.equal(single.ticks.length,1);
  const flat=chartGeometry(parseSeries(series([point(now-300000,'17.42'),point(now,'17.42')]),meter),320);assert.equal(flat.points[0].y,flat.points[1].y);assert.equal(flat.ticks.length,1);
  const tied=chartGeometry(parseSeries(series([point(now,'17.42'),point(now,'17.43')]),meter),320);assert.equal(tied.points[0].x,tied.points[1].x);assert.equal(tied.line,'');assert.equal(nearestPoint(tied,tied.points[1].x,tied.points[1].y),1);
});

test('measurement and gap bands share exactly the broken line interval boundaries',()=>{
  const data=parseSeries(series([point(now-4*3600000,'1'),point(now-4*3600000+300000,'2'),point(now-4*3600000+600000,'3'),point(now-300000,'4'),point(now,'5')]),meter);
  const g=chartGeometry(data,720);
  assert.deepEqual(g.measuredBands,[{from:g.points[0].x,to:g.points[2].x},{from:g.points[3].x,to:g.points[4].x}]);
  assert.deepEqual(g.gapBands,[{from:g.points[2].x,to:g.points[3].x}]);
  assert.equal(g.measuredBands[0].from,g.left);assert.equal(g.measuredBands.at(-1).to,g.right);
  const single=chartGeometry(data.slice(0,1),720);assert.deepEqual(single.measuredBands,[]);assert.deepEqual(single.gapBands,[]);
  const tied=chartGeometry(parseSeries(series([point(now,'1'),point(now,'2')]),meter),720);assert.deepEqual(tied.gapBands,[]);
});
test('local-time ticks are regular, within observed extent, and adapt to mobile width',()=>{
  const from=new Date(2026,1,18,15,25).getTime(),to=new Date(2026,1,18,18,5).getTime();
  const data=parseSeries(series([point(from,'288.853'),point(to,'288.854')]),meter);
  const wide=chartGeometry(data,720),narrow=chartGeometry(data,280);
  assert.deepEqual(wide.timeTicks.map(t=>[new Date(t.time).getHours(),new Date(t.time).getMinutes()]),[[15,30],[16,0],[16,30],[17,0],[17,30],[18,0]]);
  assert(narrow.timeTicks.length<wide.timeTicks.length);assert(narrow.timeTicks.length>=1);
  for(const g of [wide,narrow])for(const tick of g.timeTicks){assert(tick.time>=from&&tick.time<=to);assert(tick.x>=g.left&&tick.x<=g.right);}
  const single=chartGeometry(data.slice(0,1),280);assert.deepEqual(single.timeTicks.map(t=>t.time),[from]);
});

test('regular five-minute accepted series highlights one missing confirmation but tolerates ordinary jitter',()=>{
  const data=parseSeries(series([0,5,10,16.5,26.5,31.5,36.5].map((minute,i)=>point(now+minute*60000,String(i+1)))),meter);
  const g=chartGeometry(data,720);
  assert.deepEqual(g.gapBands,[{from:g.points[3].x,to:g.points[4].x}]);
  assert.equal(g.line.match(/M/g).length,2);
  // Two gaps provide too little evidence for a historical cadence inference.
  const sparse=chartGeometry(data.slice(2,5),720);assert.deepEqual(sparse.gapBands,[]);
});


test('pointer hit test selects only an actual retained point within a visual radius, never a long gap',()=>{
  const data=parseSeries(series([point(now-3*3600000,'1'),point(now,'2')]),meter),g=chartGeometry(data,400);
  assert.equal(pointNear(g,g.points[0].x,g.points[0].y,1,1,16),0);
  assert.equal(pointNear(g,g.points[1].x-10,g.points[1].y,1,1,16),1);
  assert.equal(pointNear(g,(g.points[0].x+g.points[1].x)/2,(g.points[0].y+g.points[1].y)/2,1,1,16),-1);
  assert.equal(pointNear(g,g.points[1].x-10,g.points[1].y,2,1,16),-1);
  assert.equal(pointNear(g,g.points[1].x,g.points[1].y+25,1,1,16),-1);
});

 test('raw meter reset/rollover breaks chart instead of drawing artificial consumption',()=>{
  const points=parseSeries(series([point(now-900000,'9.9'),point(now-600000,'10'),point(now-300000,'0.1',true),point(now,'0.2')]),meter);
  const g=chartGeometry(points,400);assert.equal(g.line.match(/M/g).length,2);assert.equal(g.line.match(/L/g).length,2);
  assert.equal(g.measuredBands.length,2);assert.deepEqual(g.gapBands,[]);
  assert.deepEqual(points.map(p=>p.raw_m3),['9.9','10','0.1','0.2']);
  const higher=parseSeries(series([point(now-900000,'2'),point(now-600000,'3'),point(now-300000,'20',true),point(now,'21')]),meter);
  assert.equal(chartGeometry(higher,400).line.match(/M/g).length,2);
});
