/* Local, opt-in learning examples. No measurement mutations or training. */
import {jpegHeaderDimensions} from './calibration-geometry.mjs';
import {reasonText,timestampText} from './reading-history.mjs';

const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HASH=/^[a-f0-9]{64}$/;
const MAX_ROWS=200,MAX_BYTES=64*1024*1024,MAX_JPEG=5*1024*1024,MAX_PREVIEW=1024*1024,MAX_JSON=512*1024,MAX_BURST_ZIP=76*1024*1024+128*1024;
const MAX_ML=9223372036854775807n;
const POLL=10000,MAX_CANDIDATES=5;
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const id=v=>typeof v==='string'&&UUID.test(v);
const integer=(v,max=Number.MAX_SAFE_INTEGER)=>Number.isSafeInteger(v)&&v>=0&&v<=max;
const invalid=()=>{throw new Error('Invalid learning response');};
const isCode=v=>typeof v==='string'&&/^[a-z0-9_]{1,64}$/.test(v);
const statuses=['pending','confirmed','uncertain'];
const attempts=['accepted','rejected','provisional','failed'];
const burstFields=['observation_id','capture_sequence','burst_index','burst_actual_count','burst_expected_count'];
const captureSequence=v=>typeof v==='string'&&/^[1-9][0-9]{0,18}$/.test(v)&&BigInt(v)<=MAX_ML;
function parseBurst(v){
  const present=burstFields.some(k=>Object.hasOwn(v,k));
  if(!present)return {};
  if(!burstFields.every(k=>Object.hasOwn(v,k))||!id(v.observation_id)||!captureSequence(v.capture_sequence)||
     !integer(v.burst_expected_count,10)||v.burst_expected_count<2||!integer(v.burst_actual_count,v.burst_expected_count)||v.burst_actual_count<1||
     !integer(v.burst_index,v.burst_actual_count-1)||BigInt(v.capture_sequence)<=BigInt(v.burst_index)||
     (v.burst_actual_count<v.burst_expected_count&&v.attempt_status!=='failed'))invalid();
  return Object.fromEntries(burstFields.map(k=>[k,v[k]]));
}
function validateBursts(examples){
  const groups=new Map();
  for(const item of examples){
    if(!Object.hasOwn(item,'burst_index'))continue;
    const group=groups.get(item.observation_id),index=item.burst_index,sequence=item.capture_sequence,first=BigInt(sequence)-BigInt(index);
    if(!group){groups.set(item.observation_id,{actual:item.burst_actual_count,expected:item.burst_expected_count,first,status:item.attempt_status,reason:item.attempt_reason,completed:item.attempt_completed_at_ms,indexes:new Set([index]),sequences:new Set([sequence])});continue;}
    if(group.actual!==item.burst_actual_count||group.expected!==item.burst_expected_count||group.first!==first||group.status!==item.attempt_status||group.reason!==item.attempt_reason||group.completed!==item.attempt_completed_at_ms||group.indexes.has(index)||group.sequences.has(sequence))invalid();
    group.indexes.add(index);group.sequences.add(sequence);
  }
}
function ml(v){if(typeof v!=='string'||! /^(0|[1-9][0-9]{0,12})(\.[0-9]{0,5}[1-9])?$/.test(v))return null;
  const [whole,fraction='']=v.split('.'),n=BigInt(whole)*1000000n+BigInt(fraction.padEnd(6,'0'));return n<=MAX_ML?n:null;}
export function canonicalLearningValue(value,resolution){
  if(typeof value!=='string'||! /^\d{1,13}(?:[.,]\d{1,6})?$/.test(value.trim()))return null;
  const [whole,fraction='']=value.trim().replace(',','.').split('.');
  const normalized=String(BigInt(whole))+(fraction.replace(/0+$/,'')?'.'+fraction.replace(/0+$/,''):'');
  const n=ml(normalized),r=ml(resolution);return n!==null&&r!==null&&r>0n&&n%r===0n?normalized:null;
}
const displayMask=v=>typeof v==='string'&&/^[0-9?]{1,13}(?:\.[0-9?]{1,6})?$/.test(v)&&/[0-9]/.test(v);
/* Completing a partial positional display must not silently turn an omitted
   fractional digit into zero or discard an unknown leading roller. Known
   leading zeros may be omitted, but every unknown position is explicit. */
