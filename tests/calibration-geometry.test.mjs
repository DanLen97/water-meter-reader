import {test} from "node:test";
import assert from "node:assert/strict";
import {orientationFrame} from "../web/calibration-geometry.mjs";

test("quarter-turn maps every raw image corner to the expanded upright canvas",()=>{
  const f=orientationFrame({width:801,height:499},{quarter_turns:1,fine_millidegrees:0});
  assert.equal(f.width,499);
  assert.equal(f.height,801);
  assert.deepEqual(f.rawToCanvas({x:0,y:0}),{x:499,y:0});
  assert.deepEqual(f.rawToCanvas({x:801,y:0}),{x:499,y:801});
  assert.deepEqual(f.rawToCanvas({x:801,y:499}),{x:0,y:801});
  assert.deepEqual(f.rawToCanvas({x:0,y:499}),{x:0,y:0});
  assert.deepEqual(f.canvasToRaw({x:0,y:801}),{x:801,y:499});
  assert.deepEqual(f.matrix,[0,1,-1,0,499,0]);
});

test("fine rotation expands the complete original and preserves the physical center",()=>{
  const f=orientationFrame({width:801,height:499},{quarter_turns:0,fine_millidegrees:17000});
  assert.equal(f.width,912);assert.equal(f.height,712);
  assert.deepEqual(f.rawToCanvas({x:400.5,y:249.5}),{x:456,y:356});
  const p=f.canvasToRaw({x:456,y:356});
  assert.ok(Math.abs(p.x-400.5)<1e-8 && Math.abs(p.y-249.5)<1e-8);
  assert.throws(()=>orientationFrame({width:801,height:499},{quarter_turns:0,fine_millidegrees:45001}), RangeError);
});

import {reprojectGeometry} from "../web/calibration-geometry.mjs";
const geometry = {
  digits:[{id:"digit1",rect:{x:100000,y:200000,width:200000,height:100000},exponent:1}],
  dials:[{id:"dial1",rect:{x:400000,y:600000,width:200000,height:200000},
    center:{x:500000,y:700000},zero:{x:500000,y:600000},direction:"cw",exponent:-1}]
};
test("temporary orientation preview reprojects rectangles and absolute dial points without mutating calibration",()=>{
  const from=orientationFrame({width:801,height:499},{quarter_turns:0,fine_millidegrees:0});
  const to=orientationFrame({width:801,height:499},{quarter_turns:1,fine_millidegrees:0});
  const snapshot=structuredClone(geometry);
  const result=reprojectGeometry(geometry,from,to);
  assert.deepEqual(result.geometry.digits[0].rect,{x:700000,y:100000,width:100000,height:200000});
  assert.deepEqual(result.geometry.dials[0],{id:"dial1",rect:{x:200000,y:400000,width:200000,height:200000},
    center:{x:300000,y:500000},zero:{x:400000,y:500000},direction:"cw",exponent:-1});
  assert.deepEqual(result.tentative.digit1,[{x:800000,y:100000},{x:800000,y:300000},{x:700000,y:300000},{x:700000,y:100000}]);
  assert.deepEqual(geometry,snapshot);
  assert.deepEqual(reprojectGeometry(geometry,from,from).geometry,snapshot);
});

import {moveRegion,resizeRegion} from "../web/calibration-geometry.mjs";
test("move stays within the canvas and translates absolute dial calibration points with it",()=>{
  const dial=geometry.dials[0],snapshot=structuredClone(dial);
  const moved=moveRegion(dial,500000,600000);
  assert.deepEqual(moved.rect,{x:800000,y:800000,width:200000,height:200000});
  assert.deepEqual(moved.center,{x:900000,y:900000});
  assert.deepEqual(moved.zero,{x:900000,y:800000});
  assert.deepEqual(dial,snapshot);
  const resized=resizeRegion(dial,{x:900000,y:900000},50000);
  assert.deepEqual(resized.rect,{x:400000,y:600000,width:500000,height:300000});
  assert.deepEqual(resized.center,dial.center);
  assert.deepEqual(resized.zero,dial.zero);
  assert.deepEqual(resizeRegion(dial,{x:0,y:0},50000).rect,{x:400000,y:600000,width:50000,height:50000});
});

