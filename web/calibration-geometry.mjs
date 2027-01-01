// Pixel-edge coordinates on the EXIF-normalized original. Positive rotation is clockwise.
export function orientationFrame(dimensions, orientation) {
  const {width:w, height:h} = dimensions;
  const {quarter_turns:q, fine_millidegrees:f} = orientation;
  if (!Number.isSafeInteger(w) || !Number.isSafeInteger(h) || w < 1 || h < 1 ||
      !Number.isInteger(q) || q < 0 || q > 3 || !Number.isInteger(f) || Math.abs(f) > 45000) {
    throw new RangeError("Invalid image dimensions or orientation");
  }
  const angle = f * Math.PI / 180000;
  const cos = Math.cos(angle), sin = Math.sin(angle);
  const c = [cos, -sin, -cos, sin][q] || 0;
  const s = [sin, cos, -sin, -cos][q] || 0;
  const width = Math.ceil(Math.abs(c)*w + Math.abs(s)*h - 1e-10);
  const height = Math.ceil(Math.abs(s)*w + Math.abs(c)*h - 1e-10);
  const tx = width/2 - c*w/2 + s*h/2;
  const ty = height/2 - s*w/2 - c*h/2;
  const matrix = [c,s,-s || 0,c,tx,ty];
  return {
    width,height,rawWidth:w,rawHeight:h,matrix,
    rawToCanvas:({x,y})=>({x:c*x-s*y+tx,y:s*x+c*y+ty}),
    canvasToRaw:({x,y})=>({x:c*(x-tx)+s*(y-ty),y:-s*(x-tx)+c*(y-ty)})
  };
}

export const coordinateUnit = 1_000_000;
const clamp = (n,min,max) => Math.min(max,Math.max(min,n));
const normalizedPoint = (frame,point) => {
  const x=point.x/frame.width*coordinateUnit,y=point.y/frame.height*coordinateUnit;
  // Only numerical round-off at the edge is tolerated. An actual crop in
  // rotation padding must be corrected by the operator, not silently clipped.
  if(!Number.isFinite(x)||!Number.isFinite(y)||x < -1e-6||y < -1e-6||
    x > coordinateUnit+1e-6||y > coordinateUnit+1e-6)throw new RangeError("Region leaves oriented canvas");
  return {x:clamp(Math.round(x),0,coordinateUnit),y:clamp(Math.round(y),0,coordinateUnit)};
};
const canvasPoint = (frame,point) => ({
  x:point.x/coordinateUnit*frame.width,y:point.y/coordinateUnit*frame.height
});
const rectCorners = ({x,y,width,height}) => [
  {x,y},{x:x+width,y},{x:x+width,y:y+height},{x,y:y+height}
];

// Preview only. The backend must validate and authoritatively reproject persisted drafts.
export function reprojectGeometry(geometry,previousFrame,nextFrame) {
  const reproject = point => normalizedPoint(nextFrame,nextFrame.rawToCanvas(
    previousFrame.canvasToRaw(canvasPoint(previousFrame,point))
  ));
  const tentative = {};
  const projectRegion = region => {
    const corners=rectCorners(region.rect).map(reproject);
    const x=Math.min(...corners.map(p=>p.x)),y=Math.min(...corners.map(p=>p.y));
    const width=Math.max(...corners.map(p=>p.x))-x,height=Math.max(...corners.map(p=>p.y))-y;
    Object.defineProperty(tentative,region.id,{value:corners,enumerable:true,configurable:true});
    const result={...region,rect:{x,y,width,height}};
    if(region.center)result.center=reproject(region.center);
    if(region.zero)result.zero=reproject(region.zero);
    return result;
  };
  return {geometry:{digits:geometry.digits.map(projectRegion),dials:geometry.dials.map(projectRegion)},tentative};
}

export function moveRegion(region,deltaX,deltaY) {
  const {x,y,width,height}=region.rect;
  const dx=clamp(Math.round(deltaX),-x,coordinateUnit-x-width);
  const dy=clamp(Math.round(deltaY),-y,coordinateUnit-y-height);
  const move=point=>({x:point.x+dx,y:point.y+dy});
  const result={...region,rect:{x:x+dx,y:y+dy,width,height}};
  if(region.center)result.center=move(region.center);
  if(region.zero)result.zero=move(region.zero);
  return result;
}

// Resizing the crop does not silently move a calibrated physical point.
// The caller must expose/review points outside the new crop before confirmation.
export function resizeRegion(region,bottomRight,minimum=1) {
  const {x,y}=region.rect;
  const width=clamp(Math.round(bottomRight.x)-x,Math.min(minimum,coordinateUnit-x),coordinateUnit-x);
  const height=clamp(Math.round(bottomRight.y)-y,Math.min(minimum,coordinateUnit-y),coordinateUnit-y);
  return {...region,rect:{x,y,width,height}};
}

