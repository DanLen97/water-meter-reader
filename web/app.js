"use strict";

const API = "/api/v1/meters";
const maxMillilitres = 9223372036854775807n;
const header = document.querySelector("#header");
const workspace = document.querySelector("#workspace");
const toast = document.querySelector("#toast");
const formAlert = document.querySelector("#form-alert");
const preferences = {
  get(key) { try { return localStorage.getItem("wmr-" + key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem("wmr-" + key, value); } catch { /* Optional display preference. */ } }
};
const browserLocale = (navigator.languages?.[0] || navigator.language || "en").toLowerCase();
let language = ["de","en"].includes(preferences.get("language")) ? preferences.get("language") : browserLocale.startsWith("de") ? "de" : "en";
let theme = ["light","dark"].includes(preferences.get("theme")) ? preferences.get("theme") : matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
const t = (de,en) => language === "de" ? de : en;

function element(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key,value] of Object.entries(attributes)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "className") node.className = value;
    else if (key === "onClick") node.addEventListener("click",value);
    else if (key === "onChange") node.addEventListener("change",value);
    else if (key === "onInput") node.addEventListener("input",value);
    else if (key === "onSubmit") node.addEventListener("submit",value);
    else if (key === "onKeyDown") node.addEventListener("keydown",value);
    else if (key === "value") node.value = value;
    else if (key === "checked" || key === "disabled") node[key] = !!value;
    else node.setAttribute(key,String(value));
  }
  for(const child of children.flat(Infinity)) if(child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}
const button = (label, action, attrs = {}) => element("button",{type:"button",onClick:action,...attrs},label);
const paragraph = (label, className = "") => element("p",{className},label);

function canonicalDecimal(value) {
  if(typeof value !== "string" || value.length > 32 || !/^[0-9]+(?:\.[0-9]{1,6})?$/.test(value)) return null;
  let [whole,fraction=""] = value.split(".");
  whole = whole.replace(/^0+(?=[0-9])/,"");
  if(whole.length > 13) return null;
  const exact = BigInt(whole) * 1000000n + BigInt(fraction.padEnd(6,"0"));
  if(exact > maxMillilitres) return null;
  fraction = fraction.replace(/0+$/,"");
  return fraction ? whole+"."+fraction : whole;
}
function displayVolume(value) {
  if(value === null) return t("Nicht festgelegt","Not set");
  return (language === "de" ? value.replace(".",",") : value)+" m³";
}
function meterRecord(value) {
  if(!value || typeof value !== "object" || Array.isArray(value) ||
     typeof value.id !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.id) ||
     typeof value.name !== "string" || !value.name.trim() || value.name!==value.name.trim() || /[\p{Cc}]/u.test(value.name) || Array.from(value.name).length > 100 || value.mode !== "demo" ||
     !(value.baseline_m3 === null || canonicalDecimal(value.baseline_m3) === value.baseline_m3) ||
     !(value.source_id===undefined||value.source_id===null||isId(value.source_id))) {
    throw new Error("invalid meter response");
  }
  return {id:value.id,name:value.name,mode:"demo",baseline_m3:value.baseline_m3,source_id:value.source_id??null};
}
async function request(path, method = "GET", data, signal) {
  const controller=new AbortController();
  const cancel=()=>controller.abort();
  if(signal?.aborted)cancel();else signal?.addEventListener("abort",cancel,{once:true});
  const timeout=setTimeout(cancel,10000);
  try{
    const response=await fetch(path,{method,signal:controller.signal,mode:"same-origin",credentials:"same-origin",redirect:"error",cache:"no-store",
      headers:{"Accept":"application/json",...(data !== undefined ? {"Content-Type":"application/json"} : {})},
      ...(data !== undefined ? {body:JSON.stringify(data)} : {})
    });
    if(!response.ok){const error=new Error("API "+response.status);error.status=response.status;throw error;}
    if(!response.headers.get("content-type")?.toLowerCase().includes("application/json"))throw new Error("invalid response type");
    return await response.json();
  }finally{clearTimeout(timeout);signal?.removeEventListener("abort",cancel);}
}
const meterUrl = id => API+"/"+encodeURIComponent(id);
const state = {meters:[],selectedId:null,record:null,page:"meter",tab:"overview",loading:true,error:null,mutation:false,drafts:new Map(),uncertainSaves:new Set(),formError:null,wizard:null,configStep:4};
let loadSequence = 0, selectionController, toastTimer;

