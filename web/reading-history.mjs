import {operationalMetadata,V2_OPERATIONAL_POLICY} from "./recognition-diagnostic.mjs";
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
  // Older durable events remain valid but must never acquire a fabricated
  // operational provenance tag from model status or a malformed field.
  const operational_policy_id=value.operational_policy_id===V2_OPERATIONAL_POLICY?V2_OPERATIONAL_POLICY:null;
  return {observation_id,raw_m3,total_m3,observed_at_ms,calibration_revision,acquisition_revision,...(operational_policy_id?{operational_policy_id}:{})};
}
export function attemptEvent(value){
  if(!identity(value)||!epoch(value.completed_at_ms)||!['accepted','rejected','provisional','failed'].includes(value.status)||typeof value.reason!=='string'||! /^[a-z0-9_]{1,64}$/.test(value.reason)||
     !(value.candidate_raw_m3===null||exactM3(value.candidate_raw_m3))||!(value.quality_ppm===null||integer(value.quality_ppm,1000000))||!integer(value.consecutive_failures)||typeof value.has_diagnostic!=='boolean')throw new Error('invalid reading attempt');
  // Older backends omit the hint. A hint is strictly an unconfirmed optical
  // observation associated with a retained image from a rejected attempt.
  const optical_hint_m3=Object.hasOwn(value,'optical_hint_m3')?value.optical_hint_m3:null;
  if(optical_hint_m3!==null&&(!exactM3(optical_hint_m3)||value.status!=='rejected'||!value.has_diagnostic||value.candidate_raw_m3!==null||value.quality_ppm!==null||!['clock_unverified','uncertain_alignment'].includes(value.reason)))throw new Error('invalid optical hint');
  const {observation_id,status,reason,candidate_raw_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic}=value;
  return {observation_id,status,reason,candidate_raw_m3,optical_hint_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic};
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
 coherent_complete_burst:['Bestätigte Bildserie','Coherent complete burst'],burst_reading_disagreement:['Bildserie zeigt unterschiedliche Zählerstände','Burst shows different meter readings'],manual_baseline_required:['Manueller Ausgangswert erforderlich','Manual baseline required'],invalid_baseline:['Ungültiger Ausgangswert','Invalid baseline'],configuration_changed:['Konfiguration geändert','Configuration changed'],clock_unverified:['Zeitbasis nicht für bestätigte Messungen qualifiziert','Time basis not qualified for confirmed readings'],invalid_attempt:['Ungültiger Versuch','Invalid attempt'],incomplete_burst:['Bildserie unvollständig','Incomplete burst'],wrong_capture_identity:['Falsche Bildzuordnung','Capture identity mismatch'],invalid_capture_metadata:['Ungültige Bildmetadaten','Invalid capture metadata'],replayed_capture:['Wiederverwendetes Bild','Reused capture'],nonmonotonic_capture:['Bildreihenfolge ungültig','Invalid capture order'],captures_too_close:['Bilder zu dicht aufeinander','Captures too close'],burst_too_long:['Bildserie zu lang','Burst too long'],stale_capture:['Bild nicht aktuell','Stale capture'],uncertain_alignment:['Ausrichtung unsicher','Uncertain alignment'],uncertain_carry:['Ziffernübertrag unsicher','Uncertain carry'],missing_duplicate_or_foreign_region:['Ausschnitte ungültig oder fehlen','Invalid or missing regions'],unresolved_region:['Ausschnitt nicht eindeutig','Unresolved region'],invalid_region_contribution:['Ungültiger Stellenwert','Invalid region contribution'],insufficient_region_confidence:['Erkennung zu unsicher','Insufficient recognition quality'],backward_without_capacity:['Rückläufiger Stand ohne Überlaufgrenze','Backward reading without rollover capacity'],max_flow_exceeded:['Maximaler Durchfluss überschritten','Maximum flow exceeded'],unwitnessed_or_false_rollover:['Überlauf nicht bestätigt','Rollover not confirmed'],ambiguous_unobserved_wrap_count:['Anzahl Überläufe unklar','Number of rollovers unknown'],cumulative_overflow:['Gesamtstand außerhalb des Wertebereichs','Cumulative value out of range'],long_gap_requires_corroboration:['Lange Pause: weitere Bestätigung nötig','Long gap: further corroboration needed'],long_gap_wrap_requires_separate_proof:['Überlauf nach langer Pause unbestätigt','Rollover after long gap unconfirmed']
};
export const reasonText=(reason,language='en')=>(Object.hasOwn(reasons,reason)?reasons[reason]:['Unbekannter Grund','Unknown reason'])[language==='de'?0:1];

