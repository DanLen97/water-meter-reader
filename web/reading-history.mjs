// Read-only presentation: never promote candidate values or manual baselines to accepted history.
const idPattern=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const exactMl=value=>typeof value==='string'&&/^(0|[1-9][0-9]{0,18})$/.test(value)&&BigInt(value)<=9223372036854775807n;
const epoch=value=>Number.isSafeInteger(value)&&value>=0&&value<=253402300799999;
const integer=(value,max=Number.MAX_SAFE_INTEGER)=>Number.isSafeInteger(value)&&value>=0&&value<=max;
const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const identity=(value,meter)=>object(value)&&idPattern.test(meter)&&value.meter_id===meter&&typeof value.observation_id==='string'&&idPattern.test(value.observation_id);
export function volumeText(value,language='en'){
  if(!exactMl(value))return '—';
  const ml=BigInt(value),fraction=(ml%1000000n).toString().padStart(6,'0').replace(/0+$/,'');
  return `${ml/1000000n}${fraction?(language==='de'?',':'.')+fraction:''} m³`;
}
export function timestampText(value,language='en'){
  if(!epoch(value))return '—';
  return new Intl.DateTimeFormat(language==='de'?'de-AT':'en-GB',{dateStyle:'medium',timeStyle:'medium'}).format(new Date(value));
}
export function acceptedEvent(value,meter){
  if(!identity(value,meter)||!exactMl(value.raw_ml)||!exactMl(value.total_ml)||!epoch(value.observed_at_ms))throw new Error('invalid accepted reading');
  return {meter_id:meter,observation_id:value.observation_id,raw_ml:value.raw_ml,total_ml:value.total_ml,observed_at_ms:value.observed_at_ms};
}
export function attemptEvent(value,meter){
  if(!identity(value,meter)||!epoch(value.completed_at_ms)||!['accepted','rejected','provisional','failed'].includes(value.status)||typeof value.reason!=='string'||! /^[a-z0-9_]{1,64}$/.test(value.reason)||
     !(value.candidate_raw_ml===null||exactMl(value.candidate_raw_ml))||!(value.quality_ppm===null||integer(value.quality_ppm,1000000))||!integer(value.consecutive_failures)||typeof value.has_diagnostic!=='boolean')throw new Error('invalid reading attempt');
  const {observation_id,status,reason,candidate_raw_ml,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic}=value;
  return {meter_id:meter,observation_id,status,reason,candidate_raw_ml,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic};
}
const reasons={
 coherent_complete_burst:['Bestätigte Bildserie','Coherent complete burst'],manual_baseline_required:['Manueller Ausgangswert erforderlich','Manual baseline required'],invalid_baseline:['Ungültiger Ausgangswert','Invalid baseline'],configuration_changed:['Konfiguration geändert','Configuration changed'],clock_unverified:['Zeit nicht bestätigt','Clock unverified'],invalid_attempt:['Ungültiger Versuch','Invalid attempt'],incomplete_burst:['Bildserie unvollständig','Incomplete burst'],wrong_capture_identity:['Falsche Bildzuordnung','Capture identity mismatch'],invalid_capture_metadata:['Ungültige Bildmetadaten','Invalid capture metadata'],replayed_capture:['Wiederverwendetes Bild','Reused capture'],nonmonotonic_capture:['Bildreihenfolge ungültig','Invalid capture order'],captures_too_close:['Bilder zu dicht aufeinander','Captures too close'],burst_too_long:['Bildserie zu lang','Burst too long'],stale_capture:['Bild nicht aktuell','Stale capture'],uncertain_alignment:['Ausrichtung unsicher','Uncertain alignment'],uncertain_carry:['Ziffernübertrag unsicher','Uncertain carry'],missing_duplicate_or_foreign_region:['Ausschnitte ungültig oder fehlen','Invalid or missing regions'],unresolved_region:['Ausschnitt nicht eindeutig','Unresolved region'],invalid_region_contribution:['Ungültiger Stellenwert','Invalid region contribution'],insufficient_region_confidence:['Erkennung zu unsicher','Insufficient recognition quality'],backward_without_capacity:['Rückläufiger Stand ohne Überlaufgrenze','Backward reading without rollover capacity'],max_flow_exceeded:['Maximaler Durchfluss überschritten','Maximum flow exceeded'],unwitnessed_or_false_rollover:['Überlauf nicht bestätigt','Rollover not confirmed'],ambiguous_unobserved_wrap_count:['Anzahl Überläufe unklar','Number of rollovers unknown'],cumulative_overflow:['Gesamtstand außerhalb des Wertebereichs','Cumulative value out of range'],long_gap_requires_corroboration:['Lange Pause: weitere Bestätigung nötig','Long gap: further corroboration needed'],long_gap_wrap_requires_separate_proof:['Überlauf nach langer Pause unbestätigt','Rollover after long gap unconfirmed']
};
export const reasonText=(reason,language='en')=>(Object.hasOwn(reasons,reason)?reasons[reason]:['Unbekannter Grund','Unknown reason'])[language==='de'?0:1];
