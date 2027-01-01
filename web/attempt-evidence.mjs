/* Read-only retained V2 observations; never a model invocation or measurement. */
import {jpegHeaderDimensions} from './calibration-geometry.mjs';
import {V2_OPERATIONAL_POLICY as POLICY,V2_CONTEXT_POLICY as CONTEXT_POLICY,V2_PARTIAL_POLICY as PARTIAL_POLICY,V2_ROLLER_POLICY as ROLLER_POLICY,V2_BOOTSTRAP_POLICY as BOOTSTRAP_POLICY} from './recognition-diagnostic.mjs';

const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HASH=/^[0-9a-f]{64}$/;
const MODEL='own-window-rollover-v2';
const MODEL_SHA='af8c918e52da30baacab581cbf9ddce33ff08ed02e34c9469879127f5c8cb6ef';
const MANIFEST_SHA='54c5160fc161d955096e4ae972bcd32832160bfc3a92ba0708e269f670dda970';
const MAX_METADATA=128*1024,MAX_SHEET=64*1024;
const RAW_GATE=900000,PRESENCE_GATE=750000;
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const integer=(v,min,max)=>Number.isInteger(v)&&v>=min&&v<=max;
const nullable=(v,valid)=>v===null||valid(v);
const hash=v=>typeof v==='string'&&HASH.test(v);
const code=v=>typeof v==='string'&&/^[a-z0-9_]{1,64}$/.test(v);
const seq=v=>typeof v==='string'&&/^[1-9][0-9]{0,18}$/.test(v)&&BigInt(v)<=9223372036854775807n;
const ppm=v=>integer(v,0,1000000);
const regionId=v=>typeof v==='string'&&/^[A-Za-z0-9_-]{1,64}$/.test(v);
const framesReasons={
  complete:['Optische Aufnahme vollständig','Optical frame complete'],
  alignment_failed:['Ausrichtung fehlgeschlagen','Registration failed'],
  incomplete:['Optische Aufnahme unvollständig','Optical frame incomplete'],
  inference_unavailable:['Modellauswertung nicht verfügbar','Model inference unavailable']
};
const digitReasons={
  raw_digit:['Sichtbare Rohziffer erkannt','Visible raw digit observed'],
  context_supported:['Plausibilitätsgestützt (unter normaler Schwelle)','Context-assisted (below normal gate)'],
  low_raw_score:['Rohscore unter der Schwelle','Raw score below threshold'],
  unknown_class:['Unbekannte Klasse erkannt','Unknown class detected'],
  tied_class:['Kein eindeutiger Klassenrang','No unique top class'],
  center_unmatched:['Walzenmitte nicht zugeordnet','Wheel center unmatched'],
  center_offset_invalid:['Walzenmitte außerhalb der gültigen Rasterzelle','Wheel center outside valid grid cell'],
  roller_single_source:['Sicher beobachtet · einzige Quelle für diese Walze','Securely observed · sole source for this roller'],
  center_ambiguous:['Walzenmitte nicht eindeutig','Wheel center ambiguous'],
  window_geometry_invalid:['Fenstergeometrie ungültig','Invalid window geometry'],
  inference_unavailable:['Modellauswertung nicht verfügbar','Model inference unavailable'],
  alignment_failed:['Ausrichtung fehlgeschlagen','Registration failed'],
  observation_unavailable:['Beobachtung nicht verfügbar','Observation unavailable']
};
const alignmentReasons={
  aligned:['Ausrichtung bestanden','Registration passed'],
  weak_static_match:['Statische Merkmale stimmen zu wenig überein','Weak static feature match'],
  possible_glare:['Mögliche Spiegelung','Possible glare'],
  ambiguous_static_match:['Statische Zuordnung mehrdeutig','Ambiguous static match'],
  excessive_motion:['Zu starke Bewegung','Excessive motion'],
  insufficient_overlap:['Überlappung zu gering','Insufficient overlap'],
  region_outside_overlap:['Bereich außerhalb der Überlappung','Region outside overlap'],
  unconfirmed_reference:['Referenz nicht bestätigt','Unconfirmed reference'],
  unsupported_canvas:['Bildabmessungen nicht unterstützt','Unsupported image canvas'],
  invalid_reference:['Referenz ungültig','Invalid reference'],
  invalid_alignment_transform:['Ausrichtungstransform ungültig','Invalid registration transform'],
  context_outside_observation:['Walzenumgebung außerhalb der Aufnahme','Wheel context outside observation'],
  context_outside_reference:['Walzenumgebung außerhalb der Referenz','Wheel context outside reference'],
  window_geometry_invalid:['Fenstergeometrie ungültig','Invalid window geometry']
};