export function partialMaskComplete(value,mask){
  if(!displayMask(mask)||!mask.includes('?')||typeof value!=='string'||! /^\d{1,13}(?:[.,]\d{1,6})?$/.test(value.trim()))return false;
  const [whole,fraction='']=value.trim().replace(',','.').split('.'),[maskWhole,maskFraction='']=mask.split('.');
  const minimumWhole=Math.max(1,maskWhole.replace(/^0+/,'').length);
  return whole.length>=minimumWhole&&fraction.length===maskFraction.length;
}
export function learningPrefill(example){
  if(example.label_m3!=null)return {value:example.label_m3,source:'label'};
  if(example.suggested_raw_m3!=null)return {value:example.suggested_raw_m3,source:'optical'};
  const mask=example.suggested_display??null,previous=example.previous_raw_m3??null;
  if(mask!==null&&!mask.includes('?'))return {value:mask,source:'optical'};
  if(previous===null)return {value:mask,source:mask===null?null:'optical'};
  const [whole,fraction='']=previous.split('.');
  if(mask===null){
    const decimals=(example.resolution_m3.split('.')[1]??'').length;
    return {value:whole+(decimals?'.'+fraction.padEnd(decimals,'0'):''),source:'previous'};
  }
  const [maskWhole,maskFraction='']=mask.split('.');
  if(whole.length>maskWhole.length||fraction.length>maskFraction.length)return {value:mask,source:'optical'};
  const fill=(m,p)=>[...m].map((c,i)=>c==='?'?p[i]:c).join('');
  const value=fill(maskWhole,whole.padStart(maskWhole.length,'0'))+
    (maskFraction?'.'+fill(maskFraction,fraction.padEnd(maskFraction.length,'0')):'');
  return canonicalLearningValue(value,example.resolution_m3)!==null?{value,source:'combined'}:{value:mask,source:'optical'};
}
// Only partial optical evidence supports alternate positional candidates. Without
// ranked OCR scores, these are possible completions, not measured/confident readings.
// More than two unknown rollers are intentionally left for manual reading.
export function learningCandidates(example){
  const mask=example.label_m3==null&&example.suggested_raw_m3==null?example.suggested_display:null;
  if(!displayMask(mask)||!mask.includes('?'))return [];
  const unknown=mask.split('?').length-1,previous=ml(example.previous_raw_m3??null);
  if(unknown>2||unknown>1&&previous===null)return [];
  let completions=[mask];
  for(let i=0;i<unknown;i++)completions=completions.flatMap(value=>Array.from({length:10},(_,digit)=>value.replace('?',String(digit))));
  const matches=completions.map(value=>({value,canonical:canonicalLearningValue(value,example.resolution_m3)})).filter(item=>item.canonical!==null);
  if(previous!==null){
    const distance=item=>{const delta=ml(item.canonical)-previous;return delta<0n?-delta:delta;};
    matches.sort((a,b)=>{const x=distance(a),y=distance(b);return x<y?-1:x>y?1:a.value.localeCompare(b.value);});
  }
  return matches.slice(0,MAX_CANDIDATES).map(item=>item.value);
}
export function parseLearningExample(v){
  if(!object(v)||!id(v.id)||!statuses.includes(v.status)||!integer(v.revision)||!attempts.includes(v.attempt_status)||
     !isCode(v.attempt_reason)||!integer(v.attempt_completed_at_ms,253402300799999)||typeof v.sha256!=='string'||!HASH.test(v.sha256)||
     !integer(v.width,4096)||v.width<1||!integer(v.height,4096)||v.height<1||v.width*v.height>4000000||
     ml(v.resolution_m3)===null||ml(v.resolution_m3)===0n||
     !(v.suggested_raw_m3===null||canonicalLearningValue(v.suggested_raw_m3,v.resolution_m3)===v.suggested_raw_m3)||
     !(v.label_m3===null||canonicalLearningValue(v.label_m3,v.resolution_m3)===v.label_m3)||
     (v.status==='confirmed')!==(v.label_m3!==null)||
     (Object.hasOwn(v,'suggested_display')&&v.suggested_display!==null&&!displayMask(v.suggested_display))||
     (Object.hasOwn(v,'previous_raw_m3')!==Object.hasOwn(v,'previous_reading_at_ms'))||
     (Object.hasOwn(v,'previous_raw_m3')&&
       !(v.previous_raw_m3===null&&v.previous_reading_at_ms===null||
         canonicalLearningValue(v.previous_raw_m3,v.resolution_m3)===v.previous_raw_m3&&v.previous_raw_m3!==null&&
         integer(v.previous_reading_at_ms,v.attempt_completed_at_ms))))invalid();
  const {id:exampleId,status,revision,attempt_status,attempt_reason,attempt_completed_at_ms,sha256,width,height,suggested_raw_m3,label_m3,resolution_m3}=v;
  return {id:exampleId,status,revision,attempt_status,attempt_reason,attempt_completed_at_ms,sha256,width,height,suggested_raw_m3,label_m3,resolution_m3,...(Object.hasOwn(v,'suggested_display')?{suggested_display:v.suggested_display}:{}),
    ...(Object.hasOwn(v,'previous_raw_m3')?{previous_raw_m3:v.previous_raw_m3,previous_reading_at_ms:v.previous_reading_at_ms}:{}),...parseBurst(v)};
}
export function parseLearningStatus(v,meterId,{examples=false}={}){
  if(!id(meterId)||!object(v)||v.meter_id!==meterId||typeof v.enabled!=='boolean'||!integer(v.revision)||!integer(v.pending_count,MAX_ROWS)||!object(v.usage))invalid();
  const u=v.usage;
  if(!integer(u.max_meter_count,MAX_ROWS)||u.max_meter_count<1||!integer(u.meter_count,u.max_meter_count)||!integer(u.max_total_image_bytes,MAX_BYTES)||u.max_total_image_bytes<1||!integer(u.total_image_bytes,u.max_total_image_bytes)||typeof u.full!=='boolean'||v.pending_count>u.meter_count)invalid();
  const result={meter_id:meterId,enabled:v.enabled,revision:v.revision,pending_count:v.pending_count,
    usage:{meter_count:u.meter_count,max_meter_count:u.max_meter_count,total_image_bytes:u.total_image_bytes,max_total_image_bytes:u.max_total_image_bytes,full:u.full}};
  const fields=['schedule_cron','schedule_timezone','schedule_next_local'];
  if(fields.some(k=>Object.hasOwn(v,k))){
    if(!fields.every(k=>Object.hasOwn(v,k))||typeof v.schedule_cron!=='string'||v.schedule_cron.length>128||!/^[-0-9*,/]+(?: [-0-9*,/]+){4}$/.test(v.schedule_cron)||
       typeof v.schedule_timezone!=='string'||v.schedule_timezone.length>64||! /^[A-Za-z0-9_+-]+(?:\/[A-Za-z0-9_+-]+)*$/.test(v.schedule_timezone)||
       !(v.schedule_next_local===null||typeof v.schedule_next_local==='string'&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}[+-]\d{2}:\d{2}$/.test(v.schedule_next_local)&&Number.isFinite(Date.parse(v.schedule_next_local))))invalid();
    Object.assign(result,Object.fromEntries(fields.map(k=>[k,v[k]])));
  }
  if(examples){
    if(!Array.isArray(v.examples)||v.examples.length!==u.meter_count||v.examples.length>MAX_ROWS)invalid();
    result.examples=v.examples.map(parseLearningExample);validateBursts(result.examples);
    if(new Set(result.examples.map(x=>x.id)).size!==result.examples.length||result.examples.filter(x=>x.status==='pending').length!==v.pending_count)invalid();
  }
  return result;
}
const meterPath=meterId=>{if(!id(meterId))invalid();return '/api/v1/meters/'+encodeURIComponent(meterId)+'/learning';};
const examplePath=(meterId,exampleId)=>{if(!id(exampleId))invalid();return meterPath(meterId)+'/examples/'+encodeURIComponent(exampleId);};
function localUrl(path,resourceUrl){
  const expected=new URL(path.slice(1),new URL('.',import.meta.url));
  const actual=new URL(resourceUrl(path),location.href);
  if(actual.href!==expected.href||actual.origin!==location.origin||actual.search||actual.hash)invalid();return actual.href;
}
async function bounded(path,{resourceUrl,method='GET',data,signal,type='application/json',limit=MAX_JSON,timeout=10000,expectedImage=null,previewSource=null}){
  const controller=new AbortController(),cancel=()=>controller.abort();
  if(signal?.aborted)cancel();else signal?.addEventListener('abort',cancel,{once:true});
  const timer=setTimeout(cancel,timeout);
  try{
    const response=await fetch(localUrl(path,resourceUrl),{method,signal:controller.signal,credentials:'same-origin',mode:'same-origin',cache:'no-store',redirect:'error',
      headers:{Accept:type,...(method==='GET'?{}:{'X-WMR-Intent':'same-origin'}),...(data===undefined?{}:{'Content-Type':'application/json'})},...(data===undefined?{}:{body:JSON.stringify(data)})});
    if(!response.ok){await response.body?.cancel().catch(()=>{});const error=new Error('Learning request failed');error.status=response.status;throw error;}
    if(method==='DELETE'){if(response.status===204)return null;await response.body?.cancel().catch(()=>{});invalid();}
    if(response.headers.get('content-type')?.split(';')[0].trim().toLowerCase()!==type){await response.body?.cancel().catch(()=>{});invalid();}
    if(expectedImage&&(response.headers.get('etag')!==String.fromCharCode(34)+expectedImage.sha256+String.fromCharCode(34)||
      response.headers.get('x-wmr-image-width')!==String(expectedImage.width)||response.headers.get('x-wmr-image-height')!==String(expectedImage.height))){await response.body?.cancel().catch(()=>{});invalid();}
    let previewMetadata=null;
    if(previewSource!==null){
      const etag=/^"([a-f0-9]{64})"$/.exec(response.headers.get('etag')??''),widthText=response.headers.get('x-wmr-image-width')??'',heightText=response.headers.get('x-wmr-image-height')??'';
      const width=Number(widthText),height=Number(heightText);
      if(!etag||response.headers.get('x-wmr-source-sha256')!==previewSource||! /^[1-9][0-9]{0,3}$/.test(widthText)||! /^[1-9][0-9]{0,3}$/.test(heightText)||width>1200||height>720){await response.body?.cancel().catch(()=>{});invalid();}
      previewMetadata={sha256:etag[1],width,height};
    }
    const length=response.headers.get('content-length');
    if(length!==null&&(!/^\d+$/.test(length)||Number(length)>limit)){await response.body?.cancel().catch(()=>{});invalid();}
    if(!response.body)invalid();
    const reader=response.body.getReader(),chunks=[];let total=0;
    try{while(true){const {done,value}=await reader.read();if(done)break;total+=value.byteLength;if(total>limit){await reader.cancel().catch(()=>{});invalid();}chunks.push(value);}}
    finally{reader.releaseLock();}
    const bytes=new Uint8Array(total);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.byteLength;}
    if(type==='application/json')return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
    return previewMetadata?{bytes,metadata:previewMetadata}:bytes;
  }finally{clearTimeout(timer);signal?.removeEventListener('abort',cancel);}
}
const el=(tag,text,className)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(className)n.className=className;return n;};
const btn=(label,action,cls)=>{const n=el('button',label,cls);n.type='button';n.addEventListener('click',action);return n;};
const text=(language,de,en)=>language==='de'?de:en;
const statusLabel=(language,s)=>({pending:['Offen','Pending'],confirmed:['Bestätigt','Confirmed'],uncertain:['Unsicher','Uncertain']})[s][language==='de'?0:1];
const formatVolume=(language,v)=>v===null?'—':(language==='de'?v.replace('.',','):v)+' m³';
function useBadge(badge,language,status){
  if(!badge?.isConnected)return;
  badge.textContent=status===null?'—':String(status.pending_count);
  const title=status===null?text(language,'Offene Bilder: nicht verfügbar','Pending images: unavailable'):
    text(language,'Offene Bilder: ','Pending images: ')+status.pending_count;
  badge.title=title;badge.setAttribute('aria-label',title);badge.parentElement?.setAttribute('aria-label',text(language,'Trainingsdaten','Training data')+', '+title);
  badge.dataset.known=String(status!==null);
}
export function learningBadge(language){
  const badge=el('span','—','learning-badge');badge.setAttribute('role','status');badge.setAttribute('aria-live','polite');badge.title=text(language,'Offene Bilder: werden geladen','Pending images: loading');return badge;
}
export function watchLearningBadge({meterId,language,resourceUrl,badge,isCurrent}){
  const controller=new AbortController();let timer=null,loading=false;
  const active=()=>!controller.signal.aborted&&badge.isConnected&&isCurrent();
  const schedule=()=>{clearTimeout(timer);if(active())timer=setTimeout(refresh,POLL);};
  async function refresh(){if(!active()||loading)return;if(document.hidden){schedule();return;}loading=true;
    try{const data=parseLearningStatus(await bounded(meterPath(meterId)+'/status',{resourceUrl,signal:controller.signal}),meterId);if(active())useBadge(badge,language,data);}
    catch{if(active())useBadge(badge,language,null);}finally{loading=false;schedule();}}
  queueMicrotask(refresh);
  return ()=>{controller.abort();clearTimeout(timer);};
}
function bytesText(language,n){const divisor=n>=1048576?1048576:1024;return new Intl.NumberFormat(language==='de'?'de-AT':'en-GB',{maximumFractionDigits:1}).format(n/divisor)+(divisor===1048576?' MiB':' KiB');}
function usageLabel(language,s){const u=s.usage;return text(language,'Bilder dieses Zählers: ','Images for this meter: ')+u.meter_count+' / '+u.max_meter_count+' · '+text(language,'Gesamtspeicher: ','Total storage: ')+bytesText(language,u.total_image_bytes)+' / '+bytesText(language,u.max_total_image_bytes);}
function fullText(language){return text(language,'Speichergrenze erreicht. Neue Trainingsbilder werden nicht gespeichert; Messungen laufen unverändert weiter. Bestehende Bilder bleiben erhalten.','Storage limit reached. New training images are not stored; measurement operation is unchanged. Existing images are retained.');}
function errorText(language,error){return error?.status===409?text(language,'Daten wurden geändert. Lade den gespeicherten Stand neu und prüfe ihn vor einem weiteren Versuch.','Data has changed. Reload and review the stored state before trying again.'):text(language,'Vorgang nicht bestätigt. Lade den gespeicherten Stand neu, bevor du es erneut versuchst.','Action not confirmed. Reload the stored state before trying again.');}
function confirmAction(root,language,title,message,action){
  const dialog=el('dialog',undefined,'meter-dialog learning-confirm');
  const heading=el('h2',title);heading.id='learning-confirm-title';dialog.setAttribute('aria-labelledby',heading.id);
  const footer=el('div',undefined,'form-footer');
  const close=()=>{dialog.close();dialog.remove();};
  footer.append(btn(text(language,'Abbrechen','Cancel'),close),btn(text(language,'Endgültig löschen','Delete permanently'),()=>{close();action();},'danger-button'));
  dialog.append(heading,el('p',message),footer);dialog.addEventListener('cancel',e=>{e.preventDefault();close();});
  root.append(dialog);dialog.showModal();
}
async function originalImage(bytes,example){
  const {width,height}=jpegHeaderDimensions(bytes);
  // SOF dimensions are pre-orientation; VerifiedJpeg reports the upright
  // EXIF-transposed size. Permit only these two candidates, then require
  // the browser's decoded natural dimensions before enabling confirmation.
  if(!((width===example.width&&height===example.height)||(width===example.height&&height===example.width)))invalid();
  if(globalThis.crypto?.subtle){
    const digest=new Uint8Array(await crypto.subtle.digest('SHA-256',bytes));
    if([...digest].map(n=>n.toString(16).padStart(2,'0')).join('')!==example.sha256)invalid();
  }
  return dataImage(bytes);
}

