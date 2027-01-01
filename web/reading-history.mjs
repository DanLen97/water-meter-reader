import {R3_PRIMARY_POLICY,R3_SINGLE_POLICY,isR3Policy,V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_PARTIAL_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY} from "./recognition-diagnostic.mjs";
import {readingChart} from "./reading-chart.mjs";
// Read-only presentation: never promote candidate values or manual baselines to accepted history.
const idPattern=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const exactM3=value=>{
  if(typeof value!=='string'||! /^(0|[1-9][0-9]{0,12})(\.[0-9]{0,5}[1-9])?$/.test(value))return false;
  const [whole,fraction='']=value.split('.');
  return BigInt(whole)*1000000n+BigInt(fraction.padEnd(6,'0'))<=9223372036854775807n;
};
const epoch=value=>Number.isSafeInteger(value)&&value>=0&&value<=253402300799999;
const integer=(value,max=Number.MAX_SAFE_INTEGER)=>Number.isSafeInteger(value)&&value>=0&&value<=max;
const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const identity=value=>object(value)&&typeof value.observation_id==='string'&&idPattern.test(value.observation_id);
const token=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
export function volumeText(value,language='en'){
  if(!exactM3(value))return '—';
  return (language==='de'?value.replace('.',','):value)+' m³';
}
export function timestampText(value,language='en'){
  if(!epoch(value))return '—';
  return new Intl.DateTimeFormat(language==='de'?'de-AT':'en-GB',{dateStyle:'medium',timeStyle:'medium'}).format(new Date(value));
}
export function scheduleTimeText(value,language='en',now=Date.now()){
  if(!epoch(value)||!epoch(now))return null;
  const date=new Date(value),today=new Date(now);
  const sameDay=date.getFullYear()===today.getFullYear()&&date.getMonth()===today.getMonth()&&date.getDate()===today.getDate();
  return new Intl.DateTimeFormat(language==='de'?'de-AT':'en-GB',sameDay?{timeStyle:'short'}:{dateStyle:'medium',timeStyle:'short'}).format(date);
}
export function acceptedEvent(value){
  if(!identity(value)||!exactM3(value.raw_m3)||!epoch(value.observed_at_ms)||!token(value.calibration_revision)||!token(value.acquisition_revision))throw new Error('invalid accepted reading');
  const {observation_id,raw_m3,observed_at_ms,calibration_revision,acquisition_revision}=value;
  // Older durable events remain valid but must never acquire a fabricated
  // operational provenance tag from model status or a malformed field.
  const contextual=value.operational_policy_id===V2_CONTEXT_POLICY&&value.context_assisted===true&&value.partial_corroboration!==true&&value.roller_corroboration!==true&&value.manual_bootstrap!==true;
  const partial=value.operational_policy_id===V2_PARTIAL_POLICY&&value.partial_corroboration===true&&value.context_assisted!==true&&value.roller_corroboration!==true&&value.manual_bootstrap!==true;
  const roller=value.operational_policy_id===V2_ROLLER_POLICY&&value.roller_corroboration===true&&value.manual_bootstrap!==true&&value.context_assisted!==true&&value.partial_corroboration!==true;
  const bootstrap=value.operational_policy_id===V2_BOOTSTRAP_POLICY&&value.manual_bootstrap===true&&value.context_assisted!==true&&value.partial_corroboration!==true&&value.roller_corroboration!==true;
  const operational_policy_id=value.operational_policy_id===V2_OPERATIONAL_POLICY&&value.context_assisted!==true&&value.partial_corroboration!==true&&value.roller_corroboration!==true&&value.manual_bootstrap!==true?V2_OPERATIONAL_POLICY:isR3Policy(value.operational_policy_id)&&value.context_assisted!==true&&value.partial_corroboration!==true&&value.roller_corroboration!==true&&value.manual_bootstrap!==true?value.operational_policy_id:contextual?V2_CONTEXT_POLICY:partial?V2_PARTIAL_POLICY:roller?V2_ROLLER_POLICY:bootstrap?V2_BOOTSTRAP_POLICY:null;
  return {observation_id,raw_m3,observed_at_ms,calibration_revision,acquisition_revision,...(operational_policy_id?{operational_policy_id}:{}),...(contextual?{context_assisted:true}:{}),...(partial?{partial_corroboration:true}:{}),...(roller?{roller_corroboration:true}:{}),...(bootstrap?{manual_bootstrap:true}:{})};
}
function attemptStages(value,duration){
  if(!object(value)||!integer(duration))return null;
  const names=['camera','preparation','recognition'];
  const keys=Object.keys(value);
  if(keys.length<2||keys.length>4||!Object.hasOwn(value,'unmeasured')||keys.some(k=>k!=='unmeasured'&&!names.includes(k)))return null;
  const result={};let remaining=duration;
  for(const name of names)if(Object.hasOwn(value,name)){
    if(!integer(value[name],remaining))return null;
    result[name]=value[name];remaining-=value[name];
  }
  if(value.unmeasured!==remaining)return null;
  return {...result,unmeasured:remaining};
}

export function attemptEvent(value){
  if(!identity(value)||!epoch(value.completed_at_ms)||!['accepted','rejected','provisional','failed'].includes(value.status)||typeof value.reason!=='string'||! /^[a-z0-9_]{1,64}$/.test(value.reason)||
     !(value.candidate_raw_m3===null||exactM3(value.candidate_raw_m3))||!(value.quality_ppm===null||integer(value.quality_ppm,1000000))||!integer(value.consecutive_failures)||typeof value.has_diagnostic!=='boolean')throw new Error('invalid reading attempt');
  // Older backends omit the hint. A hint is strictly an unconfirmed optical
  // observation associated with a retained image from a rejected attempt.
  const optical_hint_m3=Object.hasOwn(value,'optical_hint_m3')?value.optical_hint_m3:null;
  if(optical_hint_m3!==null&&(!exactM3(optical_hint_m3)||value.status!=='rejected'||!value.has_diagnostic||value.candidate_raw_m3!==null||value.quality_ppm!==null||!['clock_unverified','uncertain_alignment'].includes(value.reason)))throw new Error('invalid optical hint');
  const {observation_id,status,reason,candidate_raw_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic}=value;
  // These additive presentation fields are optional, not acceptance gates.
  const duration_ms=integer(value.duration_ms)?value.duration_ms:null;
  const stage_timings_ms=attemptStages(value.stage_timings_ms,duration_ms);
  const context_assisted=status==='accepted'&&reason==='coherent_complete_burst'&&value.context_assisted===true&&value.partial_corroboration!==true&&value.roller_corroboration!==true&&value.manual_bootstrap!==true;
  const partial_corroboration=status==='accepted'&&reason==='coherent_complete_burst'&&value.partial_corroboration===true&&value.context_assisted!==true&&value.roller_corroboration!==true&&value.manual_bootstrap!==true;
  // All three values are one optional proof summary. Never substitute a full
  // burst score or infer the missing class from the complete capture.
  const validPartialProof=partial_corroboration&&value.model_score_ppm==null&&value.context_raw_score_ppm==null&&
    integer(value.partial_raw_score_ppm,1000000)&&value.partial_raw_score_ppm>=900000&&
    integer(value.complete_last_score_ppm,1000000)&&value.complete_last_score_ppm>=950000&&value.complete_last_score_ppm>=value.partial_raw_score_ppm&&
    integer(value.complete_capture_index,1);
  const partialProof=validPartialProof?{partial_raw_score_ppm:value.partial_raw_score_ppm,complete_last_score_ppm:value.complete_last_score_ppm,complete_capture_index:value.complete_capture_index}:null;
  const context_raw_score_ppm=context_assisted&&value.model_score_ppm==null&&integer(value.context_raw_score_ppm,899999)&&value.context_raw_score_ppm>500000?value.context_raw_score_ppm:null;
  const roller_corroboration=status==='accepted'&&reason==='roller_corroborated_burst'&&value.roller_corroboration===true&&value.manual_bootstrap!==true&&value.context_assisted!==true&&value.partial_corroboration!==true&&candidate_raw_m3===null;
  const sources=value.roller_sources;
  const validRollerProof=roller_corroboration&&value.model_score_ppm==null&&value.context_raw_score_ppm==null&&value.partial_raw_score_ppm==null&&
    integer(value.roller_raw_score_ppm,1000000)&&value.roller_raw_score_ppm>500000&&
    integer(value.roller_last_score_ppm,1000000)&&value.roller_last_score_ppm>=900000&&value.roller_last_score_ppm>=value.roller_raw_score_ppm&&
    integer(value.roller_observation_index,1)&&Array.isArray(sources)&&sources.length===8&&sources.every(v=>[1,2,3].includes(v))&&
    sources.filter(v=>v===3).length>=6&&sources.some(v=>v!==3)&&(sources[7]===1?value.roller_observation_index===0:value.roller_observation_index===1)&&
    (sources[7]===3||value.roller_last_score_ppm>=950000);
  const rollerProof=validRollerProof?{roller_raw_score_ppm:value.roller_raw_score_ppm,roller_last_score_ppm:value.roller_last_score_ppm,roller_observation_index:value.roller_observation_index,roller_sources:sources.slice()}:null;
  const validBootstrap=status==='accepted'&&reason==='manual_bootstrap_burst'&&value.manual_bootstrap===true&&value.context_assisted!==true&&value.partial_corroboration!==true&&value.roller_corroboration!==true&&candidate_raw_m3===null&&value.model_score_ppm==null&&
    integer(value.bootstrap_weak_score_ppm,899999)&&value.bootstrap_weak_score_ppm>=850000&&integer(value.bootstrap_strong_score_ppm,1000000)&&value.bootstrap_strong_score_ppm>=950000&&integer(value.bootstrap_capture_index,1);
  const bootstrapProof=validBootstrap?{manual_bootstrap:true,bootstrap_weak_score_ppm:value.bootstrap_weak_score_ppm,bootstrap_strong_score_ppm:value.bootstrap_strong_score_ppm,bootstrap_capture_index:value.bootstrap_capture_index}:{};
  const model_score_ppm=value.manual_bootstrap!==true&&value.roller_corroboration!==true&&value.partial_corroboration!==true&&!context_assisted&&status==='accepted'&&reason==='coherent_complete_burst'&&integer(value.model_score_ppm,1000000)&&value.model_score_ppm>=900000?value.model_score_ppm:null;
  return {observation_id,status,reason,candidate_raw_m3,optical_hint_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic,duration_ms,stage_timings_ms,model_score_ppm,...(context_assisted?{context_assisted:true,context_raw_score_ppm}:{}),...(partial_corroboration?{partial_corroboration:true,...(partialProof??{})}:{}),...(roller_corroboration?{roller_corroboration:true,...(rollerProof??{})}:{}),...bootstrapProof,...(value.has_v3_shadow===true&&has_diagnostic?{has_v3_shadow:true}:{}),...(value.recognition_image_unavailable===true&&has_diagnostic?{recognition_image_unavailable:true}:{}),...(value.has_fallback_pilot===true&&value.has_v3_shadow===true&&has_diagnostic&&status==='rejected'?{has_fallback_pilot:true}:{}),...(typeof value.has_digit_evidence==="boolean"?{has_digit_evidence:value.has_digit_evidence}:{})};
}
// A V3 optical result can never be converted into a confirmed volume.
export function shadowEvidence(v,meter,observation){
  if(!object(v)||
    v.meter_id!==meter||v.observation_id!==observation||!idPattern.test(meter)||!idPattern.test(observation)||
    !token(v.reference_digest)||!token(v.calibration_revision)||!token(v.acquisition_revision)||!integer(v.geometry_revision)||
    !Array.isArray(v.frames)||v.frames.length<1||v.frames.length>10)throw new Error('invalid shadow identity');
  const r3=v.schema==='wmr-v3-target-r3-shadow-v1';
  if(r3){
    if(v.model_id!=='own-target-wheel-v3-r3-experimental'||v.recipe_id!=='reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1'||
      !token(v.model_sha256)||!token(v.quality_model_sha256)||!token(v.manifest_sha256)||v.quality_threshold_ppm!==970000||!Object.hasOwn(v,'threshold_ppm'))throw new Error('invalid R3 identity');
  }else if(v.schema!=='wmr-v3-calibrated-wheel-shadow-v1'||v.model_sha256!=='91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308'||
    ['quality_model_sha256','quality_threshold_ppm','recipe_id','model_id','manifest_sha256'].some(k=>Object.hasOwn(v,k)))throw new Error('invalid legacy shadow identity');
  const thresholds=shadowThresholds(v);
  let previous=null,exponents=null;
  for(const f of v.frames){
    if(!object(f)||!integer(f.sequence)||f.sequence<1||!token(f.capture_digest)||(previous!==null&&f.sequence!==previous+1)||!Array.isArray(f.wheels))throw new Error('invalid shadow frame');
    previous=f.sequence;
    if(['alignment_failed','image_not_retained'].includes(f.reason)){if(f.wheels.length)throw new Error('unexpected shadow digits');continue;}
    if(!['complete','incomplete'].includes(f.reason)||f.wheels.length!==8)throw new Error('invalid shadow frame reason');
    for(const [i,w] of f.wheels.entries()){
      const threshold=thresholds[i];
      if(!object(w)||!integer(w.score_ppm,1000000)||!Number.isInteger(w.exponent)||w.exponent< -6||w.exponent>12||
        (i>0&&w.exponent!==f.wheels[i-1].exponent-1)||!(w.raw_class===null||integer(w.raw_class,10))||!(w.candidate===null||integer(w.candidate,9)))throw new Error('invalid shadow wheel');
      if(r3?!integer(w.quality_known_ppm,1000000):Object.hasOwn(w,'quality_known_ppm'))throw new Error('invalid quality score');
      if(w.reason==='visible_digit'){if(w.candidate===null||w.candidate!==w.raw_class||w.score_ppm<threshold||(r3&&w.quality_known_ppm<970000))throw new Error('invalid visible digit');}
      else if(w.reason==='unknown_class'){if(w.candidate!==null||w.raw_class!==10)throw new Error('invalid unknown');}
      else if(w.reason==='tied_class'){if(w.candidate!==null||w.raw_class!==null)throw new Error('invalid tie');}
      else if(w.reason==='below_threshold'){if(w.candidate!==null||!integer(w.raw_class,9)||w.score_ppm>=threshold)throw new Error('invalid threshold');}
      else if(w.reason==='quality_rejected'){if(!r3||w.candidate!==null||!integer(w.raw_class,9)||w.score_ppm<threshold||w.quality_known_ppm>=970000)throw new Error('invalid quality rejection');}
      else throw new Error('invalid optical reason');
    }
    if((f.reason==='complete')!==f.wheels.every(w=>w.candidate!==null))throw new Error('invalid shadow completeness');
    const positions=f.wheels.map(w=>w.exponent).join(',');if(exponents!==null&&positions!==exponents)throw new Error('mismatched shadow geometry');exponents=positions;
  }
  return v;
}
// Optional visual evidence is validated independently; corrupt/missing images
// cannot obscure valid retained per-frame scores. The API carries no image bytes.
export function visualArtifactFrames(v){
  const a=v.visual_artifacts;
  if(v.schema!=='wmr-v3-target-r3-shadow-v1'||!object(a)||a.schema!=='wmr-v3-visual-artifacts-v1'||
    !Array.isArray(a.frames)||a.frames.length<1||a.frames.length>v.frames.length)return [];
  const indexes=[];
  for(const item of a.frames){
    if(!object(item)||!integer(item.frame_index,v.frames.length-1)||indexes.includes(item.frame_index))return [];
    const f=v.frames[item.frame_index];
    if(item.sequence!==f.sequence||item.capture_digest!==f.capture_digest||f.wheels.length!==8||
       !['complete','incomplete'].includes(f.reason)||item.stage!=='aligned_region_contact_sheet'||
       item.width!==640||item.height!==96||item.media_type!=='image/jpeg')return [];
    indexes.push(item.frame_index);
  }
  return indexes;
}
const PIPELINE_STAGES={original:[[0,0,256,192],'jpeg_capture'],oriented:[[256,0,256,192],'rgb8'],aligned:[[512,0,256,192],'rgb8'],
  aligned_regions:[[0,192,768,96],'jpeg_contact_sheet',[96,640]],canonical_rgb:[[0,288,768,96],'rgb8_8x96x48x3',[8,96,48,3]],
  raw_min:[[0,384,768,96],'replayed_float32_8x1x96x48',[8,1,96,48]],chroma_soft:[[0,480,768,96],'replayed_float32_8x1x96x48',[8,1,96,48]],
  quality_channels:[[0,576,768,288],'replayed_float32_8x3x96x48',[8,3,96,48]]};