const node=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
const rawPass=d=>d.reason==='raw_digit'&&d.candidate!==null&&d.raw_score_ppm!==null&&d.raw_score_ppm>=RAW_GATE&&d.center_presence_ppm!==null&&d.center_presence_ppm>=PRESENCE_GATE&&d.center_index!==null;
const contextPass=d=>d.reason==='context_supported'&&d.candidate!==null&&d.raw_score_ppm>500000&&d.raw_score_ppm<RAW_GATE&&d.center_presence_ppm>=PRESENCE_GATE&&d.center_index!==null;
const rollerPass=d=>d.reason==='roller_single_source'&&d.candidate!==null&&d.raw_score_ppm>=950000&&d.center_presence_ppm>=PRESENCE_GATE&&d.center_index!==null;
function invalid(){throw new Error('Invalid retained digit evidence');}

/* The identity and bounded structure are checked before any image requests.
   No reconstruction from current configuration, arithmetic or phase evidence. */
export function parseAttemptEvidence(value,{meterId,observationId,calibrationRevision=null,acquisitionRevision=null,expectedPolicy=null,contextRawScore=null,partialProof=null,rollerProof=null,bootstrapProof=null}){
  if(!object(value)||!UUID.test(meterId??'')||!UUID.test(observationId??'')||
     value.meter_id!==meterId||value.observation_id!==observationId||
     value.model_id!==MODEL||![POLICY,CONTEXT_POLICY,PARTIAL_POLICY,ROLLER_POLICY,BOOTSTRAP_POLICY].includes(value.policy_id)||
     (expectedPolicy!==null&&value.policy_id!==expectedPolicy)||(value.policy_id!==POLICY&&expectedPolicy!==value.policy_id)||value.model_sha256!==MODEL_SHA||value.manifest_sha256!==MANIFEST_SHA||
     !hash(value.calibration_revision)||!hash(value.acquisition_revision)||
     (calibrationRevision!==null&&value.calibration_revision!==calibrationRevision)||
     (acquisitionRevision!==null&&value.acquisition_revision!==acquisitionRevision)||
     !Array.isArray(value.frames)||value.frames.length<1||value.frames.length>10)invalid();
  let lastIndex=-1,lastSequence=0n,firstRegions=null;
  const frames=value.frames.map(f=>{
    if(!object(f)||!integer(f.frame_index,0,9)||f.frame_index<=lastIndex||!seq(f.capture_sequence)||
       BigInt(f.capture_sequence)<=lastSequence||!hash(f.capture_digest)||
       typeof f.aligned!=='boolean'||!code(f.alignment_reason)||!Object.hasOwn(framesReasons,f.frame_reason)||
       !nullable(f.center_count,v=>integer(v,0,96))||typeof f.has_sheet!=='boolean'||
       (!f.aligned&&f.has_sheet)||!Array.isArray(f.digits)||f.digits.length!==8)invalid();
    lastIndex=f.frame_index;lastSequence=BigInt(f.capture_sequence);
    const ids=new Set();
    const digits=f.digits.map((d,i)=>{
      if(!object(d)||d.position!==i||!regionId(d.region_id)||ids.has(d.region_id)||!integer(d.exponent,-6,12)||
         (i&&f.digits[i-1].exponent-1!==d.exponent)||!nullable(d.candidate,v=>integer(v,0,9))||
         !nullable(d.raw_score_ppm,ppm)||!nullable(d.center_presence_ppm,ppm)||
         !nullable(d.center_index,v=>integer(v,0,95))||!Object.hasOwn(digitReasons,d.reason)||
         (d.candidate!==null&&d.raw_score_ppm===null)||
         (d.reason==='roller_single_source'&&(value.policy_id!==ROLLER_POLICY||!rollerPass(d)))||
         (d.reason==='center_offset_invalid'&&[d.candidate,d.raw_score_ppm,d.center_presence_ppm,d.center_index].some(v=>v!==null))||
         (d.reason==='context_supported'&&(value.policy_id!==CONTEXT_POLICY||f.frame_reason!=='complete'||!contextPass(d))))invalid();
      ids.add(d.region_id);
      return {position:d.position,region_id:d.region_id,exponent:d.exponent,candidate:d.candidate,raw_score_ppm:d.raw_score_ppm,center_presence_ppm:d.center_presence_ppm,center_index:d.center_index,reason:d.reason};
    });
    const regions=digits.map(d=>[d.region_id,d.exponent]);
    if(firstRegions===null)firstRegions=JSON.stringify(regions);
    else if(JSON.stringify(regions)!==firstRegions)invalid();
    if(!f.aligned&&digits.some(d=>d.candidate!==null||d.raw_score_ppm!==null||d.center_presence_ppm!==null||d.center_index!==null))invalid();
    if(f.frame_reason==='complete'&&(!f.aligned||f.center_count!==8||!digits.every(d=>rawPass(d)||(value.policy_id===CONTEXT_POLICY&&contextPass(d))||(value.policy_id===ROLLER_POLICY&&rollerPass(d)))||new Set(digits.map(d=>d.center_index)).size!==8))invalid();
    return {frame_index:f.frame_index,capture_sequence:f.capture_sequence,capture_digest:f.capture_digest,aligned:f.aligned,alignment_reason:f.alignment_reason,center_count:f.center_count,frame_reason:f.frame_reason,has_sheet:f.has_sheet,digits};
  });
  if(value.policy_id===CONTEXT_POLICY){
    const digits=frames.flatMap(f=>f.digits);
    if(frames.some(f=>f.frame_reason!=='complete')||!digits.some(contextPass)||
      (contextRawScore!==null&&Math.min(...digits.map(d=>d.raw_score_ppm))!==contextRawScore))invalid();
  }
  if(value.policy_id===PARTIAL_POLICY){
    // The retained observation must itself match the exact two-frame proof;
    // the absent last digit stays absent. No reconstruction from its peer.
    const complete=frames.find(f=>f.frame_reason==='complete'),partial=frames.find(f=>f.frame_reason==='incomplete');
    if(frames.length!==2||frames[0].frame_index!==0||frames[1].frame_index!==1||frames[0].capture_digest===frames[1].capture_digest||!complete||!partial||!partial.aligned||partial.center_count!==7)invalid();
    const prefix=partial.digits.slice(0,7),last=partial.digits[7],fullLast=complete.digits[7];
    if(!prefix.every((d,i)=>rawPass(d)&&d.candidate===complete.digits[i].candidate)||new Set(prefix.map(d=>d.center_index)).size!==7||
       last.reason!=='center_unmatched'||last.candidate!==null||last.raw_score_ppm!==null||last.center_presence_ppm!==null||last.center_index!==null||fullLast.raw_score_ppm<950000)invalid();
    const minimum=Math.min(...complete.digits.map(d=>d.raw_score_ppm),...prefix.map(d=>d.raw_score_ppm));
    if(partialProof!==null&&(!object(partialProof)||partialProof.partial_raw_score_ppm!==minimum||partialProof.complete_last_score_ppm!==fullLast.raw_score_ppm||partialProof.complete_capture_index!==complete.frame_index))invalid();
  }
  if(value.policy_id===ROLLER_POLICY){
    if(frames.length!==2||frames[0].frame_index!==0||frames[1].frame_index!==1||frames[0].capture_digest===frames[1].capture_digest||
       BigInt(frames[1].capture_sequence)!==BigInt(frames[0].capture_sequence)+1n)invalid();
    const sources=[],scores=[];
    for(const f of frames){
      if(!f.aligned||![7,8].includes(f.center_count))invalid();
      let missing=0,offset=0,weak=0;const indices=new Set();
      for(const d of f.digits){
        if(rawPass(d)||rollerPass(d)){scores.push(d.raw_score_ppm);indices.add(d.center_index);}
        else if(d.reason==='low_raw_score'&&d.candidate!==null&&integer(d.raw_score_ppm,500001,899999)&&d.center_presence_ppm>=PRESENCE_GATE&&d.center_index!==null){weak++;scores.push(d.raw_score_ppm);indices.add(d.center_index);}
        else if(['center_offset_invalid','center_unmatched'].includes(d.reason)&&[d.candidate,d.raw_score_ppm,d.center_presence_ppm,d.center_index].every(v=>v===null)){if(d.reason==='center_offset_invalid')offset++;else missing++;}
        else invalid();
      }
      if(missing+offset+weak>1||missing!==8-f.center_count||indices.size+offset!==f.center_count||
         (f.frame_reason==='complete')!==(missing+offset+weak===0))invalid();
    }
    const a=frames[0].digits,b=frames[1].digits;
    for(let i=0;i<8;i++){
      if(a[i].candidate!==null&&b[i].candidate!==null&&a[i].candidate!==b[i].candidate)invalid();
      if(rawPass(a[i])&&rawPass(b[i]))sources.push(3);
      else if(rollerPass(a[i])&&!rawPass(b[i])&&!rollerPass(b[i]))sources.push(1);
      else if(rollerPass(b[i])&&!rawPass(a[i])&&!rollerPass(a[i]))sources.push(2);
      else invalid();
    }
    if(sources.filter(v=>v===3).length<6||sources.every(v=>v===3))invalid();
    const index=sources[7]===1?0:1;
    if(rollerProof!==null&&(!object(rollerProof)||rollerProof.roller_raw_score_ppm!==Math.min(...scores)||
       rollerProof.roller_last_score_ppm!==frames[index].digits[7].raw_score_ppm||rollerProof.roller_observation_index!==index||
       JSON.stringify(rollerProof.roller_sources)!==JSON.stringify(sources)))invalid();
  }
  if(value.policy_id===BOOTSTRAP_POLICY){
    if(frames.length!==2||frames[0].frame_index!==0||frames[1].frame_index!==1||
       BigInt(frames[1].capture_sequence)!==BigInt(frames[0].capture_sequence)+1n||
       frames[0].capture_digest===frames[1].capture_digest||frames.some(f=>!f.aligned||f.center_count!==8||new Set(f.digits.map(d=>d.center_index)).size!==8||!f.digits.slice(0,7).every(rawPass)))invalid();
    const [a,b]=frames;
    if(a.digits.some((d,i)=>d.candidate!==b.digits[i].candidate))invalid();
    const tails=frames.map(f=>f.digits[7]);
    if(tails.some(d=>d.candidate===null||d.center_presence_ppm<PRESENCE_GATE||d.center_index===null)||
       tails.filter(d=>d.reason==='low_raw_score'&&integer(d.raw_score_ppm,850000,899999)).length!==1||
       tails.filter(d=>rawPass(d)&&d.raw_score_ppm>=950000).length!==1)invalid();
    const index=tails.findIndex(d=>rawPass(d));
    if(frames[index].frame_reason!=='complete'||frames[1-index].frame_reason!=='incomplete')invalid();
    if(bootstrapProof!==null&&(!object(bootstrapProof)||bootstrapProof.bootstrap_capture_index!==index||
       bootstrapProof.bootstrap_weak_score_ppm!==tails[1-index].raw_score_ppm||bootstrapProof.bootstrap_strong_score_ppm!==tails[index].raw_score_ppm))invalid();
  }
  return {meter_id:meterId,observation_id:observationId,model_id:MODEL,policy_id:value.policy_id,model_sha256:MODEL_SHA,manifest_sha256:MANIFEST_SHA,
          calibration_revision:value.calibration_revision,acquisition_revision:value.acquisition_revision,frames};
}