import {pointFromClient} from "../web/calibration-geometry.mjs";
test("pointer mapping uses the actual contained image, not its letterbox",()=>{
  const viewport={left:10,top:20,width:400,height:400},frame={width:800,height:500};
  assert.deepEqual(pointFromClient({x:210,y:95},viewport,frame),{x:500000,y:0});
  assert.deepEqual(pointFromClient({x:410,y:345},viewport,frame),{x:1000000,y:1000000});
  assert.equal(pointFromClient({x:210,y:50},viewport,frame),null);
  assert.deepEqual(pointFromClient({x:430,y:50},viewport,frame,{clampOutside:true}),{x:1000000,y:0});
});

import {appendRegion,replaceRegion,removeRegion,reorderRegion} from "../web/calibration-geometry.mjs";
test("draft region collection supports add, exact edit, reorder and remove while retaining stable IDs",()=>{
  const second={id:"digit2",rect:{x:310000,y:200000,width:90000,height:100000},exponent:0};
  const added=appendRegion(geometry,"digits",second);
  assert.deepEqual(added.digits.map(x=>x.id),["digit1","digit2"]);
  const ordered=reorderRegion(added,"digits","digit2",-1);
  assert.deepEqual(ordered.digits.map(x=>x.id),["digit2","digit1"]);
  const edited=replaceRegion(ordered,"digits",{...second,exponent:-2});
  assert.equal(edited.digits[0].exponent,-2);
  const removed=removeRegion(edited,"digits","digit1");
  assert.deepEqual(removed.digits.map(x=>x.id),["digit2"]);
  assert.deepEqual(geometry.digits.map(x=>x.id),["digit1"]);
  assert.throws(()=>appendRegion(geometry,"digits",{...second,id:"dial1"}),RangeError);
  const four={...geometry,dials:Array.from({length:4},(_,i)=>({...geometry.dials[0],id:"d"+i}))};
  assert.throws(()=>appendRegion(four,"dials",{...geometry.dials[0],id:"d4"}),RangeError);
});

import {setDialPoint,dialCalibrationValid,dialAngle} from "../web/calibration-geometry.mjs";
test("dial center and zero remain explicit and angle uses physical pixel geometry, not normalized-square geometry",()=>{
  const dial={id:"d1",rect:{x:200000,y:200000,width:600000,height:600000},
    center:{x:500000,y:500000},zero:{x:500000,y:300000},direction:"cw",exponent:-1};
  const frame={width:800,height:400};
  assert.equal(dialCalibrationValid(dial,frame),true);
  assert.ok(Math.abs(dialAngle(dial,{x:600000,y:300000},frame)-45)<1e-8);
  assert.ok(Math.abs(dialAngle({...dial,direction:"ccw"},{x:600000,y:300000},frame)-315)<1e-8);
  const moved=setDialPoint(dial,"zero",{x:900000,y:100000});
  assert.deepEqual(moved.zero,{x:800000,y:200000});
  assert.equal(dialCalibrationValid(setDialPoint(dial,"zero",dial.center),frame),false);
  assert.equal(dialCalibrationValid(resizeRegion(dial,{x:300000,y:300000}),frame),false);
  assert.equal(dialAngle(dial,dial.center,frame),null);
});

test("orientation change cannot silently clip a region placed in the previous rotation padding",()=>{
  const dimensions={width:801,height:499};
  const from=orientationFrame(dimensions,{quarter_turns:0,fine_millidegrees:45000});
  const to=orientationFrame(dimensions,{quarter_turns:0,fine_millidegrees:0});
  assert.throws(()=>reprojectGeometry({digits:[{id:"bad",rect:{x:0,y:0,width:50000,height:50000},exponent:0}],dials:[]},from,to),RangeError);
});

import {regionInsideSource} from "../web/calibration-geometry.mjs";
test("final confirmation rejects an ROI in blank rotation padding while accepting actual source pixels",()=>{
  const frame=orientationFrame({width:801,height:499},{quarter_turns:0,fine_millidegrees:45000});
  assert.equal(regionInsideSource({rect:{x:0,y:0,width:100000,height:100000}},frame),false);
  assert.equal(regionInsideSource({rect:{x:450000,y:450000,width:100000,height:100000}},frame),true);
  const quarter=orientationFrame({width:801,height:499},{quarter_turns:1,fine_millidegrees:0});
  assert.equal(regionInsideSource({rect:{x:0,y:0,width:1000000,height:1000000}},quarter),true);
});

