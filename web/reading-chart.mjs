// A read-only diagnostic graph of retained confirmed physical readings; never a calculation
// of consumption or an alternate source of confirmed readings.
const idPattern=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_ML=9223372036854775807n,MAX_POINTS=10000,MAX_TIME=253402300799999;
const WINDOWS={'6h':21600000,'24h':86400000,'7d':604800000};
const HEIGHT=164;
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
function parseMl(value){
  if(typeof value!=='string'||!/^(0|[1-9][0-9]{0,12})(\.[0-9]{0,5}[1-9])?$/.test(value))throw new Error('invalid reading');
  const [whole,fraction='']=value.split('.'),ml=BigInt(whole)*1000000n+BigInt(fraction.padEnd(6,'0'));
  if(ml<0n||ml>MAX_ML)throw new Error('reading outside exact range');return ml;
}
export function parseSeries(value,meterId){
  if(typeof meterId!=='string'||!idPattern.test(meterId)||!object(value)||value.meter_id!==meterId||Object.keys(value).length!==2||!Array.isArray(value.points)||value.points.length>MAX_POINTS)throw new Error('invalid series');
  let previous=-1;
  return value.points.map(point=>{
    if(!object(point)||Object.keys(point).length!==3||typeof point.break_before!=='boolean'||!Number.isSafeInteger(point.observed_at_ms)||point.observed_at_ms<0||point.observed_at_ms>MAX_TIME||point.observed_at_ms<previous)throw new Error('invalid point');
    const ml=parseMl(point.raw_m3);previous=point.observed_at_ms;
    return {observed_at_ms:point.observed_at_ms,raw_m3:point.raw_m3,break_before:point.break_before,ml};
  });
}
export function formatMl(ml,language='en'){
  const whole=ml/1000000n,fraction=(ml%1000000n).toString().padStart(6,'0').replace(/0+$/,'');
  return whole.toString()+(fraction?(language==='de'?',':'.')+fraction:'');
}
export function seriesRange(points,range,now=Date.now()){
  if(range==='all')return points;
  if(!Object.hasOwn(WINDOWS,range)||!Number.isSafeInteger(now))return [];
  return points.filter(p=>p.observed_at_ms>=now-WINDOWS[range]&&p.observed_at_ms<=now);
}
const decimal=(v)=>Number(v.toFixed(2));
function gapLimit(points){
  const intervals=[];
  for(let i=1;i<points.length;i++){const elapsed=points[i].observed_at_ms-points[i-1].observed_at_ms;if(elapsed>0)intervals.push(elapsed);}
  // Infer a visible typical cadence only from at least three intervals.
  // The lower median resists an isolated long hole; the margin tolerates
  // ordinary acquisition jitter without requiring a historical schedule.
  if(intervals.length<3)return 3600000;
  intervals.sort((a,b)=>a-b);
  const typical=intervals[Math.floor((intervals.length-1)/2)];
  return Math.min(3600000,Math.max(typical+90000,1.8*typical));
}
const MINUTE=60000,DAY=86400000;
// Natural local wall-clock ticks, independent of the actual observations.
// Walk actual elapsed minutes (seconds for tiny ranges) below a day so a
// skipped/repeated DST hour is never invented. Calendar steps above a day
// stay on local midnight even when a day lasts 23 or 25 hours.
function localTimeTicks(from,to,left,right){
  if(from===to)return [{time:from,x:decimal((left+right)/2)}];
  const first=new Date(from),last=new Date(to),span=to-from;
  const crossesDay=first.toDateString()!==last.toDateString(),offsetChange=first.getTimezoneOffset()!==last.getTimezoneOffset();
  const spacing=offsetChange?100:crossesDay?90:72;
  const target=span/Math.max(1,Math.min(11,Math.floor((right-left)/spacing)));
  const intervals=[1000,5000,10000,15000,30000,MINUTE,2*MINUTE,5*MINUTE,10*MINUTE,15*MINUTE,30*MINUTE,60*MINUTE,2*60*MINUTE,3*60*MINUTE,6*60*MINUTE,12*60*MINUTE];
  const step=intervals.find(v=>v>=target),times=[];
  if(step){
    const unit=step<MINUTE?1000:MINUTE;
    for(let time=Math.ceil(from/unit)*unit;time<=to;time+=unit){
      const date=new Date(time),local=time-date.getTimezoneOffset()*MINUTE;
      if(local%step===0)times.push(time);
    }
  }else{
    const days=target/DAY,magnitude=10**Math.max(0,Math.floor(Math.log10(days))),stride=[1,2,5,10].map(v=>v*magnitude).find(v=>v>=days);
    const date=new Date(from);date.setHours(0,0,0,0);
    const calendarDay=Date.UTC(date.getFullYear(),date.getMonth(),date.getDate())/DAY;
    date.setDate(date.getDate()+((stride-calendarDay%stride)%stride));
    if(date.getTime()<from)date.setDate(date.getDate()+stride);
    for(;date.getTime()<=to;date.setDate(date.getDate()+stride))times.push(date.getTime());
  }
  // Extremely short/narrow ranges may have no round tick; use a real endpoint.
  if(!times.length)times.push(from);
  return times.map(time=>({time,x:decimal(left+(time-from)/span*(right-left))}));
}
export function chartGeometry(points,width=360,language='en'){
  width=Math.max(240,Math.round(width)||360);
  const top=20,bottom=HEIGHT-37,right=width-9;
  if(!points.length)return {width,height:HEIGHT,left:36,right,top,bottom,points:[],ticks:[],timeTicks:[],measuredBands:[],gapBands:[],line:'',dots:'',minMl:null};
  let low=points[0].ml,high=low;
  for(const point of points){if(point.ml<low)low=point.ml;if(point.ml>high)high=point.ml;}
  // Pad only the observed interval, never force a nonzero meter to a zero
  // origin. BigInt differences keep sub-litre changes at huge totals visible.
  const diff=high-low,pad=diff===0n?0n:(diff+11n)/12n,minMl=low>pad?low-pad:0n,maxMl=high+pad>MAX_ML?MAX_ML:high+pad;
  const tickValues=diff===0n?[low]:[...new Set([low,low+diff/2n,high])];
  const labels=tickValues.map(v=>formatMl(v,language));
  const left=Math.min(width*.52,Math.max(44,...labels.map(v=>v.length*6.4+8)));
  const from=points[0].observed_at_ms,to=points.at(-1).observed_at_ms,span=to-from;
  const y=value=>maxMl===minMl?(top+bottom)/2:bottom-Number((value-minMl)*1000000n/(maxMl-minMl))/1000000*(bottom-top);
  const projected=points.map(point=>({point,x:decimal(span===0?(left+right)/2:left+(point.observed_at_ms-from)/span*(right-left)),y:decimal(y(point.ml))}));
  const gap=gapLimit(points),segments=[],gapBands=[];let segment=[];
  for(let i=0;i<projected.length;i++){
    const p=projected[i],dt=i?p.point.observed_at_ms-projected[i-1].point.observed_at_ms:0;
    if(i&&(!(dt>0&&dt<=gap)||p.point.break_before||p.point.ml<projected[i-1].point.ml)){if(segment.length>1)segments.push(segment);if(dt>gap)gapBands.push({from:projected[i-1].x,to:p.x});segment=[];}
    segment.push(p);
  }
  if(segment.length>1)segments.push(segment);
  const line=segments.map(segment=>segment.map((p,i)=>(i?'L':'M')+p.x+' '+p.y).join(' ')).join(' ');
  const dots=projected.map(p=>`M${p.x} ${p.y}h.01`).join(' ');
  return {width,height:HEIGHT,left,right,top,bottom,minMl,maxMl,points:projected,ticks:tickValues.map((v,i)=>({ml:v,label:labels[i],y:decimal(y(v))})),timeTicks:localTimeTicks(from,to,left,right),measuredBands:segments.map(segment=>({from:segment[0].x,to:segment.at(-1).x})),gapBands,line,dots};
}
export function nearestPoint(geometry,x,y){
  const points=geometry.points;if(!points.length)return -1;
  let low=0,high=points.length;
  while(low<high){const mid=(low+high)>>1;if(points[mid].x<x)low=mid+1;else high=mid;}
  const bestX=low===0?points[0].x:low===points.length?points.at(-1).x:Math.abs(points[low].x-x)<Math.abs(points[low-1].x-x)?points[low].x:points[low-1].x;
  let first=Math.min(low,points.length-1);while(first>0&&points[first-1].x>=bestX)first--;
  let best=first,dist=Infinity;
  for(let i=first;i<points.length&&points[i].x===bestX;i++){const d=Math.abs(points[i].y-y);if(d<dist){best=i;dist=d;}}
  return best;
}
// A point tooltip is available only within a small CSS-pixel hit radius.
// This also rejects hovering an interpolated line or an empty long gap.
export function pointNear(geometry,x,y,scaleX,scaleY,radius){
  const points=geometry.points;if(!points.length||scaleX<=0||scaleY<=0)return -1;
  const left=x-radius/scaleX,right=x+radius/scaleX;let lo=0,hi=points.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(points[mid].x<left)lo=mid+1;else hi=mid;}
  let best=-1,distance=radius*radius;
  for(let i=lo;i<points.length&&points[i].x<=right;i++){
    const dx=(points[i].x-x)*scaleX,dy=(points[i].y-y)*scaleY,d=dx*dx+dy*dy;
    if(d<=distance&&(best<0||d<distance)){best=i;distance=d;}
  }
  return best;
}
const dom=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;};
const svgNode=(tag,attrs={},text)=>{const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,String(v));if(text!==undefined)el.textContent=text;return el;};
const key=p=>`${p.observed_at_ms}:${p.raw_m3}`;
export function readingChart({meterId,language='en',request,isCurrent=()=>true}){
  const t=(de,en)=>language==='de'?de:en,locale=language==='de'?'de-AT':'en-GB';
  const element=dom('section','reading-chart');element.setAttribute('aria-label',t('Diagnosegraph bestätigter Messungen','Diagnostic graph of confirmed readings'));
  const header=dom('div','reading-chart-header');header.append(dom('h3',null,t('Messverlauf','Reading trend')));
  const controls=dom('div','reading-chart-ranges');controls.setAttribute('role','group');controls.setAttribute('aria-label',t('Zeitraum','Range'));
  const options=new Map();let range='24h';
  const plot=svgNode('svg',{class:'reading-chart-svg',role:'group',preserveAspectRatio:'none','aria-label':t('Physischer Zählerstand in Kubikmetern. Pfeiltasten wählen eine gespeicherte Messung, Escape schließt den Tooltip.','Physical meter reading in cubic metres. Arrow keys select a retained reading; Escape closes the tooltip.')});
  const coverage=dom('p','muted small reading-chart-coverage');
  const frame=dom('div','reading-chart-plot'),tooltip=dom('div','reading-chart-tooltip'),tooltipTime=dom('span','reading-chart-tooltip-time'),tooltipValue=dom('strong','reading-chart-tooltip-value');
  tooltip.hidden=true;tooltip.setAttribute('aria-hidden','true');tooltip.append(tooltipTime,tooltipValue);frame.append(plot,tooltip);
  const announcement=dom('span','reading-chart-announcement');announcement.id='reading-chart-point-'+meterId;announcement.setAttribute('aria-live','off');announcement.setAttribute('aria-atomic','true');plot.setAttribute('aria-describedby',announcement.id);
  const status=dom('p','muted small reading-chart-status');status.setAttribute('role','status');
  for(const [id,label] of [['6h','6 h'],['24h','24 h'],['7d',t('7 Tage','7 d')],['all',t('Alle','All')]]){
    const button=dom('button',null,label);button.type='button';button.setAttribute('aria-pressed',String(id===range));button.addEventListener('click',()=>{if(disposed||id===range)return;range=id;setMode('idle');selectedKey=null;render();});options.set(id,button);controls.append(button);
  }
  const legend=dom('div','reading-chart-legend');legend.setAttribute('role','group');legend.setAttribute('aria-label',t('Legende','Legend'));
  for(const [kind,label] of [['measured',t('Bestätigte Messungen','Confirmed readings')],['gap',t('Lücke ohne bestätigte Messung','Gap without confirmed readings')]]){
    const item=dom('span','reading-chart-legend-item'),swatch=dom('span','reading-chart-swatch '+kind);swatch.setAttribute('aria-hidden','true');if(kind==='gap')item.title=t('Längere Lücken relativ zu den sichtbaren Messabständen, kein Nachweis eines Fehlers.','Longer gaps relative to visible reading intervals, not proof of a failure.');item.append(swatch,dom('span',null,label));legend.append(item);
  }
  header.append(controls);element.append(header,frame,legend,coverage,announcement,status);
  const fullTime=new Intl.DateTimeFormat(locale,{dateStyle:'medium',timeStyle:'medium'}),shortDate=new Intl.DateTimeFormat(locale,{month:'short',day:'numeric'}),yearDate=new Intl.DateTimeFormat(locale,{year:'numeric',month:'short',day:'numeric'}),shortTime=new Intl.DateTimeFormat(locale,{hour:'2-digit',minute:'2-digit'}),secondTime=new Intl.DateTimeFormat(locale,{hour:'2-digit',minute:'2-digit',second:'2-digit'}),offsetTime=new Intl.DateTimeFormat(locale,{timeZoneName:'shortOffset'});
  const fractionalTime=new Intl.DateTimeFormat(locale,{year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',fractionalSecondDigits:3});
  const offsetText=time=>offsetTime.formatToParts(time).find(p=>p.type==='timeZoneName')?.value??'';
  let width=360,all=[],visible=[],geometry=chartGeometry([],width,language),selected=-1,selectedKey=null,marker=null,interaction='idle',lastPointer=null;
  let loaded=false,failed=false,pending=false,queued=false,disposed=false,controller=null;
  const current=()=>!disposed&&element.isConnected&&isCurrent();
  const updateText=(el,value)=>{if(el.textContent!==value)el.textContent=value;};
  const pointTime=p=>`${(p.observed_at_ms%1000?fractionalTime:fullTime).format(p.observed_at_ms)} ${offsetText(p.observed_at_ms)}`;
  const pointValue=p=>`${formatMl(p.ml,language)} m³`;
  function setMode(mode){interaction=mode;if(mode!=='pointer')lastPointer=null;announcement.setAttribute('aria-live',mode==='idle'?'off':'polite');if(mode==='idle')tooltip.hidden=true;}
  function positionTooltip(){
    const p=geometry.points[selected];if(!p||interaction==='idle'||!current()){tooltip.hidden=true;return;}
    const bounds=frame.getBoundingClientRect(),rect=plot.getBoundingClientRect(),panel=frame.closest('#meter-panel')?.getBoundingClientRect(),viewport=window.visualViewport;
    const viewportLeft=viewport?.offsetLeft??0,viewportTop=viewport?.offsetTop??0;
    const viewportRight=viewportLeft+(viewport?.width??document.documentElement.clientWidth),viewportBottom=viewportTop+(viewport?.height??document.documentElement.clientHeight);
    const left=Math.max(bounds.left,viewportLeft,panel?.left??-Infinity),right=Math.min(bounds.right,viewportRight,panel?.right??Infinity);
    const top=Math.max(bounds.top,viewportTop,panel?.top??-Infinity),bottom=Math.min(bounds.bottom,viewportBottom,panel?.bottom??Infinity);
    const x=rect.left+p.x*rect.width/geometry.width,y=rect.top+p.y*rect.height/HEIGHT,pad=4,gap=8;
    if(x<left||x>right||y<top||y>bottom||right-left<=2*pad||bottom-top<=2*pad){tooltip.hidden=true;return;}
    tooltip.style.maxWidth=`${right-left-2*pad}px`;tooltip.hidden=false;
    const box=tooltip.getBoundingClientRect();if(box.height>bottom-top-2*pad){tooltip.hidden=true;return;}
    const clamp=(n,min,max)=>Math.max(min,Math.min(max,n));
    const tx=clamp(x-box.width/2,left+pad,right-pad-box.width),above=y-gap-box.height,below=y+gap;
    const ty=clamp(above>=top+pad?above:below,top+pad,bottom-pad-box.height);
    tooltip.style.left=`${tx-bounds.left}px`;tooltip.style.top=`${ty-bounds.top}px`;
  }
  function select(index,pin=false){
    selected=index;
    if(index<0||index>=geometry.points.length){selectedKey=null;setMode('idle');updateText(announcement,'');return;}
    const p=geometry.points[index];if(pin)selectedKey=key(p.point);
    if(marker){marker.setAttribute('cx',String(p.x));marker.setAttribute('cy',String(p.y));}
    const time=pointTime(p.point),value=pointValue(p.point);updateText(announcement,`${time} · ${value}`);
    if(interaction!=='idle'){updateText(tooltipTime,time);updateText(tooltipValue,value);positionTooltip();}
  }
  function dismiss(){setMode('idle');selectedKey=null;select(visible.length-1);}
  function render(){
    for(const [id,b] of options)b.setAttribute('aria-pressed',String(id===range));
    visible=seriesRange(all,range);geometry=chartGeometry(visible,width,language);const {left,right,top,bottom}=geometry;
    plot.setAttribute('viewBox',`0 0 ${geometry.width} ${HEIGHT}`);plot.setAttribute('tabindex',visible.length?'0':'-1');plot.replaceChildren();marker=null;
    updateText(status,failed?(loaded?t('Graph konnte nicht aktualisiert werden. Zuletzt geladene Messungen.','Graph refresh failed. Showing previously fetched readings.'):t('Messverlauf nicht verfügbar.','Reading trend unavailable.')):!loaded?t('Messverlauf wird geladen.','Loading reading trend.'):visible.length===1?t('Nur eine Messung im Zeitraum.','Only one reading in this range.'):'');
    coverage.title=all.length?t('Gesamter gespeicherter Zeitraum: ','All retained coverage: ')+fullTime.format(all[0].observed_at_ms)+' – '+fullTime.format(all.at(-1).observed_at_ms):'';
    if(!visible.length){
      plot.removeAttribute('aria-description');const message=!loaded?(failed?t('Nicht verfügbar','Unavailable'):t('Wird geladen','Loading')):all.length?t('Keine Messungen im Zeitraum','No readings in this range'):t('Keine gespeicherten Messungen','No retained readings');
      plot.append(svgNode('text',{x:geometry.width/2,y:HEIGHT/2,'text-anchor':'middle',class:'reading-chart-empty'},message));
      updateText(coverage,all.length?t('Gespeichert: ','Retained: ')+fullTime.format(all[0].observed_at_ms)+' – '+fullTime.format(all.at(-1).observed_at_ms):'');select(-1);return;
    }
    plot.append(svgNode('text',{x:4,y:10,class:'reading-chart-axis'},'m³'));
    // The bands and line are built from the same exact adjacent observations.
    // No band extends before/after recorded endpoints; zero-width ties are not gaps.
    const bandPath=bands=>bands.filter(b=>b.to>b.from).map(b=>`M${b.from} ${top}H${b.to}V${bottom}H${b.from}Z`).join(' ');
    const measured=bandPath(geometry.measuredBands),gaps=bandPath(geometry.gapBands);
    if(measured)plot.append(svgNode('path',{d:measured,class:'reading-chart-measured-band','aria-hidden':'true'}));
    if(gaps){
      const patternId='reading-chart-gap-'+meterId,defs=svgNode('defs'),pattern=svgNode('pattern',{id:patternId,width:6,height:6,patternUnits:'userSpaceOnUse',patternTransform:'rotate(45)'});
      pattern.append(svgNode('rect',{width:6,height:6,class:'reading-chart-gap-fill'}),svgNode('line',{x1:0,x2:0,y1:0,y2:6,class:'reading-chart-gap-hatch'}));defs.append(pattern);plot.append(defs,svgNode('path',{d:gaps,class:'reading-chart-gap-band',fill:`url(#${patternId})`,'aria-hidden':'true'}));
    }
    for(const tick of geometry.ticks){plot.append(svgNode('line',{x1:left,x2:right,y1:tick.y,y2:tick.y,class:'reading-chart-grid'}),svgNode('text',{x:left-5,y:tick.y+3,'text-anchor':'end',class:'reading-chart-axis'},tick.label));}
    plot.append(svgNode('line',{x1:left,x2:right,y1:bottom,y2:bottom,class:'reading-chart-axis-line'}));
    if(geometry.line)plot.append(svgNode('path',{d:geometry.line,class:'reading-chart-line'}));
    plot.append(svgNode('path',{d:geometry.dots,class:'reading-chart-dots'}));
    const first=visible[0],last=visible.at(-1),firstDate=new Date(first.observed_at_ms),lastDate=new Date(last.observed_at_ms),oneDay=firstDate.toDateString()===lastDate.toDateString();
    const includeOffset=firstDate.getTimezoneOffset()!==lastDate.getTimezoneOffset(),includeSeconds=last.observed_at_ms-first.observed_at_ms<MINUTE||geometry.timeTicks.some(tick=>tick.time%MINUTE!==0);
    const dateFormat=firstDate.getFullYear()===lastDate.getFullYear()?shortDate:yearDate;
    let labelRight=-Infinity;
    for(const tick of geometry.timeTicks){
      const time=(includeSeconds?secondTime:shortTime).format(tick.time)+(includeOffset?' '+offsetText(tick.time):'');
      const label=svgNode('text',{x:tick.x,y:bottom+13,'text-anchor':'middle',class:'reading-chart-axis reading-chart-time-tick','data-time-ms':tick.time},oneDay?time:dateFormat.format(tick.time));
      if(!oneDay)label.append(svgNode('tspan',{x:tick.x,dy:12},time));
      plot.append(svgNode('line',{x1:tick.x,x2:tick.x,y1:bottom,y2:bottom+4,class:'reading-chart-axis-line'}),label);
      // Actual font metrics avoid edge clipping/overlap under local fonts,
      // translated dates and enlarged text. Keep the regular tick marks.
      const box=label.getBBox(),padding=2,shift=Math.max(padding-box.x,Math.min(0,geometry.width-padding-box.x-box.width));
      if(box.x+shift<labelRight+5){label.remove();continue;}
      if(shift){label.setAttribute('x',String(tick.x+shift));label.querySelector('tspan')?.setAttribute('x',String(tick.x+shift));}
      labelRight=box.x+shift+box.width;
    }
    marker=svgNode('circle',{r:4,class:'reading-chart-selected'});plot.append(marker);
    const count=visible.length===1?t('1 bestätigte Messung','1 confirmed reading'):visible.length+' '+t('bestätigte Messungen','confirmed readings');
    plot.setAttribute('aria-description',t('Grün hinterlegt nahe bestätigte Messungen. Rot markiert längere Lücken relativ zu den sichtbaren Messabständen, nicht zwingend einen Fehler.','Green shades nearby confirmed readings. Red marks longer gaps relative to visible reading intervals, not necessarily a failure.'));
    const extent=fullTime.format(first.observed_at_ms)+(first.observed_at_ms===last.observed_at_ms?'':' – '+fullTime.format(last.observed_at_ms));
    updateText(coverage,count+(all.length!==visible.length?t(' von ',' of ')+all.length+t(' gespeichert',' retained'):'')+' · '+extent);
    const restored=selectedKey===null?-1:visible.findIndex(p=>key(p)===selectedKey);if(restored<0){selectedKey=null;setMode('idle');}select(restored>=0?restored:visible.length-1);
    if(interaction==='pointer'&&lastPointer)pointer(lastPointer,'pointer');
  }
  function pointer(event,mode){
    if(!geometry.points.length)return;const rect=plot.getBoundingClientRect();if(!rect.width||!rect.height)return;
    const sx=rect.width/geometry.width,sy=rect.height/HEIGHT,index=pointNear(geometry,(event.clientX-rect.left)/sx,(event.clientY-rect.top)/sy,sx,sy,mode==='touch'?26:18);
    if(index<0){dismiss();return;}setMode(mode);if(mode==='pointer')lastPointer={clientX:event.clientX,clientY:event.clientY};select(index,true);
  }
  plot.addEventListener('pointermove',event=>{if(event.pointerType!=='touch')pointer(event,'pointer');});
  plot.addEventListener('pointerdown',event=>{if(geometry.points.length){plot.focus({preventScroll:true});pointer(event,event.pointerType==='touch'?'touch':'pointer');}});
  plot.addEventListener('pointerleave',()=>{if(interaction==='pointer')dismiss();});
  plot.addEventListener('pointercancel',()=>{if(interaction==='touch')dismiss();});
  plot.addEventListener('focus',()=>{if(visible.length){setMode('keyboard');select(selected<0?visible.length-1:selected,true);}});
  plot.addEventListener('blur',()=>{if(interaction!=='pointer')dismiss();});
  plot.addEventListener('keydown',event=>{if(!visible.length)return;let next=selected;
    if(event.key==='Escape'){event.preventDefault();dismiss();return;}
    if(event.key==='ArrowLeft')next--;else if(event.key==='ArrowRight')next++;else if(event.key==='Home')next=0;else if(event.key==='End')next=visible.length-1;else return;
    event.preventDefault();setMode('keyboard');select(Math.max(0,Math.min(visible.length-1,next)),true);});
  const outside=event=>{if(interaction==='touch'&&!frame.contains(event.target))dismiss();};
  const reposition=()=>{if(interaction==='pointer')dismiss();else if(interaction!=='idle')positionTooltip();};
  const escape=event=>{if(event.key==='Escape'&&interaction==='pointer')dismiss();};
  document.addEventListener('pointerdown',outside);document.addEventListener('keydown',escape);document.addEventListener('scroll',reposition,true);window.addEventListener('resize',reposition);
  window.visualViewport?.addEventListener('resize',reposition);window.visualViewport?.addEventListener('scroll',reposition);
  const observer=typeof ResizeObserver==='function'?new ResizeObserver(entries=>{if(disposed)return;const next=Math.round(entries[0].contentRect.width);if(next>=240&&Math.abs(width-next)>=1){width=next;render();}}):null;
  observer?.observe(plot);render();
  async function refresh(){
    if(!current())return;if(pending){queued=true;return;}pending=true;const flight=new AbortController();controller=flight;const signal=flight.signal;
    // The app transport also has a timeout, but this chart's own lifecycle
    // must release its gate even if an adapter never settles after abort.
    let timedOut=false,deadline,abort;
    const stopped=new Promise((_,reject)=>{abort=()=>reject(new Error('chart read stopped'));signal.addEventListener('abort',abort,{once:true});deadline=setTimeout(()=>{timedOut=true;flight.abort();},12000);});
    try{
      const response=await Promise.race([request('/api/v1/meters/'+encodeURIComponent(meterId)+'/reading-series','GET',undefined,signal),stopped]);
      if(!current()||signal.aborted)return;all=parseSeries(response,meterId);loaded=true;failed=false;render();
    }catch{if(current()&&(timedOut||!signal.aborted)){failed=true;render();}}
    finally{clearTimeout(deadline);signal.removeEventListener('abort',abort);pending=false;controller=null;if(queued&&current()){queued=false;queueMicrotask(refresh);}}
  }
  return {element,refresh,dispose(){disposed=true;queued=false;controller?.abort();observer?.disconnect();document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape);document.removeEventListener('scroll',reposition,true);window.removeEventListener('resize',reposition);window.visualViewport?.removeEventListener('resize',reposition);window.visualViewport?.removeEventListener('scroll',reposition);}};
}