// A malformed montage is ignored without hiding independently valid optical evidence.
export function pipelineArtifactFrames(v){
  if(v.schema!=='wmr-v3-target-r3-shadow-v1'||!Array.isArray(v.pipeline_artifacts)||v.pipeline_artifacts.length>2)return [];
  const result=[];
  for(const a of v.pipeline_artifacts){
    if(!object(a)||a.schema!=='wmr-r3-pipeline-montage-v1'||!integer(a.frame_index,1)||a.frame_index>=v.frames.length||
       result.some(x=>x.frame_index===a.frame_index)||a.width!==768||a.height!==864||a.media_type!=='image/jpeg'||!token(a.image_sha256)||
       !Array.isArray(a.stages)||a.stages.length<1||a.stages.length>8)return [];
    const f=v.frames[a.frame_index];
    if(a.sequence!==f.sequence||a.capture_digest!==f.capture_digest)return [];
    const positions=[];
    for(const s of a.stages){
      if(!object(s)||!Object.hasOwn(PIPELINE_STAGES,s.stage)||positions.includes(s.stage)||!token(s.source_sha256)||!Array.isArray(s.source_shape))return [];
      const [rect,format,shape]=PIPELINE_STAGES[s.stage];
      if(JSON.stringify(s.rect)!==JSON.stringify(rect)||s.source_format!==format)return [];
      if(shape){if(JSON.stringify(s.source_shape)!==JSON.stringify(shape))return [];}
      else if(s.stage==='original'){
        if(s.source_shape.length!==2||!s.source_shape.every(x=>integer(x,4096)&&x>0)||s.source_sha256!==a.capture_digest)return [];
      }else if(s.source_shape.length!==3||!s.source_shape.slice(0,2).every(x=>integer(x,8192)&&x>0)||s.source_shape[2]!==3)return [];
      positions.push(s.stage);
    }
    if(JSON.stringify(positions)!==JSON.stringify(Object.keys(PIPELINE_STAGES).filter(x=>positions.includes(x))))return [];
    if(f.reason==='alignment_failed'&&positions.some(x=>!['original','oriented'].includes(x)))return [];
    if(f.reason!=='alignment_failed'&&!['complete','incomplete'].includes(f.reason))return [];
    if(positions.some(x=>x==='aligned_regions'||x==='canonical_rgb'||x==='raw_min'||x==='chroma_soft'||x==='quality_channels')&&!positions.includes('aligned'))return [];
    if(positions.some(x=>['raw_min','chroma_soft','quality_channels'].includes(x))&&!positions.includes('canonical_rgb'))return [];
    result.push(a);
  }
  return result;
}
// Independent optical summary for one burst, never an accepted reading.
export function r3BurstDiagnostic(v,meter,observation){
  shadowEvidence(v,meter,observation);
  if(v.schema!=='wmr-v3-target-r3-shadow-v1')return null;
  const frames=v.frames,thresholds=shadowThresholds(v);
  const base={policy:'local-r3-burst-optical-v1',local_only:true,frame_count:frames.length};
  let result;
  if(new Set(frames.map(f=>f.capture_digest)).size!==frames.length)result={...base,status:'repeated_capture'};
  else if(frames.length<2||frames.some(f=>f.wheels.length!==8||f.wheels.some(w=>!integer(w.raw_class,9))))
    result={...base,status:'insufficient_evidence'};
  else{
    const digits=frames.map(f=>f.wheels.map(w=>w.raw_class).join(''));
    if(new Set(digits).size!==1)result={...base,status:'disagreement'};
    else{
      const lowScore=thresholds.flatMap((threshold,i)=>frames.some(f=>f.wheels[i].score_ppm<threshold)?[i+1]:[]);
      const lowQuality=thresholds.flatMap((_,i)=>frames.some(f=>f.wheels[i].quality_known_ppm<970000)?[i+1]:[]);
      result={...base,status:lowScore.length||lowQuality.length?'raw_agreement_only':'profile_agreement',
        raw_digits:digits[0],min_score_ppm:Math.min(...frames.flatMap(f=>f.wheels.map(w=>w.score_ppm))),
        min_quality_ppm:Math.min(...frames.flatMap(f=>f.wheels.map(w=>w.quality_known_ppm))),
        below_score_wheels:lowScore,below_quality_wheels:lowQuality};
    }
  }
  // Old backend responses have no derived field. If present, verify the
  // server summary against the validated per-frame evidence, never trust it.
  const supplied=v.r3_burst_diagnostic;
  if(supplied!==undefined&&(!object(supplied)||Object.keys(supplied).length!==Object.keys(result).length||
      Object.entries(result).some(([k,value])=>!Object.hasOwn(supplied,k)||JSON.stringify(supplied[k])!==JSON.stringify(value))))
    throw new Error('inconsistent R3 burst diagnostic');
  return result;
}

// Local pilot data is separate from all confirmed reading DTOs.
const PILOT_REASONS={
  first_burst:['Erste vollständige Bildserie','First complete burst'],
  context_changed:['Neuer Kontext; weitere Bildserie erforderlich','New context; another burst required'],
  interval_too_short:['Zeitabstand zu kurz','Interval too short'],
  interval_too_long:['Zeitabstand zu lang','Interval too long'],
  two_bursts:['Zwei zeitlich getrennte Bildserien stimmen überein','Two separately timed bursts agree'],
  prior_clock_unqualified:['Zwei Bildserien stimmen überein – Ausgangswert aus früherer Zeitbasis, nicht qualifiziert','Two bursts agree – anchor from an earlier clock session, not qualified'],
  clock_or_identity:['Zeitbasis oder Identität nicht bestätigt','Clock or identity not qualified'],
  independent_anchor_required:['Unabhängiger V2-Ausgangswert erforderlich','Independent V2 anchor required'],
  incomplete_or_unsupported:['Unvollständige oder nicht unterstützte Bildserie','Incomplete or unsupported burst'],
  capture_envelope:['Aufnahmedaten nicht gültig','Invalid capture envelope'],
  capture_or_alignment:['Aufnahme oder Ausrichtung nicht gültig','Invalid capture or alignment'],
  v2_missing_regions:['V2-Walzen nicht eindeutig erkannt','V2 rollers not uniquely detected'],
  r3_quality_or_class:['R3-Qualitätsprüfung oder Rohklasse nicht gültig','R3 quality or class invalid'],
  r3_score:['R3-Rohscore zu niedrig','R3 raw score too low'],
  v2_score:['V2-Rohscore zu niedrig','V2 raw score too low'],
  v2_wheel6_score:['V2-Walze 6 außerhalb des Pilotbereichs','V2 roller 6 outside pilot range'],
  model_conflict:['Modelle widersprechen sich','Models disagree'],
  capture_replay:['Wiederholte Aufnahme','Repeated capture'],
  burst_disagreement:['Aufnahmen widersprechen sich','Captures disagree'],
  wheel6_no_agreement:['Walze 6 ohne V2/R3-Übereinstimmung','Roller 6 lacks V2/R3 agreement'],
  wheel8_no_support:['Walze 8 ohne ausreichenden R3-Score','Roller 8 lacks sufficient R3 score'],
  backward_or_overflow:['Rückwärtslauf oder Überlauf','Backward movement or overflow'],
  prefix_changed:['100-Liter-Präfix geändert','100-litre prefix changed'],
  clock_discontinuity:['Zeitbasis unterbrochen','Clock discontinuity'],
  long_gap:['Zeitabstand zum V2-Ausgangswert zu groß','Gap from V2 anchor too long'],
  flow_limit:['Maximaler Durchfluss überschritten','Maximum flow exceeded'],
  intervening_disagreement:['Bildserien widersprechen sich','Bursts disagree'],
};
export function fallbackPilot(v){
  const p=v.fallback_pilot;
  if(p===undefined)return null;
  if(!object(p)||p.policy!=='local-v2-r3-two-burst-pilot-v1'||p.local_only!==true||
     v.schema!=='wmr-v3-target-r3-shadow-v1'||v.threshold_profile!=='target-6-7-70'||v.threshold_ppm!==850000||
     !Object.hasOwn(PILOT_REASONS,p.reason)||!['provisional','qualified','optical_only','rejected'].includes(p.status))throw new Error('invalid pilot');
  if(p.status==='rejected'){
    if(Object.keys(p).length!==4||['first_burst','context_changed','interval_too_short','interval_too_long','two_bursts','prior_clock_unqualified'].includes(p.reason))throw new Error('invalid rejected pilot');
    return {...p};
  }
  if(p.status==='qualified'?p.reason!=='two_bursts':p.status==='optical_only'?p.reason!=='prior_clock_unqualified':!['first_burst','context_changed','interval_too_short','interval_too_long'].includes(p.reason))throw new Error('invalid pilot status');
  const count=p.status==='provisional'?2:4;
  if(typeof p.raw_ml!=='string'||!/^(0|[1-9][0-9]{0,18})$/.test(p.raw_ml)||BigInt(p.raw_ml)>9223372036854775807n||
     !Array.isArray(p.captures)||p.captures.length!==count||!Array.isArray(p.observation_ids)||p.observation_ids.length!==count/2||
     !p.observation_ids.every(id=>idPattern.test(id))||p.observation_ids.at(-1)!==v.observation_id||
     new Set(p.observation_ids).size!==count/2||!object(p.provenance)||
     p.provenance.reference_digest!==v.reference_digest||p.provenance.acquisition_revision!==v.acquisition_revision||
     p.provenance.calibration_revision!==v.calibration_revision||p.provenance.geometry_revision!==v.geometry_revision||
     p.provenance.profile!==v.threshold_profile||p.provenance.threshold_ppm!==v.threshold_ppm||
     p.provenance.r3?.manifest_sha256!==v.manifest_sha256||p.provenance.r3?.model_sha256!==v.model_sha256||
     p.provenance.r3?.quality_model_sha256!==v.quality_model_sha256||p.provenance.policy!==p.policy||
     p.provenance.v2?.policy_id!=='own-window-rollover-v2-static-burst-v1'||!Array.isArray(p.burst_contexts)||p.burst_contexts.length!==count/2||
     p.burst_contexts.some(c=>!object(c)||c.clock_qualified!==true))throw new Error('invalid pilot evidence');
  const priorClock=p.provenance.anchor_clock_qualified,priorSession=p.provenance.anchor_clock_session,session=p.provenance.clock_session;
  if(typeof priorClock!=='boolean'||typeof priorSession!=='string'||typeof session!=='string'||
     !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}:[0-9]{1,19}$/.test(priorSession)||
     !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}:[0-9]{1,19}$/.test(session)||
     !object(p.provenance.anchor)||(priorClock?(priorSession!==session||!integer(p.provenance.anchor.monotonic_ms)):
       (priorSession===session||p.provenance.anchor.monotonic_ms!==null))||
     (p.status==='qualified'&&!priorClock)||(p.status==='optical_only'&&priorClock))throw new Error('invalid pilot prior clock');
  const digits=p.captures[0]?.classes;
  if(!Array.isArray(digits)||digits.length!==8||!digits.every(n=>integer(n,9))||
     BigInt(digits.join(''))*1000n!==BigInt(p.raw_ml))throw new Error('invalid pilot reading');
  for(const [i,c] of p.captures.entries()){
    if(!object(c)||typeof c.sequence!=='string'||!/^[1-9][0-9]{0,18}$/.test(c.sequence)||
       c.capture_id!==p.observation_ids[Math.floor(i/2)]+':'+c.sequence||!token(c.digest)||
       !integer(c.utc_ms)||!integer(c.monotonic_ms)||c.clock_verified!==true||
       !Array.isArray(c.classes)||c.classes.join(',')!==digits.join(',')||
       (i>0&&(BigInt(c.sequence)!==BigInt(p.captures[i-1].sequence)+1n||c.utc_ms<=p.captures[i-1].utc_ms||
       c.monotonic_ms<=p.captures[i-1].monotonic_ms)))throw new Error('invalid pilot capture');
    const rawScores=c.r3_scores_ppm,qualities=c.r3_quality_ppm,v2Scores=c.v2_scores_ppm,v2Classes=c.v2_classes,centres=c.center_indices;
    if(![rawScores,qualities,v2Scores,v2Classes,centres].every(a=>Array.isArray(a)&&a.length===8)||
       !rawScores.every((n,i)=>integer(n,1000000)&&(i<6?n>=850000:i===6?n>500000:true))||
       !qualities.every(n=>integer(n,1000000)&&n>=970000)||
       !v2Scores.every((n,i)=>integer(n,1000000)&&(i===5?n>500000&&n<900000:n>=900000))||
       !v2Classes.every((n,i)=>integer(n,9)&&(i===5||n===digits[i]))||
       !centres.every(n=>integer(n,95))||new Set(centres).size!==8)throw new Error('invalid pilot optical evidence');
  }
  for(let i=0;i<count;i+=2){
    const pair=p.captures.slice(i,i+2);
    if(!pair.some(c=>c.v2_classes[5]===digits[5])||!pair.some(c=>c.r3_scores_ppm[7]>500000))throw new Error('invalid pilot complementary evidence');
  }
  if(new Set(p.captures.map(c=>c.digest)).size!==count||v.frames.length!==2||
     p.captures.slice(-2).some((c,i)=>c.digest!==v.frames[i].capture_digest||BigInt(c.sequence)!==BigInt(v.frames[i].sequence)||
       v.frames[i].wheels.length!==8||v.frames[i].wheels.some((w,j)=>w.raw_class!==c.classes[j]||w.score_ppm!==c.r3_scores_ppm[j]||w.quality_known_ppm!==c.r3_quality_ppm[j])))throw new Error('invalid pilot binding');
  if(count===4){
    const a=p.captures[1],b=p.captures[2],utc=b.utc_ms-a.utc_ms,mono=b.monotonic_ms-a.monotonic_ms;
    if(Math.min(utc,mono)<120000||Math.max(utc,mono)>300000||Math.abs(utc-mono)>251)throw new Error('invalid pilot interval');
  }
  return p;
}
export function pilotReasonText(reason,language='en'){
  return Object.hasOwn(PILOT_REASONS,reason)?PILOT_REASONS[reason][language==='de'?0:1]:'';
}
function pilotVolume(rawMl){
  const digits=rawMl.padStart(7,'0'),fraction=digits.slice(-6).replace(/0+$/,'');
  return digits.slice(0,-6)+(fraction?'.'+fraction:'');
}

