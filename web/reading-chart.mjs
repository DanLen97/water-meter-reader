// A read-only diagnostic graph of retained accepted totals; never a calculation
// of consumption or an alternate source of confirmed readings.
const idPattern=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_ML=9223372036854775807n,MAX_POINTS=10000,MAX_TIME=253402300799999;
const WINDOWS={'6h':21600000,'24h':86400000,'7d':604800000};
const HEIGHT=164;
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
function parseMl(value){
  if(typeof value!=='string'||!/^(0|[1-9][0-9]{0,12})(\.[0-9]{0,5}[1-9])?$/.test(value))throw new Error('invalid total');
  const [whole,fraction='']=value.split('.'),ml=BigInt(whole)*1000000n+BigInt(fraction.padEnd(6,'0'));
  if(ml<0n||ml>MAX_ML)throw new Error('total outside exact range');return ml;
}
export function parseSeries(value,meterId){
  if(typeof meterId!=='string'||!idPattern.test(meterId)||!object(value)||value.meter_id!==meterId||Object.keys(value).length!==2||!Array.isArray(value.points)||value.points.length>MAX_POINTS)throw new Error('invalid series');
  let previous=-1;
  return value.points.map(point=>{
    if(!object(point)||Object.keys(point).length!==2||!Number.isSafeInteger(point.observed_at_ms)||point.observed_at_ms<0||point.observed_at_ms>MAX_TIME||point.observed_at_ms<previous)throw new Error('invalid point');
    const ml=parseMl(point.total_m3);previous=point.observed_at_ms;
    return {observed_at_ms:point.observed_at_ms,total_m3:point.total_m3,ml};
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
  if(intervals.length<2)return 3600000;
  intervals.sort((a,b)=>a-b);
  return Math.min(3600000,Math.max(900000,3*intervals[Math.floor((intervals.length-1)/2)]));
}
export function chartGeometry(points,width=360,language='en'){
  width=Math.max(240,Math.round(width)||360);
  const top=20,bottom=HEIGHT-37,right=width-9;
  if(!points.length)return {width,height:HEIGHT,left:36,right,top,bottom,points:[],ticks:[],line:'',dots:'',minMl:null};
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
  const gap=gapLimit(points),segments=[];let segment=[];
  for(let i=0;i<projected.length;i++){
    const p=projected[i],dt=i?p.point.observed_at_ms-projected[i-1].point.observed_at_ms:0;
    if(i&&!(dt>0&&dt<=gap)){if(segment.length>1)segments.push(segment);segment=[];}
    segment.push(p);
  }
  if(segment.length>1)segments.push(segment);
  const line=segments.map(segment=>segment.map((p,i)=>(i?'L':'M')+p.x+' '+p.y).join(' ')).join(' ');
  const dots=projected.map(p=>`M${p.x} ${p.y}h.01`).join(' ');
  return {width,height:HEIGHT,left,right,top,bottom,minMl,maxMl,points:projected,ticks:tickValues.map((v,i)=>({ml:v,label:labels[i],y:decimal(y(v))})),line,dots};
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
const dom=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;};
const svgNode=(tag,attrs={},text)=>{const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,String(v));if(text!==undefined)el.textContent=text;return el;};
const key=p=>`${p.observed_at_ms}:${p.total_m3}`;
export function readingChart({meterId,language='en',request,isCurrent=()=>true}){
  const t=(de,en)=>language==='de'?de:en,locale=language==='de'?'de-AT':'en-GB';
  const element=dom('section','reading-chart');element.setAttribute('aria-label',t('Diagnosegraph bestätigter Messungen','Diagnostic graph of confirmed readings'));
  const header=dom('div','reading-chart-header');header.append(dom('h3',null,t('Messverlauf','Reading trend')));
  const controls=dom('div','reading-chart-ranges');controls.setAttribute('role','group');controls.setAttribute('aria-label',t('Zeitraum','Range'));
  const options=new Map();let range='24h';
  const plot=svgNode('svg',{class:'reading-chart-svg',role:'group',preserveAspectRatio:'none','aria-label':t('Gesamtstand in Kubikmetern. Pfeiltasten wählen eine tatsächlich gespeicherte Messung.','Cumulative total in cubic metres. Arrow keys select an actual retained reading.')});
  const coverage=dom('p','muted small reading-chart-coverage');
  const detail=dom('p','small reading-chart-detail');detail.setAttribute('aria-live','polite');
  const status=dom('p','muted small reading-chart-status');status.setAttribute('role','status');
  for(const [id,label] of [['6h','6 h'],['24h','24 h'],['7d',t('7 Tage','7 d')],['all',t('Alle','All')]]){
    const button=dom('button',null,label);button.type='button';button.setAttribute('aria-pressed',String(id===range));button.addEventListener('click',()=>{if(disposed||id===range)return;range=id;selectedKey=null;render();});options.set(id,button);controls.append(button);
  }
  header.append(controls);element.append(header,plot,coverage,detail,status);
  const fullTime=new Intl.DateTimeFormat(locale,{dateStyle:'medium',timeStyle:'medium'}),shortDate=new Intl.DateTimeFormat(locale,{month:'short',day:'numeric'}),shortTime=new Intl.DateTimeFormat(locale,{hour:'2-digit',minute:'2-digit'});
  let width=360,all=[],visible=[],geometry=chartGeometry([],width,language),selected=-1,selectedKey=null,marker=null;
  let loaded=false,failed=false,pending=false,queued=false,disposed=false,controller=null;
  const current=()=>!disposed&&element.isConnected&&isCurrent();
  const updateText=(el,value)=>{if(el.textContent!==value)el.textContent=value;};
  const pointText=p=>`${fullTime.format(p.observed_at_ms)} · ${formatMl(p.ml,language)} m³`;
  function select(index,pin=false){
    selected=index;
    if(index<0||index>=geometry.points.length){selectedKey=null;updateText(detail,'');return;}
    const p=geometry.points[index];if(pin)selectedKey=key(p.point);
    if(marker){marker.setAttribute('cx',String(p.x));marker.setAttribute('cy',String(p.y));}
    updateText(detail,pointText(p.point));
  }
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
    for(const tick of geometry.ticks){plot.append(svgNode('line',{x1:left,x2:right,y1:tick.y,y2:tick.y,class:'reading-chart-grid'}),svgNode('text',{x:left-5,y:tick.y+3,'text-anchor':'end',class:'reading-chart-axis'},tick.label));}
    plot.append(svgNode('line',{x1:left,x2:right,y1:bottom,y2:bottom,class:'reading-chart-axis-line'}));
    if(geometry.line)plot.append(svgNode('path',{d:geometry.line,class:'reading-chart-line'}));
    plot.append(svgNode('path',{d:geometry.dots,class:'reading-chart-dots'}));
    const first=visible[0],last=visible.at(-1),firstDate=new Date(first.observed_at_ms),lastDate=new Date(last.observed_at_ms),oneDay=firstDate.toDateString()===lastDate.toDateString();
    const xLabel=(point,x,align)=>{
      const el=svgNode('text',{x,y:bottom+13,'text-anchor':align,class:'reading-chart-axis'},oneDay?shortTime.format(point.observed_at_ms):shortDate.format(point.observed_at_ms));
      if(!oneDay)el.append(svgNode('tspan',{x,dy:12},shortTime.format(point.observed_at_ms)));plot.append(el);
    };
    if(first.observed_at_ms===last.observed_at_ms)xLabel(first,(left+right)/2,'middle');else{xLabel(first,left,'start');xLabel(last,right,'end');}
    marker=svgNode('circle',{r:4,class:'reading-chart-selected'});plot.append(marker);
    const count=visible.length===1?t('1 bestätigte Messung','1 confirmed reading'):visible.length+' '+t('bestätigte Messungen','confirmed readings');
    plot.setAttribute('aria-description',t('Linien verbinden nahe Messungen; längere Lücken bleiben offen.','Lines connect nearby readings; longer gaps remain open.'));
    const extent=fullTime.format(first.observed_at_ms)+(first.observed_at_ms===last.observed_at_ms?'':' – '+fullTime.format(last.observed_at_ms));
    updateText(coverage,count+(all.length!==visible.length?t(' von ',' of ')+all.length+t(' gespeichert',' retained'):'')+' · '+extent);
    const restored=selectedKey===null?-1:visible.findIndex(p=>key(p)===selectedKey);if(restored<0)selectedKey=null;select(restored>=0?restored:visible.length-1);
  }
  function pointer(event){
    if(!geometry.points.length)return;const rect=plot.getBoundingClientRect();if(!rect.width||!rect.height)return;
    select(nearestPoint(geometry,(event.clientX-rect.left)*geometry.width/rect.width,(event.clientY-rect.top)*HEIGHT/rect.height),true);
  }
  plot.addEventListener('pointermove',pointer);plot.addEventListener('pointerdown',event=>{if(geometry.points.length){plot.focus({preventScroll:true});pointer(event);}});
  plot.addEventListener('pointerleave',()=>{if(document.activeElement!==plot&&visible.length){selectedKey=null;select(visible.length-1);}});
  plot.addEventListener('keydown',event=>{if(!visible.length)return;let next=selected;
    if(event.key==='ArrowLeft')next--;else if(event.key==='ArrowRight')next++;else if(event.key==='Home')next=0;else if(event.key==='End')next=visible.length-1;else return;
    event.preventDefault();select(Math.max(0,Math.min(visible.length-1,next)),true);});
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
  return {element,refresh,dispose(){disposed=true;queued=false;controller?.abort();observer?.disconnect();}};
}