function showToast(message) {
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("show");
  toastTimer = setTimeout(()=>{toast.classList.remove("show");toast.textContent="";},3500);
}
function setLanguage(value) {
  language=value;preferences.set("language",value);render();
}
function toggleTheme() {
  theme=theme === "dark" ? "light":"dark";preferences.set("theme",theme);render();
}
function renderHeader() {
  document.documentElement.lang=language;document.documentElement.dataset.theme=theme;
  const locale=element("select",{"aria-label":t("Sprache","Language"),onChange:event=>setLanguage(event.target.value)},
    element("option",{value:"de"},"DE"),element("option",{value:"en"},"EN"));
  locale.value=language;
  header.replaceChildren(element("div",{className:"brand"},"Water Meter Reader"),
    element("div",{className:"top-controls"},locale,button(theme==="dark"?"☀":"☾",toggleTheme,{"aria-label":t("Design wechseln","Toggle theme"),title:t("Design wechseln","Toggle theme")})));
}
function replaceRecord(value) {
  state.meters=state.meters.map(m=>m.id===value.id?value:m);
  state.record=value;
}
async function selectMeter(id) {
  if(state.mutation || !state.meters.some(m=>m.id===id)) return;
  const turn=++loadSequence;
  selectionController?.abort();
  selectionController=new AbortController();
  state.selectedId=id;state.record=null;state.error=null;state.loading=true;state.page="meter";state.tab="overview";state.formError=null;state.configStep=4;cameraState.editor=null;
  render();
  try {
    const value=meterRecord(await request(meterUrl(id),"GET",undefined,selectionController.signal));
    if(turn!==loadSequence)return;
    if(value.id!==id)throw new Error("mismatched meter identity");
    replaceRecord(value);
  }catch(error) {
    if(turn!==loadSequence) return;
    state.error="detail";
  }finally {
    if(turn===loadSequence){state.loading=false;render();}
  }
}
async function loadMeters() {
  const turn=++loadSequence;
  selectionController?.abort();
  selectionController=new AbortController();
  state.loading=true;state.error=null;render();
  try{
    const result=await request(API,"GET",undefined,selectionController.signal);
    if(turn!==loadSequence) return;
    if(!result || !Array.isArray(result.meters)) throw new Error("invalid meter collection");
    const records=result.meters.map(meterRecord);
    if(new Set(records.map(m=>m.id)).size!==records.length) throw new Error("duplicate meter");
    state.meters=records;
    if(records.length) {
      state.loading=false;
      await selectMeter(records[0].id);
      return;
    }
    state.selectedId=null;state.record=null;
  }catch(error){if(turn===loadSequence)state.error="list";}
  finally{if(turn===loadSequence){state.loading=false;render();}}
}
function openIntegration() {
  if(state.loading||state.mutation)return;
  ++loadSequence;selectionController?.abort();
  state.loading=false;state.error=null;state.page="integration";cameraState.editor=null;render();
}
function meterNavigation() {
  const desktop=element("div",{className:"desktop-nav"},
    element("div",{className:"rail-heading"},element("h2",{},t("Wasserzähler","Water meters")),
      button("+",openWizard,{"aria-label":t("Neuer Zähler","New meter"),disabled:state.loading||!!state.error||state.mutation})));
  for(const meter of state.meters) desktop.append(button("",()=>selectMeter(meter.id),{
    className:"meter-nav","aria-current":String(state.page==="meter"&&state.selectedId===meter.id),disabled:state.mutation
  }));
  [...desktop.querySelectorAll(".meter-nav")].forEach((item,index)=>{
    const meter=state.meters[index];item.append(element("strong",{},meter.name),element("small",{},t("Demo","Demo")));
  });
  desktop.append(element("div",{className:"rail-footer"},
    element("div",{className:"rail-heading"},element("h2",{},t("Einstellungen","Settings"))),
    button(t("Home Assistant Integration","Home Assistant Integration"),openIntegration,{"aria-current":String(state.page==="integration"),disabled:state.loading||state.mutation})));
  const mobileSelect=element("select",{"aria-label":t("Wasserzähler auswählen","Select water meter"),disabled:state.mutation,onChange:event=>selectMeter(event.target.value)});
  mobileSelect.append(element("option",{value:""},t("Wasserzähler","Water meters")));
  for(const meter of state.meters) mobileSelect.append(element("option",{value:meter.id},meter.name));
  mobileSelect.value=state.page==="meter"?state.selectedId||"":"";
  const mobile=element("div",{className:"mobile-nav"},mobileSelect,
    button("+",openWizard,{"aria-label":t("Neuer Zähler","New meter"),disabled:state.loading||!!state.error||state.mutation}),
    button("Home Assistant",openIntegration,{"aria-label":"Home Assistant Integration",disabled:state.loading||state.mutation}));
  return element("aside",{className:"rail","aria-label":t("Navigation","Navigation")},desktop,mobile);
}
function overviewView(record) {
  return element("div",{className:"content"},
    element("section",{className:"section"},
      element("div",{className:"reading-status"},
        element("p",{className:"readout-label"},t("Letzte bestätigte Messung","Last confirmed reading")),
        element("p",{className:"readout empty","aria-hidden":"true"},"—"),
        paragraph(t("Noch keine bestätigte Messung","No confirmed reading yet")),
        paragraph(t("Dieser Zähler verwendet nur Demo-Daten. Es werden keine Messungen durchgeführt.","This meter uses demo data only. No measurements are performed."),"muted small"))),
    element("section",{className:"section"},
      element("p",{className:"readout-label"},t("Manueller Demo-Ausgangswert","Manual demo baseline")),
      element("p",{className:"readout"},displayVolume(record.baseline_m3)),
      paragraph(t("Ein Ausgangswert ist keine aufgezeichnete Messung.","A baseline is not a recorded reading."),"muted small")));
}
function historyView() {
  return element("div",{className:"content"},element("h2",{},t("Verlauf","History")),
    paragraph(t("Keine Messungen vorhanden.","No readings available."),"muted"));
}
function baselineInput(value) {
  return value === null ? "" : language === "de" ? value.replace(".",",") : value;
}
function draftFor(record) {
  let draft=state.drafts.get(record.id);
  if(!draft){
    draft={name:record.name,baseline:baselineInput(record.baseline_m3)};
    state.drafts.set(record.id,draft);
  }
  return draft;
}
function normalizeDraft(draft) {
  const name=draft.name.trim();
  if(!name || Array.from(name).length>100 || /[\p{Cc}]/u.test(name)) return {error:"name"};
  const input=draft.baseline.trim();
  const baseline=input===""?null:canonicalDecimal(input.replace(",","."));
  if(input!=="" && baseline===null)return {error:"baseline"};
  return {value:{name,baseline_m3:baseline}};
}
function formErrorMessage(error) {
  const cameraMessage=cameraFormMessage(error);if(cameraMessage)return cameraMessage;
  if(error==="name")return t("Gib einen Zählernamen mit 1–100 Zeichen ein.","Enter a meter name of 1–100 characters.");
  if(error==="baseline")return t("Gib einen gültigen nichtnegativen Dezimalwert mit höchstens sechs Nachkommastellen ein.","Enter a valid nonnegative decimal with at most six fractional digits.");
  if(error==="create")return t("Anlegen fehlgeschlagen. Die Einrichtung bleibt erhalten.","Creation failed. Your setup is retained.");
  if(error==="create_uncertain")return t("Anlegen konnte nicht bestätigt werden. Lade die Zählerliste neu, bevor du es erneut versuchst.","Creation could not be confirmed. Reload the meter list before trying again.");
  if(error==="save")return t("Speichern fehlgeschlagen. Die Änderungen bleiben erhalten.","Save failed. Your changes are retained.");
  if(error==="uncertain")return t("Speichern konnte nicht bestätigt werden. Prüfe den gespeicherten Stand, bevor du es erneut versuchst.","Save could not be confirmed. Check the stored configuration before retrying.");
  return "";
}
function field(name,id,value,onInput,extra={}) {
  const input=element("input",{id,type:"text",value,onInput:event=>onInput(event.target.value),disabled:state.mutation,...extra});
  return element("div",{className:"field"},element("label",{for:id},name),input);
}
function meterFields(draft,includeName=true,includeBaseline=true) {
  return [
    includeName?field(t("Zählername","Meter name"),"meter-name",draft.name,v=>{draft.name=v;},{autocomplete:"off",maxlength:400}):null,
    includeBaseline?element("div",{},
      field(t("Manueller Demo-Ausgangswert (m³)","Manual demo baseline (m³)"),"meter-baseline",draft.baseline,v=>{draft.baseline=v;},{inputmode:"decimal",autocomplete:"off",maxlength:32}),
      paragraph(t("Optional. Verwende Punkt oder Komma als Dezimaltrennzeichen, ohne Tausendertrennzeichen. Der Wert wird exakt gespeichert und ist keine Messung.","Optional. Use a decimal point or comma, without grouping separators. The value is stored exactly and is not a reading."),"muted small")):null
  ];
}
async function saveConfiguration(record,draft) {
  if(state.mutation||state.uncertainSaves.has(record.id)||state.page!=="meter"||state.selectedId!==record.id||state.tab!=="config")return;
  const normalized=normalizeDraft(draft);
  if(normalized.error){state.formError=normalized.error;render();return;}
  const desired=normalized.value;
  const changed={};
  if(desired.name!==record.name)changed.name=desired.name;
  if(desired.baseline_m3!==record.baseline_m3)changed.baseline_m3=desired.baseline_m3;
  if(!Object.keys(changed).length){state.formError=null;showToast(t("Keine Änderungen.","No changes."));return;}
  state.formError=null;state.mutation=true;render();
  try{
    const updated=meterRecord(await request(meterUrl(record.id),"PATCH",changed));
    if(updated.id!==record.id || updated.name!==desired.name || updated.baseline_m3!==desired.baseline_m3)throw new Error("unconfirmed configuration");
    replaceRecord(updated);state.drafts.delete(record.id);
    showToast(t("Änderungen gespeichert.","Changes saved."));
  }catch(error){
    if(error.status&&error.status<500)state.formError="save";
    else{state.formError="uncertain";state.uncertainSaves.add(record.id);}
  }
  finally{state.mutation=false;render();}
}
const SOURCES_API="/api/v1/sources";
const cameraState={sources:[],loaded:false,loading:false,error:false,choices:new Map(),editor:null,capture:null,references:new Map()};
const sourceUrl=id=>SOURCES_API+"/"+encodeURIComponent(id);
const isId=value=>typeof value==="string"&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
function normalizeCameraUrl(value) {
  if(typeof value!=="string"||!value||value.length>1024||value!==value.trim()||/[^\x21-\x7e]/.test(value)||value.includes("\\")||value.includes("?")||value.includes("#"))return null;
  const parsed=/^(https?):\/\/(\[[0-9a-f:]+\]|[0-9.]+)(?::([0-9]+))?(\/.*)?$/i.exec(value);
  if(!parsed)return null;
  const [,scheme,host,port,path="/"]=parsed;
  if(port!==undefined&&(!/^[0-9]{1,5}$/.test(port)||Number(port)<1||Number(port)>65535))return null;
  if(!/^(?:[A-Za-z0-9._~!$&'()*+,;=:@\/-]|%[0-9a-f]{2})*$/i.test(path)||/%(?:0[0-9a-f]|1[0-9a-f]|7f|5c|3f|23)/i.test(path))return null;
  try {
    const url=new URL(value);
    if(host.startsWith("[")){
      if(!/^\[f[cd][0-9a-f]{2}:/i.test(url.hostname))return null;
    }else{
      const octets=host.split(".");
      if(octets.length!==4||octets.some(x=>!/^(?:0|[1-9][0-9]{0,2})$/.test(x)||Number(x)>255))return null;
      const [a,b]=octets.map(Number);
      if(!(a===10||(a===172&&b>=16&&b<=31)||(a===192&&b===168)))return null;
    }
    // Preserve the path; normalize only scheme, literal host, and effective port.
    return scheme.toLowerCase()+"://"+url.host+path;
  }catch{return null;}
}
function cameraUrlValid(value){return normalizeCameraUrl(value)!==null;}

function sourceRecord(value) {
  if(!value||typeof value!=="object"||Array.isArray(value)||!isId(value.id)||typeof value.name!=="string"||
     !value.name||value.name!==value.name.trim()||Array.from(value.name).length>100||/[\p{Cc}\p{Cs}]/u.test(value.name)||
     !cameraUrlValid(value.url)||typeof value.has_credentials!=="boolean")throw new Error("invalid camera source response");
  // Only the four explicitly public fields; never retain an unexpected secret.
  return {id:value.id,name:value.name,url:value.url,has_credentials:value.has_credentials};
}
function sourceChoice(record) {
  if(!cameraState.choices.has(record.id))cameraState.choices.set(record.id,record.source_id);
  return cameraState.choices.get(record.id);
}
function activeCameraView() {
  return state.page==="meter"&&state.tab==="config"&&state.configStep===0&&!!state.record;
}
async function loadSources() {
  if(cameraState.loading)return;
  cameraState.loading=true;cameraState.error=false;if(activeCameraView())render();
  try{
    const result=await request(SOURCES_API);
    if(!result||!Array.isArray(result.sources))throw new Error("invalid camera collection");
    const sources=result.sources.map(sourceRecord);
    if(new Set(sources.map(s=>s.id)).size!==sources.length)throw new Error("duplicate camera");
    cameraState.sources=sources;cameraState.loaded=true;
  }catch{cameraState.error=true;cameraState.loaded=false;}
  finally{cameraState.loading=false;if(activeCameraView())render();}
}
function selectConfigStep(index) {
  if(state.mutation||![0,1,4].includes(index))return;
  cameraState.editor=null;state.formError=null;state.configStep=index;render();
  if(index===0&&!cameraState.loaded&&!cameraState.loading)loadSources();
  if(index===1&&state.record&&!referenceEntry(state.record.id).loaded)loadReference(state.record);
}
function editSource(source=null) {
  if(state.mutation||!cameraState.loaded)return;
  cameraState.editor={sourceId:source?.id??null,name:source?.name??"",url:source?.url??"",credentialMode:source?"keep":"none",uncertain:false};
  state.formError=null;render();
}
function cameraFormMessage(error) {
  const values={
    camera_name:t("Gib einen Kameranamen mit 1–100 Zeichen ein.","Enter a camera name of 1–100 characters."),
    camera_url:t("Verwende eine lokale HTTP(S)-Snapshot-URL ohne Anmeldedaten, Query oder Fragment.","Use a local HTTP(S) snapshot URL without credentials, query or fragment."),
    camera_credentials:t("Gib einen gültigen Benutzernamen und ein Passwort ein oder wähle keine Anmeldedaten.","Enter a valid username and password or choose no credentials."),
    camera_authority:t("Bei einer geänderten Kamera-Adresse müssen die gespeicherten Anmeldedaten ersetzt oder entfernt werden.","Changing the camera address requires replacing or removing the stored credentials."),
    camera_save:t("Die Kameraquelle konnte nicht gespeichert werden. Prüfe URL und Anmeldedaten.","The camera source could not be saved. Check the URL and credentials."),
    camera_uncertain:t("Speichern der Kameraquelle konnte nicht bestätigt werden. Lade die Seite neu und prüfe die Quellen.","Camera source save could not be confirmed. Reload the page and review sources."),
    assignment_save:t("Die Kamerazuordnung konnte nicht gespeichert werden.","The camera assignment could not be saved.")
  };
  return values[error]??"";
}
function sourceEditorView(editor) {
  const form=element("form",{className:"source-editor",novalidate:"",onSubmit:event=>{event.preventDefault();saveSource(editor,event.currentTarget);}},
    element("h3",{},editor.sourceId?t("Kameraquelle bearbeiten","Edit camera source"):t("Neue Kameraquelle","New camera source")),
    field(t("Kameraname","Camera name"),"camera-name",editor.name,v=>{editor.name=v;},{autocomplete:"off",maxlength:400}),
    field(t("Snapshot-URL","Snapshot URL"),"camera-url",editor.url,v=>{editor.url=v;},{autocomplete:"off",maxlength:1024}),
    paragraph(t("Private IP-Adresse mit HTTP(S), z. B. http://192.168.1.20/snapshot.jpg. Keine Anmeldedaten im URL, Query oder Fragment.","Private IP address over HTTP(S), e.g. http://192.168.1.20/snapshot.jpg. No credentials in the URL, query or fragment."),"muted small"));
  const credentials=element("select",{id:"camera-credentials",disabled:state.mutation,onChange:event=>{editor.credentialMode=event.target.value;render();}},
    ...(editor.sourceId?[element("option",{value:"keep"},t("Gespeicherte beibehalten","Keep stored credentials"))]:[element("option",{value:"none"},t("Keine Anmeldedaten","No credentials"))]),
    element("option",{value:"replace"},t("Anmeldedaten eingeben","Enter credentials")),
    ...(editor.sourceId?[element("option",{value:"clear"},t("Anmeldedaten entfernen","Remove credentials"))]:[]));
  credentials.value=editor.credentialMode;
  form.append(element("div",{className:"field"},element("label",{for:"camera-credentials"},t("Anmeldedaten","Credentials")),credentials));
  if(editor.credentialMode==="replace")form.append(
    element("div",{className:"field"},element("label",{for:"camera-username"},t("Kamera-Benutzername","Camera username")),
      element("input",{id:"camera-username",type:"text",autocomplete:"off",disabled:state.mutation,maxlength:128})),
    element("div",{className:"field"},element("label",{for:"camera-password"},t("Kamera-Passwort","Camera password")),
      element("input",{id:"camera-password",type:"password",autocomplete:"new-password",disabled:state.mutation,maxlength:256})));
  form.append(paragraph(t("Anmeldedaten werden nicht zurückgegeben oder angezeigt.","Credentials are never returned or displayed."),"muted small"),
    element("div",{className:"form-footer"},
      button(t("Abbrechen","Cancel"),()=>{cameraState.editor=null;state.formError=null;render();},{className:"quiet",disabled:state.mutation}),
      element("button",{type:"submit",className:"primary",disabled:state.mutation||editor.uncertain},t("Kameraquelle speichern","Save camera source"))));
  return form;
}
async function saveSource(editor,form) {
  if(!activeCameraView()||cameraState.editor!==editor||state.mutation||editor.uncertain)return;
  const name=editor.name.trim(),url=normalizeCameraUrl(editor.url.trim());
  if(!name||Array.from(name).length>100||/[\p{Cc}\p{Cs}]/u.test(name)){state.formError="camera_name";render();return;}
  if(url===null){state.formError="camera_url";render();return;}
  const existing=cameraState.sources.find(s=>s.id===editor.sourceId);
  if(existing?.has_credentials&&editor.credentialMode==="keep"&&new URL(existing.url).origin!==new URL(url).origin){state.formError="camera_authority";render();return;}
  const desired={};
  if(!existing||existing.name!==name)desired.name=name;
  if(!existing||existing.url!==url)desired.url=url;
  if(editor.credentialMode==="replace"){
    const username=form.querySelector("#camera-username"),password=form.querySelector("#camera-password");
    if(!username?.value||!password?.value||Array.from(username.value).length>128||Array.from(password.value).length>256||username.value.includes(":")||/[\p{Cc}\p{Cs}]/u.test(username.value+password.value)){state.formError="camera_credentials";render();return;}
    desired.username=username.value;desired.password=password.value;
    username.value="";password.value="";
  }else if(editor.credentialMode==="clear"){desired.username=null;desired.password=null;}
  if(!Object.keys(desired).length){cameraState.editor=null;state.formError=null;render();return;}
  clearTimeout(toastTimer);toast.classList.remove("show");toast.textContent="";
  state.mutation=true;state.formError=null;render();
  try{
    const saved=sourceRecord(await request(existing?sourceUrl(existing.id):SOURCES_API,existing?"PATCH":"POST",desired));
    if((existing&&saved.id!==existing.id)||(!existing&&cameraState.sources.some(s=>s.id===saved.id))||saved.name!==name||saved.url!==url||
      (editor.credentialMode==="replace"&&!saved.has_credentials)||(editor.credentialMode==="clear"&&saved.has_credentials))throw new Error("unconfirmed source save");
    cameraState.sources=existing?cameraState.sources.map(s=>s.id===saved.id?saved:s):[...cameraState.sources,saved];
    cameraState.capture=null;cameraState.editor=null;showToast(t("Kameraquelle gespeichert.","Camera source saved."));
  }catch(error){state.formError=error.status&&error.status<500?"camera_save":"camera_uncertain";if(state.formError==="camera_uncertain")editor.uncertain=true;}
  finally{delete desired.username;delete desired.password;state.mutation=false;render();}
}
async function saveAssignment(record) {
  const choice=sourceChoice(record);
  if(!activeCameraView()||!cameraState.loaded||state.mutation||state.uncertainSaves.has(record.id)||choice===record.source_id||
    (choice!==null&&!cameraState.sources.some(s=>s.id===choice)))return;
  clearTimeout(toastTimer);toast.classList.remove("show");toast.textContent="";
  state.mutation=true;state.formError=null;render();
  try{
    const saved=meterRecord(await request(meterUrl(record.id),"PATCH",{source_id:choice}));
    if(saved.id!==record.id||saved.source_id!==choice)throw new Error("unconfirmed camera assignment");
    replaceRecord(saved);cameraState.choices.set(saved.id,saved.source_id);showToast(t("Kamerazuordnung gespeichert.","Camera assignment saved."));
  }catch(error){
    if(error.status&&error.status<500)state.formError="assignment_save";
    else {state.uncertainSaves.add(record.id);state.formError="uncertain";}
  }finally{state.mutation=false;render();}
}
const IMAGE_LIMIT=5*1024*1024;
const cameraErrors=new Set(["camera_timeout","camera_busy","camera_connection","camera_auth","camera_http","camera_redirect","image_type","image_invalid","image_size","image_dimensions","image_orientation","invalid_source"]);
function cameraError(code,status=0){const error=new Error(code);error.code=code;error.status=status;return error;}
function cameraErrorText(code) {
  const values={
    camera_timeout:t("Die Kamera hat nicht rechtzeitig geantwortet. Prüfe die Verbindung und versuche es erneut.","The camera did not respond in time. Check the connection and try again."),
    camera_busy:t("Der Kameradienst ist beschäftigt. Versuche es später erneut.","Camera service is busy. Try again later."),
    camera_connection:t("Keine Verbindung zur Kamera. Prüfe IP-Adresse, Port und Netzwerk.","Unable to connect to the camera. Check the IP address, port and network."),
    camera_auth:t("Kamera-Anmeldung fehlgeschlagen. Prüfe die gespeicherten Anmeldedaten.","Camera authentication failed. Check the stored credentials."),
    camera_http:t("Die Kamera meldet einen HTTP-Fehler. Prüfe den Snapshot-Endpunkt.","The camera reported an HTTP error. Check the snapshot endpoint."),
    camera_redirect:t("Die Kamera leitet auf eine andere URL um. Verwende den direkten Snapshot-Endpunkt.","The camera redirects to another URL. Use the direct snapshot endpoint."),
    image_type:t("Die Antwort ist kein JPEG-Bild. Prüfe den Snapshot-Endpunkt.","The response is not a JPEG image. Check the snapshot endpoint."),
    image_invalid:t("Das JPEG-Bild ist ungültig oder kann nicht dekodiert werden.","The JPEG image is invalid or cannot be decoded."),
    image_size:t("Das Bild überschreitet 5 MiB. Verwende eine kleinere Aufnahme.","The image exceeds 5 MiB. Use a smaller snapshot."),
    image_dimensions:t("Das Bild ist zu groß. Maximum: 4096 je Seite und 4 Megapixel.","The image dimensions are too large. Maximum: 4096 per side and 4 megapixels."),
    image_orientation:t("Die JPEG-Ausrichtung ist ungültig. Verwende ein korrekt ausgerichtetes JPEG.","The JPEG orientation is invalid. Use a correctly oriented JPEG."),
    reference_readback:t("Upload angenommen, aber das gespeicherte Bild konnte nicht bestätigt werden. Lade die Referenz erneut.","Upload accepted, but the stored image could not be verified. Reload the reference."),
    invalid_source:t("Die Kameraquelle ist ungültig. Prüfe die lokale Snapshot-URL.","The camera source is invalid. Check the local snapshot URL.")
  };
  return values[code]??t("Das Bild konnte nicht geladen werden. Versuche es erneut.","Unable to load the image. Try again.");
}
async function imageExchange(path,{method="GET",body,headers={},expectNoContent=false}={}) {
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),15000);
  try{
    const response=await fetch(path,{method,signal:controller.signal,mode:"same-origin",credentials:"same-origin",redirect:"error",cache:"no-store",
      headers:{Accept:"image/jpeg, application/json",...headers},...(body!==undefined?{body}:{})});
    if(!response.ok){
      let code;
      try{const data=await response.json();if(cameraErrors.has(data?.code))code=data.code;}catch{/* Unrecognized response is not displayed. */}
      throw cameraError(code??"image_request",response.status);
    }
    if(expectNoContent){if(response.status!==204)throw cameraError("image_request",response.status);const etag=response.headers.get("ETag");return {etag:etag&&/^"[0-9a-f]{64}"$/.test(etag)?etag:null};}
    if(response.headers.get("content-type")?.split(";")[0].trim().toLowerCase()!=="image/jpeg")throw cameraError("image_type");
    const length=response.headers.get("content-length");
    if(length!==null&&Number(length)>IMAGE_LIMIT)throw cameraError("image_size");
    if(!response.body)throw cameraError("image_invalid");
    const reader=response.body.getReader(),chunks=[];let total=0;
    try{
      while(true){
        const {done,value}=await reader.read();if(done)break;
        total+=value.byteLength;if(total>IMAGE_LIMIT){await reader.cancel();throw cameraError("image_size");}
        chunks.push(value);
      }
    }finally{reader.releaseLock();}
    if(total<3)throw cameraError("image_invalid");
    const blob=new Blob(chunks,{type:"image/jpeg"});
    const signature=new Uint8Array(await blob.slice(0,3).arrayBuffer());
    if(signature[0]!==255||signature[1]!==216||signature[2]!==255)throw cameraError("image_invalid");
    const dataUrl=await new Promise((resolve,reject)=>{
      const fileReader=new FileReader();fileReader.onload=()=>resolve(fileReader.result);fileReader.onerror=()=>reject(cameraError("image_invalid"));fileReader.readAsDataURL(blob);
    });
    const decoded=new Image();decoded.src=dataUrl;
    try{await decoded.decode();}catch{throw cameraError("image_invalid");}
    if(!decoded.naturalWidth||!decoded.naturalHeight||decoded.naturalWidth>4096||decoded.naturalHeight>4096||decoded.naturalWidth*decoded.naturalHeight>4000000)throw cameraError("image_dimensions");
    const widthHeader=response.headers.get("X-WMR-Image-Width"),heightHeader=response.headers.get("X-WMR-Image-Height");
    if((widthHeader!==null&&widthHeader!==String(decoded.naturalWidth))||(heightHeader!==null&&heightHeader!==String(decoded.naturalHeight)))throw cameraError("image_dimensions");
    const etag=response.headers.get("ETag");
    return {dataUrl,width:decoded.naturalWidth,height:decoded.naturalHeight,etag:etag&&/^"[0-9a-f]{64}"$/.test(etag)?etag:null};
  }catch(error){if(controller.signal.aborted)throw cameraError("camera_timeout");throw error;}
  finally{clearTimeout(timeout);}
}
function captureKey(record,source){return record.id+":"+source.id;}
async function testCamera(record,source) {
  if(!activeCameraView()||!cameraState.loaded||state.mutation||cameraState.editor||sourceChoice(record)!==source.id)return;
  const key=captureKey(record,source);
  if(cameraState.capture?.key===key&&cameraState.capture.pending)return;
  const capture={key,pending:true,image:null,error:null};
  cameraState.capture=capture;render();
  try{capture.image=await imageExchange(sourceUrl(source.id)+"/capture",{method:"POST",body:"{}",headers:{"Content-Type":"application/json"}});}
  catch(error){capture.error=error.code??"camera_connection";}
  finally{capture.pending=false;if(cameraState.capture===capture&&activeCameraView())render();}
}
function captureView(record,source) {
  const capture=source&&cameraState.capture?.key===captureKey(record,source)?cameraState.capture:null;
  return element("div",{className:"source-preview"},
    element("div",{className:"source-preview-head"},element("h2",{},t("Kameratest","Camera test")),
      button(t("Kamera testen","Test camera"),()=>testCamera(record,source),{disabled:!source||!cameraState.loaded||state.mutation||!!cameraState.editor||!!capture?.pending})),
    element("div",{className:"image-panel"},
      capture?.image?element("img",{src:capture.image.dataUrl,alt:t("Kamera-Testbild","Camera test image")}):
      capture?.pending?paragraph(t("Aufnahme wird geladen…","Loading snapshot…"),"muted"):
      capture?.error?paragraph(cameraErrorText(capture.error),"source-error"):
      paragraph(t("Eine gespeicherte Quelle auswählen und den Test starten.","Select a saved source and start the test."),"muted")),
    paragraph(capture?.image?capture.image.width+" × "+capture.image.height+" px · "+t("Testaufnahme, keine Messung","Test snapshot, not a reading"):t("Die Testaufnahme wird nicht automatisch als Referenz gespeichert.","The test snapshot is not automatically stored as a reference."),"muted small"));
}

function cameraConfiguration(record) {
  const choice=sourceChoice(record),source=cameraState.sources.find(s=>s.id===choice);
  const testing=!!(source&&cameraState.capture?.key===captureKey(record,source)&&cameraState.capture.pending);
  const picker=element("select",{id:"camera-source",disabled:state.mutation||cameraState.loading||!cameraState.loaded||!!cameraState.editor,onChange:event=>{
    cameraState.choices.set(record.id,event.target.value||null);cameraState.capture=null;state.formError=null;render();
  }},element("option",{value:""},t("Keine Kamera (Demo)","No camera (demo)")),cameraState.sources.map(s=>element("option",{value:s.id},s.name)));
  if(choice&&!source)picker.append(element("option",{value:choice,disabled:true},t("Nicht verfügbare Quelle","Unavailable source")));
  picker.value=choice??"";
  const result=element("div",{className:"source-workspace"},
    element("div",{className:"source-main"},
      element("h2",{},t("Bildquelle","Image source")),
      paragraph(t("Kameraquellen können mehreren Zählern zugeordnet werden. Die Kamera wird ausschließlich vom lokalen Dienst abgerufen.","Camera sources can be assigned to multiple meters. Only the local service contacts the camera."),"muted small"),
      cameraState.loading?paragraph(t("Kameraquellen werden geladen…","Loading camera sources…"),"muted"):null,
      cameraState.error?element("div",{className:"notice"},paragraph(t("Kameraquellen konnten nicht geladen werden.","Unable to load camera sources.")),button(t("Erneut versuchen","Retry"),loadSources)):null,
      element("div",{className:"field"},element("label",{for:"camera-source"},t("Kameraquelle","Camera source")),picker),
      source?paragraph(source.has_credentials?t("Anmeldedaten gespeichert.","Credentials stored."):t("Keine Anmeldedaten gespeichert.","No credentials stored."),"muted small"):null,
      element("div",{className:"source-actions"},
        button(t("Zuordnung speichern","Save assignment"),()=>saveAssignment(record),{className:"primary",disabled:state.mutation||!cameraState.loaded||choice===record.source_id||!!cameraState.editor||testing||state.uncertainSaves.has(record.id)}),
        button(t("Neue Kameraquelle","New camera source"),()=>editSource(),{disabled:state.mutation||!cameraState.loaded||!!cameraState.editor||testing}),
        source?button(t("Kameraquelle bearbeiten","Edit camera source"),()=>editSource(source),{disabled:state.mutation||!!cameraState.editor||testing}):null),
      cameraState.editor?sourceEditorView(cameraState.editor):null),
    captureView(record,source));
  return result;
}

function activeReferenceView(id) {
  return state.page==="meter"&&state.tab==="config"&&state.configStep===1&&state.record?.id===id;
}
function referenceEntry(id) {
  if(!cameraState.references.has(id))cameraState.references.set(id,{loaded:false,pending:false,image:null,error:null,file:null,uncertain:false});
  return cameraState.references.get(id);
}
async function fetchStoredReference(id,entry) {
  entry.image=null;entry.error=null;
  try{
    entry.image=await imageExchange(meterUrl(id)+"/reference");
    entry.loaded=true;entry.uncertain=false;
  }catch(error){
    if(error.status===404){entry.loaded=true;entry.uncertain=false;}
    else{entry.loaded=false;entry.error=error.code??"image_request";}
  }
}
async function loadReference(record) {
  const entry=referenceEntry(record.id);
  if(entry.pending)return;
  entry.pending=true;if(activeReferenceView(record.id))render();
  try{await fetchStoredReference(record.id,entry);}
  finally{entry.pending=false;if(activeReferenceView(record.id))render();}
}
function chooseReferenceFile(entry,file) {
  entry.file=null;entry.error=null;
  if(file){
    if(file.type!=="image/jpeg")entry.error="upload_type";
    else if(!file.size)entry.error="image_invalid";
    else if(file.size>IMAGE_LIMIT)entry.error="image_size";
    else entry.file=file;
  }
  render();
}
async function uploadReference(record,entry) {
  if(!activeReferenceView(record.id)||record.mode!=="demo"||!entry.loaded||entry.pending||entry.uncertain||!entry.file)return;
  const file=entry.file;entry.pending=true;entry.error=null;
  clearTimeout(toastTimer);toast.classList.remove("show");toast.textContent="";render();
  try{
    const accepted=await imageExchange(meterUrl(record.id)+"/reference",{method:"POST",body:file,
      headers:{"Content-Type":"image/jpeg","X-WMR-Upload":"1"},expectNoContent:true});
    entry.file=null;
    await fetchStoredReference(record.id,entry);
    if(accepted.etag&&entry.image?.etag===accepted.etag){
      if(activeReferenceView(record.id))showToast(t("Referenzbild gespeichert.","Reference image stored."));
    }else{entry.image=null;entry.loaded=false;entry.uncertain=true;entry.error="reference_readback";}
  }catch(error){
    entry.error=error.code??"image_request";
    if(!error.status||error.status>=500){entry.uncertain=true;entry.image=null;entry.loaded=false;}
  }finally{entry.pending=false;if(activeReferenceView(record.id))render();}
}
function referenceView(record) {
  const entry=referenceEntry(record.id);
  return element("div",{className:"source-workspace"},
    element("div",{className:"source-main"},
      element("h2",{},t("Referenzbild","Reference image")),
      paragraph(t("Lade ein unabhängiges JPEG für diesen Demo-Zähler hoch. Kamera-Testbilder werden nicht automatisch als Referenz übernommen.","Upload an independent JPEG for this demo meter. Camera test images are not automatically used as references."),"muted small"),
      element("div",{className:"field"},element("label",{for:"reference-file"},t("JPEG-Referenz hochladen","Upload JPEG reference")),
        element("input",{id:"reference-file",type:"file",accept:"image/jpeg,.jpg,.jpeg",disabled:entry.pending||state.mutation||entry.uncertain,onChange:event=>chooseReferenceFile(entry,event.target.files?.[0])})),
      entry.file?paragraph(t("Ausgewählt: ","Selected: ")+entry.file.name,"muted small"):null,
      paragraph(t("Maximal 5 MiB, 4096 Pixel je Seite und 4 Megapixel.","Maximum 5 MiB, 4096 pixels per side and 4 megapixels."),"muted small"),
      element("div",{className:"source-actions"},
        button(t("Referenz speichern","Store reference"),()=>uploadReference(record,entry),{className:"primary",disabled:!entry.file||!entry.loaded||entry.pending||entry.uncertain||state.mutation}),
        button(t("Neu laden","Reload reference"),()=>loadReference(record),{disabled:entry.pending||state.mutation})),
      entry.error?paragraph(entry.error==="upload_type"?t("Wähle ein JPEG-Bild aus.","Select a JPEG image."):cameraErrorText(entry.error),"source-error"):null,
      entry.uncertain&&entry.error!=="reference_readback"?paragraph(t("Speichern konnte nicht bestätigt werden. Lade das gespeicherte Referenzbild vor einem weiteren Upload neu.","Upload could not be confirmed. Reload the stored reference before another upload."),"notice"):null),
    element("div",{className:"source-preview"},
      element("h2",{},t("Gespeicherte Referenz","Stored reference")),
      element("div",{className:"image-panel"},
        entry.pending?paragraph(t("Referenz wird geladen…","Loading reference…"),"muted"):
        entry.image?element("img",{src:entry.image.dataUrl,alt:t("Gespeichertes Referenzbild","Stored reference image")}):
        entry.loaded?paragraph(t("Kein Referenzbild gespeichert.","No reference image stored."),"muted"):
        paragraph(t("Referenzbild nicht verfügbar.","Reference image unavailable."),"muted")),
      entry.image?paragraph(entry.image.width+" × "+entry.image.height+" px · "+t("Keine Messung, noch keine Kalibrierung","Not a reading; not yet calibrated"),"muted small"):null));
}

function configView(record) {
  const draft=draftFor(record);
  const uncertain=state.uncertainSaves.has(record.id);
  const steps=[t("Bildquelle","Image source"),t("Referenz","Reference"),t("Ziffernwerk","Roller digits"),t("Zeiger","Analog dials"),t("Betrieb","Operation")];
  const stepper=element("nav",{className:"stepper","aria-label":t("Konfigurationsschritte","Configuration steps")},
    steps.map((label,i)=>button("",()=>selectConfigStep(i),{disabled:state.mutation||![0,1,4].includes(i),"aria-current":i===state.configStep?"step":"false",title:![0,1,4].includes(i)?t("Noch nicht verfügbar","Not yet available"):label})));
  [...stepper.children].forEach((node,i)=>node.append(element("span",{},String(i+1))," "+steps[i]));
  if(state.configStep===0)return element("div",{className:"content"},stepper,cameraConfiguration(record));
  if(state.configStep===1)return element("div",{className:"content"},stepper,referenceView(record));
  const form=element("form",{className:"form-area",novalidate:"",onSubmit:event=>{event.preventDefault();saveConfiguration(record,draft);}},
    element("h2",{},t("Demo-Konfiguration","Demo configuration")),
    paragraph(t("Kalibrierung und automatische Erkennung sind in dieser Version noch nicht verfügbar.","Calibration and automatic recognition are not available in this version yet."),"muted small"),
    meterFields(draft),
    element("div",{className:"form-footer"},element("button",{type:"submit",className:"primary",disabled:state.mutation||uncertain},state.mutation?t("Speichert…","Saving…"):t("Speichern","Save"))));
  return element("div",{className:"content"},stepper,form);
}

function selectTab(tab,focus=false) { if(state.mutation)return;state.tab=tab;state.formError=null;if(tab!=="config")cameraState.editor=null;render();if(tab==="config"&&state.configStep===0&&!cameraState.loaded&&!cameraState.loading)loadSources();if(tab==="config"&&state.configStep===1&&state.record&&!referenceEntry(state.record.id).loaded)loadReference(state.record);if(focus)document.getElementById("tab-"+tab)?.focus(); }
function tabKey(event,tabs,key){
  const index=tabs.findIndex(([id])=>id===key);let next;
  if(event.key==="ArrowRight")next=(index+1)%tabs.length;
  else if(event.key==="ArrowLeft")next=(index+tabs.length-1)%tabs.length;
  else if(event.key==="Home")next=0;else if(event.key==="End")next=tabs.length-1;else return;
  event.preventDefault();selectTab(tabs[next][0],true);
}
function detailView() {
  if(state.loading)return element("div",{className:"detail"},paragraph(t("Zähler wird geladen…","Loading meter…"),"initial-loading"));
  if(state.error){
    const retry=state.error==="detail"&&state.selectedId?()=>selectMeter(state.selectedId):loadMeters;
    return element("div",{className:"detail empty-area"},
      element("h1",{},t("Zähler konnten nicht geladen werden","Unable to load meters")),
      paragraph(t("Versuche es erneut.","Try again."),"muted"),button(t("Erneut versuchen","Retry"),retry));
  }
  const record=state.record;
  if(!record)return element("div",{className:"detail empty-area"},element("h1",{},t("Keine Zähler","No meters")),button(t("Demo-Zähler anlegen","Create demo meter"),openWizard,{className:"primary"}));
  const tabs=[["overview",t("Übersicht","Overview")],["config",t("Konfiguration","Configuration")],["history",t("Verlauf","History")]];
  return element("div",{className:"detail"},
    element("header",{className:"detail-head"},element("h1",{},record.name),paragraph(t("Demo-Zähler · keine automatische Erfassung","Demo meter · no automatic capture"))),
    element("div",{className:"tabs",role:"tablist","aria-label":t("Zähleransicht","Meter view")},tabs.map(([key,label])=>button(label,()=>selectTab(key,true),{id:"tab-"+key,role:"tab","aria-controls":"meter-panel","aria-selected":String(state.tab===key),tabindex:state.tab===key?"0":"-1",disabled:state.mutation,onKeyDown:event=>tabKey(event,tabs,key)}))),
    element("div",{id:"meter-panel",role:"tabpanel","aria-labelledby":"tab-"+state.tab},state.tab==="overview"?overviewView(record):state.tab==="history"?historyView():configView(record)));
}
function openWizard() {
  if(state.loading||state.error||state.mutation)return;
  cameraState.editor=null;
  state.wizard={step:0,name:"",baseline:"",previousPage:state.page,previousTab:state.tab,uncertain:false};
  state.page="wizard";state.formError=null;render();
}
function cancelWizard() {
  if(state.mutation||!state.wizard)return;
  const previous=state.wizard;
  state.page=previous.previousPage;state.tab=previous.previousTab;state.wizard=null;state.formError=null;render();
}
function wizardBack() {
  if(!state.mutation&&state.wizard&&state.wizard.step>0){
    state.wizard.step--;state.formError=null;render();
  }
}
async function advanceWizard() {
  const draft=state.wizard;
  if(!draft||state.mutation||draft.uncertain)return;
  const normalized=normalizeDraft(draft.step===0?{name:draft.name,baseline:""}:draft);
  if(normalized.error){state.formError=normalized.error;render();return;}
  if(draft.step===0){
    draft.name=normalized.value.name;draft.step=1;state.formError=null;render();return;
  }
  state.mutation=true;state.formError=null;render();
  try{
    const desired=normalized.value;
    const created=meterRecord(await request(API,"POST",desired));
    if(created.name!==desired.name||created.baseline_m3!==desired.baseline_m3||state.meters.some(m=>m.id===created.id))throw new Error("unconfirmed creation");
    state.meters=[...state.meters,created];state.record=created;state.selectedId=created.id;
    state.page="meter";state.tab="overview";state.wizard=null;
    showToast(t("Demo-Zähler hinzugefügt.","Demo meter added."));
  }catch(error){
    if(error.status&&error.status<500)state.formError="create";
    else {state.formError="create_uncertain";draft.uncertain=true;}
  }finally{state.mutation=false;render();}
}
function wizardView() {
  const draft=state.wizard;
  const textSteps=[t("Demo-Zähler","Demo meter"),t("Ausgangswert & Bestätigung","Baseline & confirmation")];
  const steps=element("nav",{className:"stepper","aria-label":t("Einrichtungsschritte","Setup steps")},
    textSteps.map((label,i)=>button("",()=>{},{disabled:true,"aria-current":draft.step===i?"step":"false"})));
  [...steps.children].forEach((node,i)=>node.append(element("span",{},String(i+1)),textSteps[i]));
  const form=element("form",{className:"form-area",novalidate:"",onSubmit:event=>{event.preventDefault();advanceWizard();}},
    draft.step===0?[
      element("h2",{},t("Demo-Zähler anlegen","Set up demo meter")),
      paragraph(t("Dieser Zähler dient nur zur lokalen Demonstration. Kamera-Testbilder sind möglich, aber es werden keine automatischen Messungen durchgeführt oder veröffentlicht.","This meter is for local demonstration only. Camera test images are available, but no automatic measurements are performed or published."),"muted small"),
      meterFields(draft,true,false)
    ]:[
      element("h2",{},t("Ausgangswert & Bestätigung","Baseline & confirmation")),
      element("dl",{className:"summary"},element("dt",{},t("Name","Name")),element("dd",{},draft.name),
        element("dt",{},t("Modus","Mode")),element("dd",{},"Demo")),
      meterFields(draft,false,true),
      paragraph(t("Mit Zähler hinzufügen wird die Demo-Konfiguration lokal gespeichert. Es werden keine echten Messungen gestartet.","Add demo meter stores the demo configuration locally. It does not start real measurements."),"muted small")
    ],
    element("div",{className:"form-footer"},
      button(t("Abbrechen","Cancel"),cancelWizard,{className:"quiet",disabled:state.mutation}),
      button(t("Zurück","Back"),wizardBack,{disabled:state.mutation||draft.step===0}),
      element("button",{type:"submit",className:"primary",disabled:state.mutation||draft.uncertain},state.mutation?t("Speichert…","Saving…"):draft.step===0?t("Weiter","Continue"):t("Demo-Zähler hinzufügen","Add demo meter"))));
  return element("div",{className:"wizard"},
    element("header",{className:"detail-head"},element("h1",{},t("Wasserzähler einrichten","Set up water meter"))),
    element("div",{className:"content"},steps,form));
}

function integrationView() {
  return element("div",{className:"detail"},
    element("header",{className:"detail-head"},element("h1",{},"Home Assistant Integration"),paragraph(t("Optional · deaktiviert","Optional · disabled"))),
    element("div",{className:"content"},paragraph(t("MQTT wird in dieser Version noch nicht unterstützt. Es werden keine Verbindungen aufgebaut.","MQTT is not supported in this version. No connections are opened."),"notice")));
}
function renderFormAlert() {
  const inConfig=state.page==="meter"&&state.tab==="config"&&!!state.record;
  const inWizard=state.page==="wizard"&&!!state.wizard;
  const uncertain=inConfig&&state.uncertainSaves.has(state.record.id);
  const uncertainCreate=inWizard&&state.wizard.uncertain;
  const error=uncertain?"uncertain":uncertainCreate?"create_uncertain":(inConfig||inWizard)?state.formError:null;
  const key=error?language+":"+error:"";
  if(formAlert.dataset.key===key)return;
  formAlert.dataset.key=key;
  formAlert.classList.toggle("show",!!error);
  formAlert.replaceChildren(...(error?[element("p",{},formErrorMessage(error)),
    ...(uncertain||uncertainCreate?[button(t("Neu laden und prüfen","Reload and review"),()=>location.reload())]:[])]:[]));
}

function render() {
  renderHeader();
  workspace.setAttribute("aria-busy",String(state.loading||state.mutation));
  workspace.replaceChildren(state.page==="wizard"&&state.wizard?wizardView():element("div",{className:"layout"},meterNavigation(),state.page==="integration"?integrationView():detailView()));
  renderFormAlert();
}
loadMeters();
