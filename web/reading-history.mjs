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
export function acceptedEvent(value){
  if(!identity(value)||!exactM3(value.raw_m3)||!exactM3(value.total_m3)||!epoch(value.observed_at_ms)||!token(value.calibration_revision)||!token(value.acquisition_revision))throw new Error('invalid accepted reading');
  const {observation_id,raw_m3,total_m3,observed_at_ms,calibration_revision,acquisition_revision}=value;
  return {observation_id,raw_m3,total_m3,observed_at_ms,calibration_revision,acquisition_revision};
}
export function attemptEvent(value){
  if(!identity(value)||!epoch(value.completed_at_ms)||!['accepted','rejected','provisional','failed'].includes(value.status)||typeof value.reason!=='string'||! /^[a-z0-9_]{1,64}$/.test(value.reason)||
     !(value.candidate_raw_m3===null||exactM3(value.candidate_raw_m3))||!(value.quality_ppm===null||integer(value.quality_ppm,1000000))||!integer(value.consecutive_failures)||typeof value.has_diagnostic!=='boolean')throw new Error('invalid reading attempt');
  const {observation_id,status,reason,candidate_raw_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic}=value;
  return {observation_id,status,reason,candidate_raw_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic};
}
function envelope(value,meter){if(!object(value)||typeof meter!=='string'||!idPattern.test(meter)||value.meter_id!==meter)throw new Error('mismatched meter history');}
export function readingSnapshot(value,meter){
  envelope(value,meter);
  if(!(value.manual_baseline_m3===null||exactM3(value.manual_baseline_m3))||typeof value.manual_baseline_confirmed!=='boolean'||typeof value.resume_required!=='boolean'||!(value.manual_event_id===null||integer(value.manual_event_id)))throw new Error('invalid reading snapshot');
  return {meter_id:meter,last_accepted:value.last_accepted===null?null:acceptedEvent(value.last_accepted),latest_attempt:value.latest_attempt===null?null:attemptEvent(value.latest_attempt),manual_baseline_m3:value.manual_baseline_m3,manual_baseline_confirmed:value.manual_baseline_confirmed,manual_event_id:value.manual_event_id,resume_required:value.resume_required};
}
export function historySnapshot(value,meter){
  envelope(value,meter);
  const parse=(list,mapper)=>{if(!Array.isArray(list)||list.length>100)throw new Error('invalid bounded history');const values=list.map(mapper);if(new Set(values.map(x=>x.observation_id)).size!==values.length)throw new Error('duplicate observation');return values;};
  return {meter_id:meter,readings:parse(value.readings,acceptedEvent),attempts:parse(value.attempts,attemptEvent)};
}
const reasons={
 coherent_complete_burst:['Bestätigte Bildserie','Coherent complete burst'],manual_baseline_required:['Manueller Ausgangswert erforderlich','Manual baseline required'],invalid_baseline:['Ungültiger Ausgangswert','Invalid baseline'],configuration_changed:['Konfiguration geändert','Configuration changed'],clock_unverified:['Zeit nicht bestätigt','Clock unverified'],invalid_attempt:['Ungültiger Versuch','Invalid attempt'],incomplete_burst:['Bildserie unvollständig','Incomplete burst'],wrong_capture_identity:['Falsche Bildzuordnung','Capture identity mismatch'],invalid_capture_metadata:['Ungültige Bildmetadaten','Invalid capture metadata'],replayed_capture:['Wiederverwendetes Bild','Reused capture'],nonmonotonic_capture:['Bildreihenfolge ungültig','Invalid capture order'],captures_too_close:['Bilder zu dicht aufeinander','Captures too close'],burst_too_long:['Bildserie zu lang','Burst too long'],stale_capture:['Bild nicht aktuell','Stale capture'],uncertain_alignment:['Ausrichtung unsicher','Uncertain alignment'],uncertain_carry:['Ziffernübertrag unsicher','Uncertain carry'],missing_duplicate_or_foreign_region:['Ausschnitte ungültig oder fehlen','Invalid or missing regions'],unresolved_region:['Ausschnitt nicht eindeutig','Unresolved region'],invalid_region_contribution:['Ungültiger Stellenwert','Invalid region contribution'],insufficient_region_confidence:['Erkennung zu unsicher','Insufficient recognition quality'],backward_without_capacity:['Rückläufiger Stand ohne Überlaufgrenze','Backward reading without rollover capacity'],max_flow_exceeded:['Maximaler Durchfluss überschritten','Maximum flow exceeded'],unwitnessed_or_false_rollover:['Überlauf nicht bestätigt','Rollover not confirmed'],ambiguous_unobserved_wrap_count:['Anzahl Überläufe unklar','Number of rollovers unknown'],cumulative_overflow:['Gesamtstand außerhalb des Wertebereichs','Cumulative value out of range'],long_gap_requires_corroboration:['Lange Pause: weitere Bestätigung nötig','Long gap: further corroboration needed'],long_gap_wrap_requires_separate_proof:['Überlauf nach langer Pause unbestätigt','Rollover after long gap unconfirmed']
};
export const reasonText=(reason,language='en')=>(Object.hasOwn(reasons,reason)?reasons[reason]:['Unbekannter Grund','Unknown reason'])[language==='de'?0:1];