const statusLabels={accepted:['Bestätigt','Accepted'],rejected:['Abgelehnt','Rejected'],provisional:['Weitere Bestätigung nötig','Provisional'],failed:['Fehlgeschlagen','Failed']};
const node=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
function control(label,action){const b=node('button',label);b.type='button';b.addEventListener('click',action);return b;}
export function readingPanel({meterId,language='en',history=false,request,resourceUrl,isCurrent=()=>true,onHistory,onAcquisitionStatus,paused=false}){
  const t=(de,en)=>language==='de'?de:en;
  const panel=node('div',undefined,'content reading-panel');
  const heading=node('div',undefined,'history-heading');
  heading.append(node('h2',history?t('Verlauf','History'):t('Messstatus','Reading status')));
  const refresh=history?control(t('Aktualisieren','Refresh'),()=>load()):null;if(refresh)heading.append(refresh);
  const content=node('div',undefined,'history-content');
  const status=node('p','', 'muted small reading-load-status');status.setAttribute('role','status');
  panel.append(heading,status,content);
  const path='/api/v1/meters/'+encodeURIComponent(meterId);
  const current=()=>panel.isConnected&&isCurrent();
  const volume=value=>volumeText(value,language),time=value=>timestampText(value,language);
  const locale=language==='de'?'de-AT':'en-GB';
  let pending=false,timer=null,manualPending=false,manualButton=null,lastSnapshot=null,historyFilter='all';
  // Only a live scheduled state can accept an ordinary request-now. A
  // legacy backend that does not advertise scheduling may fall back to the
  // selected meter configuration, but malformed/unavailable status cannot.
  const manualAvailable=()=>lastSnapshot?.schedule_source==='legacy'?paused===false:lastSnapshot?.schedule_source==='live'&&lastSnapshot.schedule.state==='scheduled';
  const manualTitle=()=>{
    if(manualAvailable())return '';
    if(lastSnapshot?.schedule_source==='legacy'&&paused===true)return t('Geplante Messungen sind deaktiviert.','Scheduled measurements are paused.');
    const reasons={paused:t('Geplante Messungen sind deaktiviert.','Scheduled measurements are paused.'),running:t('Ein Messversuch läuft bereits.','A measurement attempt is already running.'),due:t('Ein geplanter Messversuch ist bereits fällig.','A scheduled measurement attempt is already due.'),retry_wait:t('Eine Wiederholung ist bereits geplant.','A retry is already scheduled.'),corroboration_wait:t('Ein weiterer Messversuch ist bereits geplant.','A corroborating measurement attempt is already scheduled.')};
    return lastSnapshot?.schedule_source==='live'&&Object.hasOwn(reasons,lastSnapshot.schedule.state)?reasons[lastSnapshot.schedule.state]:t('Betriebsstatus nicht verfügbar.','Acquisition status unavailable.');
  };
  const legacyPausedBadge=node('span',t('Geplante Messungen deaktiviert','Scheduled measurements paused'),'history-status is-neutral');legacyPausedBadge.hidden=true;
  const scheduleStatus=node('section',undefined,'schedule-status');scheduleStatus.setAttribute('aria-label',t('Nächster geplanter Messversuch','Next planned measurement attempt'));
  const scheduleHeading=node('h3',t('Nächster geplanter Messversuch','Next planned measurement attempt'));
  const scheduleState=node('p','', 'schedule-state');scheduleState.setAttribute('aria-live','polite');
  const scheduleDetail=node('p','', 'muted small schedule-detail');
  const scheduleTime=node('p','', 'muted small schedule-time');
  scheduleStatus.append(scheduleHeading,scheduleState,scheduleDetail,scheduleTime);
  const modelStatus=node('p',t('Messmodell wird geprüft.','Checking measurement model.'),'muted small operational-model-status');
  modelStatus.setAttribute('aria-live','polite');
  let modelPending=false;
  async function refreshModelStatus(){
    if(history||modelPending||!current())return;
    modelPending=true;
    try{
      const meta=operationalMetadata(await request('/api/v1/recognition-engine','GET'));
      if(!current())return;
      if(!meta){modelStatus.textContent=t('Keine freigegebene V2-Messrichtlinie gemeldet. Versuche können reine Diagnosen bleiben.','No approved V2 measurement policy reported. Attempts may remain diagnostic only.');return;}
      const scope=t('Nur acht bestätigte Walzen ohne Zeiger; jede Messung muss alle Prüfungen bestehen.','Eight confirmed rollers without dials only; each reading must pass all checks.');
      const ready=!meta.available?t('V2-Messmodell ausgefallen. Keine neuen V2-Messwerte möglich.','V2 measurement model unavailable. No new V2 readings possible.'):
        meta.clock_ready?t('V2-Messrichtlinie aktiv; Zeitkontinuität bereit.','V2 measurement policy active; clock continuity ready.'):
        t('V2-Messmodell vorhanden. Zeitprüfung läuft oder wurde unterbrochen; Host-Zeitsynchronisation prüfen.','V2 measurement model available. Clock continuity is warming up or interrupted; check host time synchronization.');
      modelStatus.textContent=ready+' '+scope+' ('+meta.policy_id+')';
    }catch{if(current())modelStatus.textContent=t('Status des Messmodells nicht verfügbar.','Measurement model status unavailable.');}
    finally{modelPending=false;}
  }
  const manualStatus=node('p','', 'muted small reading-request-status');manualStatus.setAttribute('role','status');
  const section=(title,className='section')=>{const el=node('section',undefined,className);el.append(node('h2',title));return el;};
  const line=(label,value)=>node('p',`${label}: ${value}`,'small');
  function durationText(ms){
    const parts=[];let remaining=ms;
    for(const [unit,de,en] of [[86400000,'T','d'],[3600000,'Std.','h'],[60000,'Min.','min']]){
      const count=Math.floor(remaining/unit);remaining%=unit;if(count)parts.push(count+' '+t(de,en));
    }
    if(remaining||!parts.length){const secs=new Intl.NumberFormat(locale,{maximumFractionDigits:3,useGrouping:false}).format(remaining/1000);parts.push(secs+' '+t('Sek.','sec'));}
    return parts.join(' ');
  }
  function updateSchedule(schedule){
    const labels={paused:t('Pausiert','Paused'),unavailable:t('Nicht verfügbar','Unavailable'),running:t('Läuft','Running'),due:t('Fällig','Due'),scheduled:t('Geplant','Scheduled'),retry_wait:t('Warte auf Wiederholung','Waiting to retry'),corroboration_wait:t('Warte auf weiteren Messversuch','Waiting for corroboration')};
    const future=futureScheduleStates.has(schedule.state);
    if(scheduleState.textContent!==labels[schedule.state])scheduleState.textContent=labels[schedule.state];
    scheduleDetail.textContent=future?t('Noch '+durationText(schedule.next_attempt_in_ms)+' beim letzten Statusabruf.','Remaining at last status read: '+durationText(schedule.next_attempt_in_ms)+'.'):
      t('Der Zeitplan allein ist keine bestätigte Messung.','The schedule alone is not a confirmed reading.');
    scheduleTime.textContent=future?(schedule.next_attempt_at_ms===null?t('Server-Uhrzeit nicht verfügbar.','Server clock unavailable.'):
      t('Server-Uhrzeit (ungefähr, nicht qualifiziert; lokale Anzeige): ','Server clock (approximate, not qualified; local display): ')+time(schedule.next_attempt_at_ms))+' '+t('Keine bestätigte Messung.','Not a confirmed reading.') : '';
    legacyPausedBadge.hidden=lastSnapshot?.schedule_source!=='legacy'||paused!==true;
    if(lastSnapshot?.schedule_source==='live'&&schedule.state!=='unavailable'&&onAcquisitionStatus)onAcquisitionStatus(schedule.state!=='paused');
    if(manualButton){manualButton.disabled=!manualAvailable()||manualPending||pending;manualButton.title=manualTitle();}
  }
  function displaySnapshot(next){
    // Schedule readback changes continuously even when the evidence does not.
    // Preserve the expanded last attempt, selected image and scroll on a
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
  function imageFigure(attempt,kind){
    const label=kind==='original'?t('Originalbild','Original image'):t('Erkennungs-Markierungen','Recognition overlay');
    const figure=node('figure',undefined,'attempt-image');const img=node('img');img.alt=label;
    img.addEventListener('error',()=>figure.replaceChildren(node('p',t('Bild nicht mehr verfügbar.','Image no longer available.'),'muted small')),{once:true});
    figure.append(node('figcaption',label),img);
    img.src=resourceUrl(path+'/attempts/'+encodeURIComponent(attempt.observation_id)+'/diagnostic/'+kind);
    return figure;
  }
  function details(attempt){
    const area=node('div',undefined,'attempt-images');
    const open=control(t('Diagnosebilder anzeigen','Show diagnostic images'),()=>{
      if(!current())return;open.remove();area.append(imageFigure(attempt,'original'),imageFigure(attempt,'overlay'));
    });area.append(open);return area;
  }
  function photoBlock(a,previous){
    const block=section(previous?t('Vorheriges gespeichertes Bild','Previous retained image'):t('Letztes Bild','Latest image'),'photo-block');
    const head=node('div',undefined,'photo-header');head.append(block.firstChild);block.append(head);
    if(!a){block.append(node('p',t('Kein Bild für den letzten Versuch verfügbar.','No image available for the latest attempt.'),'reading-image empty muted'));return block;}
    const segmented=node('div',undefined,'segmented'),picture=node('div',undefined,'reading-image');
    const original=control(t('Original','Original'),()=>choose('original'));
    const overlay=control(t('Erkennung','Recognition'),()=>choose('overlay'));
    function choose(kind){original.setAttribute('aria-pressed',String(kind==='original'));overlay.setAttribute('aria-pressed',String(kind==='overlay'));picture.replaceChildren(imageFigure(a,kind));}
    segmented.append(original,overlay);head.append(segmented);choose('overlay');block.append(picture);
    const caption=node('div',undefined,'photo-caption');caption.append(node('span',t('Versuch: ','Attempt: ')+time(a.completed_at_ms),'muted small'),badge(a));block.append(caption);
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
    if(a.quality_ppm!==null)detail.append(line(t('Qualität (Score, keine Wahrscheinlichkeit)','Quality (score, not a probability)'),new Intl.NumberFormat(locale,{maximumFractionDigits:2}).format(a.quality_ppm/10000)+' / 100'));
    if(a.reason==='clock_unverified')detail.append(node('p',t('Die Zeitprüfung schützt die Messungen. Prüfe die Zeitsynchronisation des Hosts; diese Meldung allein beweist keine falsche Uhrzeit.','Clock continuity protects readings. Check host time synchronization; this message alone does not prove that the clock is wrong.'),'muted small'));
    return detail;
  }
  function overview(v){
    const grid=node('div',undefined,'overview-a'),summary=node('div',undefined,'reading-summary');
    const last=section(t('Letzte bestätigte Messung','Last confirmed reading'));
    const readoutActions=node('div',undefined,'readout-actions');
    const r=v.last_accepted;
    if(r){last.append(node('p',t('Fortlaufende Gesamtsumme','Continuous cumulative total'),'readout-label'));readoutActions.append(node('p',volume(r.total_m3),'readout'));}
    else readoutActions.append(node('p',t('Noch keine bestätigte Messung','No confirmed reading yet'),'readout empty'));
    manualButton=control(t('Jetzt Messwert aktualisieren','Update reading now'),()=>requestNow());manualButton.className='primary';manualButton.disabled=!manualAvailable()||manualPending||pending;
    const action=node('div',undefined,'reading-now');action.append(manualButton);
    manualButton.title=manualTitle();
    readoutActions.append(action);last.append(readoutActions,manualStatus);
    if(r)last.append(line(t('Rohstand am Zähler','Raw meter display'),volume(r.raw_m3)),line(t('Letzter gültiger Messzeitpunkt','Last valid reading time'),time(r.observed_at_ms)));
    if(r?.operational_policy_id===V2_OPERATIONAL_POLICY)last.append(line(t('Messrichtlinie','Measurement policy'),r.operational_policy_id));
    summary.append(last);
    const a=v.latest_attempt;
    const meterStatus=node('div',undefined,'attempt-status');
    meterStatus.append(legacyPausedBadge);
    meterStatus.append(badge(a));
    if(a)meterStatus.append(node('p',reasonText(a.reason,language),'small'),node('p',time(a.completed_at_ms),'muted small'));
    summary.append(meterStatus,scheduleStatus,modelStatus);
    if(a){
      if(a.status!=='accepted')summary.append(opticalBlock(a));
      const attempt=node('details',undefined,'last-attempt');attempt.append(node('summary',t('Letzter Versuch','Latest attempt')));attempt.append(attemptDetails(a));
      if(onHistory)attempt.append(control(t('Im Verlauf anzeigen','View in history'),()=>{if(current())onHistory();}));summary.append(attempt);
    }else summary.append(node('p',t('Prüfe in Konfiguration > Betrieb, ob geplante Messungen aktiviert sind. Ein Versuch wird erst nach bestandenen Prüfungen als Messung gespeichert.','In Configuration > Operation, check whether scheduled measurements are enabled. An attempt is accepted only after it passes all checks.'),'muted small'));
    if(v.resume_required)summary.append(node('p',t('Manuelle Wiederaufnahme in der Konfiguration erforderlich. Der letzte bestätigte Stand bleibt erhalten.','Manual resume is required in configuration. The last confirmed reading remains unchanged.'),'notice'));
    const diagnostic=a?.has_diagnostic?a:v.latest_diagnostic;
    grid.append(summary,photoBlock(diagnostic,!!(diagnostic&&diagnostic.observation_id!==a?.observation_id)));
    content.replaceChildren(grid);
  }
  function histories(v){
    const list=node('div',undefined,'history-list');
    const filter=node('select');filter.setAttribute('aria-label',t('Verlauf filtern','Filter history'));
    for(const [key,label] of [['all',t('Alle Einträge','All entries')],['confirmed',t('Bestätigte Messungen','Confirmed readings')],['diagnostic',t('Diagnosen','Diagnostics')],['error',t('Fehler','Failures')]]){
      const option=node('option',label);option.value=key;filter.append(option);
    }
    filter.value=historyFilter;filter.addEventListener('change',()=>{historyFilter=filter.value;histories(v);content.querySelector('select')?.focus();});
    // Join only by observation identity; an accepted attempt without a retained
    // accepted event does not supply an authoritative cumulative reading.
    const attempts=new Map(v.attempts.map(a=>[a.observation_id,a]));
    const rows=v.readings.map(r=>({r,a:attempts.get(r.observation_id),date:r.observed_at_ms}));
    const acceptedIds=new Set(v.readings.map(r=>r.observation_id));
    for(const a of v.attempts)if(!acceptedIds.has(a.observation_id))rows.push({a,date:a.completed_at_ms});
    rows.sort((a,b)=>b.date-a.date);
    if(!v.readings.length)list.append(node('p',t('Keine Messungen vorhanden.','No readings available.'),'muted small'));
    if(!rows.length)list.append(node('p',t('Keine Versuche vorhanden.','No attempts available.'),'muted small'));
    let lastDate=null,shown=0;
    const day=new Intl.DateTimeFormat(locale,{dateStyle:'long'}),clock=new Intl.DateTimeFormat(locale,{timeStyle:'short'});
    for(const {r,a,date} of rows){
      const kind=r?'confirmed':a.status==='accepted'?'diagnostic':statusKind(a);
      if(historyFilter!=='all'&&historyFilter!==kind)continue;shown++;
      const group=day.format(new Date(date));if(group!==lastDate){list.append(node('h3',group,'history-date'));lastDate=group;}
      const row=node('details',undefined,'history-row');
      const header=node('summary');header.append(node('time',clock.format(new Date(date)),'history-time muted'));
      const acceptedStatus=r?{status:'accepted',reason:'coherent_complete_burst',optical_hint_m3:null}:a;
      const eventBadge=!r&&a.status==='accepted'?node('span',t('Bestätigter Versuch (Messwert nicht verfügbar)','Accepted attempt (reading unavailable)'),'history-status is-neutral'):badge(acceptedStatus);
      // Only a matching attempt supplies its reason. Never manufacture an
      // acceptance reason for a historical reading whose attempt was pruned.
      const reason=a&&(!r||a.status==='accepted')?reasonText(a.reason,language):'';
      header.append(eventBadge,node('span',reason,'history-reason muted'),node('span',r?volume(r.total_m3):a.status==='accepted'?'-':volume(a.optical_hint_m3??a.candidate_raw_m3),'history-value'));
      row.append(header);
      if(r){const detail=node('div',undefined,'history-detail');detail.append(line(t('Rohstand','Raw display'),volume(r.raw_m3)),node('p',time(r.observed_at_ms),'muted small'));if(r.operational_policy_id===V2_OPERATIONAL_POLICY)detail.append(line(t('Messrichtlinie','Measurement policy'),r.operational_policy_id));row.append(detail);}
      if(a){row.append(attemptDetails(a));if(a.status!=='accepted')row.append(opticalBlock(a));if(a.has_diagnostic)row.append(details(a));}
      list.append(row);
    }
    if(rows.length&&!shown)list.append(node('p',t('Keine passenden Einträge.','No matching entries.'),'muted small'));
    content.replaceChildren(filter,list);
  }
  async function requestNow(){
    if(!current()||!manualAvailable()||manualPending||pending||!lastSnapshot)return;
    manualPending=true;clearTimeout(timer);manualButton.disabled=true;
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
        const v=readingSnapshot(await request(path+'/reading'),meterId);
        if(!current())return;
        displaySnapshot(v);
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
    }}finally{manualPending=false;if(current()){manualButton.disabled=!manualAvailable();scheduleRefresh();}}
  }
  function scheduleRefresh(){clearTimeout(timer);if(!history)timer=setTimeout(()=>{if(current()&&!document.hidden)load();else if(current())scheduleRefresh();},30000);}
  async function load(){
    if(!current()||pending||manualPending)return;
    pending=true;clearTimeout(timer);refreshModelStatus();if(manualButton)manualButton.disabled=true;if(refresh)refresh.disabled=true;if(history||!lastSnapshot)status.textContent=t('Wird geladen.','Loading.');
    try{
      const value=await request(path+(history?'/history?limit=100':'/reading'));
      if(!current())return;
      if(history)histories(historySnapshot(value,meterId));else displaySnapshot(readingSnapshot(value,meterId));
      status.textContent='';
    }catch{if(current()){lastSnapshot=null;content.replaceChildren();status.textContent=history?t('Messdaten konnten nicht geladen werden. Bitte aktualisieren.','Reading data could not be loaded. Please refresh.'):t('Messdaten konnten nicht geladen werden. Der Status wird automatisch erneut abgerufen.','Reading data could not be loaded. An automatic status retry follows.');}}
    finally{pending=false;if(current()){if(manualButton)manualButton.disabled=!manualAvailable()||manualPending;if(refresh)refresh.disabled=false;scheduleRefresh();}}
  }
  queueMicrotask(load);return panel;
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
      panel.append(node('h2',t('Manuelle Wiederaufnahme','Manual replacement or resume')),node('p',t('Die bisherige bestätigte Gesamtsumme und Historie bleiben unverändert. Der neue Rohstand ist ein manueller Ausgangspunkt, keine Messung oder zusätzlicher Verbrauch.','The previous confirmed cumulative total and history remain unchanged. The new raw display is a manual starting point, not a reading or additional consumption.'),'muted small'));
      if(!v.last_accepted||!v.manual_baseline_confirmed||!v.manual_event_id||v.manual_baseline_m3===null||v.manual_baseline_m3!==config.operation.baseline_m3||!eligible()){
        panel.append(node('p',t('Speichere zuerst einen ausdrücklich bestätigten neuen manuellen Ausgangspunkt bei deaktivierten geplanten Messungen.','First store an explicitly confirmed fresh manual baseline with scheduled measurements disabled.'),'notice'));return;
      }
      panel.append(node('p',`${t('Bisherige bestätigte Gesamtsumme','Previous confirmed cumulative total')}: ${volumeText(v.last_accepted.total_m3,language)}`),node('p',`${t('Neuer manueller Rohstand','New manual raw display')}: ${volumeText(v.manual_baseline_m3,language)}`));
      const check=node('input');check.type='checkbox';check.id='resume-confirm';
      const label=node('label',undefined,'calibration-check');label.htmlFor=check.id;label.append(check,t('Ich bestätige die manuelle Wiederaufnahme ohne zusätzlichen Verbrauch.','I confirm manual resume without adding consumption.'));
      const status=node('p','', 'muted small');status.setAttribute('role','status');
      const confirm=control(t('Wiederaufnahme bestätigen','Confirm resume'),async()=>{
        if(!current()||!eligible()||busy||!check.checked)return;
        busy=true;confirm.disabled=true;check.disabled=true;
        try{
          const result=readingSnapshot(await request(path+'/configuration/resume','POST',{expected_revision:config.revision,reference_digest:config.reference.digest,manual_event_id:v.manual_event_id,previous_observation_id:v.last_accepted.observation_id,confirm_replacement:true}),config.id);
          if(!current())return;
          if(result.resume_required||!result.last_accepted||result.last_accepted.observation_id!==v.last_accepted.observation_id||result.last_accepted.total_m3!==v.last_accepted.total_m3)throw new Error('unconfirmed resume');
          status.textContent=t('Wiederaufnahme bestätigt. Geplante Messungen bei Bedarf separat aktivieren und speichern.','Resume confirmed. Enable and save scheduled measurements separately if desired.');
        }catch{if(current())status.textContent=t('Wiederaufnahme nicht bestätigt. Lade die Konfiguration neu und prüfe den Stand vor einem weiteren Versuch.','Resume not confirmed. Reload configuration and review the current state before trying again.');}
      });
      confirm.disabled=true;check.addEventListener('change',()=>{confirm.disabled=!check.checked||!eligible()||busy;});
      panel.append(label,confirm,status);
    }catch{if(current())panel.append(node('p',t('Wiederaufnahme-Status nicht verfügbar.','Resume status unavailable.'),'muted small'));}
  }
  queueMicrotask(load);return panel;
}