// Standard SHA-256 compression, bounded to the preview byte limit. WebCrypto
// is not exposed on ordinary insecure LAN HTTP; the local fallback verifies
// payload integrity against the response ETag, not transport authentication.
const SHA256_K=new Uint32Array([0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
  0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
  0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
  0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
  0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
  0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
  0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
  0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2]);
const rotr=(x,n)=>(x>>>n)|(x<<(32-n));
const digestHex=bytes=>[...bytes].map(n=>n.toString(16).padStart(2,'0')).join('');
export function previewSha256Fallback(bytes){
  if(!(bytes instanceof Uint8Array)||bytes.length>MAX_PREVIEW)invalid();
  const padded=new Uint8Array(Math.ceil((bytes.length+9)/64)*64);padded.set(bytes);padded[bytes.length]=128;
  const view=new DataView(padded.buffer);view.setUint32(padded.length-4,bytes.length*8);
  const h=new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]),w=new Uint32Array(64);
  for(let offset=0;offset<padded.length;offset+=64){
    for(let i=0;i<16;i++)w[i]=view.getUint32(offset+i*4);
    for(let i=16;i<64;i++){const a=w[i-15],b=w[i-2];w[i]=(w[i-16]+(rotr(a,7)^rotr(a,18)^(a>>>3))+w[i-7]+(rotr(b,17)^rotr(b,19)^(b>>>10)))>>>0;}
    let [a,b,c,d,e,f,g,j]=h;
    for(let i=0;i<64;i++){const t1=(j+(rotr(e,6)^rotr(e,11)^rotr(e,25))+((e&f)^((~e)&g))+SHA256_K[i]+w[i])>>>0;
      const t2=((rotr(a,2)^rotr(a,13)^rotr(a,22))+((a&b)^(a&c)^(b&c)))>>>0;
      j=g;g=f;f=e;e=(d+t1)>>>0;d=c;c=b;b=a;a=(t1+t2)>>>0;}
    [a,b,c,d,e,f,g,j].forEach((value,i)=>h[i]=(h[i]+value)>>>0);
  }
  return [...h].map(n=>n.toString(16).padStart(8,'0')).join('');
}
async function previewImage({bytes,metadata}){
  if(!(bytes instanceof Uint8Array)||bytes.length>MAX_PREVIEW)invalid();
  const {width,height}=jpegHeaderDimensions(bytes);
  if(width!==metadata.width||height!==metadata.height)invalid();
  let hash;
  try{if(globalThis.crypto?.subtle)hash=digestHex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)));}catch{/* local fallback */}
  if((hash??previewSha256Fallback(bytes))!==metadata.sha256)invalid();
  return dataImage(bytes);
}
function dataImage(bytes){
  // Existing ingress CSP permits data images, not arbitrary remote or blob URLs.
  let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return 'data:image/jpeg;base64,'+btoa(binary);
}
function downloadZip(bytes,filename){
  if(bytes.length<22||bytes[0]!==80||bytes[1]!==75||bytes[2]!==3||bytes[3]!==4)invalid();
  // Require a bounded ZIP end-of-central-directory record (including comment).
  let end=-1;for(let i=bytes.length-22;i>=Math.max(0,bytes.length-65557);i--)if(bytes[i]===80&&bytes[i+1]===75&&bytes[i+2]===5&&bytes[i+3]===6&&i+22+bytes[i+20]+bytes[i+21]*256===bytes.length){end=i;break;}
  if(end<0)invalid();
  const url=URL.createObjectURL(new Blob([bytes],{type:'application/zip'})),link=el('a');
  link.href=url;link.download=filename;link.hidden=true;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function learningSettings({meters,language,resourceUrl,isCurrent,onOpenMeter}){
  const t=(a,b)=>text(language,a,b),root=el('div',undefined,'detail learning-settings');
  const head=el('header',undefined,'detail-head');head.append(el('h1',t('Trainingsdaten','Training data')),el('p',t('Pro Zähler · standardmäßig deaktiviert','Per meter · off by default')));
  const content=el('div',undefined,'content'),intro=el('p',t('Wenn aktiv, sammelt der Zähler lokale Originalbilder aus Messversuchen zur manuellen Beschriftung. Das ändert keine Messwerte und trainiert kein Modell auf dem Server. Beim Deaktivieren bleiben Bilder erhalten.','When enabled, the meter collects local original images from measurement attempts for manual labeling. This does not change readings or train a model on the server. Disabling retains saved images.'),'muted');
  const list=el('div',undefined,'learning-settings-list');content.append(intro,list);root.append(head,content);
  const controller=new AbortController(),active=()=>!controller.signal.aborted&&root.isConnected&&isCurrent();
  if(!meters.length)list.append(el('p',t('Keine Zähler vorhanden.','No meters available.'),'muted'));
  let timer=null,loading=false;
  const rows=meters.map(meter=>{
    const row=el('section',undefined,'learning-setting-row'),name=el('h2',meter.name),summary=el('p',t('Wird geladen…','Loading…'),'muted small'),notice=el('p',undefined,'learning-action-status small');notice.setAttribute('role','status');
    const toggle=el('input');toggle.type='checkbox';toggle.disabled=true;
    const label=el('label',undefined,'learning-toggle');label.append(toggle,el('span',t('Trainingsdaten erfassen','Training data collection enabled')));toggle.setAttribute('aria-label',t('Trainingsdaten erfassen: ','Training data collection enabled: ')+meter.name);
    const open=btn(t('Trainingsbilder ansehen','View training images'),()=>onOpenMeter(meter.id),'quiet');
    const schedule=el('div',undefined,'learning-schedule');
    const cron=el('input');cron.type='text';cron.maxLength=128;cron.autocomplete='off';cron.spellcheck=false;cron.disabled=true;
    cron.setAttribute('aria-label',t('Cron-Zeitplan: ','Cron schedule: ')+meter.name);
    const cronLabel=el('label');cronLabel.append(el('span',t('Cron-Zeitplan (5 Felder)','Cron schedule (5 fields)')),cron);
    const zone=el('input');zone.type='text';zone.maxLength=64;zone.autocomplete='off';zone.spellcheck=false;zone.disabled=true;
    zone.setAttribute('aria-label',t('Zeitzone: ','Timezone: ')+meter.name);
    const zoneLabel=el('label');zoneLabel.append(el('span',t('Zeitzone','Timezone')),zone);
    let status=null,busy=false,epoch=0,dirty=false;
    const nextNote=el('p',undefined,'muted small');
    const help=el('p',t('Minute Stunde Tag Monat Wochentag (0/7 = Sonntag). Beispiel: */30 4-21 * * * = alle 30 Minuten von 04:00 bis vor 22:00. Je Termin wird höchstens eine Aufnahmegruppe aus laufenden Messungen gespeichert, maximal 30 Minuten nach dem Termin. Keine zusätzlichen Aufnahmen; gleiche Bilder bleiben gefiltert.','Minute hour day month weekday (0/7 = Sunday). Example: */30 4-21 * * * = every 30 minutes from 04:00 until 22:00. At most one capture group from regular measurements is saved per occurrence, up to 30 minutes after it. No extra captures; duplicates remain filtered.'),'muted small');
    const exampleZone=Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC';
    const zoneHelp=el('p',t('local = Server-Zeitzone, oder gültige IANA-Zeitzone wie ','local = server timezone, or a valid IANA timezone like ')+exampleZone+'.','muted small');
    const save=btn(t('Zeitplan speichern','Save schedule'),()=>persist(status?.enabled,true),'primary');save.disabled=true;
    const revert=btn(t('Änderungen verwerfen','Discard changes'),()=>{dirty=false;paint();},'quiet');revert.disabled=true;
    const actions=el('div',undefined,'learning-schedule-actions');actions.append(save,revert);
    schedule.append(cronLabel,zoneLabel,help,zoneHelp,nextNote,actions);
    row.append(name,label,schedule,summary,notice,open);list.append(row);
    const paint=()=>{
      if(!status){toggle.disabled=true;cron.disabled=true;zone.disabled=true;save.disabled=true;revert.disabled=true;summary.textContent=t('Status nicht verfügbar.','Status unavailable.');return;}
      toggle.checked=status.enabled;toggle.disabled=busy||dirty;
      if(!dirty){cron.value=status.schedule_cron??'*/30 4-21 * * *';zone.value=status.schedule_timezone??'local';}
      cron.disabled=busy;zone.disabled=busy;save.disabled=busy||!dirty;revert.disabled=busy||!dirty;
      nextNote.textContent=dirty?t('Speichere, um den nächsten Cron-Termin anzuzeigen.','Save to display the next cron occurrence.'):
        status.schedule_next_local?t('Nächster Cron-Termin: ','Next cron occurrence: ')+status.schedule_next_local.replace('T',' ')+
          (status.enabled?'':' · '+t('Erfassung deaktiviert','Collection disabled')):
          t('Kein nächster Cron-Termin verfügbar.','No next cron occurrence available.');
      summary.textContent=usageLabel(language,status)+(status.usage.full?' · '+t('Grenze erreicht','Limit reached'):'');
    };
    const edit=()=>{if(!status||busy)return;dirty=cron.value!==(status.schedule_cron??'*/30 4-21 * * *')||zone.value!==(status.schedule_timezone??'local');++epoch;paint();};
    cron.addEventListener('input',edit);zone.addEventListener('input',edit);
    const refresh=async()=>{if(busy||dirty||!active())return;const turn=epoch;try{const next=parseLearningStatus(await bounded(meterPath(meter.id)+'/status',{resourceUrl,signal:controller.signal}),meter.id);if(active()&&!busy&&!dirty&&turn===epoch){status=next;paint();}}
      catch{if(active()&&!busy&&!dirty&&turn===epoch){status=null;paint();}}};
    async function persist(desired,includeSchedule){
      if(!active()||busy||!status||(includeSchedule&&!dirty))return;
      const previous=status,requestedCron=cron.value.trim().replace(/ +/g,' '),requestedZone=zone.value.trim();
      if(includeSchedule&&(!/^[-0-9*,/]+(?: [-0-9*,/]+){4}$/.test(requestedCron)||! /^[A-Za-z0-9_+-]+(?:\/[A-Za-z0-9_+-]+)*$/.test(requestedZone))){notice.textContent=t('Ungültiger Cron-Zeitplan oder Zeitzone.','Invalid cron schedule or timezone.');return;}
      ++epoch;busy=true;paint();toggle.checked=desired;notice.textContent=t('Wird gespeichert…','Saving…');
      const data={expected_revision:previous.revision,enabled:desired,...(includeSchedule?{schedule_cron:requestedCron,schedule_timezone:requestedZone}:{})};
      try{const next=parseLearningStatus(await bounded(meterPath(meter.id),{resourceUrl,method:'PATCH',data,signal:controller.signal}),meter.id);
        if(next.enabled!==desired||next.revision<previous.revision||(!includeSchedule&&next.revision<=previous.revision)||
          (includeSchedule&&(next.schedule_cron!==requestedCron||next.schedule_timezone!==requestedZone)))invalid();
        if(active()){status=next;dirty=false;notice.textContent=t('Gespeichert.','Saved.');}}
      catch(error){if(active()){
        if(includeSchedule&&error?.status===422)notice.textContent=t('Ungültiger Cron-Zeitplan oder Zeitzone. Prüfe Zahlenbereiche und Zeitzonenname.','Invalid cron schedule or timezone. Check numeric ranges and timezone name.');
        else{status=null;dirty=false;toggle.checked=previous.enabled;notice.textContent=errorText(language,error);}
      }}finally{busy=false;if(active()){paint();if(!status)await refresh();}}
    }
    toggle.addEventListener('change',()=>persist(toggle.checked,false));
    return {refresh};
  });
  async function refresh(){if(!active()||loading)return;loading=true;
    try{if(!document.hidden){for(const row of rows){if(!active())break;await row.refresh();}}}finally{loading=false;if(active())timer=setTimeout(refresh,POLL);}}
  root.disposeLearning=()=>{controller.abort();clearTimeout(timer);};
  queueMicrotask(refresh);return root;
}
export function learningPanel({meterId,language,resourceUrl,isCurrent,onSettings,badge}){
  const t=(a,b)=>text(language,a,b),root=el('div',undefined,'content learning-panel');
  const controller=new AbortController();let timer=null,loading=false,busy=false,status=null,filter='pending',selected=null,editor=null,imageController=null,blocked=false,mutationEpoch=0,advanceAfterConfirm=false;
  const active=()=>root.isConnected&&isCurrent()&&!controller.signal.aborted;
  const heading=el('div',undefined,'learning-heading');heading.append(el('h2',t('Trainingsbilder','Training images')));
  const refresh=btn(t('Aktualisieren','Refresh'),()=>load());heading.append(refresh);
  const info=el('p',undefined,'muted small'),cap=el('p',undefined,'learning-cap notice');cap.hidden=true;
  const stateLine=el('p',t('Trainingsbilder werden geladen…','Loading training images…'),'muted small');stateLine.setAttribute('role','status');
  const actionStatus=el('p',undefined,'learning-action-status small');actionStatus.setAttribute('role','status');
  const controls=el('div',undefined,'learning-controls'),select=el('select');select.setAttribute('aria-label',t('Trainingsbilder filtern','Filter training images'));
  const filters=Object.entries({pending:t('Offen','Pending'),confirmed:t('Bestätigt','Confirmed'),uncertain:t('Unsicher','Uncertain'),all:t('Alle','All')});
  for(const [key,label] of filters){const o=el('option',label);o.value=key;select.append(o);}select.value=filter;
  const burstExportButton=btn(t('Aufnahmen herunterladen (ZIP)','Download captures (ZIP)'),exportBursts,'primary');
  const burstExportNote=el('p',undefined,'muted small');burstExportNote.hidden=true;
  const bulkButton=btn(t('Alle Fotos löschen','Delete all photos'),()=>bulkDelete(),'danger-button');
  controls.append(select,burstExportButton);const list=el('div',undefined,'learning-example-list'),detail=el('div',undefined,'learning-editor'),examplesArea=el('div',undefined,'learning-examples-area');examplesArea.append(list,detail);
  const lower=el('div',undefined,'learning-storage-actions');lower.append(bulkButton);
  root.append(heading,el('p',t('Manuelle Bildbeschriftung · nur lokal gespeichert, kein Training auf diesem Server und keine Änderung von Messwerten.','Manual image labeling · stored locally only, no training on this server and no change to readings.'),'muted small'),info,cap,stateLine,actionStatus,controls,burstExportNote,examplesArea,lower);
  function closeEditor(){imageController?.abort();imageController=null;editor=null;selected=null;examplesArea.classList.remove('has-selection');detail.removeAttribute('aria-busy');detail.replaceChildren();}
  function showState(){
    refresh.disabled=loading||busy;
    if(!status){info.textContent='';controls.hidden=true;lower.hidden=true;cap.hidden=true;burstExportButton.disabled=true;burstExportNote.hidden=true;bulkButton.disabled=true;select.disabled=true;return;}
    controls.hidden=false;lower.hidden=false;info.replaceChildren(el('span',usageLabel(language,status)));
    if(status.enabled)info.append(el('span',t(' · Trainingsdatenerfassung aktiv',' · Training data collection enabled')));
    if(!status.enabled){info.append(el('span',t(' · Trainingsdatenerfassung deaktiviert. Gespeicherte Bilder bleiben verfügbar. ',' · Training data collection disabled. Saved images remain available. ')));
      info.append(btn(t('In Einstellungen aktivieren','Enable in Settings'),onSettings,'quiet learning-settings-link'));}
    cap.hidden=!status.usage.full;cap.textContent=status.usage.full?fullText(language):'';
    const grouped=status.examples.some(x=>Object.hasOwn(x,'burst_index'));
    burstExportNote.hidden=false;
    burstExportNote.textContent=grouped?t('ZIP enthält alle erhaltenen Aufnahmegruppen mit Status und Beschriftung, auch offene und unsichere Bilder. Alte Einzelbilder ohne Aufnahmegruppe sind nicht enthalten.','ZIP includes all retained capture groups, including pending and uncertain images, with status and labels. Older individual photos without a group are not included.'):
      t('Keine exportierbaren Aufnahmegruppen vorhanden. Alte Einzelbilder ohne Aufnahmegruppe sind nicht enthalten.','No capture groups available to export. Older individual photos without a group are not included.');
    burstExportButton.disabled=busy||!grouped||blocked||advanceAfterConfirm;
    bulkButton.disabled=busy||!status.examples.length||blocked||advanceAfterConfirm;select.disabled=busy||advanceAfterConfirm;
    refresh.disabled=loading||busy;
  }
  function burstText(example){
    if(!Object.hasOwn(example,'burst_index'))return null;
    const label=t('Aufnahme ','Capture ')+(example.burst_index+1)+'/'+example.burst_actual_count;
    return example.burst_actual_count<example.burst_expected_count?label+' · '+example.burst_actual_count+'/'+example.burst_expected_count+t(' aufgenommen (unvollständig)',' captured (incomplete)'):label;
  }
  function paintList(){
    if(!status){list.replaceChildren();return;}
    const filtered=status.examples.filter(x=>filter==='all'||x.status===filter);
    const rows=filtered.map(example=>{
      const row=btn('',()=>{openExample(example);if(detail.childElementCount)detail.scrollIntoView({block:'nearest',behavior:'auto'});},'learning-example-row');row.setAttribute('aria-pressed',String(selected===example.id));row.disabled=busy||advanceAfterConfirm;
      const label=el('span',statusLabel(language,example.status),'learning-example-state is-'+example.status);
      const time=el('time',timestampText(example.attempt_completed_at_ms,language));
      const suggestion=example.suggested_raw_m3??example.suggested_display??null;
      const value=example.status==='confirmed'?formatVolume(language,example.label_m3):suggestion===null?'—':t('Vorschlag: ','Suggestion: ')+formatVolume(language,suggestion);
      row.append(label,time);const burst=burstText(example);if(burst!==null)row.append(el('span',burst,'learning-example-burst muted small'));row.append(el('span',value,'learning-example-value'));return row;
    });
    list.replaceChildren(...(rows.length?rows:[el('p',status.examples.length?t('Keine Bilder in diesem Filter.','No images in this filter.'):status.enabled?t('Noch keine Trainingsbilder gespeichert. Neue Bilder erscheinen nach einem Messversuch.','No training images yet. New images appear after measurement attempts.'):t('Noch keine Trainingsbilder. Aktiviere die Trainingsdaten in den Einstellungen, um neue Bilder zu sammeln.','No training images yet. Enable Training data in Settings to collect new images.'),'muted small')]));
  }
  select.addEventListener('change',()=>{advanceAfterConfirm=false;filter=select.value;paintList();if(selected&&!status?.examples.some(e=>e.id===selected&&(filter==='all'||e.status===filter)))closeEditor();});
  function resetEditorMessage(){
    if(!editor)return;editor.notice.textContent='';editor.notice.className='learning-action-status small';
  }
  function setEditorBusy(){
    if(!editor)return;const lock=busy||blocked||editor.stale||advanceAfterConfirm;
    const incomplete=editor.input.value.includes('?')||(editor.partialMask!==null&&!partialMaskComplete(editor.input.value,editor.partialMask));
    editor.input.disabled=lock;editor.confirm.disabled=lock||!editor.imageReady||incomplete;
    editor.unknownWarning.hidden=!incomplete;editor.uncertain.disabled=lock;editor.remove.disabled=lock;editor.preview.disabled=busy||advanceAfterConfirm;editor.original.disabled=busy||advanceAfterConfirm;
    if(editor.candidateGroup){
      editor.candidateGroup.dataset.ready=String(editor.imageReady);
      editor.candidateGroup.setAttribute('aria-hidden',String(!editor.imageReady));
      for(const choice of editor.candidateButtons)choice.disabled=lock||!editor.imageReady;
    }
  }
  function openExample(example,force=false){
    if(!active()||busy||!status?.examples.some(x=>x.id===example.id&&x.revision===example.revision))return;
    if(selected===example.id&&editor&&!editor.stale&&!force)return;
    advanceAfterConfirm=false;imageController?.abort();imageController=null;editor=null;selected=example.id;examplesArea.classList.add('has-selection');paintList();
    const title=el('h3',t('Trainingsbild prüfen','Review training image')),meta=el('p',statusLabel(language,example.status)+' · '+timestampText(example.attempt_completed_at_ms,language),'muted small');
    const reason=el('p',t('Messversuch: ','Measurement attempt: ')+reasonText(example.attempt_reason,language),'muted small');
    const imageBox=el('div',undefined,'learning-image'),imageNote=el('p',undefined,'learning-image-note muted small');imageNote.setAttribute('role','status');
    const zoom=btn(t('Vergrößern','Zoom in'),()=>{const enlarged=imageBox.classList.toggle('zoomed');zoom.textContent=enlarged?t('Einpassen','Fit image'):t('Vergrößern','Zoom in');zoom.setAttribute('aria-pressed',String(enlarged));},'quiet');zoom.disabled=true;zoom.setAttribute('aria-pressed','false');
    const preview=btn(t('Ausschnitt','Preview'),()=>loadImage('preview')),original=btn(t('Original','Original'),()=>loadImage('original'));
    const imageHead=el('div',undefined,'learning-image-head'),modes=el('div',undefined,'learning-image-modes');
    modes.setAttribute('role','group');modes.setAttribute('aria-label',t('Bildansicht','Image view'));modes.append(preview,original);imageHead.append(modes,zoom);
    const form=el('div',undefined,'learning-label-form');
    if(example.suggested_raw_m3!==null)form.append(el('p',t('Optischer Vorschlag (nicht bestätigt): ','Optical suggestion (unconfirmed): ')+formatVolume(language,example.suggested_raw_m3),'muted small'));
    else if(example.suggested_display!=null)form.append(el('p',t('Optische Anzeige (nicht bestätigt): ','Optical display (unconfirmed): ')+formatVolume(language,example.suggested_display),'muted small'));
    const label=el('label',t('Abgelesener Rohstand (m³)','Observed raw display (m³)'));label.htmlFor='learning-label-value';
    const input=el('input');input.id=label.htmlFor;input.type='text';input.inputMode='decimal';input.maxLength=21;input.autocomplete='off';
    const prefill=learningPrefill(example),initial=prefill.value;
    if(prefill.source==='previous'||prefill.source==='combined'){
      const message=prefill.source==='combined'?t('Fehlende Ziffern aus der letzten gültigen Messung ergänzt. Bitte am Bild prüfen.',
        'Missing digits filled from the previous accepted reading. Verify against the image.'):
        t('Vorbefüllt aus letzter gültiger Messung. Kein OCR-Ergebnis. Bitte am Bild prüfen.',
          'Prefilled from the previous accepted reading. Not an OCR result. Verify against the image.');
      form.append(el('p',message,'learning-unknown small'));
    }
    const partialMask=example.label_m3===null&&example.suggested_raw_m3===null&&example.suggested_display?.includes('?')?example.suggested_display:null;
    input.value=initial===null?'':language==='de'?initial.replace('.',','):initial;
    const resolution=el('p',t('Auflösung: ','Resolution: ')+formatVolume(language,example.resolution_m3),'muted small');
    const unknownWarning=el('p',t('Unbekannte Ziffern (?) am Bild ablesen und ersetzen. Alle Stellen beibehalten, auch Nullen.','Read and replace unknown digits (?) from the image. Keep every position, including zeros.'),'learning-unknown small');unknownWarning.setAttribute('role','status');unknownWarning.hidden=true;
    const notice=el('p',undefined,'learning-action-status small');notice.setAttribute('role','status');
    const buttons=el('div',undefined,'learning-label-actions');
    const confirm=btn(example.status==='confirmed'?t('Beschriftung speichern','Save label'):t('Wert bestätigen','Confirm value'),()=>saveLabel('confirmed'),'primary');
    const uncertain=btn(t('Als unsicher markieren','Mark uncertain'),()=>saveLabel('uncertain'),'quiet');
    const remove=btn(t('Bild löschen','Delete image'),()=>confirmAction(root,language,t('Trainingsbild löschen?','Delete training image?'),t('Dieses Bild und seine Beschriftung werden endgültig gelöscht. Messwertverlauf und Einstellungen bleiben unverändert.','This image and label will be permanently deleted. Reading history and settings are unchanged.'),()=>deleteExample(example)),'danger-button');
    const valueEntry=el('div',undefined,'learning-value-entry');valueEntry.append(input,confirm);
    buttons.append(uncertain,remove);form.append(label,valueEntry,resolution,unknownWarning,notice,buttons);
    const values=learningCandidates(example),candidateButtons=[];
    let candidateGroup=null;
    if(values.length){
      candidateGroup=el('section',undefined,'learning-candidates');candidateGroup.dataset.ready='false';
      const head=el('h4',t('Mögliche Werte direkt bestätigen','Confirm a possible value'));const help=el('p',example.previous_raw_m3!=null?
        t('Unbestätigte Ergänzungen, nach Nähe zur letzten gültigen Messung geordnet. Klick bestätigt den Wert.','Unconfirmed completions, ordered by proximity to the previous accepted reading. Clicking confirms the value.'):
        t('Begrenzte Auswahl unbestätigter Ergänzungen, keine Rangfolge. Klick bestätigt den Wert.','Limited selection of unconfirmed completions, not ranked. Clicking confirms the value.'),'muted small');
      const choices=el('div',undefined,'learning-candidate-buttons');
      for(const value of values){
        const localized=language==='de'?value.replace('.',','):value;
        const choice=btn(localized+' m³',()=>{
          if(!active()||editor?.example!==example||editor.stale||!editor.imageReady||busy||blocked||advanceAfterConfirm)return;
          editor.input.value=localized;saveLabel('confirmed');
        },'learning-candidate');choice.setAttribute('aria-label',t('Wert '+localized+' bestätigen','Confirm '+localized));choice.disabled=true;candidateButtons.push(choice);choices.append(choice);
      }
      candidateGroup.append(head,help,choices);
    }
    const burst=burstText(example);
    detail.replaceChildren(title,meta,reason,...(burst!==null?[el('p',burst,'learning-detail-burst muted small')]:[]),form,imageHead,imageNote,imageBox,...(candidateGroup?[candidateGroup]:[]));
    detail.removeAttribute('aria-busy');
    editor={example,input,notice,confirm,uncertain,remove,unknownWarning,partialMask,preview,original,candidateGroup,candidateButtons,imageBox,stale:false,dirty:false,imageReady:false};
    input.addEventListener('input',()=>{if(editor?.example.id===example.id){editor.dirty=true;resetEditorMessage();setEditorBusy();}});
    async function loadImage(kind,fallback=false){
      if(!active()||busy||editor?.example.id!==example.id)return;
      imageController?.abort();const imageSession=new AbortController();imageController=imageSession;
      const live=()=>active()&&!imageSession.signal.aborted&&imageController===imageSession&&selected===example.id&&editor?.example.id===example.id;
      const isPreview=kind==='preview';editor.imageReady=false;setEditorBusy();
      preview.setAttribute('aria-pressed',String(isPreview));original.setAttribute('aria-pressed',String(!isPreview));
      imageBox.classList.remove('zoomed');zoom.textContent=t('Vergrößern','Zoom in');zoom.setAttribute('aria-pressed','false');zoom.disabled=true;
      imageNote.textContent=fallback?t('Ausschnitt nicht verfügbar. Original wird geladen.','Preview unavailable. Loading original.'):'';
      imageBox.setAttribute('aria-busy','true');imageBox.replaceChildren(el('p',isPreview?t('Ausschnitt wird geladen…','Loading preview…'):t('Originalbild wird geladen…','Loading original image…'),'muted small'));
      function rejectImage(){
        if(!live())return;
        if(isPreview){loadImage('original',true);return;}
        editor.imageReady=false;setEditorBusy();zoom.disabled=true;
        if(fallback)imageNote.textContent=t('Ausschnitt nicht verfügbar.','Preview unavailable.');
        imageBox.setAttribute('aria-busy','false');imageBox.replaceChildren(el('p',t('Originalbild nicht verfügbar.','Original image unavailable.'),'muted'));
      }
      try{
        let src,metadata;
        if(isPreview){const data=await bounded(examplePath(meterId,example.id)+'/preview',{resourceUrl,signal:imageSession.signal,type:'image/jpeg',limit:MAX_PREVIEW,timeout:15000,previewSource:example.sha256});
          metadata=data.metadata;src=await previewImage(data);
        }else{const data=await bounded(examplePath(meterId,example.id)+'/image',{resourceUrl,signal:imageSession.signal,type:'image/jpeg',limit:MAX_JPEG,timeout:15000,expectedImage:example});
          metadata=example;src=await originalImage(data,example);}
        if(!live())return;
        const image=el('img');image.alt=isPreview?t('Ausschnitt des gespeicherten Zählerbilds','Cropped retained meter image'):t('Gespeichertes Originalbild des Zählers','Retained original meter image');
        image.addEventListener('load',()=>{if(live()){
          if(image.naturalWidth!==metadata.width||image.naturalHeight!==metadata.height){rejectImage();return;}
          imageBox.replaceChildren(image);if(!image.isConnected)return;editor.imageReady=true;imageBox.setAttribute('aria-busy','false');zoom.disabled=false;setEditorBusy();if(fallback)imageNote.textContent=t('Ausschnitt nicht verfügbar. Original wird angezeigt.','Preview unavailable. Showing original.');
        }},{once:true});image.addEventListener('error',rejectImage,{once:true});
        image.src=src;
      }catch{rejectImage();}
    }
    setEditorBusy();loadImage('preview');
  }
  async function load(){
    if(!active()||loading||busy)return;const turn=mutationEpoch;loading=true;refresh.disabled=true;clearTimeout(timer);timer=null;
    try{const next=parseLearningStatus(await bounded(meterPath(meterId),{resourceUrl,signal:controller.signal}),meterId,{examples:true});if(!active()||busy||turn!==mutationEpoch)return;
      const changed=!status||JSON.stringify(next)!==JSON.stringify(status);status=next;blocked=false;useBadge(badge,language,status);stateLine.textContent='';
      if(changed){
        if(editor&&!advanceAfterConfirm){const item=status.examples.find(x=>x.id===selected);
          if(!item){closeEditor();}
          else if(JSON.stringify(item)!==JSON.stringify(editor.example)){
            if(editor.dirty){editor.stale=true;editor.notice.textContent=t('Beschriftung wurde geändert. Öffne das Bild erneut, um den gespeicherten Stand zu prüfen.','The label changed. Reopen this image to review the stored state.');}
            else openExampleAfterRefresh(item);
          }}
        paintList();
      }
      if(advanceAfterConfirm){
        advanceAfterConfirm=false;
        const nextPending=status.examples.find(x=>x.status==='pending');
        if(nextPending){
          if(filter!=='pending'&&filter!=='all'){filter='pending';select.value=filter;}
          openExample(nextPending);
        }else closeEditor();
      }
    }catch{if(active()&&!busy&&turn===mutationEpoch){blocked=true;useBadge(badge,language,null);stateLine.textContent=t('Trainingsbilder konnten nicht aktualisiert werden. Gespeicherter Stand nicht bestätigt.','Training images could not be refreshed. Stored state not confirmed.');}}
    finally{loading=false;if(active()){showState();setEditorBusy();if(turn!==mutationEpoch&&!busy)queueMicrotask(load);else schedule();}}
  }
  function openExampleAfterRefresh(item){openExample(item,true);}
  function schedule(){clearTimeout(timer);if(active())timer=setTimeout(()=>{if(document.hidden||busy)schedule();else load();},POLL);}
  async function mutate(action){
    if(!active()||busy||blocked)return;++mutationEpoch;busy=true;clearTimeout(timer);actionStatus.textContent=t('Wird gespeichert…','Saving…');showState();setEditorBusy();paintList();
    try{await action();if(active()){actionStatus.textContent=t('Gespeichert.','Saved.');}}
    catch(error){if(active()){blocked=true;actionStatus.textContent=errorText(language,error);}}
    finally{busy=false;if(active()){showState();setEditorBusy();paintList();await load();}}
  }
  function saveLabel(kind){
    if(!editor||editor.stale||busy||blocked||(kind==='confirmed'&&!editor.imageReady))return;
    if(kind==='confirmed'&&editor.partialMask!==null&&!partialMaskComplete(editor.input.value,editor.partialMask)){setEditorBusy();editor.input.focus();return;}
    const example=editor.example,label=kind==='confirmed'?canonicalLearningValue(editor.input.value,example.resolution_m3):null;
    if(kind==='confirmed'&&label===null){editor.notice.textContent=t('Gib einen exakten, nichtnegativen Rohstand passend zur Auflösung ein.','Enter an exact nonnegative raw display matching the resolution.');editor.notice.className='notice error';editor.input.focus();return;}
    mutate(async()=>{
      const updated=parseLearningExample(await bounded(examplePath(meterId,example.id)+'/label',{resourceUrl,method:'PATCH',data:{expected_revision:example.revision,status:kind,label_m3:label},signal:controller.signal}));
      if(updated.id!==example.id||updated.revision<=example.revision||updated.status!==kind||updated.label_m3!==label||updated.sha256!==example.sha256)invalid();
      if(active()){
        advanceAfterConfirm=kind==='confirmed'&&example.status!=='confirmed';
        if(advanceAfterConfirm&&editor){
          // Reserve the current review layout until the authoritative next list
          // arrives. Never display the old image alongside the next label.
          imageController?.abort();imageController=null;editor.stale=true;editor.imageReady=false;
          detail.setAttribute('aria-busy','true');editor.imageBox.setAttribute('aria-busy','true');
          editor.imageBox.classList.remove('zoomed');editor.imageBox.replaceChildren(el('p',t('Nächste Aufnahme wird geladen.','Loading next capture.'),'muted small'));setEditorBusy();
        }else closeEditor();
      }
    });
  }
  function deleteExample(example){mutate(async()=>{
    await bounded(examplePath(meterId,example.id),{resourceUrl,method:'DELETE',data:{expected_revision:example.revision,confirm_delete:true},signal:controller.signal});
    if(active()&&selected===example.id)closeEditor();
  });}
  function bulkDelete(){
    if(!status||busy||blocked)return;
    const examples=status.examples.map(x=>({id:x.id,expected_revision:x.revision}));
    if(!examples.length)return;
    const confirmed=status.examples.filter(x=>x.status==='confirmed').length,pending=status.pending_count,uncertain=examples.length-confirmed-pending;
    confirmAction(root,language,t('Alle Trainingsfotos löschen?','Delete all training photos?'),
      t('Alle '+examples.length+' Trainingsfotos dieses Zählers werden endgültig gelöscht ('+confirmed+' bestätigt, '+pending+' offen, '+uncertain+' unsicher). Lade das Aufnahmegruppen-ZIP zuerst herunter, wenn du Gruppenbilder behalten möchtest. Alte Einzelbilder ohne Aufnahmegruppe sind nicht im ZIP enthalten und gehen verloren. Messwertverlauf, Einstellungen und Fotos anderer Zähler bleiben unverändert.',
        'All '+examples.length+' training photos for this meter will be permanently deleted ('+confirmed+' confirmed, '+pending+' pending, '+uncertain+' uncertain). Download the capture groups ZIP first if you want to keep grouped images. Older individual photos without a group are not in the ZIP and will be lost. Reading history, settings, and other meters\' photos are unchanged.'),
      ()=>mutate(async()=>{
        const result=parseLearningStatus(await bounded(meterPath(meterId)+'/delete-all',{resourceUrl,method:'POST',data:{confirm_delete:true,examples},signal:controller.signal}),meterId);
        if(result.usage.meter_count!==0)invalid();
        if(active()&&examples.some(e=>e.id===selected))closeEditor();
      }));
  }
  async function exportBursts(){
    if(!active()||busy||blocked||advanceAfterConfirm||!status?.examples.some(x=>Object.hasOwn(x,'burst_index')))return;
    busy=true;clearTimeout(timer);showState();setEditorBusy();paintList();actionStatus.textContent=t('Aufnahmegruppen-ZIP wird vorbereitet…','Preparing capture groups ZIP…');
    try{const bytes=await bounded(meterPath(meterId)+'/export-bursts',{resourceUrl,signal:controller.signal,type:'application/zip',limit:MAX_BURST_ZIP,timeout:60000});
      if(active()){downloadZip(bytes,'water-meter-learning-bursts.zip');actionStatus.textContent=t('Aufnahmegruppen-ZIP-Download gestartet. Alle Trainingsbilder bleiben gespeichert.','Capture groups ZIP download started. All training images remain stored.');}}
    catch(error){if(active())actionStatus.textContent=t('Aufnahmegruppen-ZIP konnte nicht heruntergeladen werden. Es wurde nichts gelöscht.','Capture groups ZIP could not be downloaded. Nothing was deleted.')+(Number.isInteger(error?.status)?' (HTTP '+error.status+')':'');}
    finally{busy=false;if(active()){showState();setEditorBusy();paintList();schedule();}}
  }
  root.disposeLearning=()=>{controller.abort();imageController?.abort();clearTimeout(timer);};
  showState();queueMicrotask(load);return root;
}
