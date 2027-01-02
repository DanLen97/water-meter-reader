import {uiIcon} from './ui-icons.mjs';
// A diagnostic presentation only. Never derives a complete reading or mutates a meter.
const reasonLabels={
  window_geometry_invalid:['Ungültige Fenstergeometrie','Invalid window geometry'],
  window_center_unmatched:['Walzenmitte passt nicht zum Fenster','Window center unmatched'],
  window_digit_uncertain:['Ziffer im Fenster unsicher','Window digit uncertain'],
  window_phase_uncertain:['Walzenphase im Fenster unsicher','Window phase uncertain'],
  window_digit_phase_disagree:['Ziffer und Walzenphase widersprüchlich','Window digit and phase disagree'],
  window_center_offset_invalid:['Walzenmitte außerhalb der gültigen Rasterzelle','Wheel center outside valid grid cell'],
  window_center_ambiguous:['Walzenmitte nicht eindeutig','Window center ambiguous'],
  phase_engine_unavailable:['Lokales Phasenmodell nicht verfügbar','Local phase model unavailable'],
  insufficient_contrast:['Zu wenig Kontrast','Insufficient contrast'],
  occlusion_or_unreadable:['Verdeckt oder nicht lesbar','Occluded or unreadable'],
  glare_or_occlusion:['Spiegelung oder Verdeckung','Glare or occlusion'],
  blur_or_low_detail:['Unscharf oder zu wenig Details','Blur or low detail'],
  invalid_phase_distribution:['Ungültige Phasenverteilung','Invalid phase distribution'],
  low_phase_mass:['Phasenscore zu gering','Phase score too low'],
  near_transition_boundary:['Nahe Ziffernübergang','Near digit transition'],
  phase_peak_disagrees:['Phasenspitze widersprüchlich','Phase peak disagrees'],
  observed_settled:['Ruhende Ziffer erkannt','Settled digit observed'],
  observed_adjacent_transition:['Ziffernübergang erkannt','Adjacent digit transition observed'],
  context_mismatch:['Bildkontext stimmt nicht überein','Image context mismatch'],
  context_outside_reference:['Benachbarter Bildkontext fehlt','Adjacent image context unavailable'],
  reference_unavailable:['Referenz nicht verfügbar','Reference unavailable'],
  settled_candidate:['Lokaler Kandidat','Local candidate'],
  partial_or_clipped:['Teilweise sichtbare oder abgeschnittene Ziffer','Partial or clipped digit'],
  geometry_invalid:['Ungültiger Ausschnitt','Invalid crop geometry'],
  image_quality:['Unzureichende Bildqualität','Insufficient image quality'],
  polarity_ambiguous:['Hell/Dunkel nicht eindeutig','Ink polarity is ambiguous'],
  unreadable:['Nicht lesbar','Unreadable'],
  low_confidence:['Unsichere Erkennung','Uncertain recognition'],
  engine_unavailable:['Erkennung nicht verfügbar','Recognition unavailable'],
  unsupported_crop:['Nicht unterstützter Ausschnitt','Unsupported crop'],
  alignment_unavailable:['Ausrichtung nicht verfügbar','Alignment unavailable'],
  ambiguous:['Mehrdeutige Erkennung','Ambiguous recognition'],
  glare:['Spiegelung','Glare'],
  missing_needle:['Zeiger nicht erkennbar','Needle not visible'],
  near_boundary:['Nahe Zifferngrenze','Near digit boundary'],
  candidate:['Lokaler Kandidat','Local candidate'],
  boundary_ambiguous:['Nahe Zifferngrenze (auch 9 zu 0)','Near digit boundary (including 9 to 0)'],
  alignment_canvas_mismatch:['Ausrichtung passt nicht zur Referenz','Alignment does not match reference'],
  invalid_dial_value:['Ungültiger Zeigerwert','Invalid dial value'],
  possible_glare:['Mögliche Spiegelung','Possible glare'],
  needle_missing_or_low_contrast:['Zeiger fehlt oder zu wenig Kontrast','Needle missing or low contrast'],
  weak_or_occluded_radial_support:['Zeiger schwach sichtbar oder verdeckt','Weak or occluded needle evidence'],
  competing_radial_peaks:['Mehrere mögliche Zeigerrichtungen','Competing needle directions'],
  broad_angle_peak:['Winkel nicht eindeutig','Angle is not definite'],
  invalid_angle_evidence:['Ungültige Winkelauswertung','Invalid angle evidence']
};
const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const finite=(value,min,max)=>typeof value==='number'&&Number.isFinite(value)&&value>=min&&value<=max;
const nullable=(value,test)=>value===null||test(value);
const angle=value=>finite(value,0,360);
const digit=value=>Number.isInteger(value)&&value>=0&&value<=9;
const phaseIndex=value=>Number.isInteger(value)&&value>=0&&value<=99;
const adjacent=value=>Array.isArray(value)&&value.length===2&&digit(value[0])&&value[1]===(value[0]+1)%10;
// Inspect bounded SOF dimensions before handing untrusted bytes to an image decoder.
function safeCrop(value){
  if(value===null)return true;
  if(typeof value!=='string'||value.length>174764||value.length%4!==0||!/^\/9j\/[A-Za-z0-9+/]*={0,2}$/.test(value))return false;
  try{
    const bytes=atob(value),octet=i=>bytes.charCodeAt(i),word=i=>octet(i)*256+octet(i+1);
    if(bytes.length>131072||word(0)!==0xffd8)return false;
    for(let i=2;i+4<bytes.length;){
      if(octet(i++)!==255)return false;
      while(i<bytes.length&&octet(i)===255)i++;
      const marker=octet(i++);
      if(marker===0xda||marker===0xd9)return false;
      const length=word(i);
      if(length<2||i+length>bytes.length)return false;
      if([0xc0,0xc1,0xc2,0xc3,0xc5,0xc6,0xc7,0xc9,0xca,0xcb,0xcd,0xce,0xcf].includes(marker)){
        if(length<8)return false;
        const h=word(i+3),w=word(i+5);
        return h>0&&h<=256&&w>0&&w<=256;
      }
      i+=length;
    }
  }catch{return false;}
  return false;
}
// Treat model identity as an opaque, bounded identifier; no provider/model-specific UI logic.
const validModelId=value=>typeof value==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$/.test(value);
// Only the documented exact reviewed V2 capability may be presented as
// operational. This is read-only metadata, never client qualification.
export const V2_OPERATIONAL_POLICY='own-window-rollover-v2-static-burst-v1';
export const R3_PRIMARY_POLICY='own-target-r3-two-burst-primary-v1';
export const R3_SINGLE_POLICY='own-target-r3-single-burst-primary-v1';
export const isR3Policy=value=>value===R3_PRIMARY_POLICY||value===R3_SINGLE_POLICY;
export const V2_CONTEXT_POLICY='own-window-rollover-v2-static-burst-physics-context-v1';
export const V2_PARTIAL_POLICY='own-window-rollover-v2-static-burst-last-center-absent-v1';
export function operationalMetadata(value){
  if(!object(value)||!object(value.operational)||!object(value.phase)||!object(value.stock)||
     value.stock.available!==true||value.stock.diagnostic_only!==true)return null;
  const {available,model_id,policy_id,clock_policy,clock_ready,scope}=value.operational;
  if(typeof available!=='boolean'||typeof clock_ready!=='boolean'||clock_policy!=='local-clock-continuity-v1'||scope!=='eight_confirmed_rollers'||
     value.phase.diagnostic_only!==true)return null;
  if(policy_id===V2_OPERATIONAL_POLICY){
    if(model_id!=='own-window-rollover-v2'||value.phase.available!==available||value.phase.model_id!==(available?model_id:null))return null;
  }else if(isR3Policy(policy_id)){
    if(model_id!=='own-target-wheel-v3-r3-experimental'||value.phase.available!==false||value.phase.model_id!==null)return null;
  }else return null;
  return {available,model_id,policy_id,clock_policy,clock_ready,scope};
}
function parseMetadata(value){
  if(!object(value)||!object(value.phase)||!object(value.stock)||typeof value.phase.available!=='boolean'||
     value.phase.diagnostic_only!==true||value.stock.available!==true||value.stock.diagnostic_only!==true||
     !(value.phase.available?validModelId(value.phase.model_id):value.phase.model_id===null))throw new Error('invalid model status');
  return value.phase;
}
function parseResponse(value,config,engine,metadata,legacy){
  if(!object(value)||value.engine!==engine||value.meter_id!==config.id||value.revision!==config.revision||value.reference_digest!==config.reference.digest||!Array.isArray(value.regions))throw new Error('invalid diagnostic result');
  const old=engine==='stock'&&legacy&&value.diagnostic_only===undefined&&value.model_id===undefined;
  if(engine==='phase'&&metadata?.available!==true)throw new Error('unverified phase model');
  if(!old&&(value.diagnostic_only!==true||
      (engine==='phase' ? !nullable(value.model_id,validModelId) : value.model_id!==null)||
      (engine==='phase'&&metadata?.available&&value.model_id!==metadata.model_id)))throw new Error('invalid diagnostic model identity');
  const expected=[...config.digits.map(x=>({...x,kind:'digit'})),...config.dials.map(x=>({...x,kind:'dial'}))];
  if(value.regions.length!==expected.length||expected.length>23)throw new Error('invalid diagnostic regions');
  const regions=expected.map(region=>{
    const matches=value.regions.filter(r=>object(r)&&r.id===region.id&&r.kind===region.kind);
    if(matches.length!==1)throw new Error('invalid diagnostic region');
    const r=matches[0];
    if(!['candidate','uncertain','unreadable'].includes(r.status)||typeof r.reason!=='string'||!/^[a-z_]{1,48}$/.test(r.reason)||
       !nullable(r.candidate,n=>Number.isInteger(n)&&n>=0&&n<=9)||!nullable(r.confidence,n=>finite(n,0,r.kind==="digit"&&engine==="phase"?1.001:1))||!safeCrop(r.crop_jpeg_base64)||
       (r.status!=='candidate'&&r.candidate!==null))throw new Error('invalid diagnostic evidence');
    if(r.status==='candidate'&&r.candidate===null)throw new Error('missing digit candidate');
    if(r.kind==='dial'&&['angle_deg','zero_angle_deg','uncertainty_deg','phase_deg'].some(k=>r[k]!==undefined&&!nullable(r[k],angle)))throw new Error('invalid dial evidence');
    if(r.kind==='dial'&&r.clockwise!==undefined&&typeof r.clockwise!=='boolean')throw new Error('invalid dial direction');
    if(r.kind==='digit'&&engine==='stock'&&!nullable(r.raw_candidate,digit))throw new Error('invalid raw OCR evidence');
    if(r.kind==='digit'&&engine==='phase'){
      const p=r.phase;
      // Raw optical classification is independent of strict phase evidence.
      const raw=r.raw_candidate??null,rawConfidence=r.raw_confidence??null;
      if(!nullable(raw,digit)||!nullable(rawConfidence,n=>finite(n,0,1))||
         (raw===null)!==(rawConfidence===null)||(raw!==null&&!validModelId(value.model_id)))throw new Error('invalid raw model evidence');
      if(!object(p)||p.reason!==r.reason||p.candidate!==r.candidate||p.group_mass!==r.confidence||r.polarity!==null||
         !['settled_candidate','transition_candidate','uncertain','unreadable'].includes(p.status)||
         (p.status==='settled_candidate'?'candidate':p.status==='unreadable'?'unreadable':'uncertain')!==r.status||
         !nullable(p.raw_phase_tenth,phaseIndex)||!nullable(p.phase_tenth,phaseIndex)||!nullable(p.adjacent,adjacent)||
         !nullable(p.group_mass,n=>finite(n,0,1.001))||!nullable(p.missing_mass,n=>finite(n,0,1))||
         !nullable(p.experimental_candidate,digit)||!nullable(p.experimental_adjacent,adjacent)||!nullable(p.experimental_phase_tenth,phaseIndex)||
         (p.adjacent!==null&&(p.candidate!==null||p.phase_tenth===null||p.phase_tenth<p.adjacent[0]*10+2||p.phase_tenth>p.adjacent[0]*10+8))||
         (p.status==='settled_candidate'&&(p.phase_tenth!==r.candidate*10||p.adjacent!==null))||
         (p.status==='transition_candidate'&&p.adjacent===null)||
         (p.experimental_candidate!==null&&(p.experimental_adjacent!==null||p.experimental_phase_tenth!==p.experimental_candidate*10))||
         (p.experimental_adjacent!==null&&(p.experimental_phase_tenth===null||p.experimental_phase_tenth<p.experimental_adjacent[0]*10+2||p.experimental_phase_tenth>p.experimental_adjacent[0]*10+8)))throw new Error('invalid phase evidence');
    }
    if(r.kind==='digit'&&r.polarity!==undefined&&![null,'dark_on_light','light_on_dark'].includes(r.polarity))throw new Error('invalid polarity');
    return r;
  });
  if(!old&&engine==='phase'&&value.model_id===null&&regions.some(r=>r.kind==='digit'&&
    (r.status==='candidate'||r.phase.adjacent!==null||r.phase.experimental_candidate!==null||r.phase.experimental_adjacent!==null)))throw new Error('missing phase model identity');
  return {regions,modelId:old?null:value.model_id};
}
const node=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
export function recognitionDiagnostic({config,language='en',eligible=false,request,isCurrent=()=>true}){
  const de=language==='de',t=(a,b)=>de?a:b;
  const panel=node('section',undefined,'recognition-diagnostic');
  panel.append(node('h2',t('Erkennung testen','Test recognition')),
    node('p',t('Lokaler Test mit dem gespeicherten Referenzbild. Keine Messung, keine Übernahme eines Zählerstands.','Local test using the stored reference image. No measurement or reading is accepted.'),'muted small'));
  const button=node('button',t('Erkennung testen','Test recognition'));button.type='button';
  const ready=!!(eligible&&config?.reference&&config.calibration_status==='confirmed'&&config.confirmed_geometry_revision===config.geometry_revision&&config.digits?.length&&Array.isArray(config.dials));
  button.disabled=true;
  const outcome=node('div',undefined,'recognition-results');outcome.setAttribute('aria-live','polite');
  if(!ready)outcome.append(node('p',t('Speichere und bestätige zuerst die Geometrie.','Store and confirm geometry first.'),'muted'));
  const select=node('select');select.id='recognition-engine';
  const phase=node('option',t('Lokales Phasenmodell','Local phase model'));phase.value='phase';
  const stock=node('option',t('Tesseract (Vergleich)','Tesseract (comparison)'));stock.value='stock';
  select.append(phase,stock);select.value='phase';select.disabled=!ready;
  const label=node('label',t('Erkennungsmodell','Recognition engine'));label.htmlFor=select.id;
  const field=node('div',undefined,'field');field.append(label,select);
  const modelStatus=node('div',undefined,'recognition-results');modelStatus.setAttribute('aria-live','polite');
  const status=node('p',t('Modellstatus wird geladen.','Loading model status.'),'muted small');
  modelStatus.append(status);
  const statusFrame=node('div',undefined,'recognition-model-status');
  // Reserve real wrapped text in the current locale while metadata is loading.
  // The disabled model gate and live message still depend on the fresh response.
  for(const [heading,detail] of [
    [t('Modellstatus nicht verfügbar','Model status unavailable'),t('Phasentest deaktiviert, da das Modell nicht verifiziert werden kann. Tesseract kann manuell gewählt werden.','Phase test disabled: model identity could not be verified. Select stock comparison manually.')],
    [t('Lokales Phasenmodell verfügbar','Local phase model available'),t('Modell','Model')+': '+('W'.repeat(96))]
  ]){const reserve=node('div',undefined,'recognition-model-reserve');reserve.dataset.heading=heading;reserve.dataset.detail=detail;reserve.setAttribute('aria-hidden','true');statusFrame.append(reserve);}
  statusFrame.append(modelStatus);
  panel.append(field,statusFrame,node('p',t('Dieser Referenzbildtest ist nur eine Diagnose. Er übernimmt keine Messwerte und veröffentlicht nichts an Home Assistant.','This saved-reference test is diagnostic only. It accepts no reading and publishes nothing to Home Assistant.'),'muted small'),button,outcome);
  function opticalStatus(label,kind){
    const row=node('strong',undefined,'optical-'+kind);
    const icon=uiIcon(kind==='success'?'optical-hint':'warning',{size:14,className:'optical-status-icon'});
    row.append(icon,node('span',label));return row;
  }
  let pending=false,blocked=false,metadata=null,statusLoading=true,legacy=false;
  const current=()=>panel.isConnected&&isCurrent();
  const phaseReady=()=>!statusLoading&&metadata?.available===true;
  const refreshControls=()=>{select.disabled=!ready||pending||blocked;button.disabled=!ready||pending||blocked||statusLoading||(select.value==='phase'&&!phaseReady());};
  function updateStatus(text,modelId=null){
    status.textContent=text;
    if(modelId!==null)modelStatus.append(node('p',t('Modell','Model')+': '+modelId,'muted small'));
  }
  select.addEventListener('change',()=>{if(!pending&&!blocked){outcome.replaceChildren();refreshControls();}});
  // Model availability is read only; no automatic inference or switching to stock OCR.
  // Defer until the panel has been attached to the active configuration.
  queueMicrotask(async()=>{
    if(!panel.isConnected)return;
    try{
      const value=await request('/api/v1/recognition-engine','GET');
      if(!panel.isConnected)return;
      metadata=parseMetadata(value);
      updateStatus(metadata.available?t('Lokales Phasenmodell verfügbar','Local phase model available'):t('Lokales Phasenmodell nicht verfügbar','Local phase model unavailable'),metadata.model_id);
    }catch(error){
      if(!panel.isConnected)return;
      // An older backend may still support explicit stock OCR, but never trust
      // a phase model whose diagnostic-only identity cannot be verified.
      legacy=error.status===404||error.status===405;
      updateStatus(t('Modellstatus nicht verfügbar','Model status unavailable'));
      modelStatus.append(node('p',t('Phasentest deaktiviert, da das Modell nicht verifiziert werden kann. Tesseract kann manuell gewählt werden.','Phase test disabled: model identity could not be verified. Select stock comparison manually.'),'muted small'));
    }finally{statusLoading=false;if(panel.isConnected)refreshControls();}
  });
  refreshControls();
  button.addEventListener('click',async()=>{
    if(!ready||pending||blocked||statusLoading||!current()||(select.value==='phase'&&!phaseReady()))return;
    const engine=select.value,requestedMetadata=metadata,requestedLegacy=legacy;pending=true;refreshControls();outcome.replaceChildren(node('p',t('Erkennung läuft…','Testing recognition…'),'muted'));
    try{
      const response=await request(`/api/v1/meters/${encodeURIComponent(config.id)}/configuration/test-recognition`,'POST',{expected_revision:config.revision,reference_digest:config.reference.digest,engine});
      if(!current())return;
      const {regions,modelId}=parseResponse(response,config,engine,requestedMetadata,requestedLegacy);
      outcome.replaceChildren();
      if(modelId!==null)outcome.append(node('p',t('Ergebnismodell','Result model')+': '+modelId,'muted small'));
      const complete=regions.length>0&&regions.every(r=>r.status==='candidate'&&r.candidate!==null);
      const summary=node('div',undefined,'recognition-summary');
      summary.append(opticalStatus(complete?t('Optischer Test erfolgreich','Optical test succeeded'):t('Optischer Test: nicht eindeutig','Optical test: uncertain'),complete?'success':'uncertain'));
      const rawDigits=regions.filter(r=>r.kind==='digit');
      if(engine==='phase'&&rawDigits.length&&rawDigits.every(r=>typeof r.raw_confidence==='number')){
        const lowest=Math.min(...rawDigits.map(r=>r.raw_confidence));
        summary.append(node('p',new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:1}).format(lowest*100)+' / 100','optical-score'),
          node('p',config.dials.length?t('Niedrigster Ziffern-Modellscore (unkalibriert; ohne Zeiger), keine Wahrscheinlichkeit.','Lowest raw digit-model score (uncalibrated; excludes dials), not a probability.'):
            t('Niedrigster optischer Modellscore (unkalibriert), keine Wahrscheinlichkeit.','Lowest optical model score (uncalibrated), not a probability.'),'muted small'));
      }else summary.append(node('p',t('Kein vergleichbarer Ziffern-Modellscore verfügbar.','No comparable raw digit-model score available.'),'muted small'));
      summary.append(node('p',t('Kein bestätigter Messwert.','Not a confirmed reading.'),'muted small'));
      const details=node('details',undefined,'recognition-details');
      details.append(node('summary',t('Details','Details')));
      outcome.append(summary,details);
      let digits=0,dials=0;
      for(const r of regions){
        const title=r.kind==='digit'?`${t('Ziffer','Digit')} ${++digits}`:`${t('Zeiger','Dial')} ${++dials}`;
        const row=node('article',undefined,'recognition-region');row.append(node('h3',title));
        if(r.status==='candidate'&&r.candidate!==null)row.append(node('p',`${t('Kandidat','Candidate')}: ${r.candidate}`));
        else row.append(node('p',t('Kein eindeutiger Kandidat','No definite candidate'),'muted'));
        if(r.kind==='digit'&&engine==='stock'&&r.status!=='candidate'&&r.raw_candidate!==null)row.append(node('p',t('OCR-Rohwert (kein Kandidat)','Raw OCR (not a candidate)')+': '+r.raw_candidate,'muted small'));
        if(r.kind==='digit'&&engine==='phase'){
          if(r.raw_candidate!=null){
            row.append(node('p',t('Modell-Rohhinweis (kein bestätigter Messwert)','Raw model hint (not an accepted reading)')+': '+r.raw_candidate,'muted small'));
            row.append(node('p',t('Modell-Rohscore (unkalibriert)','Raw model confidence (uncalibrated score)')+': '+new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:3}).format(r.raw_confidence)+' / 1','small'));
          }
          const p=r.phase;const fmt=value=>new Intl.NumberFormat(de?'de':'en',{minimumFractionDigits:1,maximumFractionDigits:1}).format(value/10);
          if(p.raw_phase_tenth!==null)row.append(node('p',t('Walzenphase roh (keine Ziffer)','Raw wheel phase (not a digit)')+': '+fmt(p.raw_phase_tenth),'muted small'));
          if(p.adjacent!==null)row.append(node('p',`${t('Benachbarte Ziffern','Adjacent digits')}: ${p.adjacent.join(' → ')} (${t('nicht aufgelöst','unresolved')})`));
          for(const [key,label] of [['group_mass',t('Phasengruppen-Score','Phase group score')],['missing_mass',t('Fehlende Masse','Missing mass')]])if(p[key]!==null)row.append(node('p',`${label} (${t('keine Wahrscheinlichkeit','not a probability')}): ${new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:3}).format(p[key])} / 1`,'small'));
          if(r.status!=='candidate'&&p.experimental_candidate!==null)row.append(node('p',`${t('Experimenteller Hinweis (nicht bestätigt)','Experimental hint (not confirmed)')}: ${p.experimental_candidate}`,'muted small'));
          if(p.adjacent===null&&p.experimental_adjacent!==null)row.append(node('p',`${t('Experimenteller Übergang (nicht aufgelöst)','Experimental transition (unresolved)')}: ${p.experimental_adjacent.join(' → ')}`,'muted small'));
        }
        const reason=Object.hasOwn(reasonLabels,r.reason)?reasonLabels[r.reason]:null;row.append(node('p',reason?reason[de?0:1]:t('Keine verlässliche Detailauswertung','No reliable detailed evidence'),'muted small'));
        if(r.confidence!==null&&!(r.kind==='digit'&&engine==='phase'))row.append(node('p',`${t('OCR-Rohscore (keine Wahrscheinlichkeit)','Raw OCR score (not a probability)')}: ${new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:2}).format(r.confidence)} / 1`,'small'));
        if(r.kind==='dial')for(const [key,label] of [['angle_deg',t('Erkannter Winkel','Detected angle')],['zero_angle_deg',t('Kalibrierter Nullpunkt','Calibrated zero')],['uncertainty_deg',t('Winkelunsicherheit','Angle uncertainty')],['phase_deg',t('Relativer Winkel','Relative angle')]]){
          if(typeof r[key]==='number')row.append(node('p',`${label}: ${new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:2}).format(r[key])}°`,'small'));
        }
        if(r.kind==='dial'&&typeof r.clockwise==='boolean')row.append(node('p',t('Drehrichtung','Direction')+': '+(r.clockwise?t('Im Uhrzeigersinn','Clockwise'):t('Gegen den Uhrzeigersinn','Counterclockwise')),'small'));
        if(r.kind==='digit'&&r.polarity)row.append(node('p',r.polarity==='dark_on_light'?t('Dunkel auf hell','Dark on light'):t('Hell auf dunkel','Light on dark'),'small'));
        if(r.crop_jpeg_base64!==null){const img=node('img');img.alt=t('Diagnoseausschnitt','Diagnostic crop');img.width=128;img.loading='lazy';img.src='data:image/jpeg;base64,'+r.crop_jpeg_base64;row.append(img);}
        details.append(row);
      }
      if(!config.dials.length)details.append(node('p',t('Keine Zeiger konfiguriert.','No dials configured.'),'muted small'));
        }catch(error){if(current()){
      blocked=error.status===409;
      const message=blocked?t('Konfiguration geändert. Gespeicherte Konfiguration neu laden.','Configuration changed. Reload the stored configuration.'):
        error.status===429?t('Lokale Bilderkennung beschäftigt. Versuche es später erneut.','Local recognition is busy. Try again later.'):
        error.status===408?t('Erkennungstest hat das Zeitlimit erreicht.','Recognition test timed out.'):
        t('Erkennungstest nicht verfügbar.','Recognition test unavailable.');
      outcome.replaceChildren(opticalStatus(message,'error'),node('p',t('Kein bestätigter Messwert.','Not a confirmed reading.'),'muted small'));
    }}
    finally{pending=false;if(current())refreshControls();}
  });
  return panel;
}

export const V2_ROLLER_POLICY="own-window-rollover-v2-static-burst-roller-corroboration-v1";

export const V2_BOOTSTRAP_POLICY="own-window-rollover-v2-static-burst-manual-bootstrap-v1";