// Legacy comparisons predate the optional threshold and always used 90/100.
export function shadowThreshold(v){
  const value=Object.hasOwn(v,'threshold_ppm')?v.threshold_ppm:900000;
  if(value!==850000&&value!==900000)throw new Error('invalid shadow threshold');
  return value;
}
// Historical comparisons without profile fields retain their original scalar.
export function shadowThresholds(v){
  const base=shadowThreshold(v),hasProfile=Object.hasOwn(v,'threshold_profile'),hasWheels=Object.hasOwn(v,'wheel_thresholds_ppm');
  if(!hasProfile&&!hasWheels)return Array(8).fill(base);
  const required=[850000,850000,850000,850000,850000,700000,700000,850000];
  if(v.schema!=='wmr-v3-target-r3-shadow-v1'||base!==850000||v.threshold_profile!=='target-6-7-70'||!Array.isArray(v.wheel_thresholds_ppm)||v.wheel_thresholds_ppm.length!==8||required.some((n,i)=>v.wheel_thresholds_ppm[i]!==n))throw new Error('invalid shadow threshold profile');
  return required;
}
// Exact display strings only. Unknown wheels stay question marks, and no
// physical total or carry is inferred from this optical classification.
export function shadowDigitText(wheels,key,language='en'){
  const sequence=wheels.map(w=>integer(w[key],9)?String(w[key]):'?').join('');
  const point=wheels.findIndex(w=>w.exponent===0);
  if(point<0)return sequence;
  const whole=sequence.slice(0,point+1),fraction=sequence.slice(point+1);
  return whole+(fraction?(language==='de'?',':'.')+fraction:'')+' m³';
}
function envelope(value,meter){if(!object(value)||typeof meter!=='string'||!idPattern.test(meter)||value.meter_id!==meter)throw new Error('mismatched meter history');}
const futureScheduleStates=new Set(['scheduled','retry_wait','corroboration_wait']);
const inactiveScheduleStates=new Set(['paused','unavailable','running','due']);
function validatedSchedule(value){
  if(!object(value))return null;
  const {state,next_attempt_at_ms,next_attempt_in_ms}=value;
  if(futureScheduleStates.has(state)&&integer(next_attempt_in_ms)&&next_attempt_in_ms>0&&(next_attempt_at_ms===null||epoch(next_attempt_at_ms)))return {state,next_attempt_at_ms,next_attempt_in_ms};
  if(inactiveScheduleStates.has(state)&&next_attempt_at_ms===null&&next_attempt_in_ms===null)return {state,next_attempt_at_ms,next_attempt_in_ms};
  // Scheduling is optional presentation data: malformed values never invalidate
  // the reading or diagnostic evidence, but cannot provide a deadline.
  return null;
}
export function scheduleSnapshot(value){
  return validatedSchedule(value)??{state:'unavailable',next_attempt_at_ms:null,next_attempt_in_ms:null};
}
export function readingSnapshot(value,meter){
  envelope(value,meter);
  if(!(value.manual_baseline_m3===null||exactM3(value.manual_baseline_m3))||typeof value.manual_baseline_confirmed!=='boolean'||typeof value.resume_required!=='boolean'||!(value.manual_event_id===null||integer(value.manual_event_id)))throw new Error('invalid reading snapshot');
  const latest_attempt=value.latest_attempt===null?null:attemptEvent(value.latest_attempt);
  // Older backends expose only the latest attempt. A separate retained image
  // must be backed by its own validated attempt, never the latest attempt's label.
  const latest_diagnostic=Object.hasOwn(value,'latest_diagnostic')
    ?value.latest_diagnostic===null?null:attemptEvent(value.latest_diagnostic)
    :latest_attempt?.has_diagnostic?latest_attempt:null;
  // The backend orders attempts by stored insertion order, not wall time. A
  // regressed unqualified clock does not invalidate a distinct retained pair.
  if(latest_diagnostic&&(!latest_diagnostic.has_diagnostic||!latest_attempt||
    (latest_diagnostic.observation_id===latest_attempt.observation_id&&JSON.stringify(latest_diagnostic)!==JSON.stringify(latest_attempt))||
    (latest_attempt.has_diagnostic&&latest_diagnostic.observation_id!==latest_attempt.observation_id)))throw new Error('inconsistent retained diagnostic');
  const liveSchedule=validatedSchedule(value.schedule);
  return {meter_id:meter,last_accepted:value.last_accepted===null?null:acceptedEvent(value.last_accepted),latest_attempt,latest_diagnostic,manual_baseline_m3:value.manual_baseline_m3,manual_baseline_confirmed:value.manual_baseline_confirmed,manual_event_id:value.manual_event_id,resume_required:value.resume_required,schedule:liveSchedule??scheduleSnapshot(null),schedule_source:liveSchedule?'live':Object.hasOwn(value,'schedule')?'invalid':'legacy'};
}
export function historySnapshot(value,meter){
  envelope(value,meter);
  const parse=(list,mapper)=>{if(!Array.isArray(list)||list.length>100)throw new Error('invalid bounded history');const values=list.map(mapper);if(new Set(values.map(x=>x.observation_id)).size!==values.length)throw new Error('duplicate observation');return values;};
  return {meter_id:meter,readings:parse(value.readings,acceptedEvent),attempts:parse(value.attempts,attemptEvent)};
}
const reasons={
 camera_timeout:['Zeitlimit der Kamera erreicht','Camera timed out'],camera_busy:['Kamera beschäftigt','Camera busy'],camera_connection:['Kamera nicht erreichbar','Camera connection failed'],camera_auth:['Kamera-Anmeldung fehlgeschlagen','Camera authentication failed'],camera_http:['Kamera lieferte einen HTTP-Fehler','Camera HTTP error'],image_invalid:['Ungültiges Bild','Invalid image'],image_size:['Bild zu groß','Image too large'],image_type:['Nicht unterstütztes Bildformat','Unsupported image format'],capture_error:['Bildaufnahme fehlgeschlagen','Capture failed'],capture_timeout:['Bildaufnahme dauerte zu lange','Capture timed out'],prepare_error:['Versuch konnte nicht vorbereitet werden','Attempt preparation failed'],prepare_timeout:['Vorbereitung dauerte zu lange','Attempt preparation timed out'],snapshot_stale:['Konfigurationsstand nicht mehr aktuell','Configuration snapshot stale'],configuration_review_required:['Konfiguration erneut prüfen','Configuration review required'],invalid_frame:['Ungültiges Einzelbild','Invalid frame'],evaluation_error:['Auswertung fehlgeschlagen','Evaluation failed'],evaluation_timeout:['Auswertung dauerte zu lange','Evaluation timed out'],invalid_evidence:['Ungültige Erkennungsevidenz','Invalid recognition evidence'],invalid_evaluation:['Ungültiges Auswertungsergebnis','Invalid evaluation'],scheduler_error:['Zeitplanung fehlgeschlagen','Scheduler error'],
 coherent_complete_burst:['Bestätigte Bildserie','Coherent complete burst'],roller_corroborated_burst:['Walzen einzeln bestätigt','Rollers individually corroborated'],manual_bootstrap_burst:['Optische Erstmessung','Initial optical bootstrap'],burst_reading_disagreement:['Bildserie zeigt unterschiedliche Zählerstände','Burst shows different meter readings'],manual_baseline_required:['Manueller Ausgangswert erforderlich','Manual baseline required'],invalid_baseline:['Ungültiger Ausgangswert','Invalid baseline'],configuration_changed:['Konfiguration geändert','Configuration changed'],clock_unverified:['Zeitbasis nicht für bestätigte Messungen qualifiziert','Time basis not qualified for confirmed readings'],invalid_attempt:['Ungültiger Versuch','Invalid attempt'],incomplete_burst:['Bildserie unvollständig','Incomplete burst'],wrong_capture_identity:['Falsche Bildzuordnung','Capture identity mismatch'],invalid_capture_metadata:['Ungültige Bildmetadaten','Invalid capture metadata'],replayed_capture:['Wiederverwendetes Bild','Reused capture'],nonmonotonic_capture:['Bildreihenfolge ungültig','Invalid capture order'],captures_too_close:['Bilder zu dicht aufeinander','Captures too close'],burst_too_long:['Bildserie zu lang','Burst too long'],stale_capture:['Bild nicht aktuell','Stale capture'],uncertain_alignment:['Ausrichtung unsicher','Uncertain alignment'],uncertain_carry:['Ziffernübertrag unsicher','Uncertain carry'],missing_duplicate_or_foreign_region:['Ausschnitte ungültig oder fehlen','Invalid or missing regions'],unresolved_region:['Ausschnitt nicht eindeutig','Unresolved region'],invalid_region_contribution:['Ungültiger Stellenwert','Invalid region contribution'],insufficient_region_confidence:['Erkennung zu unsicher','Insufficient recognition quality'],backward_without_capacity:['Rückläufiger Stand ohne Überlaufgrenze','Backward reading without rollover capacity'],max_flow_exceeded:['Maximaler Durchfluss überschritten','Maximum flow exceeded'],unwitnessed_or_false_rollover:['Überlauf nicht bestätigt','Rollover not confirmed'],ambiguous_unobserved_wrap_count:['Anzahl Überläufe unklar','Number of rollovers unknown'],cumulative_overflow:['Interne Wertebereichsgrenze erreicht','Internal value range exceeded'],r3_requires_second_burst:['V3: zweite unabhängige Messung nötig','V3: second independent burst required'],long_gap_requires_corroboration:['Lange Pause: weitere Bestätigung nötig','Long gap: further corroboration needed'],long_gap_wrap_requires_separate_proof:['Überlauf nach langer Pause unbestätigt','Rollover after long gap unconfirmed']
};
export const reasonText=(reason,language='en')=>(Object.hasOwn(reasons,reason)?reasons[reason]:['Unbekannter Grund','Unknown reason'])[language==='de'?0:1];