function apiPath({meterId,observationId},frame=null){
  if(!UUID.test(meterId??'')||!UUID.test(observationId??''))invalid();
  const base='/api/v1/meters/'+encodeURIComponent(meterId)+'/attempts/'+encodeURIComponent(observationId)+'/digit-evidence';
  if(frame===null)return base;
  if(!integer(frame,0,9))invalid();
  return base+'/'+frame+'/sheet';
}
function localUrl(path,resourceUrl){
  const base=new URL('.',import.meta.url),expected=new URL(path.slice(1),base);
  const actual=new URL(resourceUrl(path),location.href);
  if(actual.href!==expected.href||actual.origin!==location.origin||actual.search||actual.hash)invalid();
  return actual.href;
}
async function boundedResponse(url,type,limit,signal,expectedDigest=null){
  const response=await fetch(url,{method:'GET',credentials:'same-origin',cache:'no-store',redirect:'error',
    headers:{Accept:type},signal});
  if(!response.ok||response.headers.get('content-type')?.split(';')[0].trim().toLowerCase()!==type||
     (expectedDigest!==null&&response.headers.get('etag')!==('\"'+expectedDigest+'\"'))){
    await response.body?.cancel().catch(()=>{});throw new Error('Evidence unavailable');
  }
  const length=response.headers.get('content-length');
  if(length!==null&&(!/^\d+$/.test(length)||Number(length)>limit)){
    await response.body?.cancel().catch(()=>{});invalid();
  }
  if(!response.body)invalid();
  const reader=response.body.getReader(),chunks=[];let total=0;
  try{
    while(true){
      const {done,value}=await reader.read();if(done)break;
      total+=value.byteLength;if(total>limit){await reader.cancel().catch(()=>{});invalid();}
      chunks.push(value);
    }
  }finally{reader.releaseLock();}
  const bytes=new Uint8Array(total);let offset=0;
  for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.byteLength;}
  return bytes;
}
export function validatedSheet(bytes){
  if(!(bytes instanceof Uint8Array)||bytes.byteLength>MAX_SHEET)invalid();
  const {width,height}=jpegHeaderDimensions(bytes);
  if(width!==640||height!==96)invalid();
  let binary='';
  for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return 'data:image/jpeg;base64,'+btoa(binary);
}