// The zoomed view is UI-only: normalized position, never calibration data.
// Uniform zoom preserves the oriented image aspect ratio, including padding.
export function calibrationView(frame,{zoom=1,cx=coordinateUnit/2,cy=coordinateUnit/2}={}) {
  const z=clamp(Number.isFinite(zoom)?zoom:1,1,8), half=coordinateUnit/(2*z);
  const x=clamp(Number.isFinite(cx)?cx:coordinateUnit/2,half,coordinateUnit-half);
  const y=clamp(Number.isFinite(cy)?cy:coordinateUnit/2,half,coordinateUnit-half);
  return {zoom:z,cx:x,cy:y,x:(x-half)/coordinateUnit*frame.width,y:(y-half)/coordinateUnit*frame.height,width:frame.width/z,height:frame.height/z};
}

// Map a mouse/touch client point onto the actual contained, possibly zoomed image.
// The result is *always* normalized to the whole oriented canvas, not the view.
// Letterbox clicks have no geometry; a previously active drag may clamp outside.
export function pointFromClient(client,viewport,frame,{clampOutside=false,view=null}={}) {
  const box=view??{x:0,y:0,width:frame.width,height:frame.height};
  if(!(viewport.width>0 && viewport.height>0 && frame.width>0 && frame.height>0 && box.width>0 && box.height>0))return null;
  const scale=Math.min(viewport.width/box.width,viewport.height/box.height);
  const width=box.width*scale,height=box.height*scale;
  const x=(client.x-viewport.left-(viewport.width-width)/2)/width;
  const y=(client.y-viewport.top-(viewport.height-height)/2)/height;
  if(!Number.isFinite(x)||!Number.isFinite(y)||(!clampOutside&&(x<0||x>1||y<0||y>1)))return null;
  return {
    x:Math.round(clamp((box.x+clamp(x,0,1)*box.width)/frame.width*coordinateUnit,0,coordinateUnit)),
    y:Math.round(clamp((box.y+clamp(y,0,1)*box.height)/frame.height*coordinateUnit,0,coordinateUnit))
  };
}

// Use a single shared translation, so clipping one boundary cannot distort a grid.
export function moveRegionGroup(regions,deltaX,deltaY,frame){
  if(!regions.length||!Number.isFinite(deltaX)||!Number.isFinite(deltaY)||regions.some(r=>{
    const {x,y,width,height}=r.rect;
    return ![x,y,width,height].every(Number.isInteger)||x<0||y<0||width<=0||height<=0||x+width>coordinateUnit||y+height>coordinateUnit;
  }))return null;
  const dx=clamp(Math.round(deltaX),-Math.min(...regions.map(r=>r.rect.x)),coordinateUnit-Math.max(...regions.map(r=>r.rect.x+r.rect.width)));
  const dy=clamp(Math.round(deltaY),-Math.min(...regions.map(r=>r.rect.y)),coordinateUnit-Math.max(...regions.map(r=>r.rect.y+r.rect.height)));
  const moved=regions.map(r=>moveRegion(r,dx,dy));
  return frame&&moved.some(r=>!regionInsideSource(r,frame))?null:moved;
}

// A following digit starts with the first digit's size and top edge. The user
// chooses its horizontal centre and can edit every rectangle independently.
export function templateDigitRect(first,centerX){
  const {y,width,height}=first.rect;
  if(![y,width,height].every(Number.isInteger)||!Number.isFinite(centerX)||y<0||width<=0||height<=0||width>coordinateUnit||y+height>coordinateUnit)return null;
  return {x:clamp(Math.round(centerX-width/2),0,coordinateUnit-width),y,width,height};
}

const limits = Object.freeze({digits:19,dials:4});
function regionList(geometry,kind){
  if(!Object.hasOwn(limits,kind))throw new RangeError("Unknown region kind");
  return geometry[kind];
}
export function appendRegion(geometry,kind,region) {
  const regions=regionList(geometry,kind);
  if(regions.length>=limits[kind] || typeof region.id!=="string" || !/^[A-Za-z0-9_-]{1,64}$/.test(region.id) ||
      [...geometry.digits,...geometry.dials].some(r=>r.id===region.id))throw new RangeError("Duplicate or excess region");
  return {...geometry,[kind]:[...regions,region]};
}
export function replaceRegion(geometry,kind,region) {
  const regions=regionList(geometry,kind);
  if(!regions.some(r=>r.id===region.id))throw new RangeError("Unknown region");
  return {...geometry,[kind]:regions.map(r=>r.id===region.id?region:r)};
}
export function removeRegion(geometry,kind,id) {
  return {...geometry,[kind]:regionList(geometry,kind).filter(r=>r.id!==id)};
}
export function reorderRegion(geometry,kind,id,delta) {
  const regions=[...regionList(geometry,kind)],i=regions.findIndex(r=>r.id===id);
  if(i<0||!Number.isInteger(delta))throw new RangeError("Unknown region or invalid direction");
  const dest=clamp(i+delta,0,regions.length-1);
  regions.splice(dest,0,regions.splice(i,1)[0]);
  return {...geometry,[kind]:regions};
}