const statusLabels={accepted:['Bestätigt','Accepted'],rejected:['Abgelehnt','Rejected'],provisional:['Weitere Bestätigung nötig','Provisional'],failed:['Fehlgeschlagen','Failed']};
const node=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
function control(label,action){const b=node('button',label);b.type='button';b.addEventListener('click',action);return b;}
export function readingPanel({meterId,language='en',history=false,request,resourceUrl,isCurrent=()=>true,onHistory,onAcquisitionStatus,paused=false,onRefreshState,registerRefresh}){
  const t=(de,en)=>language==='de'?de:en;
  const panel=node('div',undefined,'content reading-panel');
  const heading=node('div',undefined,'history-heading');
  if(history)heading.append(node('h2',t('Verlauf','History')));
  const refresh=history?control(t('Aktualisieren','Refresh'),()=>load()):null;if(refresh)heading.append(refresh);
  const content=node('div',undefined,'history-content');
  const status=node('p','', 'muted small reading-load-status');status.setAttribute('role','status');
  if(history)panel.append(heading);panel.append(status,content);
  const path='/api/v1/meters/'+encodeURIComponent(meterId);
  const current=()=>!disposed&&panel.isConnected&&isCurrent();
  const volume=value=>volumeText(value,language),time=value=>timestampText(value,language);
  const locale=language==='de'?'de-AT':'en-GB';
  let pending=false,timer=null,manualPending=false,manualButton=null,lastSnapshot=null,historyFilter='all';
  let disposed=false,lastSuccessMs=null,refreshFailed=false,lastHistory=null,historyList=null,historySelect=null,viewController=null;
  const historyRows=new Map(),historyGroups=new Map(),digitEvidenceClosers=new WeakMap();
  const chart=history?readingChart({meterId,language,request,isCurrent:current}):null;
  if(chart)panel.insertBefore(chart.element,content);
  // Only a live scheduled state can accept an ordinary request-now. A
  // legacy backend that does not advertise scheduling may fall back to the
  // selected meter configuration, but malformed/unavailable status cannot.
  const manualAvailable=()=>!refreshFailed&&(lastSnapshot?.schedule_source==='legacy'?paused===false:lastSnapshot?.schedule_source==='live'&&lastSnapshot.schedule.state==='scheduled');
  const manualTitle=()=>{
    if(manualAvailable())return '';
    if(refreshFailed)return t('Daten nicht aktuell. Bitte aktualisieren.','Data is stale. Please refresh.');
    if(lastSnapshot?.schedule_source==='legacy'&&paused===true)return t('Geplante Messungen sind deaktiviert.','Scheduled measurements are paused.');
    const reasons={paused:t('Geplante Messungen sind deaktiviert.','Scheduled measurements are paused.'),running:t('Ein Messversuch läuft bereits.','A measurement attempt is already running.'),due:t('Ein geplanter Messversuch ist bereits fällig.','A scheduled measurement attempt is already due.'),retry_wait:t('Eine Wiederholung ist bereits geplant.','A retry is already scheduled.'),corroboration_wait:t('Ein weiterer Messversuch ist bereits geplant.','A corroborating measurement attempt is already scheduled.')};
    return lastSnapshot?.schedule_source==='live'&&Object.hasOwn(reasons,lastSnapshot.schedule.state)?reasons[lastSnapshot.schedule.state]:t('Betriebsstatus nicht verfügbar.','Acquisition status unavailable.');
  };
  const scheduleStatus=node('section',undefined,'schedule-status');scheduleStatus.setAttribute('aria-label',t('Nächste Messung','Next reading'));
  const scheduleHeading=node('h3',t('Nächste Messung','Next reading'));
  const scheduleState=node('p','', 'schedule-state');scheduleState.setAttribute('aria-live','polite');
  const scheduleTime=node('p','', 'muted small schedule-time');
  scheduleStatus.append(scheduleHeading,scheduleState,scheduleTime);
  const manualStatus=node('p','', 'muted small reading-request-status');manualStatus.setAttribute('role','status');
  const section=(title,className='section')=>{const el=node('section',undefined,className);el.append(node('h2',title));return el;};
  const line=(label,value)=>node('p',`${label}: ${value}`,'small');
  const contextLabel=t('Plausibilitätsgestützt','Context-assisted');
  const contextExplanation=t('Der bestätigte vorherige Stand und die physikalisch möglichen Änderungen stützen unveränderte Stellen. Der Rohscore bleibt unverändert und ist keine kalibrierte Wahrscheinlichkeit.','The confirmed previous reading and physically possible changes support invariant positions. The raw score is unchanged and is not a calibrated probability.');
  const contextMarker=(label=contextLabel)=>{const el=node('span',label,'context-assisted-marker');el.title=contextExplanation;return el;};
  const contextMatches=(r,a)=>r?.operational_policy_id===V2_CONTEXT_POLICY&&r.context_assisted===true&&a?.status==='accepted'&&a.context_assisted===true&&a.observation_id===r.observation_id;
  const contextScore=(r,a)=>contextMatches(r,a)?a.context_raw_score_ppm??null:null;
  const partialLabel=t('Teilbestätigung','Partial corroboration');
  const partialExplanation=t('Eine vollständige Aufnahme und eine zweite mit sieben erkannten Walzen bestätigen den Stand. Die letzte Ziffer wurde in der zweiten Aufnahme nicht erkannt. Rohscores sind keine kalibrierten Wahrscheinlichkeiten.','One complete capture and a second with seven observed rollers corroborate the reading. The last digit was not observed in the partial capture. Raw scores are not calibrated probabilities.');
  const partialMarker=(label=partialLabel)=>{const el=node('span',label,'partial-corroboration-marker');el.title=partialExplanation;return el;};
  const isPartial=r=>r?.operational_policy_id===V2_PARTIAL_POLICY&&r.partial_corroboration===true;
  const partialMatches=(r,a)=>isPartial(r)&&a?.status==='accepted'&&a.partial_corroboration===true&&a.observation_id===r.observation_id;
  const partialProof=(r,a)=>partialMatches(r,a)&&integer(a.partial_raw_score_ppm,1000000)?{partial_raw_score_ppm:a.partial_raw_score_ppm,complete_last_score_ppm:a.complete_last_score_ppm,complete_capture_index:a.complete_capture_index}:null;
  const partialScoreText=p=>t('Min. Rohscore (15 Ziffern): ','Min. raw score (15 digits): ')+formattedRawScore(p.partial_raw_score_ppm);
  const partialCaptureText=p=>t('Vollständige Aufnahme ','Complete capture ')+(p.complete_capture_index+1)+t(' · letzte Walze: ',' · last roller: ')+formattedRawScore(p.complete_last_score_ppm);
  const rollerLabel=t('Walzenbestätigung','Per-roller corroboration');
  const rollerExplanation=t('Zwei Aufnahmen bestätigen einzelne Walzen; nur tatsächlich sicher beobachtete Ziffern und physikalisch unveränderliche höhere Stellen werden kombiniert. Keine fehlende Ziffer wird als beobachtet dargestellt.','Two captures corroborate individual rollers; only securely observed digits and physically invariant higher places are combined. Missing digits are not represented as observed.');
  const rollerMarker=(label=rollerLabel)=>{const el=node('span',label,'partial-corroboration-marker');el.title=rollerExplanation;return el;};
  const isRoller=r=>r?.operational_policy_id===V2_ROLLER_POLICY&&r.roller_corroboration===true;
  const rollerMatches=(r,a)=>isRoller(r)&&a?.status==='accepted'&&a.roller_corroboration===true&&a.observation_id===r.observation_id;
  const rollerProof=(r,a)=>rollerMatches(r,a)&&integer(a.roller_raw_score_ppm,1000000)?{roller_raw_score_ppm:a.roller_raw_score_ppm,roller_last_score_ppm:a.roller_last_score_ppm,roller_observation_index:a.roller_observation_index,roller_sources:a.roller_sources}:null;
  const rollerScoreText=p=>t('Min. Rohscore: ','Min. raw score: ')+formattedRawScore(p.roller_raw_score_ppm);
  const rollerCaptureText=p=>t('Letzte Walze: Aufnahme ','Last roller: capture ')+(p.roller_observation_index+1)+' · '+formattedRawScore(p.roller_last_score_ppm);
  const isBootstrap=r=>r?.operational_policy_id===V2_BOOTSTRAP_POLICY&&r.manual_bootstrap===true;
  const bootstrapLabel=t('Optische Erstmessung (lokal)','Initial optical bootstrap (local)');
  const bootstrapExplanation=t('Zwei unabhängige Aufnahmen zeigen denselben Stand. Eine letzte Walze liegt unter der normalen Schwelle. Nur lokal; Home Assistant erst nach regulärer Bestätigung.','Two independent captures agree. One last-wheel raw score is below the ordinary gate. Local only; Home Assistant requires a subsequent ordinary confirmed reading.');
  const bootstrapMarker=(label=bootstrapLabel)=>{const el=node('span',label,'partial-corroboration-marker');el.title=bootstrapExplanation;return el;};
  const bootstrapMatches=(r,a)=>isBootstrap(r)&&a?.manual_bootstrap===true&&a.observation_id===r.observation_id;
  const bootstrapDetail=(r,a)=>bootstrapMatches(r,a)?{bootstrap_weak_score_ppm:a.bootstrap_weak_score_ppm,bootstrap_strong_score_ppm:a.bootstrap_strong_score_ppm,bootstrap_capture_index:a.bootstrap_capture_index}:null;
  const bootstrapScore=(r,a)=>bootstrapMatches(r,a)?formattedRawScore(a.bootstrap_weak_score_ppm)+' · '+formattedRawScore(a.bootstrap_strong_score_ppm):null;
  const formattedRawScore=score=>new Intl.NumberFormat(locale,{maximumFractionDigits:4}).format(score/10000)+' / 100';
  function updateManualButton(){
    if(!manualButton)return;
    const busy=manualPending||(!refreshFailed&&lastSnapshot?.schedule.state==='running');
    manualButton.disabled=!manualAvailable()||manualPending||pending;
    manualButton.setAttribute('aria-busy',String(busy));
    manualButton.title=manualTitle();
  }
  function reportRefresh(){
    if(!current())return;
    if(refresh)refresh.disabled=pending||manualPending;
    updateManualButton();
    if(onRefreshState)onRefreshState({lastSuccessMs,pending,failed:refreshFailed,blocked:manualPending});
  }
  function updateSchedule(schedule){
    const labels={paused:t('Pausiert','Paused'),unavailable:t('Nicht verfügbar','Unavailable'),running:t('Läuft','Running'),due:t('Fällig','Due'),scheduled:t('Geplant','Scheduled'),retry_wait:t('Warte auf Wiederholung','Waiting to retry'),corroboration_wait:t('Warte auf weiteren Messversuch','Waiting for corroboration')};
    const state=lastSnapshot?.schedule_source==='legacy'&&paused===true?'paused':schedule.state;
    if(scheduleState.textContent!==labels[state])scheduleState.textContent=labels[state];
    scheduleTime.textContent=futureScheduleStates.has(schedule.state)?scheduleTimeText(schedule.next_attempt_at_ms,language)??t('Uhrzeit nicht verfügbar','Time unavailable'):'';
    // The local displayed time is a scheduler projection, never a reading.
    scheduleTime.title=schedule.next_attempt_at_ms===null?'':t('Ungefährer geplanter Zeitpunkt','Approximate scheduled time');
    if(lastSnapshot?.schedule_source==='live'&&schedule.state!=='unavailable'&&onAcquisitionStatus)onAcquisitionStatus(schedule.state!=='paused');
    updateManualButton();
  }
  function displaySnapshot(next){
    // Schedule readback changes continuously even when the evidence does not.
    // Preserve the selected image and scroll on a
    // schedule-only change rather than replacing the entire overview.
    const {schedule:nextSchedule,schedule_source:nextSource,...nextEvidence}=next;
    const {schedule:oldSchedule,schedule_source:oldSource,...oldEvidence}=lastSnapshot??{};
    const evidenceChanged=!lastSnapshot||JSON.stringify(nextEvidence)!==JSON.stringify(oldEvidence);
    lastSnapshot=next;
    if(evidenceChanged)overview(next);
    if(evidenceChanged||nextSource!==oldSource||JSON.stringify(nextSchedule)!==JSON.stringify(oldSchedule))updateSchedule(nextSchedule);
  }
  function statusKind(a){
    if(!a)return 'neutral';
    if(a.status==='accepted')return 'confirmed';
    if(a.status==='provisional'||a.optical_hint_m3!==null||['clock_unverified','uncertain_alignment'].includes(a.reason))return 'diagnostic';
    return 'error';
  }
  function attemptLabel(a){
    if(!a)return t('Noch kein Versuch','No attempt yet');
    if(statusKind(a)==='diagnostic')return t('Diagnose, nicht bestätigt','Diagnostic, not confirmed');
    return statusLabels[a.status][language==='de'?0:1];
  }
  function badge(a){
    const kind=statusKind(a),el=node('span',undefined,'history-status is-'+kind);
    const icon=node('span',kind==='confirmed'?'✓':kind==='diagnostic'?'!':kind==='error'?'×':'–','status-icon');icon.setAttribute('aria-hidden','true');
    el.append(icon,attemptLabel(a));return el;
  }
  function imageFigure(attempt,kind,showHeading=true){
    const label=kind==='original'?t('Originalbild','Original image'):t('Erkennungs-Markierungen','Recognition overlay');
    const figure=node('figure',undefined,'attempt-image');
    if(kind==='overlay'&&(attempt.recognition_image_unavailable===true||(attempt.reason==='uncertain_alignment'&&attempt.optical_hint_m3===null))){
      if(showHeading)figure.append(node('figcaption',label));
      figure.append(node('p',t('Keine verlässlich ausgerichtete Erkennung verfügbar. Das Originalbild ist separat verfügbar.','No reliably aligned recognition image is available. The original image is available separately.'),'recognition-unavailable muted small'));
      return figure;
    }
    const img=node('img');img.alt=label;
    img.addEventListener('error',()=>figure.replaceChildren(node('p',t('Bild nicht mehr verfügbar.','Image no longer available.'),'muted small')),{once:true});
    if(showHeading)figure.append(node('figcaption',label));figure.append(img);
    img.src=resourceUrl(path+'/attempts/'+encodeURIComponent(attempt.observation_id)+'/diagnostic/'+kind);
    return figure;
  }
  function details(attempt,revealed=false){
    const area=node('div',undefined,'attempt-images');
    const show=()=>{area.dataset.imagesOpen='true';area.replaceChildren(imageFigure(attempt,'original'),imageFigure(attempt,'overlay'));};
    if(revealed)show();else area.append(control(t('Diagnosebilder anzeigen','Show diagnostic images'),()=>{if(current())show();}));
    return area;
  }
  function photoBlock(a,previous,acceptedId){
    const block=section(previous?t('Vorheriges gespeichertes Bild','Previous retained image'):t('Letztes Bild','Latest image'),'photo-block');
    const head=node('div',undefined,'photo-header');head.append(block.firstChild);block.append(head);
    if(!a){block.append(node('p',t('Kein Bild für den letzten Versuch verfügbar.','No image available for the latest attempt.'),'reading-image empty muted'));return block;}
    const segmented=node('div',undefined,'segmented'),picture=node('div',undefined,'reading-image');
    const original=control(t('Original','Original'),()=>choose('original'));
    const overlay=control(t('Erkennung','Recognition'),()=>choose('overlay'));
    function choose(kind){original.setAttribute('aria-pressed',String(kind==='original'));overlay.setAttribute('aria-pressed',String(kind==='overlay'));picture.replaceChildren(imageFigure(a,kind,false));}
    segmented.append(original,overlay);head.append(segmented);choose('overlay');block.append(picture);
    const attachedStatus=a.status==='accepted'&&a.observation_id!==acceptedId?node('span',t('Bestätigter Versuch (Messwert nicht verfügbar)','Accepted attempt (reading unavailable)'),'history-status is-neutral'):badge(a);
    const caption=node('div',undefined,'photo-caption');caption.append(node('span',time(a.completed_at_ms),'muted small'),attachedStatus);block.append(caption);
    if(previous)block.append(node('p',t('Der jüngste Versuch hat kein Bild. Dieses Bild stammt aus einem früheren Versuch.','The latest attempt has no image. This image belongs to an earlier attempt.'),'muted small'));
    return block;
  }
  function opticalBlock(a){
    const box=node('div',undefined,'optical-block');
    if(a.optical_hint_m3!==null){
      box.append(node('p',t('Optischer Vorschlag (nicht bestätigt)','Optical hint (not confirmed)')+': '+volume(a.optical_hint_m3),'attempt-optical-hint'));
      box.append(node('p',t('Optisch abgelesene Ziffern aus einem Bild. Keine bestätigte Messung, keine Verbrauchsberechnung.','Optically read digits from one image. Not a confirmed reading or consumption calculation.'),'muted small'));
    }
    if(a.candidate_raw_m3!==null)box.append(line(t('Kandidat (kein bestätigter Stand)','Candidate (not a confirmed reading)'),volume(a.candidate_raw_m3)));
    if(a.reason==='clock_unverified'&&a.optical_hint_m3===null&&a.has_diagnostic)box.append(node('p',t('Kein vollständiger optischer Vorschlag verfügbar. Die Diagnosebilder zeigen die Auswertung.','No complete optical hint available. The diagnostic images show the evaluation.'),'muted small'));
    return box;
  }
  function attemptDetails(a){
    const detail=node('div',undefined,'history-detail');
    detail.append(line(t('Grund','Reason'),reasonText(a.reason,language)),line(t('Fehler in Folge','Consecutive failures'),a.consecutive_failures));
    if(a.duration_ms!==null)detail.append(line(t('Dauer','Duration'),a.duration_ms+' ms'));
    if(a.stage_timings_ms){
      const labels={camera:t('Kamera','Camera'),preparation:t('Vorbereitung/Ausrichtung','Preparation/alignment'),
        recognition:t('Erkennung','Recognition'),unmeasured:t('Übriges / ungemessen','Other / unmeasured')};
      const stages=Object.entries(a.stage_timings_ms),stageText=stages.map(([stage,ms])=>labels[stage]+' '+ms+' ms').join(' · ');
      if(a.duration_ms>0){
        const bar=node('div',undefined,'history-timing-bar');bar.setAttribute('role','img');
        bar.setAttribute('aria-label',t('Aufteilung der Gesamtdauer: ','Breakdown of total duration: ')+stageText);
        for(const [stage,ms] of stages){
          const part=node('span',undefined,'history-timing-part stage-'+stage);
          part.style.width=(100*ms/a.duration_ms)+'%';part.title=labels[stage]+': '+ms+' ms';bar.append(part);
        }
        detail.append(bar);
      }
      const legend=node('p',t('Laufzeiten: ','Stage times: '),'small history-timing-legend');
      stages.forEach(([stage,ms],i)=>{if(i)legend.append(document.createTextNode(' · '));legend.append(node('span',labels[stage]+' '+ms+' ms','history-timing-key stage-'+stage));});
      detail.append(legend);
      detail.append(node('p',t('Übriges enthält z. B. Bildabstände, Wartezeiten und nicht separat gemessene Verarbeitung. Datenbankspeicherung und spätere Diagnosen sind nicht in der Gesamtdauer enthalten.','Other includes e.g. frame spacing, waits and processing not timed separately. Database recording and later diagnostics are excluded from the total.'),'muted small'));
    }

    if(a.quality_ppm!==null)detail.append(line(t('Qualität (Score, keine Wahrscheinlichkeit)','Quality (score, not a probability)'),new Intl.NumberFormat(locale,{maximumFractionDigits:2}).format(a.quality_ppm/10000)+' / 100'));
    if(a.reason==='clock_unverified')detail.append(node('p',t('Die Zeitprüfung schützt die Messungen. Prüfe die Zeitsynchronisation des Hosts; diese Meldung allein beweist keine falsche Uhrzeit.','Clock continuity protects readings. Check host time synchronization; this message alone does not prove that the clock is wrong.'),'muted small'));
    return detail;
  }
  function overview(v){
    const grid=node('div',undefined,'overview-a'),summary=node('div',undefined,'reading-summary');
    const last=section(t('Letzte Messung','Last reading'));
    const readoutActions=node('div',undefined,'readout-actions');
    const r=v.last_accepted,a=v.latest_attempt;
    if(r){last.append(node('p',t('Bestätigter Zählerstand','Confirmed meter reading'),'readout-label'));readoutActions.append(node('p',volume(r.raw_m3),'readout'));}
    else readoutActions.append(node('p',t('Noch keine bestätigte Messung','No confirmed reading yet'),'readout empty'));
    manualButton=control(t('Jetzt Messwert aktualisieren','Update reading now'),()=>requestNow());manualButton.className='primary reading-update';
    const iconSlot=node('span',undefined,'reading-action-icon');iconSlot.setAttribute('aria-hidden','true');
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','reading-reload-icon');svg.setAttribute('fill','none');svg.setAttribute('stroke','currentColor');svg.setAttribute('stroke-width','2');svg.setAttribute('stroke-linecap','round');svg.setAttribute('stroke-linejoin','round');
    const reload=document.createElementNS('http://www.w3.org/2000/svg','path');reload.setAttribute('d','M20 11a8 8 0 1 0-2 6M20 4v7h-7');svg.append(reload);
    iconSlot.append(svg,node('span',undefined,'reading-spinner'));manualButton.prepend(iconSlot);
    const action=node('div',undefined,'reading-now');action.append(manualButton);
    updateManualButton();
    readoutActions.append(action);last.append(readoutActions,manualStatus);
    if(r)last.append(line(t('Messzeitpunkt','Reading time'),time(r.observed_at_ms)));
    if(r?.operational_policy_id===V2_CONTEXT_POLICY&&r.context_assisted===true){
      const provenance=node('p',undefined,'context-assisted-summary');
      provenance.append(contextMarker(contextMatches(r,a)?contextLabel:t('Letzte bestätigte Messung: ','Last confirmed: ')+contextLabel));
      const raw=contextScore(r,a);if(raw!==null)provenance.append(node('span',t('Niedrigster Rohscore: ','Minimum raw score: ')+formattedRawScore(raw),'small'));
      last.append(provenance);
    }
    if(isBootstrap(r)){
      const provenance=node('p',undefined,'partial-corroboration-summary');
      provenance.append(bootstrapMarker(bootstrapMatches(r,a)?bootstrapLabel:t('Letzte bestätigte Messung: ','Last confirmed: ')+bootstrapLabel));
      const score=bootstrapScore(r,a);if(score)provenance.append(node('span',t('Letzte Walze: ','Last roller: ')+score,'small'));
      last.append(provenance);
    }
    if(isRoller(r)){
      const provenance=node('p',undefined,'partial-corroboration-summary');
      provenance.append(rollerMarker(rollerMatches(r,a)?rollerLabel:t('Letzte bestätigte Messung: ','Last confirmed: ')+rollerLabel));
      const proof=rollerProof(r,a);if(proof)provenance.append(node('span',rollerScoreText(proof),'small'));
      last.append(provenance);
    }
    if(isPartial(r)){
      const provenance=node('p',undefined,'partial-corroboration-summary');
      provenance.append(partialMarker(partialMatches(r,a)?partialLabel:t('Letzte bestätigte Messung: ','Last confirmed: ')+partialLabel));
      const proof=partialProof(r,a);if(proof)provenance.append(node('span',partialScoreText(proof),'small'),node('span',partialCaptureText(proof),'small'));
      last.append(provenance);
    }
    // The total/time above comes only from the last accepted event. The
    // status and actual elapsed duration always describe the newest attempt,
    // including failed attempts after a valid reading. Never reuse an earlier
    // accepted duration or imply that an unmatched attempt has a reading.
    if(a){
      const confirmed=a.status==='accepted'&&a.observation_id===r?.observation_id;
      const kind=confirmed?'confirmed':a.status==='accepted'?'neutral':statusKind(a);
      const label=confirmed?t('Erfolgreiche Messung','Successful reading'):
        a.status==='accepted'?t('Bestätigter Versuch (Messwert nicht verfügbar)','Accepted attempt (reading unavailable)'):
        a.status==='failed'?t('Fehlgeschlagene Messung','Failed reading attempt'):
        a.status==='provisional'?t('Weitere Bestätigung nötig','Further confirmation needed'):
        kind==='diagnostic'?t('Diagnose, nicht bestätigt','Diagnostic, not confirmed'):t('Messung abgelehnt','Reading rejected');
      const duration=a.duration_ms===null?'':t(' (Dauer ',' (Duration ')+a.duration_ms+' ms)';
      const mark=node('p',undefined,confirmed?'reading-success is-confirmed':'attempt-status current-attempt-note');
      const badgeLabel=node('span',undefined,'history-status is-'+kind);
      const icon=node('span',kind==='confirmed'?'✓':kind==='diagnostic'?'!':kind==='error'?'×':'–','status-icon');icon.setAttribute('aria-hidden','true');
      badgeLabel.append(icon,label+duration);mark.append(badgeLabel);
      if(a.status!=='accepted')mark.append(node('span',reasonText(a.reason,language),'current-attempt-reason'));
      if(!confirmed&&r)mark.append(node('span',t('Letzte bestätigte Messung unverändert','Last confirmed reading unchanged'),'current-attempt-reason'));
      last.append(mark);
    }
    summary.append(last,scheduleStatus);
    if(v.resume_required)summary.append(node('p',t('Manuelle Wiederaufnahme in der Konfiguration erforderlich. Der letzte bestätigte Stand bleibt erhalten.','Manual resume is required in configuration. The last confirmed reading remains unchanged.'),'notice'));
    const diagnostic=a?.has_diagnostic?a:v.latest_diagnostic;
    grid.append(summary,photoBlock(diagnostic,!!(diagnostic&&diagnostic.observation_id!==a?.observation_id),r?.observation_id));
    content.replaceChildren(grid);
  }
  function digitEvidenceDetails(row,attempt,reading){
    const unavailable=t('Keine gespeicherten Zifferndetails verfügbar.','No retained digit evidence available.');
    if(attempt?.has_digit_evidence!==true)return node('p',unavailable,'muted small digit-evidence-unavailable');
    const disclosure=node('details',undefined,'digit-evidence-disclosure');
    disclosure.append(node('summary',t('Zifferndiagnose pro Aufnahme (V2)','Digit evidence by capture (V2)')));
    const destination=node('div',undefined,'digit-evidence-body');
    disclosure.append(destination);
    let controller=null;
    const close=()=>{controller?.abort();controller=null;destination.replaceChildren();};
    digitEvidenceClosers.set(row,()=>{disclosure.open=false;close();});
    disclosure.addEventListener('toggle',async event=>{
      if(event.target!==disclosure)return;
      if(!disclosure.open){close();return;}
      if(!current()||!disclosure.isConnected||!row.open)return;
      close();controller=new AbortController();const session=controller;
      const live=()=>current()&&row.open&&disclosure.open&&disclosure.isConnected&&controller===session&&!session.signal.aborted;
      const pending=node('p',t('Zifferndetails werden geladen.','Loading retained digit evidence.'),'muted small');pending.setAttribute('role','status');
      destination.replaceChildren(pending);
      try{
        const {showAttemptEvidence}=await import('./attempt-evidence.mjs');
        if(!live())return;
        await showAttemptEvidence({target:destination,meterId,observationId:attempt.observation_id,resourceUrl,language,
          calibrationRevision:reading?.calibration_revision??null,acquisitionRevision:reading?.acquisition_revision??null,
          expectedPolicy:reading?.operational_policy_id??null,contextRawScore:contextScore(reading,attempt),partialProof:partialProof(reading,attempt),rollerProof:rollerProof(reading,attempt),bootstrapProof:bootstrapDetail(reading,attempt),
          attemptReason:attempt.reason,attemptReasonLabel:reasonText(attempt.reason,language),isCurrent:live,signal:session.signal});
      }catch{if(live())destination.replaceChildren(node('p',unavailable,'muted small'));}
    });
    row.addEventListener('toggle',event=>{if(event.target===row&&!row.open){disclosure.open=false;close();}});
    return disclosure;
  }
  function pipelinePanel(attempt,artifact,frame,outerSignal,isCurrent){
    const panel=node('details',undefined,'r3-pipeline-disclosure digit-evidence-disclosure');
    panel.append(node('summary',t('Bildpipeline anzeigen','Show image pipeline')));
    const body=node('div',undefined,'r3-pipeline-body');panel.append(body);
    let controller=null;
    function close(){controller?.abort();controller=null;body.replaceChildren();}
    outerSignal.addEventListener('abort',close,{once:true});
    panel.addEventListener('toggle',async event=>{
      if(event.target!==panel)return;
      if(!panel.open){close();return;}
      if(!isCurrent()||!panel.isConnected)return;
      close();controller=new AbortController();const session=controller;
      const live=()=>isCurrent()&&panel.open&&panel.isConnected&&controller===session&&!session.signal.aborted;
      const timeout=setTimeout(()=>session.abort(),10000);
      body.append(node('p',t('Bildpipeline wird geladen…','Loading image pipeline…'),'muted small'));
      try{
        const {fetchValidatedPipeline}=await import('./attempt-evidence.mjs');
        const source=await fetchValidatedPipeline(path+'/attempts/'+encodeURIComponent(attempt.observation_id)+'/v3-shadow/'+artifact.frame_index+'/pipeline',resourceUrl,artifact.image_sha256,session.signal);
        if(!live())return;
        const titles={original:t('1 · Originalaufnahme','1 · Original capture'),oriented:t('2 · Gedreht (konfigurierte Orientierung)','2 · Rotated (configured orientation)'),
          aligned:t('3 · Ausgerichtet (Referenzabgleich)','3 · Aligned (reference registration)'),aligned_regions:t('4 · Walzenausschnitte','4 · Roller crops'),
          canonical_rgb:t('5 · Modell-Eingabe RGB','5 · Model input RGB'),raw_min:t('6a · Helligkeitsansicht (Raw-Min)','6a · Raw-min view'),
          chroma_soft:t('6b · Farbkontrastansicht (Chroma-Soft)','6b · Chroma-soft view'),quality_channels:t('7 · Qualitätskanäle: Raw-Min, Grau, Chroma','7 · Quality channels: raw-min, gray, chroma')};
        const gallery=node('div',undefined,'r3-pipeline-gallery'),present=new Map(artifact.stages.map(s=>[s.stage,s]));
        for(const [name,[rect]] of Object.entries(PIPELINE_STAGES)){
          const stage=present.get(name),card=node('figure',undefined,'r3-pipeline-stage stage-'+name);
          card.append(node('figcaption',titles[name]));
          const view=node('div',undefined,'r3-pipeline-view');view.style.aspectRatio=rect[2]+'/'+rect[3];
          if(stage){
            const img=node('img');img.alt=t('Gespeicherte Vorschau: ','Retained preview: ')+titles[name];
            img.style.width=(100*artifact.width/rect[2])+'%';img.style.height=(100*artifact.height/rect[3])+'%';
            img.style.left=(-100*rect[0]/rect[2])+'%';img.style.top=(-100*rect[1]/rect[3])+'%';
            img.addEventListener('error',()=>{view.classList.add('empty');view.replaceChildren(node('span',t('Vorschau nicht verfügbar.','Preview unavailable.')));},{once:true});
            img.src=source;view.append(img);
          }else{view.classList.add('empty');view.append(node('span',t('Nicht gespeichert / nicht erreicht','Not retained / not reached')));}
          card.append(view);gallery.append(card);
        }
        const note=node('p',t('Bildvorschauen aus derselben gespeicherten Aufnahme. Die Float32-Modellansichten wurden bei der Aufnahme aus den exakten RGB-Eingabedaten deterministisch rekonstruiert und für die Vorschau auf 8 Bit gerundet. Keine neue Modellvorhersage.','Display previews from the same retained capture. The float32 model views were deterministically reconstructed at capture time from the exact RGB input bytes, then rounded to 8 bits for display. No new model prediction.'),'muted small');
        const scores=node('section',undefined,'r3-pipeline-scores');scores.append(node('h4',t('8 · Erkannte Rohziffern mit Score','8 · Observed raw digits with score')));
        if(frame.wheels.length){const values=node('div',undefined,'r3-pipeline-score-grid');frame.wheels.forEach((w,i)=>{
          const item=node('div',undefined,'r3-pipeline-score');item.append(node('strong',t('Walze ','Roller ')+(i+1)),
            node('span',w.raw_class===null?'—':w.raw_class===10?'?':String(w.raw_class)),node('span',formattedRawScore(w.score_ppm),'small'));values.append(item);
        });scores.append(values);}else scores.append(node('p',t('Erkennung nicht ausgeführt: Ausrichtung fehlgeschlagen.','Recognition did not run: alignment failed.'),'muted small'));
        body.replaceChildren(note,gallery,scores);
      }catch{if(isCurrent()&&panel.open&&controller===session)body.replaceChildren(node('p',t('Gespeicherte Bildpipeline nicht verfügbar.','Retained image pipeline unavailable.'),'muted small'));}
      finally{clearTimeout(timeout);}
    });
    return panel;
  }
  function shadowDetails(row,attempt,primary=false){
    const disclosure=node('details',undefined,'digit-evidence-disclosure v3-shadow-disclosure');
    disclosure.append(node('summary',primary?t('V3 R3 Messdiagnose','V3 R3 measurement diagnostics'):t('V3 Einzelwalzen – Diagnosedetails (nicht bestätigt)','V3 individual roller diagnostics (unconfirmed)')));
    const body=node('div',undefined,'digit-evidence-body');disclosure.append(body);
    if(attempt.has_fallback_pilot)disclosure.querySelector('summary').append(node('span',t(' · Lokaler Pilot',' · Local pilot'),'small'));
    let controller=null;
    function close(){controller?.abort();controller=null;body.replaceChildren();}
    disclosure.addEventListener('toggle',async event=>{
      if(event.target!==disclosure)return;
      if(!disclosure.open){close();return;}
      if(!current()||!row.open||!disclosure.isConnected)return;
      close();controller=new AbortController();const session=controller;
      const live=()=>current()&&row.open&&disclosure.open&&controller===session&&disclosure.isConnected&&!session.signal.aborted;
      body.append(node('p',t('Vergleich wird geladen…','Loading comparison…'),'muted small'));
      try{
        const raw=await request(path+'/attempts/'+encodeURIComponent(attempt.observation_id)+'/v3-shadow','GET',undefined,session.signal);
        if(!live())return;
        const v=shadowEvidence(raw,meterId,attempt.observation_id);
        const r3=v.schema==='wmr-v3-target-r3-shadow-v1',profile=v.threshold_profile==='target-6-7-70',thresholds=shadowThresholds(v);
        const note=node('p',t('Tatsächliche optische Diagnosedaten pro Aufnahme. V3 hat keinen Mittenscore; optische Schwelle ','Actual optical diagnostic data by capture. V3 has no centre score; optical threshold ')+shadowThreshold(v)/10000+'/100.'+(profile?t(' Walzen 6 und 7: 70/100.',' Rollers 6 and 7: 70/100.') : ''),'muted small');
        const nodes=[note],sheetIndexes=visualArtifactFrames(v),sheetJobs=[],pipelineFrames=pipelineArtifactFrames(v);
        if(r3)nodes.push(node('p',t('Ausschnitte zeigen die gespeicherten Walzenregionen vor der Modellaufbereitung. Ältere Aufnahmen ohne gespeicherten Ausschnitt werden nicht nachträglich rekonstruiert.','Crops show retained roller regions before model preprocessing. Older captures without retained crops are not reconstructed.'),'muted small'));
        if(r3){
          try{
            const diagnostic=r3BurstDiagnostic(v,meterId,attempt.observation_id);
            const summary=node('section',undefined,'history-detail r3-burst-diagnostic');
            summary.append(node('h4',t('R3 Bildserie – unabhängig von V2','R3 burst – independent of V2')),
              node('p',t('Nur optische Diagnose, kein bestätigter Messwert und keine Weitergabe an Home Assistant.','Optical diagnostic only, not a confirmed reading and no Home Assistant output.'),'muted small'));
            const labels={profile_agreement:t('Rohziffern stimmen überein; optische Prüfungen bestanden','Raw digits agree; optical checks passed'),
              raw_agreement_only:t('Rohziffern stimmen überein; optische Prüfungen nicht vollständig bestanden','Raw digits agree; some optical checks failed'),
              disagreement:t('Rohziffern der Aufnahmen unterscheiden sich','Raw digits disagree between captures'),
              repeated_capture:t('Wiederholte Aufnahme; keine Übereinstimmung gewertet','Repeated capture; agreement not evaluated'),
              insufficient_evidence:t('Zu wenige vollständige Rohziffernfolgen','Insufficient complete raw digit sequences')};
            summary.append(node('p',labels[diagnostic.status]+' · '+diagnostic.frame_count+t(' Aufnahmen',' captures')));
            if(diagnostic.raw_digits!==undefined){
              summary.append(node('p',t('Übereinstimmende Rohziffern (nicht bestätigt): ','Matching raw digits (unconfirmed): ')+shadowDigitText(v.frames[0].wheels,'raw_class',language)),
                node('p',t('Min. Rohscore: ','Min. raw score: ')+formattedRawScore(diagnostic.min_score_ppm)+' · '+t('Min. Qualität: ','Min. quality: ')+formattedRawScore(diagnostic.min_quality_ppm),'small'));
              if(diagnostic.below_score_wheels.length)summary.append(node('p',t('Unter Rohscore-Schwelle, Walzen: ','Below raw-score threshold, rollers: ')+diagnostic.below_score_wheels.join(', '),'muted small'));
              if(diagnostic.below_quality_wheels.length)summary.append(node('p',t('Unter Qualitätsschwelle, Walzen: ','Below quality threshold, rollers: ')+diagnostic.below_quality_wheels.join(', '),'muted small'));
            }
            nodes.push(summary);
          }catch{nodes.push(node('p',t('R3-Bildserien-Diagnose nicht verfügbar.','R3 burst diagnostic unavailable.'),'muted small'));}
        }
        if(v.fallback_pilot!==undefined){
          try{
            const p=fallbackPilot(v),panel=node('section',undefined,'history-detail');
            const title=p.status==='qualified'?t('Pilot-Kandidat: zeitlich qualifiziert','Pilot candidate: temporally qualified'):
              p.status==='optical_only'?t('Pilot-Kandidat: nur optisch übereinstimmend','Pilot candidate: optical agreement only'):
              p.status==='provisional'?t('Pilot-Kandidat: vorläufig','Pilot candidate: provisional'):t('Pilot: abgelehnt','Pilot: rejected');
            panel.append(node('h4',title),node('p',t('Nur lokale Diagnose – kein bestätigter Messwert, keine Weitergabe an Home Assistant.','Local diagnostic only – not a confirmed reading, no Home Assistant output.'),'muted small'));
            if(p.raw_ml!==undefined)panel.append(node('p',volumeText(pilotVolume(p.raw_ml),language)));
            if(p.provenance?.anchor_clock_qualified===false)
              panel.append(node('p',t('Ausgangswert aus früherer Zeitbasis; UTC nur zur Plausibilitätsprüfung, keine zeitliche Qualifikation.','Anchor from an earlier clock session; UTC plausibility checks only, no temporal qualification.'),'muted small'));
            panel.append(node('p',pilotReasonText(p.reason,language),'small'));
            if(p.captures)for(const [i,c] of p.captures.entries())
              panel.append(node('p',t('Bildserie ','Burst ')+(Math.floor(i/2)+1)+' · '+t('Aufnahme ','Capture ')+(i%2+1)+' · '+timestampText(c.utc_ms,language)+' · '+t('Sequenz ','Sequence ')+c.sequence,'small'));
            nodes.push(panel);
          }catch{nodes.push(node('p',t('Pilot-Diagnose nicht verfügbar.','Pilot diagnostic unavailable.'),'muted small'));}
        }

        if(r3)nodes.push(node('p',t('V3 R3 · unabhängige Qualitätsprüfung: 97/100','V3 R3 · independent quality check: 97/100'),'muted small'));
        for(const [index,f] of v.frames.entries()){
          const box=node('section',undefined,'history-detail');
          box.append(node('h4',t('Aufnahme ','Capture ')+(index+1)+' · '+t('Sequenz ','Sequence ')+f.sequence));
          const pipeline=pipelineFrames.find(x=>x.frame_index===index);
          if(pipeline)box.append(pipelinePanel(attempt,pipeline,f,session.signal,live));
          else if(r3)box.append(node('p',t('Keine Bildpipeline gespeichert.','No retained image pipeline.'),'muted small'));
          if(!f.wheels.length){box.append(node('p',f.reason==='alignment_failed'?t('Ausrichtung nicht bestanden','Alignment failed'):t('Ausgerichtetes Bild nicht verfügbar','Aligned image unavailable'),'muted small'));nodes.push(box);continue;}
          const labels={visible_digit:t('Optisch erkannt','Optically recognised'),below_threshold:t('Unter Schwelle','Below threshold'),unknown_class:t('Unbekannte Klasse','Unknown class'),tied_class:t('Mehrdeutige Klasse','Tied class'),quality_rejected:t('Qualitätsprüfung nicht bestanden','Quality check failed')};
          const summary=shadowDigitText(f.wheels,'candidate',language),rawSummary=shadowDigitText(f.wheels,'raw_class',language);
          box.append(node('p',(r3?t('Optische Ziffernfolge (nach Prüfungen): ','Optical digit sequence (after checks): '):t('Optische Ziffernfolge (über Schwelle): ','Optical digit sequence (above threshold): '))+summary));
          if(rawSummary!==summary)box.append(node('p',(r3?t('Rohziffern (auch abgelehnte): ','Raw digit sequence (including rejected): '):t('Rohziffern (auch unter Schwelle): ','Raw digit sequence (including below threshold): '))+rawSummary,'muted small'));
          const grid=node('div',undefined,'digit-evidence-grid'),crops=[];
          const hasSheet=sheetIndexes.includes(index),cropUnavailable=t('Ausschnitt nicht verfügbar.','Crop unavailable.');
          for(const [i,w] of f.wheels.entries()){
            const item=node('div',undefined,'digit-evidence-card'+(w.reason==='visible_digit'?'':' digit-evidence-card-failed'));
            item.append(node('strong',t('Walze ','Roller ')+(i+1)),node('p','10^'+w.exponent+' m³','muted small'));
            if(r3){const crop=node('div',hasSheet?t('Ausschnitt wird geladen.','Loading crop.'):cropUnavailable,'digit-evidence-crop empty');crops.push(crop);item.append(crop);}
            item.append(node('p',t('Rohklasse: ','Raw class: ')+(w.raw_class===null?'—':w.raw_class===10?'?':w.raw_class)),node('p',formattedRawScore(w.score_ppm)+' · '+labels[w.reason],'small'));
            if(profile)item.append(node('p',t('Optische Schwelle: ','Optical threshold: ')+thresholds[i]/10000+'/100','small'));
            if(r3)item.append(node('p',t('Qualität: ','Quality: ')+formattedRawScore(w.quality_known_ppm),'small'));
            grid.append(item);
          }
          box.append(grid);nodes.push(box);
          if(hasSheet)sheetJobs.push({index,crops,cropUnavailable});
        }
        body.replaceChildren(...nodes);
        if(sheetJobs.length){
          const timeout=setTimeout(()=>session.abort(),15000);
          try{
            const {fetchValidatedSheet}=await import('./attempt-evidence.mjs');
            // One same-origin bounded JPEG request per retained frame, never
            // one request per roller. Tile positions match the persisted sheet.
            for(const {index,crops,cropUnavailable} of sheetJobs){
              if(!live())break;
              try{
                const source=await fetchValidatedSheet(path+'/attempts/'+encodeURIComponent(attempt.observation_id)+'/v3-shadow/'+index+'/sheet',resourceUrl,session.signal);
                if(!live())break;
                for(const [i,tile] of crops.entries()){
                  const img=node('img');img.alt=t('Ausgerichteter Ausschnitt für Walze ','Aligned visual crop for roller ')+(i+1);
                  img.style.left=(-i*100)+'%';
                  img.addEventListener('error',()=>{tile.classList.add('empty');tile.replaceChildren(node('span',cropUnavailable));},{once:true});
                  img.src=source;tile.classList.remove('empty');tile.replaceChildren(img);
                }
              }catch{if(body.isConnected&&disclosure.open&&controller===session)for(const tile of crops)tile.replaceChildren(node('span',cropUnavailable));}
            }
          }catch{/* Optional image rendering never removes retained score evidence. */}finally{
            clearTimeout(timeout);
            if(body.isConnected&&disclosure.open&&controller===session)for(const {crops,cropUnavailable} of sheetJobs)for(const tile of crops)
              if(!tile.querySelector('img'))tile.replaceChildren(node('span',cropUnavailable));
          }
        }
      }catch{if(live())body.replaceChildren(node('p',t('V3-Vergleich nicht verfügbar.','V3 comparison unavailable.'),'muted small'));}
    });
    row.addEventListener('toggle',event=>{if(event.target===row&&!row.open){disclosure.open=false;close();}});
    return disclosure;
  }
  function historyRow(r,a,date,previous){
    const row=node('details',undefined,'history-row');row.dataset.observationId=(r??a).observation_id;
    row.open=previous?.open===true;
    const clock=new Intl.DateTimeFormat(locale,{timeStyle:'short'});
    const header=node('summary');header.append(node('time',clock.format(new Date(date)),'history-time muted'));
    const acceptedStatus=r?{status:'accepted',reason:isBootstrap(r)?'manual_bootstrap_burst':isRoller(r)?'roller_corroborated_burst':'coherent_complete_burst',optical_hint_m3:null}:a;
    const eventBadge=!r&&a.status==='accepted'?node('span',t('Bestätigter Versuch (Messwert nicht verfügbar)','Accepted attempt (reading unavailable)'),'history-status is-neutral'):badge(acceptedStatus);
    // Only a matching attempt supplies its reason. Never manufacture an
    // acceptance reason for a historical reading whose attempt was pruned.
    const reason=a&&(!r||a.status==='accepted')?reasonText(a.reason,language):'';
    header.append(eventBadge,node('span',reason,'history-reason muted'));
    if(r?.context_assisted)header.append(contextMarker());
    if(isPartial(r))header.append(partialMarker());
    if(isRoller(r))header.append(rollerMarker());
    if(isBootstrap(r)){header.append(bootstrapMarker());const score=bootstrapScore(r,a);if(score)header.append(node('span',t('Letzte Walze: ','Last roller: ')+score,'history-model-score partial-corroboration-marker'));}
    const roller=rollerProof(r,a);if(roller){const label=node('span',rollerScoreText(roller),'history-model-score partial-corroboration-marker');label.title=rollerExplanation;header.append(label);}
    const partial=partialProof(r,a);if(partial){const label=node('span',partialScoreText(partial),'history-model-score partial-corroboration-marker');label.title=partialExplanation;header.append(label);}
    const assistedScore=contextScore(r,a);
    if(assistedScore!==null){const label=node('span',t('Rohscore min. ','Min. raw score ')+formattedRawScore(assistedScore),'history-model-score context-assisted-marker');label.title=contextExplanation;header.append(label);}
    const modelScore=r&&a?.status==='accepted'&&a.model_score_ppm!==null&&r.operational_policy_id===V2_OPERATIONAL_POLICY;
    const modelScoreExplanation=t('Niedrigster Rohscore der Ziffernerkennung; keine kalibrierte Wahrscheinlichkeit oder Sicherheitsgarantie.','Lowest raw digit-model score; not a calibrated probability or safety guarantee.');
    if(modelScore){
      const score=new Intl.NumberFormat(locale,{maximumFractionDigits:2}).format(a.model_score_ppm/10000)+' / 100';
      const label=node('span',t('Modellscore','Model score')+' '+score,'history-model-score muted');
      label.title=modelScoreExplanation;label.setAttribute('aria-label',label.textContent+'. '+modelScoreExplanation);header.append(label);
    }
    header.append(node('span',r?volume(r.raw_m3):a.status==='accepted'?'-':volume(a.optical_hint_m3??a.candidate_raw_m3),'history-value'));
    const chevron=node('span',undefined,'history-chevron');chevron.setAttribute('aria-hidden','true');header.append(chevron);
    row.append(header);
    if(r){const detail=node('div',undefined,'history-detail');detail.append(line(t('Zählerstand','Meter reading'),volume(r.raw_m3)),node('p',time(r.observed_at_ms),'muted small'));if([V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_PARTIAL_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY,R3_PRIMARY_POLICY,R3_SINGLE_POLICY].includes(r.operational_policy_id))detail.append(line(t('Messrichtlinie','Measurement policy'),r.operational_policy_id));if(modelScore)detail.append(node('p',modelScoreExplanation,'muted small'));if(r.context_assisted)detail.append(node('p',contextExplanation,'muted small'));if(isPartial(r)){if(partial)detail.append(node('p',partialCaptureText(partial),'small'));detail.append(node('p',partialExplanation,'muted small'));}if(isRoller(r)){if(roller){detail.append(node('p',rollerCaptureText(roller),'small'));detail.append(node('p',t('Walzenquellen (Aufnahme 1 / 2 / beide): ','Roller sources (capture 1 / 2 / both): ')+roller.roller_sources.map(v=>v===3?t('beide','both'):String(v)).join(' · '),'small'));}detail.append(node('p',rollerExplanation,'muted small'));}if(isBootstrap(r))detail.append(node('p',bootstrapExplanation,'muted small'));row.append(detail);}
    if(a){row.append(attemptDetails(a));if(a.status!=='accepted')row.append(opticalBlock(a));if(a.has_diagnostic)row.append(details(a,previous?.querySelector('.attempt-images')?.dataset.imagesOpen==='true'));}
    if(a?.has_digit_evidence===true||a?.has_v3_shadow!==true)row.append(digitEvidenceDetails(row,a,r));
    if(a?.has_v3_shadow===true)row.append(shadowDetails(row,a,isR3Policy(r?.operational_policy_id)||a.reason==='r3_requires_second_burst'));
    const footer=node('div',undefined,'history-row-footer');
    footer.append(control(t('Details zuklappen','Collapse details'),()=>{
      row.open=false;header.focus({preventScroll:true});header.scrollIntoView({block:'nearest'});
    }));row.append(footer);
    return row;
  }
  function histories(v,force=false){
    if(!force&&lastHistory&&JSON.stringify(v)===JSON.stringify(lastHistory))return;
    lastHistory=v;
    if(!historyList){
      historyList=node('div',undefined,'history-list');historySelect=node('select');historySelect.setAttribute('aria-label',t('Verlauf filtern','Filter history'));
      for(const [key,label] of [['all',t('Alle Einträge','All entries')],['confirmed',t('Bestätigte Messungen','Confirmed readings')],['diagnostic',t('Diagnosen','Diagnostics')],['error',t('Fehler','Failures')]]){
        const option=node('option',label);option.value=key;historySelect.append(option);
      }
      historySelect.value=historyFilter;historySelect.addEventListener('change',()=>{historyFilter=historySelect.value;histories(lastHistory,true);historySelect.focus();});
      content.replaceChildren(historySelect,historyList);
    }
    // Join only by observation identity; an accepted attempt without a retained
    // event does not supply an authoritative confirmed reading. Unchanged
    // rows keep their DOM, disclosures, focus and already loaded images.
    const attempts=new Map(v.attempts.map(a=>[a.observation_id,a]));
    const rows=v.readings.map(r=>({r,a:attempts.get(r.observation_id),date:r.observed_at_ms}));
    const acceptedIds=new Set(v.readings.map(r=>r.observation_id));
    for(const a of v.attempts)if(!acceptedIds.has(a.observation_id))rows.push({a,date:a.completed_at_ms});
    rows.sort((a,b)=>b.date-a.date);
    const scroller=panel.closest('#meter-panel')??document.scrollingElement;
    const scrollTop=scroller?.scrollTop??0,viewportTop=scroller?.getBoundingClientRect().top??0;
    const anchor=scrollTop>0?[...historyList.querySelectorAll('.history-row')].find(row=>row.getBoundingClientRect().bottom>viewportTop):null;
    const anchorId=anchor?.dataset.observationId,anchorTop=anchor?.getBoundingClientRect().top;
    const focused=historyList.contains(document.activeElement)?document.activeElement:null;
    const desired=[],liveIds=new Set(),liveGroups=new Set();
    if(!v.readings.length)desired.push(node('p',t('Keine Messungen vorhanden.','No readings available.'),'muted small'));
    if(!rows.length)desired.push(node('p',t('Keine Versuche vorhanden.','No attempts available.'),'muted small'));
    let lastDate=null,shown=0;
    const day=new Intl.DateTimeFormat(locale,{dateStyle:'long'});
    for(const {r,a,date} of rows){
      const id=(r??a).observation_id;liveIds.add(id);
      const kind=r?'confirmed':a.status==='accepted'?'diagnostic':statusKind(a);
      const signature=JSON.stringify({r,a,date});let entry=historyRows.get(id);
      // Do not fetch diagnostic images for rows filtered out and never opened.
      if(historyFilter!=='all'&&historyFilter!==kind)continue;
      if(entry&&entry.signature!==signature){const old=entry.row;digitEvidenceClosers.get(old)?.();entry={signature,row:historyRow(r,a,date,old)};historyRows.set(id,entry);}
      if(!entry){entry={signature,row:historyRow(r,a,date)};historyRows.set(id,entry);}
      shown++;
      const group=day.format(new Date(date));liveGroups.add(group);
      if(group!==lastDate){if(!historyGroups.has(group))historyGroups.set(group,node('h3',group,'history-date'));desired.push(historyGroups.get(group));lastDate=group;}
      desired.push(entry.row);
    }
    if(rows.length&&!shown)desired.push(node('p',t('Keine passenden Einträge.','No matching entries.'),'muted small'));
    for(const id of historyRows.keys())if(!liveIds.has(id)){digitEvidenceClosers.get(historyRows.get(id).row)?.();historyRows.delete(id);}
    for(const group of historyGroups.keys())if(!liveGroups.has(group))historyGroups.delete(group);
    // Reconcile in place. Insert a new record before old ones without
    // detaching the same rows (and without re-requesting their images).
    for(const [i,child] of desired.entries())if(historyList.children[i]!==child)historyList.insertBefore(child,historyList.children[i]??null);
    while(historyList.children.length>desired.length){const el=historyList.lastElementChild;digitEvidenceClosers.get(el)?.();el.remove();}
    if(focused?.isConnected&&document.activeElement!==focused)focused.focus({preventScroll:true});
    if(scroller&&scrollTop>0){const retained=historyRows.get(anchorId)?.row;if(retained?.isConnected)scroller.scrollTop+=retained.getBoundingClientRect().top-anchorTop;else scroller.scrollTop=scrollTop;}
  }
  async function requestNow(){
    if(!current()||!manualAvailable()||manualPending||pending||!lastSnapshot)return;
    manualPending=true;clearTimeout(timer);reportRefresh();
    manualStatus.textContent=t('Messversuch wird angefordert.','Requesting a measurement attempt.');
    let scheduled=false;
    try{
      const config=await request(path+'/configuration');
      if(!current())return; // do not acquire after navigating away during readback
      if(!object(config)||config.id!==meterId||!integer(config.revision)||!object(config.operation)||config.operation.enabled!==true){
        manualStatus.textContent=t('Anforderung nicht verfügbar. Prüfe, ob geplante Messungen aktiviert sind und die Konfiguration aktuell ist.','Request unavailable. Check that scheduled measurements are enabled and the configuration is current.');return;
      }
      const result=await request(path+'/reading/request-now','POST',{expected_revision:config.revision});
      if(!current())return;
      if(!object(result)||result.meter_id!==meterId||result.status!=='scheduled'||!Object.hasOwn(result,'anchor_observation_id')||
        !(result.anchor_observation_id===null||typeof result.anchor_observation_id==='string'&&idPattern.test(result.anchor_observation_id)))throw new Error('invalid scheduling response');
      const anchor=result.anchor_observation_id?.toLowerCase()??null;
      scheduled=true;
      manualStatus.textContent=t('Angefordert. Warte auf einen neu gespeicherten Versuch.','Requested. Waiting for a newer stored attempt.');
      // The server anchors the latest committed observation at the scheduling
      // instant. A normal attempt may have completed since our last browser
      // snapshot. An anchor match is not a newer attempt. Even a different
      // observation is not necessarily the requested attempt (e.g. after a
      // configuration change or restart), so never claim completion here.
      const deadline=Date.now()+60000;
      while(current()&&Date.now()<deadline){
        const v=await fetchView();
        if(!current()||!v)return;
        if(v.latest_attempt&&v.latest_attempt.observation_id.toLowerCase()!==anchor){
          manualStatus.textContent=t('Angefordert. Ein neu gespeicherter Versuch ist sichtbar; die Zuordnung zur Anforderung ist nicht bestätigt.','Requested. A newer stored attempt is displayed; it is not confirmed as the requested attempt.');return;
        }
        await new Promise(resolve=>setTimeout(resolve,2000));
      }
      if(current())manualStatus.textContent=t('Angefordert; noch kein neu gespeicherter Versuch sichtbar. Der Messstatus wird automatisch aktualisiert.','Requested; no newer stored attempt visible yet. The reading status updates automatically.');
    }catch(error){if(current()){
      manualStatus.textContent=scheduled?t('Angefordert; Messstatus konnte nicht geladen werden. Er wird automatisch erneut abgerufen.','Requested; reading status could not be loaded. An automatic status retry follows.'):
        error?.status===409?t('Anforderung nicht verfügbar. Prüfe die Konfiguration, den laufenden Versuch oder die Zeitplanung.','Request unavailable. Check configuration, an ongoing attempt, or scheduling.'):
        t('Anforderung nicht bestätigt. Messstatus prüfen, bevor du es erneut versuchst.','Request not confirmed. Check the reading status before retrying.');
    }}finally{manualPending=false;if(current()){reportRefresh();scheduleRefresh();}}
  }
  function scheduleRefresh(){
    clearTimeout(timer);timer=null;
    if(current()&&!pending&&!manualPending)timer=setTimeout(()=>{timer=null;if(current()&&!document.hidden)load();else if(current())scheduleRefresh();},30000);
  }
  async function fetchView(){
    const controller=new AbortController();viewController=controller;pending=true;reportRefresh();
    if(lastSuccessMs===null)status.textContent=t('Wird geladen.','Loading.');
    try{
      const value=await request(path+(history?'/history?limit=100':'/reading'),'GET',undefined,controller.signal);
      if(!current())return null;
      const parsed=history?historySnapshot(value,meterId):readingSnapshot(value,meterId);
      if(history)histories(parsed);else displaySnapshot(parsed);
      // Browser-local time of successful validated view data, never a camera
      // timestamp nor the time a request was started.
      lastSuccessMs=Date.now();refreshFailed=false;status.textContent='';return parsed;
    }catch(error){
      if(current()){
        refreshFailed=true;
        status.textContent=lastSuccessMs===null?t('Messdaten konnten nicht geladen werden. Der Status wird automatisch erneut abgerufen.','Reading data could not be loaded. An automatic status retry follows.'):
          t('Aktualisierung fehlgeschlagen. Die zuletzt geladenen Daten werden angezeigt.','Refresh failed. Showing previously fetched data.');
      }
      throw error;
    }finally{if(viewController===controller)viewController=null;pending=false;reportRefresh();}
  }
  async function load(){
    if(!current()||pending||manualPending)return;
    clearTimeout(timer);timer=null;
    // The History graph has its own read-only request and failure state.
    // It never delays or changes the main history/reading refresh result.
    chart?.refresh();
    try{await fetchView();}catch{/* stale status already displayed; retry on timer */}
    finally{scheduleRefresh();}
  }
  panel.disposeRefresh=()=>{disposed=true;clearTimeout(timer);timer=null;viewController?.abort();chart?.dispose();for(const entry of historyRows.values())digitEvidenceClosers.get(entry.row)?.();};
  if(registerRefresh)registerRefresh(load);
  queueMicrotask(()=>{if(current()&&!document.hidden)load();else{reportRefresh();scheduleRefresh();}});return panel;

}