// Shared strict same-origin, bounded sheet reader for distinct V2 and R3 visual evidence.
export async function fetchValidatedSheet(path,resourceUrl,signal){
  return validatedSheet(await boundedResponse(localUrl(path,resourceUrl),'image/jpeg',MAX_SHEET,signal));
}

export async function fetchValidatedPipeline(path,resourceUrl,expectedDigest,signal){
  if(!HASH.test(expectedDigest))invalid();
  const bytes=await boundedResponse(localUrl(path,resourceUrl),'image/jpeg',256*1024,signal,expectedDigest);
  const {width,height}=jpegHeaderDimensions(bytes);
  if(width!==768||height!==864)invalid();
  let binary='';
  for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return 'data:image/jpeg;base64,'+btoa(binary);
}

export async function showAttemptEvidence({target,meterId,observationId,calibrationRevision=null,acquisitionRevision=null,
  resourceUrl,language='en',expectedPolicy=null,contextRawScore=null,partialProof=null,rollerProof=null,bootstrapProof=null,attemptReason='',attemptReasonLabel='',isCurrent=()=>true,signal}){
  const de=language==='de',t=(a,b)=>de?a:b,translated=(map,key)=>Object.hasOwn(map,key)?map[key][de?0:1]:key;
  const num=new Intl.NumberFormat(de?'de-AT':'en-GB',{maximumFractionDigits:[CONTEXT_POLICY,PARTIAL_POLICY,ROLLER_POLICY,BOOTSTRAP_POLICY].includes(expectedPolicy)?4:2});
  const score=value=>value===null?'—':num.format(value/10000)+' / 100';
  const unavailable=t('Keine gespeicherten Zifferndetails verfügbar.','No retained digit evidence available.');
  const cropUnavailable=t('Ausschnitt nicht verfügbar.','Crop unavailable.');
  const controller=new AbortController(),cancel=()=>controller.abort();
  if(signal?.aborted)return;
  signal?.addEventListener('abort',cancel,{once:true});
  // One bounded lifetime for metadata and all ten possible local sheets.
  const timeout=setTimeout(cancel,15000);
  const active=()=>!controller.signal.aborted&&target.isConnected&&isCurrent();
  const context={meterId,observationId,calibrationRevision,acquisitionRevision,expectedPolicy,contextRawScore,partialProof,rollerProof,bootstrapProof};
  const fetchBytes=(path,type,limit)=>boundedResponse(localUrl(path,resourceUrl),type,limit,controller.signal);
  try{
    const bytes=await fetchBytes(apiPath(context),'application/json',MAX_METADATA);
    const value=parseAttemptEvidence(JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes)),context);
    if(!active())return;
    const root=node('div',undefined,'digit-evidence-content');
    root.append(node('p',t('Modell: ','Model: ')+value.model_id+' · '+t('Richtlinie: ','Policy: ')+value.policy_id,'muted small'));
    if(attemptReasonLabel)root.append(node('p',t('Versuchsgrund: ','Attempt reason: ')+attemptReasonLabel,'digit-evidence-attempt-reason'));
    root.append(node('p',t('Nur tatsächlich gespeicherte Aufnahmen werden gezeigt. Rohscores sind keine kalibrierten Wahrscheinlichkeiten.','Only retained captures are shown. Raw scores are not calibrated accuracy probabilities.'),'muted small'),
      node('p',t('Ausschnitte dienen nur der visuellen Orientierung im ausgerichteten Referenzraum. Das V2-Modell wertet den gesamten Ziffernstreifen aus.','Crops are visual references in aligned reference space only. The V2 model evaluates the whole digit strip.'),'muted small'));
    const disagreements=new Set();
    if(attemptReason==='burst_reading_disagreement')for(let pos=0;pos<8;pos++){
      const values=new Set(value.frames.map(f=>f.digits[pos].candidate).filter(v=>v!==null));
      if(values.size>1)disagreements.add(pos);
    }
    const jobs=[];
    for(const frame of value.frames){
      const section=node('section',undefined,'digit-evidence-frame');
      section.append(node('h3',t('Aufnahme ','Capture ')+(frame.frame_index+1)+' · '+t('Sequenz ','Sequence ')+frame.capture_sequence));
      const complete=frame.frame_reason==='complete',assisted=frame.digits.some(contextPass),partialPolicy=value.policy_id===PARTIAL_POLICY,rollerPolicy=value.policy_id===ROLLER_POLICY,bootstrapPolicy=value.policy_id===BOOTSTRAP_POLICY;
      section.append(bootstrapPolicy&&!complete?node('p',t('Erstmessung: letzte Walze unter Normalschwelle','Initial bootstrap: last wheel below ordinary gate'),'partial-corroboration-marker'):rollerPolicy&&!complete?node('p',t('Teilaufnahme · einzelne Walzen bestätigt','Partial capture · individual rollers corroborated'),'partial-corroboration-marker'):partialPolicy?node('p',complete?t('Vollständige Aufnahme · alle acht Walzen erkannt','Complete capture · all eight rollers observed'):t('Teilaufnahme zur Bestätigung · letzte Walzenmitte fehlt','Partial corroborating capture · last wheel center absent'),complete?'digit-evidence-complete':'partial-corroboration-marker'):assisted?node('p',t('Aufnahme mit Kontextunterstützung vollständig','Frame completed with contextual support'),'context-assisted-marker'):node('p',(complete?'✓ ':'! ')+translated(framesReasons,frame.frame_reason),complete?'digit-evidence-complete':'digit-evidence-failed'));
      section.append(node('p',t('Ausrichtung: ','Registration: ')+translated(alignmentReasons,frame.alignment_reason),'small'));
      if(frame.digits.some(d=>d.reason==='center_offset_invalid')){
        const matched=new Set(frame.digits.filter(d=>d.center_index!==null&&d.center_presence_ppm>=PRESENCE_GATE).map(d=>d.center_index)).size;
        section.append(node('p',t('Detektierte Peaks: ','Detected peaks: ')+(frame.center_count??'\u2014')+' / 8','muted small'),
          node('p',t('G\u00fcltig zugeordnete Walzenmitten: ','Valid matched wheel centers: ')+matched+' / 8 '+(rollerPolicy?t('\u00b7 Walzenbest\u00e4tigung','\u00b7 per-roller corroboration'):t('erforderlich','required')),
            rollerPolicy?'partial-corroboration-marker small':'digit-evidence-failed small'));
      }else section.append(node('p',t('Erkannte Walzenmitten: ','Detected wheel centers: ')+(frame.center_count===null?'\u2014':frame.center_count)+' / 8 '+((partialPolicy||rollerPolicy)&&!complete?t('\u00b7 Teilbest\u00e4tigung','\u00b7 partial corroboration'):t('erforderlich','required')),
          (partialPolicy||rollerPolicy)&&!complete?'partial-corroboration-marker small':frame.center_count!==null&&frame.center_count!==8?'digit-evidence-failed small':'muted small'));
      const duplicate=value.frames.some(other=>other!==frame&&other.capture_digest===frame.capture_digest);
      if(duplicate)section.append(node('p',t('Identische Bildbytes innerhalb der Serie.','Identical image bytes within the burst.'),'digit-evidence-failed small'));
      const grid=node('div',undefined,'digit-evidence-grid'),crops=[];
      for(const d of frame.digits){
        const pass=rawPass(d),assisted=contextPass(d),diff=disagreements.has(d.position),absent=partialPolicy&&!complete&&d.position===7,single=rollerPolicy&&rollerPass(d),localGap=rollerPolicy&&!pass&&!single;
        const card=node('article',undefined,'digit-evidence-card'+((absent||single||localGap)?' digit-evidence-card-assisted':(!pass&&!assisted)||diff?' digit-evidence-card-failed':assisted?' digit-evidence-card-assisted':''));
        const title=node('h4',t('Walze ','Roller ')+(d.position+1));
        const place=node('p','10^'+d.exponent+' m³','muted small');
        const crop=node('div',frame.has_sheet?t('Ausschnitt wird geladen.','Loading crop.'):cropUnavailable,'digit-evidence-crop empty');
        crops.push(crop);
        card.append(title,place,crop,node('p',d.candidate===null?'—':String(d.candidate),'digit-evidence-value'));
        card.append(node('p',t('Rohziffer','Raw digit'),'muted small'),
          node('p',t('Rohscore: ','Raw score: ')+score(d.raw_score_ppm),assisted?'context-assisted-marker small':d.raw_score_ppm!==null&&d.raw_score_ppm<RAW_GATE?'digit-evidence-failed small':'small'),
          node('p',(single||partialPolicy&&complete&&d.position===7)?t('Schwelle ≥ 95 / 100','Gate ≥ 95 / 100'):t('Schwelle ≥ 90 / 100','Gate ≥ 90 / 100'),'muted small'),
          node('p',t('Mitten-Score: ','Center score: ')+score(d.center_presence_ppm),d.center_presence_ppm!==null&&d.center_presence_ppm<PRESENCE_GATE?'digit-evidence-failed small':'small'),
          node('p',t('Schwelle ≥ 75 / 100','Gate ≥ 75 / 100'),'muted small'));
        card.append(single||localGap?node('p',translated(digitReasons,d.reason),'partial-corroboration-marker small'):absent?node('p',t('Walzenmitte fehlt · Ziffer nicht beobachtet','Wheel center absent · digit not observed'),'partial-corroboration-marker small'):node('p',(pass?'✓ ':assisted?'':'! ')+translated(digitReasons,d.reason),assisted?'context-assisted-marker small':pass?'digit-evidence-pass small':'digit-evidence-failed small'));
        if(assisted)card.append(node('p',t('Kontext: Rohscore > 50 / 100 und < 90 / 100','Context: raw score > 50 / 100 and < 90 / 100'),'muted small'));
        if(d.center_presence_ppm!==null&&d.center_presence_ppm<PRESENCE_GATE)card.append(node('p',t('Mitten-Score unter der Schwelle.','Center score below threshold.'),'digit-evidence-failed small'));
        if(d.raw_score_ppm!==null&&d.raw_score_ppm<RAW_GATE&&d.reason!=='low_raw_score'&&!assisted)card.append(node('p',t('Rohscore unter der Schwelle.','Raw score below threshold.'),'digit-evidence-failed small'));
        if(diff)card.append(node('p',t('Rohziffer weicht in der Serie ab.','Raw digit differs across burst.'),'digit-evidence-failed small'));
        grid.append(card);
      }
      section.append(grid);root.append(section);
      if(frame.has_sheet)jobs.push({frame,crops});
    }
    target.replaceChildren(root);
    // Only one sheet is requested at a time; each is fetched once, validated
    // and shown as eight exact fixed-width visual tiles.
    for(const {frame,crops} of jobs){
      if(!active())break;
      try{
        const sheet=validatedSheet(await fetchBytes(apiPath(context,frame.frame_index),'image/jpeg',MAX_SHEET));
        if(!active())break;
        for(let i=0;i<crops.length;i++){
          const tile=crops[i],img=node('img');img.alt=t('Ausgerichteter Ausschnitt für Walze ','Aligned visual crop for roller ')+(i+1);
          img.style.left=(-i*100)+'%';
          img.addEventListener('error',()=>{tile.classList.add('empty');tile.replaceChildren(node('span',cropUnavailable));},{once:true});
          img.src=sheet;tile.classList.remove('empty');tile.replaceChildren(img);
        }
      }catch{if(target.isConnected&&isCurrent()&&!signal?.aborted)for(const tile of crops){tile.classList.add('empty');tile.replaceChildren(node('span',cropUnavailable));}}
    }
    if(target.isConnected&&isCurrent()&&!signal?.aborted)for(const {crops} of jobs)for(const tile of crops)
      if(!tile.querySelector('img')&&tile.textContent!==cropUnavailable)tile.replaceChildren(node('span',cropUnavailable));
  }catch{if(target.isConnected&&isCurrent()&&!signal?.aborted)target.replaceChildren(node('p',unavailable,'muted small'));}
  finally{clearTimeout(timeout);signal?.removeEventListener('abort',cancel);}
}
