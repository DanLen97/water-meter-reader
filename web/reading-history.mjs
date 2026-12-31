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
  // Older backends omit the hint. A hint is strictly an unconfirmed optical
  // observation associated with a retained image from a rejected attempt.
  const optical_hint_m3=Object.hasOwn(value,'optical_hint_m3')?value.optical_hint_m3:null;
  if(optical_hint_m3!==null&&(!exactM3(optical_hint_m3)||value.status!=='rejected'||!value.has_diagnostic||value.candidate_raw_m3!==null||value.quality_ppm!==null||!['clock_unverified','uncertain_alignment'].includes(value.reason)))throw new Error('invalid optical hint');
  const {observation_id,status,reason,candidate_raw_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic}=value;
  return {observation_id,status,reason,candidate_raw_m3,optical_hint_m3,quality_ppm,consecutive_failures,completed_at_ms,has_diagnostic};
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
 camera_timeout:['Zeitlimit der Kamera erreicht','Camera timed out'],camera_busy:['Kamera beschäftigt','Camera busy'],camera_connection:['Kamera nicht erreichbar','Camera connection failed'],camera_auth:['Kamera-Anmeldung fehlgeschlagen','Camera authentication failed'],camera_http:['Kamera lieferte einen HTTP-Fehler','Camera HTTP error'],image_invalid:['Ungültiges Bild','Invalid image'],image_size:['Bild zu groß','Image too large'],image_type:['Nicht unterstütztes Bildformat','Unsupported image format'],capture_error:['Bildaufnahme fehlgeschlagen','Capture failed'],capture_timeout:['Bildaufnahme dauerte zu lange','Capture timed out'],prepare_error:['Versuch konnte nicht vorbereitet werden','Attempt preparation failed'],prepare_timeout:['Vorbereitung dauerte zu lange','Attempt preparation timed out'],snapshot_stale:['Konfigurationsstand nicht mehr aktuell','Configuration snapshot stale'],configuration_review_required:['Konfiguration erneut prüfen','Configuration review required'],invalid_frame:['Ungültiges Einzelbild','Invalid frame'],evaluation_error:['Auswertung fehlgeschlagen','Evaluation failed'],evaluation_timeout:['Auswertung dauerte zu lange','Evaluation timed out'],invalid_evidence:['Ungültige Erkennungsevidenz','Invalid recognition evidence'],invalid_evaluation:['Ungültiges Auswertungsergebnis','Invalid evaluation'],scheduler_error:['Zeitplanung fehlgeschlagen','Scheduler error'],
 coherent_complete_burst:['Bestätigte Bildserie','Coherent complete burst'],manual_baseline_required:['Manueller Ausgangswert erforderlich','Manual baseline required'],invalid_baseline:['Ungültiger Ausgangswert','Invalid baseline'],configuration_changed:['Konfiguration geändert','Configuration changed'],clock_unverified:['Zeitbasis nicht für bestätigte Messungen qualifiziert','Time basis not qualified for confirmed readings'],invalid_attempt:['Ungültiger Versuch','Invalid attempt'],incomplete_burst:['Bildserie unvollständig','Incomplete burst'],wrong_capture_identity:['Falsche Bildzuordnung','Capture identity mismatch'],invalid_capture_metadata:['Ungültige Bildmetadaten','Invalid capture metadata'],replayed_capture:['Wiederverwendetes Bild','Reused capture'],nonmonotonic_capture:['Bildreihenfolge ungültig','Invalid capture order'],captures_too_close:['Bilder zu dicht aufeinander','Captures too close'],burst_too_long:['Bildserie zu lang','Burst too long'],stale_capture:['Bild nicht aktuell','Stale capture'],uncertain_alignment:['Ausrichtung unsicher','Uncertain alignment'],uncertain_carry:['Ziffernübertrag unsicher','Uncertain carry'],missing_duplicate_or_foreign_region:['Ausschnitte ungültig oder fehlen','Invalid or missing regions'],unresolved_region:['Ausschnitt nicht eindeutig','Unresolved region'],invalid_region_contribution:['Ungültiger Stellenwert','Invalid region contribution'],insufficient_region_confidence:['Erkennung zu unsicher','Insufficient recognition quality'],backward_without_capacity:['Rückläufiger Stand ohne Überlaufgrenze','Backward reading without rollover capacity'],max_flow_exceeded:['Maximaler Durchfluss überschritten','Maximum flow exceeded'],unwitnessed_or_false_rollover:['Überlauf nicht bestätigt','Rollover not confirmed'],ambiguous_unobserved_wrap_count:['Anzahl Überläufe unklar','Number of rollovers unknown'],cumulative_overflow:['Gesamtstand außerhalb des Wertebereichs','Cumulative value out of range'],long_gap_requires_corroboration:['Lange Pause: weitere Bestätigung nötig','Long gap: further corroboration needed'],long_gap_wrap_requires_separate_proof:['Überlauf nach langer Pause unbestätigt','Rollover after long gap unconfirmed']
};
export const reasonText=(reason,language='en')=>(Object.hasOwn(reasons,reason)?reasons[reason]:['Unbekannter Grund','Unknown reason'])[language==='de'?0:1];

