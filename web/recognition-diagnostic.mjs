// A diagnostic presentation only. Never derives a complete reading or mutates a meter.
const reasonLabels={
  settled_candidate:['Lokaler Kandidat','Local candidate'],
  partial_or_clipped:['Teilweise sichtbare oder abgeschnittene Ziffer','Partial or clipped digit'],
  geometry_invalid:['Ungültiger Ausschnitt','Invalid crop geometry'],
  image_quality:['Unzureichende Bildqualität','Insufficient image quality'],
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
const safeCrop=value=>value===null||typeof value==='string'&&value.length<=174764&&value.length%4===0&&/^\/9j\/[A-Za-z0-9+/]*={0,2}$/.test(value);
function parseResponse(value,config){
  if(!object(value)||value.meter_id!==config.id||value.revision!==config.revision||value.reference_digest!==config.reference.digest||!Array.isArray(value.regions))throw new Error('invalid diagnostic result');
  const expected=[...config.digits.map(x=>({...x,kind:'digit'})),...config.dials.map(x=>({...x,kind:'dial'}))];
  if(value.regions.length!==expected.length||expected.length>20)throw new Error('invalid diagnostic regions');
  return expected.map(region=>{
    const matches=value.regions.filter(r=>object(r)&&r.id===region.id&&r.kind===region.kind);
    if(matches.length!==1)throw new Error('invalid diagnostic region');
    const r=matches[0];
    if(!['candidate','uncertain','unreadable'].includes(r.status)||typeof r.reason!=='string'||!/^[a-z_]{1,48}$/.test(r.reason)||
       !nullable(r.candidate,n=>Number.isInteger(n)&&n>=0&&n<=9)||!nullable(r.confidence,n=>finite(n,0,1))||!safeCrop(r.crop_jpeg_base64)||
       (r.status!=='candidate'&&r.candidate!==null))throw new Error('invalid diagnostic evidence');
    if(r.status==='candidate'&&r.candidate===null)throw new Error('missing digit candidate');
    if(r.kind==='dial'&&['angle_deg','zero_angle_deg','uncertainty_deg','phase_deg'].some(k=>r[k]!==undefined&&!nullable(r[k],angle)))throw new Error('invalid dial evidence');
    if(r.kind==='dial'&&r.clockwise!==undefined&&typeof r.clockwise!=='boolean')throw new Error('invalid dial direction');
    if(r.kind==='digit'&&r.polarity!==undefined&&![null,'dark_on_light','light_on_dark'].includes(r.polarity))throw new Error('invalid polarity');
    return r;
  });
}
const node=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
export function recognitionDiagnostic({config,language='en',eligible=false,request,isCurrent=()=>true}){
  const de=language==='de',t=(a,b)=>de?a:b;
  const panel=node('section',undefined,'recognition-diagnostic');
  panel.append(node('h2',t('Erkennung testen','Test recognition')),
    node('p',t('Lokaler Test mit dem gespeicherten Referenzbild. Keine Messung, keine Übernahme eines Zählerstands.','Local test using the stored reference image. No measurement or reading is accepted.'),'muted small'));
  const button=node('button',t('Erkennung testen','Test recognition'));button.type='button';
  const ready=!!(eligible&&config?.reference&&config.calibration_status==='confirmed'&&config.confirmed_geometry_revision===config.geometry_revision&&config.digits?.length&&Array.isArray(config.dials));
  button.disabled=!ready;
  const outcome=node('div',undefined,'recognition-results');outcome.setAttribute('aria-live','polite');
  if(!ready)outcome.append(node('p',t('Speichere und bestätige zuerst die Geometrie.','Store and confirm geometry first.'),'muted'));
  panel.append(button,outcome);
  let pending=false;
  const current=()=>panel.isConnected&&isCurrent();
  button.addEventListener('click',async()=>{
    if(!ready||pending||!current())return;
    pending=true;button.disabled=true;outcome.replaceChildren(node('p',t('Erkennung läuft…','Testing recognition…'),'muted'));
    try{
      const response=await request(`/api/v1/meters/${encodeURIComponent(config.id)}/configuration/test-recognition`,'POST',{expected_revision:config.revision,reference_digest:config.reference.digest});
      if(!current())return;
      const regions=parseResponse(response,config);
      outcome.replaceChildren();let digits=0,dials=0;
      for(const r of regions){
        const title=r.kind==='digit'?`${t('Ziffer','Digit')} ${++digits}`:`${t('Zeiger','Dial')} ${++dials}`;
        const row=node('article',undefined,'recognition-region');row.append(node('h3',title));
        if(r.status==='candidate'&&r.candidate!==null)row.append(node('p',`${t('Kandidat','Candidate')}: ${r.candidate}`));
        else row.append(node('p',t('Kein eindeutiger Kandidat','No definite candidate'),'muted'));
        const reason=reasonLabels[r.reason];row.append(node('p',reason?reason[de?0:1]:t('Keine verlässliche Detailauswertung','No reliable detailed evidence'),'muted small'));
        if(r.confidence!==null)row.append(node('p',`${t('Erkennungsscore','Recognition score')}: ${new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:2}).format(r.confidence)} / 1`,'small'));
        if(r.kind==='dial')for(const [key,label] of [['angle_deg',t('Erkannter Winkel','Detected angle')],['zero_angle_deg',t('Kalibrierter Nullpunkt','Calibrated zero')],['uncertainty_deg',t('Winkelunsicherheit','Angle uncertainty')],['phase_deg',t('Relativer Winkel','Relative angle')]]){
          if(typeof r[key]==='number')row.append(node('p',`${label}: ${new Intl.NumberFormat(de?'de':'en',{maximumFractionDigits:2}).format(r[key])}°`,'small'));
        }
        if(r.kind==='dial'&&typeof r.clockwise==='boolean')row.append(node('p',t('Drehrichtung','Direction')+': '+(r.clockwise?t('Im Uhrzeigersinn','Clockwise'):t('Gegen den Uhrzeigersinn','Counterclockwise')),'small'));
        if(r.kind==='digit'&&r.polarity)row.append(node('p',r.polarity==='dark_on_light'?t('Dunkel auf hell','Dark on light'):t('Hell auf dunkel','Light on dark'),'small'));
        if(r.crop_jpeg_base64!==null){const img=node('img');img.alt=t('Diagnoseausschnitt','Diagnostic crop');img.width=128;img.height=128;img.loading='lazy';img.src='data:image/jpeg;base64,'+r.crop_jpeg_base64;row.append(img);}
        outcome.append(row);
      }
      if(!config.dials.length)outcome.append(node('p',t('Keine Zeiger konfiguriert.','No dials configured.'),'muted small'));
    }catch(error){if(current())outcome.replaceChildren(node('p',error.status===409?t('Konfiguration geändert. Gespeicherte Konfiguration neu laden.','Configuration changed. Reload the stored configuration.'):t('Erkennungstest nicht verfügbar.','Recognition test unavailable.'),'notice'));}
    finally{pending=false;if(current())button.disabled=false;}
  });
  return panel;
}