// A fresh manual baseline and an explicit continuity review are separate from accepted readings.
export function resumeReview({config,language='en',request,isCurrent=()=>true,eligible=()=>false}){
  const t=(de,en)=>language==='de'?de:en;
  const panel=node('section',undefined,'resume-review');
  const current=()=>panel.isConnected&&isCurrent();
  const path='/api/v1/meters/'+encodeURIComponent(config.id);
  let busy=false;
  async function load(){
    try{
      const v=readingSnapshot(await request(path+'/reading'),config.id);
      if(!current()||!v.resume_required)return;
      panel.append(node('h2',t('Manuelle Wiederaufnahme','Manual replacement or resume')),node('p',t('Bisherige bestätigte Messungen bleiben unverändert. Der neue Zählerstand (z. B. 0 bei einem neuen Zähler) ist ein manueller Ausgangspunkt, keine Messung. Erst eine neue bestätigte Kameramessung wird übermittelt.','Previous confirmed readings remain unchanged. The new meter display (e.g. 0 for a new meter) is a manual starting point, not a reading. Only a new confirmed camera reading is published.'),'muted small'));
      if(!v.last_accepted||!v.manual_baseline_confirmed||!v.manual_event_id||v.manual_baseline_m3===null||v.manual_baseline_m3!==config.operation.baseline_m3||!eligible()){
        panel.append(node('p',t('Speichere zuerst einen ausdrücklich bestätigten neuen manuellen Ausgangspunkt bei deaktivierten geplanten Messungen.','First store an explicitly confirmed fresh manual baseline with scheduled measurements disabled.'),'notice'));return;
      }
      panel.append(node('p',`${t('Letzter bestätigter Zählerstand','Last confirmed meter reading')}: ${volumeText(v.last_accepted.raw_m3,language)}`),node('p',`${t('Neuer manueller Rohstand','New manual raw display')}: ${volumeText(v.manual_baseline_m3,language)}`));
      const check=node('input');check.type='checkbox';check.id='resume-confirm';
      const label=node('label',undefined,'calibration-check');label.htmlFor=check.id;label.append(check,t('Ich bestätige die manuelle Wiederaufnahme ohne zusätzlichen Verbrauch.','I confirm manual resume without adding consumption.'));
      const status=node('p','', 'muted small');status.setAttribute('role','status');
      const confirm=control(t('Wiederaufnahme bestätigen','Confirm resume'),async()=>{
        if(!current()||!eligible()||busy||!check.checked)return;
        busy=true;confirm.disabled=true;check.disabled=true;
        try{
          const result=readingSnapshot(await request(path+'/configuration/resume','POST',{expected_revision:config.revision,reference_digest:config.reference.digest,manual_event_id:v.manual_event_id,previous_observation_id:v.last_accepted.observation_id,confirm_replacement:true}),config.id);
          if(!current())return;
          if(result.resume_required||!result.last_accepted||result.last_accepted.observation_id!==v.last_accepted.observation_id||result.last_accepted.raw_m3!==v.last_accepted.raw_m3)throw new Error('unconfirmed resume');
          status.textContent=t('Wiederaufnahme bestätigt. Geplante Messungen bei Bedarf separat aktivieren und speichern.','Resume confirmed. Enable and save scheduled measurements separately if desired.');
        }catch{if(current())status.textContent=t('Wiederaufnahme nicht bestätigt. Lade die Konfiguration neu und prüfe den Stand vor einem weiteren Versuch.','Resume not confirmed. Reload configuration and review the current state before trying again.');}
      });
      confirm.disabled=true;check.addEventListener('change',()=>{confirm.disabled=!check.checked||!eligible()||busy;});
      panel.append(label,confirm,status);
    }catch{if(current())panel.append(node('p',t('Wiederaufnahme-Status nicht verfügbar.','Resume status unavailable.'),'muted small'));}
  }
  queueMicrotask(load);return panel;
}