const statusLabels={accepted:['Bestätigt','Accepted'],rejected:['Abgelehnt','Rejected'],provisional:['Weitere Bestätigung nötig','Provisional'],failed:['Fehlgeschlagen','Failed']};
const node=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
function control(label,action){const b=node('button',label);b.type='button';b.addEventListener('click',action);return b;}
export function readingPanel({meterId,language='en',history=false,request,resourceUrl,isCurrent=()=>true}){
  const t=(de,en)=>language==='de'?de:en;
  const panel=node('div',undefined,'content reading-panel');
  const heading=node('div',undefined,'history-heading');
  heading.append(node('h2',history?t('Verlauf','History'):t('Messstatus','Reading status')));
  const refresh=control(t('Aktualisieren','Refresh'),()=>load());heading.append(refresh);
  const content=node('div',undefined,'history-content');
  const status=node('p','', 'muted small history-status');status.setAttribute('role','status');
  panel.append(heading,status,content);
  const path='/api/v1/meters/'+encodeURIComponent(meterId);
  const current=()=>panel.isConnected&&isCurrent();
  const volume=value=>volumeText(value,language),time=value=>timestampText(value,language);
  let pending=false,timer=null;
  const section=(title)=>{const el=node('section',undefined,'section');el.append(node('h2',title));return el;};
  const line=(label,value)=>node('p',`${label}: ${value}`,'small');
  function details(attempt){
    const area=node('div',undefined,'attempt-images');
    const open=control(t('Diagnosebilder anzeigen','Show diagnostic images'),()=>{
      if(!current())return;open.remove();
      for(const [kind,label] of [['original',t('Originalbild','Original image')],['overlay',t('Erkennungs-Markierungen','Recognition overlay')]]){
        const figure=node('figure',undefined,'attempt-image');const img=node('img');img.alt=label;
        img.loading='lazy';img.addEventListener('error',()=>figure.replaceChildren(node('p',t('Bild nicht mehr verfügbar.','Image no longer available.'),'muted small')),{once:true});
        figure.append(node('figcaption',label),img);area.append(figure);
        img.src=resourceUrl(path+'/attempts/'+encodeURIComponent(attempt.observation_id)+'/diagnostic/'+kind);
      }
    });area.append(open);return area;
  }
  function attemptRow(a,includeImages){
    const el=node('article',undefined,'attempt-row');
    el.append(node('strong',statusLabels[a.status][language==='de'?0:1]),node('p',time(a.completed_at_ms),'muted small'),line(t('Grund','Reason'),reasonText(a.reason,language)),line(t('Fehler in Folge','Consecutive failures'),a.consecutive_failures));
    if(a.quality_ppm!==null)el.append(line(t('Qualität (Score, keine Wahrscheinlichkeit)','Quality (score, not a probability)'),new Intl.NumberFormat(language==='de'?'de-AT':'en-GB',{maximumFractionDigits:2}).format(a.quality_ppm/10000)+' / 100'));
    if(a.optical_hint_m3!==null){
      el.append(node('p',t('Optischer Vorschlag (nicht bestätigt)','Optical hint (not confirmed)')+': '+volume(a.optical_hint_m3),'attempt-optical-hint'));
      el.append(node('p',t('Optisch abgelesene Ziffern aus einem Bild. Keine bestätigte Messung, keine Verbrauchsberechnung.','Optically read digits from one image. Not a confirmed reading or consumption calculation.'),'muted small'));
    }
    if(a.candidate_raw_m3!==null)el.append(line(t('Kandidat (kein bestätigter Stand)','Candidate (not a confirmed reading)'),volume(a.candidate_raw_m3)));
    if(a.reason==='clock_unverified'){
      el.append(node('p',t('Das ist eine Sicherheitsvoraussetzung, kein Hinweis auf eine falsch eingestellte Uhr.','This is a safety requirement, not a notification that your clock is faulty.'),'muted small'));
      if(a.optical_hint_m3===null&&a.has_diagnostic)el.append(node('p',t('Kein vollständiger optischer Vorschlag verfügbar. Die Diagnosebilder zeigen die Auswertung.','No complete optical hint available. The diagnostic images show the evaluation.'),'muted small'));
    }
    if(includeImages&&a.has_diagnostic)el.append(details(a));return el;
  }
  function overview(v){
    const last=section(t('Letzte bestätigte Messung','Last confirmed reading'));
    if(v.last_accepted){const r=v.last_accepted;last.append(node('p',t('Fortlaufende Gesamtsumme','Continuous cumulative total'),'readout-label'),node('p',volume(r.total_m3),'readout'),line(t('Rohstand am Zähler','Raw meter display'),volume(r.raw_m3)),line(t('Letzter gültiger Messzeitpunkt','Last valid reading time'),time(r.observed_at_ms)));}
    else last.append(node('p','—','readout empty'),node('p',t('Noch keine bestätigte Messung','No confirmed reading yet')));
    const attempt=section(t('Letzter Versuch','Latest attempt'));
    if(v.latest_attempt)attempt.append(attemptRow(v.latest_attempt,true));
    else{
      attempt.append(node('p',t('Noch kein Versuch','No attempt yet'),'muted'));
      attempt.append(node('p',t('Prüfe in Konfiguration > Betrieb, ob geplante Diagnosen aktiviert sind. Diese erzeugen nur Diagnoseversuche, bis die Messwertübernahme qualifiziert ist.','In Configuration > Operation, check whether scheduled diagnostics are enabled. These only produce diagnostic attempts until reading acceptance is qualified.'),'muted small'));
    }
    const baseline=section(t('Manueller Ausgangswert','Manual baseline'));baseline.append(node('p',v.manual_baseline_m3===null?t('Nicht festgelegt','Not set'):volume(v.manual_baseline_m3),'readout'),node('p',t('Ein Ausgangswert ist keine aufgezeichnete Messung.','A baseline is not a recorded reading.'),'muted small'),node('p',v.manual_baseline_confirmed?t('Bestätigt','Confirmed'):t('Nicht bestätigt','Not confirmed'),'muted small'));
    if(v.resume_required)baseline.append(node('p',t('Manuelle Wiederaufnahme in der Konfiguration erforderlich. Der letzte bestätigte Stand bleibt erhalten.','Manual resume is required in configuration. The last confirmed reading remains unchanged.'),'notice'));
    content.replaceChildren(last,attempt,baseline);
  }
  function histories(v){
    const readings=section(t('Bestätigte Messungen','Accepted readings'));
    if(!v.readings.length)readings.append(node('p',t('Keine Messungen vorhanden.','No readings available.'),'muted'));
    for(const r of v.readings){const row=node('article',undefined,'attempt-row');row.append(node('strong',volume(r.total_m3)),line(t('Rohstand','Raw display'),volume(r.raw_m3)),node('p',time(r.observed_at_ms),'muted small'));readings.append(row);}
    const attempts=section(t('Versuche','Attempts'));
    if(!v.attempts.length)attempts.append(node('p',t('Keine Versuche vorhanden.','No attempts available.'),'muted'));
    for(const a of v.attempts)attempts.append(attemptRow(a,true));
    content.replaceChildren(readings,attempts);
  }
  async function load(){
    if(!current()||pending)return;
    pending=true;clearTimeout(timer);refresh.disabled=true;status.textContent=t('Wird geladen…','Loading…');
    try{
      const value=await request(path+(history?'/history?limit=100':'/reading'));
      if(!current())return;
      if(history)histories(historySnapshot(value,meterId));else overview(readingSnapshot(value,meterId));
      status.textContent='';
    }catch{if(current()){content.replaceChildren();status.textContent=t('Messdaten konnten nicht geladen werden. Bitte aktualisieren.','Reading data could not be loaded. Please refresh.');}}
    finally{pending=false;if(current()){refresh.disabled=false;if(!history)timer=setTimeout(()=>{if(current()&&!document.hidden)load();else if(current())timer=setTimeout(load,30000);},30000);}}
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
        panel.append(node('p',t('Speichere zuerst einen ausdrücklich bestätigten neuen manuellen Ausgangspunkt bei deaktivierten geplanten Diagnosen.','First store an explicitly confirmed fresh manual baseline with scheduled diagnostics disabled.'),'notice'));return;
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
          status.textContent=t('Wiederaufnahme bestätigt. Geplante Diagnosen bei Bedarf separat aktivieren und speichern.','Resume confirmed. Enable and save scheduled diagnostics separately if desired.');
        }catch{if(current())status.textContent=t('Wiederaufnahme nicht bestätigt. Lade die Konfiguration neu und prüfe den Stand vor einem weiteren Versuch.','Resume not confirmed. Reload configuration and review the current state before trying again.');}
      });
      confirm.disabled=true;check.addEventListener('change',()=>{confirm.disabled=!check.checked||!eligible()||busy;});
      panel.append(label,confirm,status);
    }catch{if(current())panel.append(node('p',t('Wiederaufnahme-Status nicht verfügbar.','Resume status unavailable.'),'muted small'));}
  }
  queueMicrotask(load);return panel;
}