import {jpegHeaderDimensions} from "../web/calibration-geometry.mjs";
test("JPEG predecode scanner rejects oversized, truncated and missing-SOF inputs without decoding",()=>{
  // Compact synthetic SOF0/SOS marker stream; not a decodable photograph.
  const header=(w,h)=>new Uint8Array([0xff,0xd8,0xff,0xc0,0,11,8,h>>8,h&255,w>>8,w&255,1,1,0x11,0,0xff,0xda,0,8,1,1,0,0,63,0,0xff,0xd9]);
  assert.deepEqual(jpegHeaderDimensions(header(800,500)),{width:800,height:500});
  assert.throws(()=>jpegHeaderDimensions(header(5000,5000)),e=>e.code==="image_dimensions");
  assert.throws(()=>jpegHeaderDimensions(header(4000,2000)),e=>e.code==="image_dimensions");
  assert.throws(()=>jpegHeaderDimensions(new Uint8Array([0xff,0xd8,0xff,0xe0,0,20,1,0xff,0xd9])),e=>e.code==="image_invalid");
  assert.throws(()=>jpegHeaderDimensions(new Uint8Array([0xff,0xd8,0xff,0xd9])),e=>e.code==="image_invalid");
});

import {calibrationView,moveRegionGroup,templateDigitRect} from "../web/calibration-geometry.mjs";
test("zoom and pan preserve full oriented native coordinates at multiple magnifications",()=>{
  const frame={width:800,height:500},viewport={left:10,top:20,width:400,height:400};
  for(const zoom of [1,2,4,8]){
    const view=calibrationView(frame,{zoom,cx:600000,cy:400000});
    const point={x:view.cx,y:view.cy};
    assert.deepEqual(pointFromClient({x:210,y:220},viewport,frame,{view}),point);
    assert.deepEqual(pointFromClient({x:10,y:95},viewport,frame,{view}),{x:Math.round(view.x/800*1e6),y:Math.round(view.y/500*1e6)});
    assert.equal(pointFromClient({x:210,y:80},viewport,frame,{view}),null);
  }
  const edge=calibrationView(frame,{zoom:4,cx:0,cy:2e6});
  assert.deepEqual([edge.x,edge.y,edge.width,edge.height],[0,375,200,125]);
  assert.deepEqual(pointFromClient({x:410,y:345},viewport,frame,{view:edge}),{x:250000,y:1000000});
  assert.deepEqual(calibrationView(frame,{zoom:999,cx:NaN}),calibrationView(frame,{zoom:8}));
});
test("moving the grid clamps every rectangle by one translation and preserves its dimensions",()=>{
  const regions=[geometry.digits[0],{id:"digit2",rect:{x:350000,y:200000,width:200000,height:100000},exponent:0}];
  const snapshot=structuredClone(regions),frame=orientationFrame({width:800,height:500},{quarter_turns:0,fine_millidegrees:0});
  const moved=moveRegionGroup(regions,900000,-900000,frame);
  assert.deepEqual(moved.map(r=>r.rect),[{x:550000,y:0,width:200000,height:100000},{x:800000,y:0,width:200000,height:100000}]);
  assert.deepEqual(regions,snapshot);
  const rotated=orientationFrame({width:800,height:500},{quarter_turns:0,fine_millidegrees:45000});
  assert.equal(moveRegionGroup(regions,-100000,-200000,rotated),null);
});
test("new template uses first digit dimensions and vertical line without sharing geometry",()=>{
  const first=geometry.digits[0],template=templateDigitRect(first,550000);
  assert.deepEqual(template,{x:450000,y:200000,width:200000,height:100000});
  template.height=50;
  assert.equal(first.rect.height,100000);
  assert.deepEqual(templateDigitRect(first,999999),{x:800000,y:200000,width:200000,height:100000});
  assert.equal(templateDigitRect({rect:{x:0,y:900000,width:10,height:200000}},0),null);
});