export function setDialPoint(dial,key,point) {
  if(key!=="center"&&key!=="zero")throw new RangeError("Unknown dial point");
  const {x,y,width,height}=dial.rect,margin=key==="center"?1:0;
  if(width<2*margin||height<2*margin)throw new RangeError("Dial crop too small");
  return {...dial,[key]:{x:clamp(Math.round(point.x),x+margin,x+width-margin),
    y:clamp(Math.round(point.y),y+margin,y+height-margin)}};
}

export function dialCalibrationValid(dial,frame) {
  const {x,y,width,height}=dial.rect;
  const within=(p,strict)=>p&&Number.isInteger(p.x)&&Number.isInteger(p.y)&&
    (strict?p.x>x&&p.x<x+width&&p.y>y&&p.y<y+height:p.x>=x&&p.x<=x+width&&p.y>=y&&p.y<=y+height);
  if(!within(dial.center,true)||!within(dial.zero,false)||!["cw","ccw"].includes(dial.direction))return false;
  const a=canvasPoint(frame,dial.center),b=canvasPoint(frame,dial.zero);
  return Math.hypot(a.x-b.x,a.y-b.y)>=1;
}
export function dialAngle(dial,pointer,frame) {
  if(!dialCalibrationValid(dial,frame))return null;
  const c=canvasPoint(frame,dial.center),z=canvasPoint(frame,dial.zero),p=canvasPoint(frame,pointer);
  if(!Number.isFinite(p.x)||!Number.isFinite(p.y)||(p.x===c.x&&p.y===c.y))return null;
  const delta=(Math.atan2(p.y-c.y,p.x-c.x)-Math.atan2(z.y-c.y,z.x-c.x))*180/Math.PI;
  return ((dial.direction==="ccw"?-delta:delta)%360+360)%360;
}

// Final-calibration footprint test, in the same raw pixel-edge convention
// as the backend. The expanded canvas can contain blank corner triangles.
export function regionInsideSource(region,frame){
  const tolerance=2*Math.max(frame.width,frame.height)/coordinateUnit+1e-8;
  const points=[...rectCorners(region.rect),...(region.center?[region.center,region.zero]:[])];
  return points.every(point=>{
    if(!point||!Number.isFinite(point.x)||!Number.isFinite(point.y))return false;
    const raw=frame.canvasToRaw(canvasPoint(frame,point));
    return raw.x>=-tolerance&&raw.y>=-tolerance&&raw.x<=frame.rawWidth+tolerance&&raw.y<=frame.rawHeight+tolerance;
  });
}
// Read only bounded JPEG marker headers before a browser decoder can allocate
// pixels. SOF dimensions are raw raster dimensions (EXIF may swap the axes).
// Complete pixel validation still belongs to the browser and the server.
export function jpegHeaderDimensions(bytes){
  const fail=(code)=>{const error=new Error(code);error.code=code;throw error;};
  if(!(bytes instanceof Uint8Array)||bytes.length<4||bytes[0]!==255||bytes[1]!==216||
    bytes[bytes.length-2]!==255||bytes[bytes.length-1]!==217)fail("image_invalid");
  if(bytes.length>5*1024*1024)fail("image_size");
  let offset=2,dimensions=null,inScan=false,seenScan=false;
  while(offset<bytes.length){
    if(inScan){while(offset<bytes.length&&bytes[offset]!==255)offset++;}
    if(bytes[offset++]!==255)fail("image_invalid");
    while(bytes[offset]===255)offset++;
    const marker=bytes[offset++];
    if(inScan&&(marker===0||marker===1||marker>=208&&marker<=215))continue;
    inScan=false;
    if(marker===217){if(dimensions&&seenScan&&offset===bytes.length)return dimensions;fail("image_invalid");}
    if(marker===1)continue; // TEM, no segment length
    if(marker===0||marker===216||marker===220||marker===222||marker===223||marker>=208&&marker<=215||offset+2>bytes.length)fail("image_invalid");
    const length=bytes[offset]*256+bytes[offset+1];
    if(length<2||offset+length>bytes.length)fail("image_invalid");
    const sof=marker>=192&&marker<=207&&![196,200,204].includes(marker);
    if(sof){
      if(dimensions||length<11)fail("image_invalid");
      const height=bytes[offset+3]*256+bytes[offset+4],width=bytes[offset+5]*256+bytes[offset+6],
        components=bytes[offset+7];
      if(!width||!height||!components||length!==8+3*components)fail("image_invalid");
      if(width>4096||height>4096||width*height>4000000)fail("image_dimensions");
      dimensions={width,height};
    }
    if(marker===218){if(!dimensions||length<8)fail("image_invalid");inScan=true;seenScan=true;}
    offset+=length;
  }
  fail("image_invalid");
}
