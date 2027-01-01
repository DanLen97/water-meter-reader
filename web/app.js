"use strict";
import {orientationFrame,reprojectGeometry,pointFromClient,calibrationView,moveRegion,moveRegionGroup,templateDigitRect,resizeRegion,
  appendRegion,replaceRegion,removeRegion,reorderRegion,setDialPoint,dialCalibrationValid,regionInsideSource,jpegHeaderDimensions,coordinateUnit}
  from "./calibration-geometry.mjs";
import {recognitionDiagnostic} from "./recognition-diagnostic.mjs";
import {readingPanel,resumeReview} from "./reading-history.mjs";
import {learningBadge,watchLearningBadge,learningPanel,learningSettings} from "./learning.mjs";

// The module's directory is the authenticated ingress mount (or "/" standalone).
// Only resolve internal, app-owned API route strings; never use forwarded headers,
// camera URLs, backend-provided URLs, or external origins to determine the mount.
const appBase=new URL(".",import.meta.url);
function appUrl(path){
  if(typeof path!=="string"||!/^\/api\/v1\/[a-zA-Z0-9_/-]+(?:\?[a-zA-Z0-9_=&-]+)?$/.test(path))throw new Error("invalid internal API path");
  const url=new URL(path.slice(1),appBase);
  if(url.origin!==location.origin||!url.pathname.startsWith(appBase.pathname))throw new Error("invalid API mount");
  return url.href;
}
const intentHeaders=method=>method==="GET"||method==="HEAD"?{}:{"X-WMR-Intent":"same-origin"};
const APP_VERSION = '0.10.0';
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
     !(value.source_id===undefined||value.source_id===null||isId(value.source_id))||
     !(value.acquisition_enabled===undefined||typeof value.acquisition_enabled==="boolean")) {
    throw new Error("invalid meter response");
  }
  return {id:value.id,name:value.name,mode:"demo",baseline_m3:value.baseline_m3,source_id:value.source_id??null,acquisition_enabled:value.acquisition_enabled??null};
}
async function request(path, method = "GET", data, signal) {
  const controller=new AbortController();
  const cancel=()=>controller.abort();
  if(signal?.aborted)cancel();else signal?.addEventListener("abort",cancel,{once:true});
  const timeout=setTimeout(cancel,data?.reference_jpeg_base64?25000:path.endsWith("/configuration/test-recognition")?13000:10000);
  try{
    const response=await fetch(appUrl(path),{method,signal:controller.signal,mode:"same-origin",credentials:"same-origin",redirect:"error",cache:"no-store",
      headers:{"Accept":"application/json",...intentHeaders(method),...(data !== undefined ? {"Content-Type":"application/json"} : {})},
      ...(data !== undefined ? {body:JSON.stringify(data)} : {})
    });
    if(!response.ok){const error=new Error("API "+response.status);error.status=response.status;throw error;}
    if(method==="DELETE"&&response.status===204)return null;
    if(!response.headers.get("content-type")?.toLowerCase().includes("application/json"))throw new Error("invalid response type");
    return await response.json();
  }finally{clearTimeout(timeout);signal?.removeEventListener("abort",cancel);}
}
const meterUrl = id => API+"/"+encodeURIComponent(id);
const state = {meters:[],selectedId:null,record:null,page:"meter",tab:"overview",loading:true,error:null,mutation:false,uncertainSaves:new Set(),formError:null,wizard:null,configStep:4,meterAction:null};
let loadSequence = 0, selectionController, toastTimer, routesReady=false, stopLearningBadge=null;
const routeSteps=["source","reference","digits","dials","operation"];
// View identity only. Strictly allow known route segments and a meter UUID;
// never serialize drafts, secrets, names, camera URLs, image data or values.
function parseRoute(hash){
  if(hash==="#/settings/home-assistant")return {page:"integration"};
  if(hash==="#/settings/learning")return {page:"learning-settings"};
  if(hash==="#/new")return {page:"wizard"};
  if(hash==="#/meters")return {page:"meter",id:null,tab:"overview",step:4};
  const match=/^#\/meter\/([0-9a-f-]{36})\/(overview|history|config|learning)(?:\/(source|reference|digits|dials|operation))?$/i.exec(hash);
  if(!match||!isId(match[1])||!(["overview","history","config","learning"].includes(match[2]))||((match[2]==="config")!==!!match[3]))return null;
  const step=match[3]?routeSteps.indexOf(match[3]):4;if(step<0)return null;
  return {page:"meter",id:match[1].toLowerCase(),tab:match[2],step};
}
function stateHash(){
  if(state.page==="wizard")return "#/new";
  if(state.page==="integration")return "#/settings/home-assistant";
  if(state.page==="learning-settings")return "#/settings/learning";
  if(!state.selectedId)return "#/meters";
  return "#/meter/"+state.selectedId+"/"+state.tab+(state.tab==="config"?"/"+routeSteps[state.configStep]:"");
}
function writeRoute(mode="push"){
  const hash=stateHash();if(location.hash===hash)return;
  // A fragment-only URL preserves the current standalone or authenticated
  // ingress document, including its index.html form. No network navigation.
  history[mode==="replace"?"replaceState":"pushState"](null,"",hash);
}
function exitWizard(){
  if(!state.wizard)return;
  if(portableDialog?.wizardDraft===state.wizard)closePortable(portableDialog);
  invalidateProposals(state.wizard);state.wizard=null;cameraState.editor=null;cameraState.capture=null;
}
async function applyRoute(){
  if(state.mutation){writeRoute("replace");return;}
  const route=parseRoute(location.hash);
  if(!routesReady){
    // During the collection request, its completion reads the latest hash.
    // After a collection failure, settings can still be opened independently;
    // returning to a meter retries the collection, never assumes it is empty.
    if(state.loading)return;
    if(route?.page==="integration"){openIntegration("replace",true);return;}
    if(state.page==="integration")clearHaSettings();
    state.page="meter";state.record=null;state.selectedId=null;
    await loadMeters();return;
  }
  if(state.meterAction)state.meterAction=null;
  if(route?.page==="wizard"){
    if(state.page!=="wizard"||!state.wizard)openWizard("replace",true);
    else render();
    return;
  }
  exitWizard();
  if(route?.page==="integration"){openIntegration("replace",true);return;}
  if(route?.page==="learning-settings"){openLearningSettings("replace",true);return;}
  const meter=state.meters.find(m=>m.id.toLowerCase()===route?.id);
  const chosen=meter??state.meters[0];
  const tab=meter?route.tab:"overview",step=meter?route.step:4;
  if(chosen){
    if(state.page==="meter"&&state.record?.id===chosen.id&&!state.loading&&!state.error){
      if(tab==="config"){if(state.configStep!==step)cameraState.editor=null;state.configStep=step;}
      selectTab(tab,false,"replace");
    }else await selectMeter(chosen.id,{tab,step,routeMode:"replace"});
  }else{
    if(state.page==="integration")clearHaSettings();
    ++loadSequence;selectionController?.abort();state.record=null;state.selectedId=null;state.page="meter";
    state.tab="overview";state.configStep=4;state.loading=false;state.error=null;state.formError=null;
    cameraState.editor=null;writeRoute("replace");render();
  }
}
let haState={loading:false,record:null,draft:null,error:null,blocked:false};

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
function brandMark(){
  const svg=svgElement("svg",{viewBox:"0 0 64 64",width:"28",height:"28","aria-hidden":"true",focusable:"false",class:"brand-mark"});
  svg.append(svgElement("path",{class:"logo-ink-stroke",fill:"none","stroke-width":7,"stroke-linecap":"square",d:"M10 43a26 26 0 1 1 44 0"}),
    svgElement("path",{class:"logo-ink",d:"m43 16-15 17 5 5 17-17Z"}),
    svgElement("path",{class:"logo-accent-stroke",fill:"none","stroke-width":7,"stroke-linecap":"square","stroke-linejoin":"round",d:"M5 51c9.5 0 9.5-6 19-6s10 6 19 6 9.5-6 16-6"}));
  return svg;
}
function renderHeader() {
  document.documentElement.lang=language;document.documentElement.dataset.theme=theme;
  const locale=element("select",{"aria-label":t("Sprache","Language"),onChange:event=>setLanguage(event.target.value)},
    element("option",{value:"de"},"DE"),element("option",{value:"en"},"EN"));
  locale.value=language;
  document.title=t("Wasserzähler-Ausleser","Water Meter Reader");
  header.replaceChildren(element("div",{className:"brand"},brandMark(),document.title),
    element("div",{className:"top-controls"},locale,button(theme==="dark"?"☀":"☾",toggleTheme,{"aria-label":t("Design wechseln","Toggle theme"),title:t("Design wechseln","Toggle theme")})));
}
function replaceRecord(value) {
  state.meters=state.meters.map(m=>m.id===value.id?value:m);
  state.record=value;
}
async function selectMeter(id,{tab="overview",step=4,routeMode="push"}={}) {
  if(!routesReady||state.mutation || !state.meters.some(m=>m.id===id)) return;if(state.page==="integration")clearHaSettings();if(state.record)invalidateProposals(calibrationEntries.get(state.record.id),{pendingOnly:true});
  const turn=++loadSequence;
  selectionController?.abort();
  selectionController=new AbortController();
  state.selectedId=id;state.record=null;state.error=null;state.loading=true;state.page="meter";state.tab=tab;state.formError=null;state.configStep=step;cameraState.editor=null;
  writeRoute(routeMode);render();
  try {
    const value=meterRecord(await request(meterUrl(id),"GET",undefined,selectionController.signal));
    if(turn!==loadSequence)return;
    if(value.id!==id)throw new Error("mismatched meter identity");
    replaceRecord(value);
  }catch(error) {
    if(turn!==loadSequence) return;
    if(error.status===404){
      state.meters=state.meters.filter(m=>m.id!==id);state.loading=false;
      // A meter removed since collection read cannot remain selected.
      // Resolve against the remaining known identities, never against URL input alone.
      await applyRoute();return;
    }
    state.error="detail";
  }finally {
    if(turn===loadSequence){state.loading=false;render();if(state.record&&state.tab==="config")loadCurrentConfiguration();}
  }
}
async function loadMeters() {
  const turn=++loadSequence;
  selectionController?.abort();
  selectionController=new AbortController();
  routesReady=false;state.loading=true;state.error=null;render();
  try{
    const result=await request(API,"GET",undefined,selectionController.signal);
    if(turn!==loadSequence) return;
    if(!result || !Array.isArray(result.meters)) throw new Error("invalid meter collection");
    const records=result.meters.map(meterRecord);
    if(new Set(records.map(m=>m.id)).size!==records.length) throw new Error("duplicate meter");
    state.meters=records;state.record=null;state.selectedId=null;
    routesReady=true;state.loading=false;await applyRoute();
  }catch(error){if(turn===loadSequence){
    if(parseRoute(location.hash)?.page==="integration"){state.loading=false;openIntegration("replace",true);}
    else state.error="list";
  }}
  finally{if(turn===loadSequence){state.loading=false;render();}}
}
function openIntegration(routeMode="push",fromRoute=false) {
  if((state.loading&&!fromRoute)||state.mutation)return;if(state.record)invalidateProposals(calibrationEntries.get(state.record.id),{pendingOnly:true});
  ++loadSequence;selectionController?.abort();
  state.loading=false;state.error=null;if(state.page!=="integration")clearHaSettings();state.page="integration";cameraState.editor=null;writeRoute(routeMode);render();
}
function openLearningSettings(routeMode="push",fromRoute=false){
  if((state.loading&&!fromRoute)||state.mutation||!routesReady)return;
  if(state.record)invalidateProposals(calibrationEntries.get(state.record.id),{pendingOnly:true});
  ++loadSequence;selectionController?.abort();state.loading=false;state.error=null;
  if(state.page==="integration")clearHaSettings();state.page="learning-settings";cameraState.editor=null;writeRoute(routeMode);render();
}
function meterStatus(meter){
  return meter.acquisition_enabled===true?t("Geplant aktiv","Scheduled active"):meter.acquisition_enabled===false?t("Pausiert","Paused"):t("Lokal","Local");
}
function closeMeterAction(){
  if(state.mutation)return;
  const action=state.meterAction,id=action?.meter.id;state.meterAction=null;render();
  if(!id)return;
  const visible=b=>b.offsetParent!==null&&!b.disabled&&b.dataset.meterId===id;
  if(action.origin==="header"){
    const key=["pause","resume"].includes(action.kind)?"acquisition":action.kind;
    const target=[...workspace.querySelectorAll(".meter-title-actions button")].find(b=>visible(b)&&b.dataset.meterAction===key);
    if(target){target.focus();return;}
  }
  [...workspace.querySelectorAll(".meter-menu-trigger")].find(visible)?.focus();
}
async function openMeterAction(meter,kind,origin="menu"){
  if(state.mutation||state.loading||state.page==="wizard"||state.meterAction)return;
  if(kind==="edit") {if(state.selectedId!==meter.id||state.page!=="meter")await selectMeter(meter.id,{tab:"config",step:0});else if(state.record?.id===meter.id){state.configStep=0;selectTab("config",true);}return;}
  const entry=calibrationEntries.get(meter.id);
  if(Object.values(entry?.dirty??{}).some(Boolean)||state.uncertainSaves.has(meter.id)){
    showToast(t("Bitte speichere oder verwirf zuerst die Konfigurationsänderungen dieses Zählers.","Save or discard this meter’s configuration changes first."));return;
  }
  const action={meter,kind,origin,config:null,loading:true,error:null,name:meter.name};state.meterAction=action;render();
  try{
    const config=configurationRecord(await request(configurationUrl(meter.id)),meter.id);
    if(state.meterAction!==action)return;
    if(config.name!==meter.name){action.error=t("Der Zähler wurde zwischenzeitlich geändert. Lade die Liste neu.","The meter changed in the meantime. Reload the meter list.");return;}
    if((kind==="pause"&&!config.operation.enabled)||(kind==="resume"&&config.operation.enabled)){action.error=t("Der Betriebsstatus wurde geändert. Lade die Liste neu.","Acquisition status changed. Reload the meter list.");return;}
    action.config=config;
  }catch{if(state.meterAction===action)action.error=t("Konfiguration konnte nicht geladen werden.","Unable to load meter configuration.");}
  finally{if(state.meterAction===action){action.loading=false;render();}}
}
// Explain only prerequisites established by the freshly read configuration.
// This is an early UI guard, not a substitute for server-side CAS/eligibility.
function resumePrerequisite(config){
  if(!config)return null;
  if(config.source_id===null)return {step:0,label:t("Zur Bildquelle","Open image source"),reason:t("Es ist keine Kameraquelle zugeordnet. Wähle zuerst eine Kameraquelle und speichere sie.","No camera source is assigned. Select and save a camera source first.")};
  if(config.reference===null)return {step:1,label:t("Zur Referenz","Open reference"),reason:t("Es ist kein Referenzbild gespeichert. Füge zuerst ein Referenzbild hinzu und speichere es.","No reference image is stored. Add and save a reference image first.")};
  if(!config.digits.length)return {step:2,label:t("Zum Ziffernwerk","Open roller digits"),reason:t("Es sind keine Ziffernbereiche eingerichtet. Lege sie zuerst fest und speichere sie.","No roller digit regions are configured. Define and save them first.")};
  if(config.calibration_status!=="confirmed"||config.confirmed_geometry_revision!==config.geometry_revision)return {step:4,label:t("Zum Betrieb","Open Operation"),reason:t("Die aktuelle Geometrie ist noch nicht bestätigt. Prüfe und bestätige sie im Schritt Betrieb.","The current geometry is not confirmed. Review and confirm it in Operation.")};
  const operation=config.operation;
  if(!operation.baseline_confirmed||operation.baseline_m3===null||operation.baseline_confirmation_error)return {step:4,label:t("Zum Betrieb","Open Operation"),reason:t("Der manuelle Ausgangswert ist für die aktuelle Kalibrierung nicht bestätigt. Prüfe und bestätige ihn im Schritt Betrieb.","The manual baseline is not confirmed for the current calibration. Review and confirm it in Operation.")};
  if(operation.max_rate_m3_per_hour===null||operation.max_rate_m3_per_hour==="0")return {step:4,label:t("Zum Betrieb","Open Operation"),reason:t("Es ist kein gültiger maximaler Durchfluss gespeichert. Lege ihn im Schritt Betrieb fest und speichere ihn.","No valid maximum flow rate is stored. Set and save it in Operation.")};
  return null;
}
function openResumePrerequisite(action){
  if(state.meterAction!==action||state.mutation||action.error||action.loading||action.kind!=="resume")return;
  const prerequisite=resumePrerequisite(action.config);if(!prerequisite)return;
  const id=action.meter.id,entry=calibrationEntries.get(id);
  if(Object.values(entry?.dirty??{}).some(Boolean)||state.uncertainSaves.has(id))return;
  // Re-enter configuration through the normal route/readback path rather
  // than auto-confirming or reusing an older loaded calibration snapshot.
  if(entry){calibrationEntries.delete(id);cameraState.choices.delete(id);}
  state.meterAction=null;
  selectMeter(id,{tab:"config",step:prerequisite.step});
}
async function confirmMeterAction(action){
  if(state.meterAction!==action||state.mutation||!action.config||action.error)return;
  const {kind,meter,config}=action,id=meter.id,name=action.name.trim();
  if(kind==="resume"&&resumePrerequisite(config))return;
  if(kind==="rename"&&(!name||Array.from(name).length>100||/[\p{Cc}\p{Cs}]/u.test(name))){action.validation=t("Gib einen Zählernamen mit 1–100 Zeichen ein.","Enter a meter name of 1–100 characters.");render();return;}
  state.mutation=true;render();
  try{
    if(kind==="delete"){
      const result=await request(meterUrl(id),"DELETE",{expected_revision:config.revision,confirm_delete:true});
      if(result!==null)throw new Error("unconfirmed deletion");
      calibrationEntries.delete(id);cameraState.choices.delete(id);state.uncertainSaves.delete(id);state.meters=state.meters.filter(m=>m.id!==id);
      if(state.selectedId===id){state.record=null;state.selectedId=null;state.page="meter";state.tab="overview";}
      state.meterAction=null;state.mutation=false;render();showToast(t("Zähler gelöscht.","Meter deleted."));
      if(!state.selectedId&&state.meters.length)await selectMeter(state.meters[0].id,{routeMode:"replace"});else writeRoute("replace");return;
    }
    const enabled=kind==="resume";
    const update=configurationRecord(await request(kind==="rename"?configurationUrl(id):meterUrl(id)+"/acquisition","PATCH",kind==="rename"?{expected_revision:config.revision,step:"source",name}:{expected_revision:config.revision,enabled}),id);
    if(update.revision<=config.revision||(kind==="rename"?update.name!==name:update.operation.enabled!==enabled))throw new Error("unconfirmed meter change");
    const record=configToMeter(update);state.meters=state.meters.map(m=>m.id===id?record:m);if(state.selectedId===id)state.record=record;
    calibrationEntries.delete(id);cameraState.choices.delete(id);state.meterAction=null;
    showToast(kind==="rename"?t("Zähler umbenannt.","Meter renamed."):enabled?t("Geplante Messversuche fortgesetzt.","Scheduled measurement attempts resumed."):t("Geplante Messversuche pausiert.","Scheduled measurement attempts paused."));
  }catch(error){
    action.error=error.status===409?(kind==="delete"?t("Löschen nicht möglich: Der Zähler wurde geändert, Home Assistant-Ausgabe ist noch aktiv oder die MQTT-Bereinigung nicht abgeschlossen. Prüfe diese Einstellungen separat und lade die Liste neu. Es wurde nichts automatisch deaktiviert.","Deletion unavailable: the meter changed, Home Assistant output is still enabled or its MQTT cleanup incomplete. Check those settings separately and reload the list. Nothing was disabled automatically."):t("Änderung nicht möglich: Konfiguration, Betrieb oder Home Assistant prüfen. Lade die Liste neu, bevor du es erneut versuchst.","Change unavailable: check configuration, operation or Home Assistant. Reload the meter list before retrying.")):t("Änderung nicht bestätigt. Lade die Liste neu und prüfe den gespeicherten Stand.","Change not confirmed. Reload the meter list and check the stored state.");
    if(state.meters.some(m=>m.id===id)){calibrationEntries.delete(id);cameraState.choices.delete(id);}
  }finally{state.mutation=false;render();if(state.record?.id===id&&activeConfiguration(id)&&!calibrationEntry(id).loaded)loadCalibration(state.record);}
}
function meterActionDialog(){
  const action=state.meterAction;if(!action)return null;const {kind,meter,config}=action;
  const prerequisite=kind==="resume"&&config&&!action.error?resumePrerequisite(config):null;
  const label={rename:t("Umbenennen","Rename"),pause:t("Pausieren","Pause"),resume:t("Fortsetzen","Resume"),delete:t("Endgültig löschen","Delete permanently")}[kind];
  const dialog=element("dialog",{className:"meter-dialog","aria-labelledby":"meter-dialog-title"},
    element("h2",{id:"meter-dialog-title"},label+": "+meter.name),
    action.loading?paragraph(t("Konfiguration wird geladen.","Loading configuration."),"muted"):null,
    action.error?paragraph(action.error,"notice error"):null,
    config&&kind==="rename"?field(t("Zählername","Meter name"),"meter-rename",action.name,value=>{action.name=value;action.validation=null;},{maxlength:100}):null,
    config&&kind==="delete"?paragraph(t("Dieser Zähler, seine Konfiguration und seine gespeicherten Messdaten werden unwiderruflich gelöscht. Die Kameraquelle bleibt erhalten.","This meter, its configuration and stored readings will be permanently deleted. Its camera source remains.")):null,
    config&&kind==="delete"?paragraph(t("Für das Löschen muss die globale Home Assistant-Ausgabe aus sein und ihre Bereinigung für diesen Zähler abgeschlossen sein. Geplante Messversuche dieses Zählers enden mit dem Löschen.","Global Home Assistant output must be disabled and its cleanup for this meter finished. Scheduled measurement attempts for this meter stop upon deletion."),"muted small"):null,
    config&&kind==="pause"?paragraph(t("Geplante lokale Messversuche werden angehalten. Gespeicherte Messungen bleiben erhalten.","Scheduled local measurement attempts will be paused. Stored readings remain unchanged.")):null,
    prerequisite?element("div",{className:"notice"},paragraph(prerequisite.reason),button(prerequisite.label,()=>openResumePrerequisite(action),{disabled:state.mutation})):null,
    config&&kind==="resume"&&!prerequisite&&!action.error?paragraph(t("Geplante lokale Messversuche fortsetzen, sofern alle Sicherheitsvoraussetzungen erfüllt sind. Nur geprüfte Messwerte werden übernommen.","Resume scheduled local measurement attempts if all safety prerequisites are met. Only readings that pass all checks are accepted.")):null,
    action.validation?paragraph(action.validation,"notice error"):null,
    element("div",{className:"form-footer"},button(t("Abbrechen","Cancel"),closeMeterAction,{disabled:state.mutation}),
      action.error?button(t("Liste neu laden","Reload meter list"),()=>{state.meterAction=null;loadMeters();},{disabled:state.mutation}):button(label,()=>confirmMeterAction(action),{className:kind==="delete"?"danger-button":"primary",disabled:state.mutation||action.loading||!config||!!prerequisite})));
  dialog.addEventListener("cancel",event=>{event.preventDefault();closeMeterAction();});return dialog;
}
// Portable configuration is intentionally transient: no browser persistence
// or automatic camera acquisition. Only server-validated input can prefill
// a wizard; every edited document is revalidated before the atomic import.
const PORTABLE_LIMIT=Math.ceil(5*1024*1024/3)*4+65536;
let portableDialog=null;
function portableModal(title){
  if(portableDialog||state.mutation||state.loading)return null;
  const dialog=element("dialog",{className:"meter-dialog portable-dialog","aria-label":title});
  portableDialog=dialog;dialog.append(element("h2",{},title));document.body.append(dialog);dialog.showModal();
  return dialog;
}
function closePortable(dialog){
  if(portableDialog!==dialog)return;
  for(const field of dialog.querySelectorAll("input,textarea")){if(field.type!=="file")field.value="";}
  dialog.close();dialog.remove();portableDialog=null;
}
async function exportPortable(meter){
  const dialog=portableModal(t("Konfiguration exportieren","Export configuration"));if(!dialog)return;
  const status=paragraph(t("Wird geladen…","Loading…"),"muted"),area=element("textarea",{readonly:"",rows:5,"aria-label":t("Portable Konfiguration","Portable configuration"),spellcheck:"false"});
  const close=button(t("Schließen","Close"),()=>closePortable(dialog));
  const copy=button(t("Kopieren","Copy"),async()=>{try{await navigator.clipboard.writeText(area.value);status.textContent=t("Kopiert.","Copied.");}catch{area.select();status.textContent=t("Text markieren und manuell kopieren.","Select and copy the text manually.");}},{disabled:true});
  const download=button(t("Datei speichern","Download file"),()=>{const url=URL.createObjectURL(new Blob([area.value],{type:"application/json"}));const a=element("a",{href:url,download:"meter-configuration.json"});dialog.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);},{disabled:true});
  dialog.append(paragraph(t("Enthält Kameradresse und Referenzbild. Privat aufbewahren. Keine Zugangsdaten oder Messhistorie.","Includes camera address and reference image. Keep private. No credentials or reading history."),"muted small"),status,area,element("div",{className:"form-footer"},close,copy,download));
  dialog.addEventListener("cancel",event=>{event.preventDefault();closePortable(dialog);},{once:true});
  try{const value=await request(meterUrl(meter.id)+"/portable");if(portableDialog!==dialog)return;
    if(value?.schema!==1)throw new Error("unsupported export");area.value=JSON.stringify(value);copy.disabled=false;download.disabled=false;status.textContent=t("Export bereit.","Export ready.");
  }catch{if(portableDialog===dialog)status.textContent=t("Export benötigt vollständige Kamera, Referenz, Geometrie und Betriebsdaten.","Export requires complete camera, reference, geometry and operation settings.");}
}
async function portablePost(path,text){
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),30000);
  try{const response=await fetch(appUrl(path),{method:"POST",signal:controller.signal,mode:"same-origin",credentials:"same-origin",redirect:"error",cache:"no-store",headers:{"Accept":"application/json","Content-Type":"application/json",...intentHeaders("POST")},body:text});
    if(!response.ok){const error=new Error("API "+response.status);error.status=response.status;throw error;}
    if(!response.headers.get("content-type")?.toLowerCase().includes("application/json"))throw new Error("invalid response");return await response.json();
  }finally{clearTimeout(timeout);}
}
function portableReview(result){
  if(!/^[a-f0-9]{64}$/.test(result?.review_token)||typeof result.name!=="string"||!result.name.trim()||
    result.name!==result.name.trim()||Array.from(result.name).length>100||/[\p{Cc}\p{Cs}]/u.test(result.name)||
    !result.camera||typeof result.camera.name!=="string"||!result.camera.name.trim()||
    result.camera.name!==result.camera.name.trim()||Array.from(result.camera.name).length>100||/[\p{Cc}\p{Cs}]/u.test(result.camera.name)||
    !cameraUrlValid(result.camera.url)||typeof result.camera.requires_credentials!=="boolean"||
    !result.image||!Number.isInteger(result.image.width)||!Number.isInteger(result.image.height)||
    result.image.width<1||result.image.height<1||result.image.width>4096||result.image.height>4096||result.image.width*result.image.height>4000000||
    !Number.isInteger(result.digits)||result.digits<1||result.digits>19||!Number.isInteger(result.dials)||result.dials<0||result.dials>4||
    typeof result.baseline_m3!=="string"||canonicalDecimal(result.baseline_m3)!==result.baseline_m3||
    !result.conflicts||Object.keys(result.conflicts).length!==3||
    ["meter_name","camera_name","camera_url"].some(key=>!Number.isSafeInteger(result.conflicts[key])||result.conflicts[key]<0))throw new Error("invalid portable preview");
  return result;
}
const portableMatches=review=>Object.values(review.conflicts).some(count=>count>0);
function portableConflictText(review){
  return t("Vorhandene Treffer: ","Existing matches: ")+t("Zählername","meter name")+" "+review.conflicts.meter_name+
    ", "+t("Kameraname","camera name")+" "+review.conflicts.camera_name+", URL "+review.conflicts.camera_url;
}
async function portableWizardDraft(raw,review){
  // The raw JSON was validated by the server *before* interpretation here:
  // duplicate keys, unknown fields, image bounds and geometry are checked by
  // the existing portable-config rules. Do not copy instance IDs or flags.
  const value=JSON.parse(raw),reference=value.reference_jpeg_base64;
  if(value.schema!==1||typeof reference!=="string"||reference.length>Math.ceil(IMAGE_LIMIT/3)*4||
     reference.length%4!==0||!/^[A-Za-z0-9+/]+={0,2}$/.test(reference))throw new Error("invalid import image");
  const binary=atob(reference);if(binary.length>IMAGE_LIMIT)throw new Error("invalid import image");
  jpegHeaderDimensions(Uint8Array.from(binary,ch=>ch.charCodeAt(0)));
  const dataUrl="data:image/jpeg;base64,"+reference,img=new Image();img.src=dataUrl;await img.decode();
  if(img.naturalWidth!==review.image.width||img.naturalHeight!==review.image.height)throw new Error("import image dimensions mismatch");
  const image={dataUrl,width:img.naturalWidth,height:img.naturalHeight};
  const geometry={digits:value.digits.map((r,index)=>({id:"import-digit-"+index,rect:clone(r.rect),exponent:r.exponent})),
    dials:value.dials.map((r,index)=>({id:"import-dial-"+index,rect:clone(r.rect),exponent:r.exponent,center:clone(r.center),zero:clone(r.zero),direction:r.direction}))};
  const orientation=clone(value.orientation),frame=orientationFrame(image,orientation);
  if(geometry.digits.length!==review.digits||geometry.dials.length!==review.dials||!completeGeometryValid(geometry,frame))throw new Error("invalid import geometry");
  const operation=operationFromConfig({operation:{interval_seconds:value.operation.interval_seconds,frames_per_attempt:value.operation.frames_per_attempt,
    retry_count:value.operation.retry_count,max_rate_m3_per_hour:canonicalDecimal(value.operation.max_rate_m3_per_hour),
    baseline_m3:review.baseline_m3,rollover_capacity_m3:value.operation.rollover_capacity_m3===null?null:canonicalDecimal(value.operation.rollover_capacity_m3),
    enabled:false,ha_included:false}});
  return {name:review.name,importCamera:{name:review.camera.name,url:review.camera.url,requires_credentials:review.camera.requires_credentials},
    image,orientation,geometry,operation,staticAnchors:clone(value.static_anchors??[]),anchorPreview:null};
}
function importPortable(){
  const draft=state.wizard;
  if(!draft||draft.step!==0||draft.uncertain)return;
  const dialog=portableModal(t("Konfiguration importieren","Import configuration"));if(!dialog)return;
  dialog.wizardDraft=draft;
  let busy=false,prepared=null;
  const status=paragraph("","muted"),summary=element("div",{className:"notice"}),area=element("textarea",{rows:5,maxlength:PORTABLE_LIMIT,"aria-label":t("Konfiguration einfügen","Paste configuration"),spellcheck:"false"});
  const file=element("input",{type:"file",accept:".json,application/json,text/plain","aria-label":t("Konfigurationsdatei","Configuration file")});
  const current=()=>portableDialog===dialog&&state.wizard===draft&&draft.step===0;
  const dismiss=()=>{if(!busy)closePortable(dialog);};
  const close=button(t("Schließen","Close"),dismiss);
  const reset=()=>{prepared=null;summary.replaceChildren();use.disabled=true;};
  const setBusy=value=>{busy=value;close.disabled=area.disabled=file.disabled=preview.disabled=value;use.disabled=value||!prepared;};
  const preview=button(t("Vorschau prüfen","Validate preview"),async()=>{
    if(busy||!current())return;reset();const raw=area.value.trim();if(!raw||raw.length>PORTABLE_LIMIT||new TextEncoder().encode(raw).length>PORTABLE_LIMIT){status.textContent=t("Ungültige oder zu große Datei.","Invalid or oversized document.");return;}
    setBusy(true);status.textContent=t("Wird geprüft…","Validating…");
    try{
      const review=portableReview(await portablePost(API+"/import/preview",raw));if(!current())return;
      prepared=await portableWizardDraft(raw,review);if(!current())return;
      summary.replaceChildren(element("strong",{},review.name),paragraph(review.camera.name+": "+review.camera.url),
        paragraph(review.image.width+" × "+review.image.height+" · "+review.digits+" "+t("Ziffern","digits")+" · "+review.dials+" "+t("Zeiger","dials")),
        portableMatches(review)?paragraph(portableConflictText(review)):null,
        paragraph(t("Prüfe und bearbeite alle Werte im Assistenten. Vor dem Anlegen werden vorhandene Treffer erneut geprüft.","Review and edit every value in the wizard. Existing matches will be checked again before creation."),"small"));
      status.textContent=t("Prüfung erfolgreich. Noch nichts gespeichert.","Validated. Nothing has been saved.");
    }catch{prepared=null;status.textContent=t("Konfiguration ungültig oder nicht verfügbar.","Configuration invalid or unavailable.");}finally{setBusy(false);}
  });
  const use=button(t("Im Assistenten übernehmen","Use in setup"),()=>{
    if(busy||!current()||!prepared)return;
    invalidateProposals(draft);cameraState.editor=null;cameraState.capture=null;
    Object.assign(draft,prepared,{digitRoi:null,setupMode:"advanced",source_id:null,sourceRevision:null,sourceReviewRequired:false,sourceFieldConflict:null,
      pendingImage:null,selection:{},drawRegion:null,adoptedSuggestionIds:new Set(),rotationAnchor:null,tentative:null,
      rotationPreviewUnavailable:false,referenceError:null,confirmGeometry:false,pointerReviewed:new Set(),guidedRotationReview:false,guidedRotationReviewed:false});
    state.formError=null;closePortable(dialog);render();
  },{className:"primary",disabled:true});
  area.addEventListener("input",()=>{if(!busy&&current()){reset();status.textContent="";}});
  file.addEventListener("change",async()=>{if(busy||!current())return;reset();const chosen=file.files?.[0];file.value="";if(!chosen)return;try{if(chosen.size>PORTABLE_LIMIT)throw new Error();setBusy(true);area.value=await chosen.text();status.textContent="";}catch{status.textContent=t("Datei zu groß oder nicht lesbar.","File too large or unreadable.");}finally{setBusy(false);}});
  dialog.append(paragraph(t("JSON einfügen oder Datei auswählen. Es wird keine Kamera kontaktiert.","Paste JSON or choose a file. No camera will be contacted."),"muted small"),file,area,status,summary,element("div",{className:"form-footer"},close,preview,use));
  dialog.addEventListener("cancel",event=>{event.preventDefault();dismiss();});
}
function importCameraView(draft){
  const camera=draft.importCamera;
  const change=(key,value)=>{camera[key]=value;invalidateProposals(draft);draft.confirmGeometry=false;draft.operation.confirmBaseline=false;};
  const auth=element("select",{id:"import-camera-auth",onChange:e=>change("requires_credentials",e.target.value==="required"),disabled:state.mutation},
    element("option",{value:"none"},t("Keine Anmeldedaten","No credentials")),element("option",{value:"required"},t("Anmeldedaten eingeben","Enter credentials")));
  auth.value=camera.requires_credentials?"required":"none";
  return element("div",{className:"form-area"},
    element("h2",{},t("Bildquelle","Image source")),meterNameField(draft),
    element("h3",{},t("Neue Kameraquelle","New camera source")),
    field(t("Kameraname","Camera name"),"import-camera-name",camera.name,v=>change("name",v),{autocomplete:"off",maxlength:400}),
    field(t("Snapshot-URL","Snapshot URL"),"import-camera-url",camera.url,v=>change("url",v),{autocomplete:"off",maxlength:1024}),
    element("div",{className:"field"},element("label",{for:"import-camera-auth"},t("Anmeldedaten","Credentials")),auth),
    paragraph(t("Die neue Kameraquelle wird erst zusammen mit dem Zähler angelegt. Zugangsdaten bei Bedarf am Ende lokal eingeben; kein Kamerazugriff vor dem Anlegen.","The new camera source is created only together with the meter. Enter credentials locally at the end if required; no camera contact before creation."),"notice"));
}
function portableDocument(draft,desired){
  const omitId=({id,...region})=>region;
  const {enabled,ha_included,...operation}=desired.operation;
  return {schema:1,name:desired.name,camera:{name:draft.importCamera.name.trim(),url:normalizeCameraUrl(draft.importCamera.url.trim()),
    requires_credentials:draft.importCamera.requires_credentials},reference_jpeg_base64:desired.reference_jpeg_base64,
    orientation:desired.orientation,digits:desired.digits.map(omitId),dials:desired.dials.map(omitId),operation,
    ...(desired.static_anchors?.length?{static_anchors:desired.static_anchors}:{})};
}
async function finishImportedWizard(draft,desired){
  const dialog=portableModal(t("Neuen Zähler anlegen","Create new meter"));if(!dialog)return;
  dialog.wizardDraft=draft;
  const documentValue=portableDocument(draft,desired),text=JSON.stringify(documentValue);
  let busy=true,review=null,uncertain=false;
  const status=paragraph(t("Wird geprüft…","Validating…"),"muted"),summary=element("div",{className:"notice"});
  const user=element("input",{type:"text",autocomplete:"off",maxlength:128,"aria-label":t("Kamera Benutzername","Camera username")});
  const pass=element("input",{type:"password",autocomplete:"new-password",maxlength:256,"aria-label":t("Kamera Passwort","Camera password")});
  const auth=element("div",{},paragraph(t("Kamera-Zugangsdaten lokal erneut eingeben.","Re-enter camera credentials locally.")),user,pass);auth.hidden=!documentValue.camera.requires_credentials;
  const ack=element("input",{type:"checkbox"}),conflict=element("label",{},ack,t("Trotz bestehender Treffer separate Einträge erstellen","Create separate records despite existing matches"));conflict.hidden=true;
  const dismiss=()=>{
    if(busy)return;
    state.mutation=false;closePortable(dialog);
    if(uncertain){const previousHash=draft.previousHash;exitWizard();history.replaceState(null,"",previousHash);loadMeters();}
    else render();
  };
  const close=button(t("Schließen","Close"),dismiss,{disabled:true});
  const updateCommit=()=>{commit.disabled=busy||!review||(!conflict.hidden&&!ack.checked)||uncertain;};
  const setBusy=value=>{busy=value;close.disabled=value;ack.disabled=user.disabled=pass.disabled=value||uncertain;updateCommit();};
  const commit=button(t("Neuen Zähler importieren","Import new meter"),async()=>{
    if(busy||state.wizard!==draft||!review||uncertain||(!conflict.hidden&&!ack.checked))return;
    if(!auth.hidden&&(!user.value||!pass.value||Array.from(user.value).length>128||Array.from(pass.value).length>256||
       user.value.includes(":")||/[\p{Cc}\p{Cs}]/u.test(user.value+pass.value))){status.textContent=t("Gültige Kamera-Zugangsdaten eingeben.","Enter valid camera credentials.");return;}
    const controls={review_token:review.review_token,confirm_new:true,confirm_calibration:true,confirm_baseline:true,
      acknowledge_conflicts:ack.checked,credentials:auth.hidden?null:{username:user.value,password:pass.value}};
    const payload=JSON.stringify({...documentValue,...controls});user.value="";pass.value="";
    setBusy(true);status.textContent=t("Wird importiert…","Importing…");
    let committed=false;
    try{
      const result=await portablePost(API+"/import",payload);committed=true;
      const confirmed=configurationRecord(result);
      const stripIds=rows=>rows.map((r,index)=>({...r,id:"import-readback-"+index}));
      if(confirmed.name!==desired.name||!confirmed.source_id||confirmed.source_revision!==0||
        state.meters.some(m=>m.id===confirmed.id)||cameraState.sources.some(source=>source.id===confirmed.source_id)||
        !sameOrientation(confirmed.orientation,desired.orientation)||!sameRegions(stripIds(confirmed.digits),stripIds(desired.digits))||
        !sameRegions(stripIds(confirmed.dials),stripIds(desired.dials))||!sameAnchorRects(confirmed.static_anchors,desired.static_anchors)||
        Object.entries(desired.operation).some(([k,v])=>confirmed.operation[k]!==v)||
        confirmed.calibration_status!=="confirmed"||confirmed.confirmed_geometry_revision!==confirmed.geometry_revision||
        !confirmed.operation.baseline_confirmed||confirmed.operation.enabled||confirmed.operation.ha_included)throw new Error("unconfirmed import setup");
      const source=sourceRecord(await request(sourceUrl(confirmed.source_id)));
      if(source.id!==confirmed.source_id||source.name!==documentValue.camera.name||source.url!==documentValue.camera.url||
        source.has_credentials!==documentValue.camera.requires_credentials||source.revision!==confirmed.source_revision)throw new Error("unconfirmed import camera");
      const stored=await imageExchange(meterUrl(confirmed.id)+"/reference");
      if(!confirmed.reference||stored.etag!=='"'+confirmed.reference.digest+'"'||stored.width!==confirmed.reference.width||
        stored.height!==confirmed.reference.height||base64Image(stored)!==desired.reference_jpeg_base64)throw new Error("unconfirmed import reference");
      const created=configToMeter(confirmed);state.meters=[...state.meters,created];state.record=created;state.selectedId=created.id;
      cameraState.sources=[...cameraState.sources,source];state.page="meter";state.tab="overview";state.configStep=4;
      state.wizard=null;cameraState.capture=null;state.mutation=false;closePortable(dialog);writeRoute("replace");render();
      showToast(t("Zähler hinzugefügt. Geplante Messungen und HA bleiben aus.","Meter added. Scheduled measurements and HA remain off."));
    }catch(error){
      review=null;
      if(!committed&&error.status&&error.status<500){status.textContent=t("Import abgelehnt. Schließen und die Einrichtung erneut prüfen.","Import refused. Close and review the setup again.");}
      else{uncertain=true;draft.uncertain=true;status.textContent=t("Importstatus unklar. Schließen und Liste neu laden; nicht erneut importieren.","Import status uncertain. Close and reload the list; do not retry.");}
    }finally{setBusy(false);}
  },{className:"primary",disabled:true});
  dialog.append(status,summary,auth,conflict,element("div",{className:"form-footer"},close,commit));
  dialog.addEventListener("cancel",event=>{event.preventDefault();dismiss();});ack.addEventListener("change",()=>{if(!busy&&!uncertain)updateCommit();});
  state.mutation=true;render();
  try{
    review=portableReview(await portablePost(API+"/import/preview",text));
    if(review.name!==documentValue.name||review.camera.name!==documentValue.camera.name||review.camera.url!==documentValue.camera.url||
      review.camera.requires_credentials!==documentValue.camera.requires_credentials||review.image.width!==currentImage(draft).width||
      review.image.height!==currentImage(draft).height||review.digits!==documentValue.digits.length||review.dials!==documentValue.dials.length||
      review.baseline_m3!==documentValue.operation.baseline_m3)throw new Error("preview changed");
    conflict.hidden=!portableMatches(review);
    summary.replaceChildren(element("strong",{},review.name),paragraph(review.camera.name+": "+review.camera.url),
      paragraph(t("Bestätigter Ausgangswert: ","Confirmed manual baseline: ")+displayVolume(review.baseline_m3)),
      portableMatches(review)?paragraph(portableConflictText(review)):null,
      paragraph(t("Neue, getrennte Kamera und pausierter Zähler. Home Assistant bleibt aus.","New separate camera and paused meter. Home Assistant stays off."),"small"));
    status.textContent=t("Prüfung erfolgreich. Noch nichts gespeichert.","Validated. Nothing has been saved.");
  }catch{review=null;status.textContent=t("Konfiguration ungültig oder nicht verfügbar. Schließen und prüfen.","Configuration invalid or unavailable. Close and review.");}finally{setBusy(false);}
}
function meterMenu(meter){
  const pop=element("div",{className:"meter-menu-panel",hidden:""});pop.hidden=true;
  const trigger=button("⋯",()=>{const wasOpen=!pop.hidden;for(const panel of workspace.querySelectorAll(".meter-menu-panel"))panel.hidden=true;for(const b of workspace.querySelectorAll(".meter-menu-trigger"))b.setAttribute("aria-expanded","false");pop.hidden=wasOpen;trigger.setAttribute("aria-expanded",String(!wasOpen));},{className:"meter-menu-trigger","aria-label":t("Zähleraktionen: ","Meter actions: ")+meter.name,"aria-expanded":"false","data-meter-id":meter.id,disabled:state.mutation});
  const choice=(label,kind,cls)=>button(label,()=>{pop.hidden=true;trigger.setAttribute("aria-expanded","false");openMeterAction(meter,kind);},{className:cls});
  pop.append(choice(t("Umbenennen","Rename"),"rename"),choice(t("Konfiguration bearbeiten","Edit configuration"),"edit"),button(t("Konfiguration exportieren","Export configuration"),()=>{pop.hidden=true;trigger.setAttribute("aria-expanded","false");exportPortable(meter);}));if(meter.acquisition_enabled!==null)pop.append(choice(meter.acquisition_enabled?t("Pausieren","Pause"):t("Fortsetzen","Resume"),meter.acquisition_enabled?"pause":"resume"));pop.append(choice(t("Löschen","Delete"),"delete","danger"));
  const menu=element("div",{className:"meter-menu"},trigger,pop);menu.addEventListener("keydown",event=>{if(event.key==="Escape"&&!pop.hidden){pop.hidden=true;trigger.setAttribute("aria-expanded","false");trigger.focus();}});return menu;
}
function meterHeaderIcon(kind){
  const paths={rename:["M13.5 6.5 17.5 10.5","M5 19l4.8-1 10-10a2.1 2.1 0 0 0-3-3l-10 10L5 19Z"],pause:["M9 5v14","M15 5v14"],resume:["M8 5l12 7-12 7V5Z"],delete:["M4 7h16","M9 7V4h6v3","M6 7l1 13h10l1-13","M10 10v7m4-7v7"],refresh:["M20 5v5h-5","M20 10a8 8 0 0 0-14-4","M4 19v-5h5","M4 14a8 8 0 0 0 14 4"],unknown:["M9 8a3 3 0 0 1 6 0c0 3-3 3-3 6","M12 18h.01"]};
  return svgElement("svg",{class:"meter-header-icon",viewBox:"0 0 24 24",width:16,height:16,fill:"none",stroke:"currentColor","stroke-width":1.8,"stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true",focusable:"false"},
    ...(paths[kind]??paths.unknown).map(d=>svgElement("path",{d})));
}
function meterTitleActions(meter){
  const run=kind=>{
    if(state.page!=="meter"||state.selectedId!==meter.id||state.record?.id!==meter.id)return;
    // The title control shares the exact revision-guarded dialog and mutation
    // path used by the sidebar; only the focus-return origin is different.
    openMeterAction(state.record,kind,"header");
  };
  const enabled=meter.acquisition_enabled;
  const choice=(label,fullLabel,kind,key=kind,extra={})=>button([meterHeaderIcon(extra.disabled?"unknown":kind),label],()=>run(kind),{
    "aria-label":fullLabel,"data-meter-id":meter.id,"data-meter-action":key,disabled:state.mutation,...extra});
  const acquisition=enabled===null?choice(t("Betrieb unbekannt","Acquisition unknown"),t("Betriebsstatus nicht verfügbar","Acquisition status unavailable"),"pause","acquisition",{disabled:true}):
    choice(enabled?t("Pausieren","Pause"):t("Fortsetzen","Resume"),enabled?t("Geplante Messungen pausieren","Pause scheduled measurements"):t("Geplante Messungen fortsetzen","Resume scheduled measurements"),enabled?"pause":"resume","acquisition");
  return element("div",{className:"meter-title-actions",role:"group","aria-label":t("Aktionen für diesen Zähler","Actions for this meter")},
    choice(t("Umbenennen","Rename"),t("Zähler umbenennen","Rename meter"),"rename"),
    acquisition,
    choice(t("Löschen","Delete"),t("Zähler löschen","Delete meter"),"delete","delete",{className:"meter-title-delete"}));
}
function meterNavigation() {
  const desktop=element("div",{className:"desktop-nav"},element("div",{className:"rail-heading"},element("h2",{},t("Wasserzähler","Water meters"))));
  for(const meter of state.meters){const selected=state.page==="meter"&&state.selectedId===meter.id;
    desktop.append(element("div",{className:"meter-entry"+(selected?" selected":"")},button([element("strong",{},meter.name),element("small",{className:meter.acquisition_enabled===true?"meter-active":""},meterStatus(meter))],()=>selectMeter(meter.id),{className:"meter-nav","aria-current":String(selected),disabled:state.mutation}),meterMenu(meter)));
  }
  desktop.append(button(t("+  Neuer Zähler","+  New meter"),()=>openWizard(),{className:"add-meter","aria-label":t("Neuer Zähler","New meter"),disabled:state.loading||!!state.error||state.mutation}),element("div",{className:"rail-footer"},element("div",{className:"rail-heading"},element("h2",{},t("Einstellungen","Settings"))),button("Home Assistant Integration",()=>openIntegration(),{"aria-current":String(state.page==="integration"),disabled:state.loading||state.mutation}),button(t("Trainingsdaten","Training data"),()=>openLearningSettings(),{"aria-current":String(state.page==="learning-settings"),disabled:state.loading||state.mutation||!routesReady})));
  const mobileSelect=element("select",{"aria-label":t("Wasserzähler auswählen","Select water meter"),disabled:state.mutation,onChange:event=>selectMeter(event.target.value)});
  mobileSelect.append(element("option",{value:""},t("Wasserzähler","Water meters")));
  for(const meter of state.meters)mobileSelect.append(element("option",{value:meter.id},meter.name));
  mobileSelect.value=state.page==="meter"?state.selectedId||"":"";
  const mobile=element("div",{className:"mobile-nav"},mobileSelect,button("+",()=>openWizard(),{"aria-label":t("Neuer Zähler","New meter"),disabled:state.loading||!!state.error||state.mutation}),state.record&&state.page==="meter"?meterMenu(state.record):null,element("div",{className:"mobile-settings"},button("Home Assistant",()=>openIntegration(),{"aria-label":"Home Assistant Integration",disabled:state.loading||state.mutation}),button(t("Trainingsdaten","Training data"),()=>openLearningSettings(),{"aria-label":t("Trainingsdaten Einstellungen","Training data settings"),"aria-current":String(state.page==="learning-settings"),disabled:state.loading||state.mutation||!routesReady})));
  return element("aside",{className:"rail","aria-label":t("Navigation","Navigation")},desktop,mobile,
    element("small",{className:"rail-version","aria-label":t("Anwendungsversion ","Application version ")+APP_VERSION},"v"+APP_VERSION));
}
// A live scheduler readback can supersede an earlier collection/detail read
// when another tab pauses or resumes this meter. Update only its navigation
// and heading, never rerender the active reading panel or mutate configuration.
function applyLiveAcquisition(id,enabled){
  if(typeof enabled!=="boolean"||state.mutation||state.page!=="meter"||state.tab!=="overview"||state.record?.id!==id||state.record.acquisition_enabled===enabled)return;
  const record={...state.record,acquisition_enabled:enabled};replaceRecord(record);
  const heading=workspace.querySelector(".meter-detail > .detail-head p");if(heading){heading.textContent=meterStatus(record);heading.className=enabled?"meter-active":"";}
  const actions=workspace.querySelector(".meter-title-actions");if(actions){
    const focused=actions.contains(document.activeElement)?document.activeElement.dataset.meterAction:null;
    const updated=meterTitleActions(record);actions.replaceWith(updated);
    if(focused)[...updated.querySelectorAll("button")].find(b=>b.dataset.meterAction===focused&&!b.disabled)?.focus();
  }
  const rail=workspace.querySelector(".rail");if(rail)rail.replaceWith(meterNavigation());
}
function meterDataRefresh(record,tab){
  let refresh=null,lastSuccessMs=null;
  const status=element("span",{className:"meter-data-status",id:"meter-data-status"});
  const fetched=element("time",{className:"meter-data-time",id:"meter-data-time"});fetched.hidden=true;
  const control=button([meterHeaderIcon("refresh"),element("span",{className:"meter-data-label"},status,fetched)],()=>{
    if(control.disabled||!control.isConnected||state.loading||state.mutation||state.page!=="meter"||state.record?.id!==record.id||state.tab!==tab)return;
    refresh?.();
  },{className:"meter-data-refresh","aria-label":t("Angezeigte Daten aktualisieren","Refresh displayed data"),"aria-describedby":"meter-data-status meter-data-time",disabled:true});
  const format=new Intl.DateTimeFormat(language==="de"?"de-AT":"en-GB",{dateStyle:"short",timeStyle:"medium"});
  function update(value){
    const {pending,failed,blocked}=value;
    const ms=value.lastSuccessMs;
    lastSuccessMs=Number.isSafeInteger(ms)&&ms>=0&&ms<=253402300799999?ms:null;
    const label=pending?t("Daten werden geladen…","Refreshing data…"):blocked?t("Datenabruf wartet","Data refresh blocked"):failed?(lastSuccessMs===null?t("Datenabruf fehlgeschlagen","Refresh failed"):t("Abruf fehlgeschlagen · letzter Abruf","Refresh failed · last fetched")):lastSuccessMs===null?t("Noch keine Daten geladen","Data not loaded yet"):t("Daten abgerufen","Data fetched");
    if(status.textContent!==label)status.textContent=label;
    if(lastSuccessMs===null){fetched.hidden=true;fetched.removeAttribute("datetime");fetched.textContent="";}
    else{const date=new Date(lastSuccessMs);fetched.hidden=false;fetched.dateTime=date.toISOString();fetched.textContent=format.format(date);}
    const mode=pending?"pending":blocked?"blocked":failed?"failed":lastSuccessMs===null?"empty":"ready";
    control.dataset.refreshState=mode;control.setAttribute("aria-busy",String(pending));
    control.title=blocked?t("Ein Messversuch wurde angefordert. Datenabruf wartet.","A measurement attempt was requested. Data refresh is blocked."):
      failed?t("Datenabruf fehlgeschlagen. Falls angezeigt, stammt die Zeit vom letzten erfolgreichen Abruf. Erneut abrufen.","Data refresh failed. Any displayed time is the last successful fetch. Try again."):
      t("Angezeigte Daten neu abrufen. Die Zeit zeigt den letzten erfolgreichen Datenabruf, nicht den Messzeitpunkt.","Refresh displayed data. Time is the last successful data fetch, not the measurement time.");
    control.disabled=state.loading||state.mutation||pending||blocked||!refresh;
  }
  let snapshot={lastSuccessMs:null,pending:true,failed:false,blocked:false};update(snapshot);
  return {control,options:{onRefreshState:value=>{snapshot=value;update(snapshot);},registerRefresh:callback=>{refresh=callback;update(snapshot);}}};
}
function overviewView(record,refreshOptions) {
  return readingPanel({...refreshOptions,meterId:record.id,language,request,resourceUrl:appUrl,paused:record.acquisition_enabled===null?null:!record.acquisition_enabled,onHistory:()=>selectTab("history",true),onAcquisitionStatus:enabled=>applyLiveAcquisition(record.id,enabled),isCurrent:()=>state.page==='meter'&&state.tab==='overview'&&state.record?.id===record.id});
}
function historyView(record,refreshOptions) {
  return readingPanel({...refreshOptions,meterId:record.id,language,history:true,request,resourceUrl:appUrl,isCurrent:()=>state.page==='meter'&&state.tab==='history'&&state.record?.id===record.id});
}
function baselineInput(value) {
  return value === null ? "" : language === "de" ? value.replace(".",",") : value;
}
function formErrorMessage(error) {
  const cameraMessage=cameraFormMessage(error);if(cameraMessage)return cameraMessage;
  if(error==="name")return t("Gib einen Zählernamen mit 1–100 Zeichen ein.","Enter a meter name of 1–100 characters.");
  if(error==="baseline")return t("Gib einen gültigen nichtnegativen Dezimalwert mit höchstens sechs Nachkommastellen ein.","Enter a valid nonnegative decimal with at most six fractional digits.");
  if(error==="create")return t("Anlegen fehlgeschlagen. Die Einrichtung bleibt erhalten.","Creation failed. Your setup is retained.");
  if(["guided_count","guided_pointer","guided_order","guided_rotation_review","geometry_padding","source_conflict","calibration_load","calibration_invalid","reference_required","rotation_bounds","save_regions_first","geometry_review","baseline_review","baseline_missing","baseline_resolution","baseline_range","operation_invalid","reference_readback"].includes(error))return calibrationErrorMessage(error);
  if(error==="create_uncertain")return t("Anlegen konnte nicht bestätigt werden. Lade die Zählerliste neu, bevor du es erneut versuchst.","Creation could not be confirmed. Reload the meter list before trying again.");
  if(error==="save")return t("Speichern fehlgeschlagen. Die Änderungen bleiben erhalten.","Save failed. Your changes are retained.");
  if(error==="uncertain")return t("Speichern konnte nicht bestätigt werden. Prüfe den gespeicherten Stand, bevor du es erneut versuchst.","Save could not be confirmed. Check the stored configuration before retrying.");
  return "";
}
function field(name,id,value,onInput,extra={}) {
  const input=element("input",{id,type:"text",value,onInput:event=>onInput(event.target.value),disabled:state.mutation,...extra});
  return element("div",{className:"field"},element("label",{for:id},name),input);
}
const SOURCES_API="/api/v1/sources";
const cameraState={sources:[],loaded:false,loading:false,error:false,choices:new Map(),editor:null,capture:null};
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
     !cameraUrlValid(value.url)||typeof value.has_credentials!=="boolean"||!Number.isSafeInteger(value.revision)||value.revision<0)throw new Error("invalid camera source response");
  // Only the four explicitly public fields; never retain an unexpected secret.
  return {id:value.id,name:value.name,url:value.url,has_credentials:value.has_credentials,revision:value.revision};
}
function sourceChoice(record) {
  if(state.page==="wizard")return state.wizard.source_id;
  if(!cameraState.choices.has(record.id))cameraState.choices.set(record.id,record.source_id);
  return cameraState.choices.get(record.id);
}
function sourceDraft(record){return state.page==="wizard"?state.wizard:calibrationEntry(record.id);}
function selectedSourceRevision(record){return sourceDraft(record).sourceRevision??null;}
function sourceNeedsReview(record){
  const entry=sourceDraft(record),id=sourceChoice(record),source=cameraState.sources.find(s=>s.id===id);
  return !!entry.sourceReviewRequired||!!entry.sourceFieldConflict||(id!==null&&(!source||source.revision!==selectedSourceRevision(record)));
}
function pinSource(record,id){
  const entry=sourceDraft(record),source=cameraState.sources.find(s=>s.id===id);
  const reviewRequired=!!entry.sourceConfigConflict;const oldId=sourceChoice(record),oldRevision=entry.sourceRevision??null;if(oldId!==id||oldRevision!==(source?.revision??null))invalidateProposals(entry);
  if(state.page==="wizard")entry.source_id=id;
  else{cameraState.choices.set(record.id,id);entry.assignmentEdited=id!==entry.config.source_id;entry.dirty.source=!!(entry.assignmentEdited||entry.nameEdited);}
  entry.sourceRevision=source?.revision??null;if(oldId!==id||oldRevision!==entry.sourceRevision)revokeCameraFrames(entry,id,entry.sourceRevision);
  entry.sourceReviewRequired=reviewRequired;entry.confirmGeometry=false;entry.operation.confirmBaseline=false;
}
async function reviewSelectedCamera(record){
  if(state.mutation||!cameraState.loaded||cameraState.loading)return;
  const entry=sourceDraft(record),id=sourceChoice(record),source=cameraState.sources.find(s=>s.id===id);
  if(id!==null&&!source)return;
  if(state.page!=="wizard"&&entry.sourceConfigConflict){
    state.mutation=true;render();
    try{
      const latest=configurationRecord(await request(configurationUrl(record.id)),record.id);
      // A stale local region or operation draft must not be rebased over external changes.
      const old=entry.config;
      if((entry.dirty.reference||entry.dirty.digits||entry.dirty.dials||entry.dirty.operation)&&
          (latest.geometry_revision!==old.geometry_revision||Object.entries(old.operation).some(([k,v])=>latest.operation[k]!==v))){
        state.uncertainSaves.add(record.id);state.formError="uncertain";return;
      }
      const nameConflict=!!entry.nameEdited&&latest.name!==old.name&&latest.name!==entry.name.trim();
      const assignmentConflict=!!entry.assignmentEdited&&latest.source_id!==old.source_id&&latest.source_id!==id;
      applyCalibration(entry,latest,"source-review");
      await loadBoundReference(entry,true);
      entry.sourceConfigConflict=false;
      if(nameConflict||assignmentConflict){
        entry.sourceFieldConflict={nameConflict,assignmentConflict};
        entry.sourceReviewRequired=true;state.formError=null;return;
      }
    }catch{state.formError="calibration_load";return;}
    finally{state.mutation=false;render();}
  }
  pinSource(record,entry.assignmentEdited||state.page==="wizard"?id:entry.config.source_id);entry.sourceReviewRequired=false;
  state.formError=null;render();
}
function resolveSourceFields(record,keepEdited){
  const entry=sourceDraft(record),conflict=entry.sourceFieldConflict;
  if(!conflict||state.mutation)return;
  if(!keepEdited&&conflict.nameConflict){entry.name=entry.config.name;entry.nameEdited=false;}
  const id=!keepEdited&&conflict.assignmentConflict?entry.config.source_id:sourceChoice(record);
  const source=cameraState.sources.find(s=>s.id===id);
  if(id!==null&&!source)return;
  entry.sourceFieldConflict=null;pinSource(record,id);entry.sourceReviewRequired=false;state.formError=null;render();
}
function sourceConflictView(record){
  const entry=sourceDraft(record),conflict=entry.sourceFieldConflict;
  if(!conflict)return null;
  const sourceName=id=>cameraState.sources.find(s=>s.id===id)?.name??(id||t("Keine Kamera","No camera"));
  return element("div",{className:"notice"},paragraph(t("Dasselbe Feld wurde anderweitig geändert. Wähle, welchen Wert du behalten möchtest.","The same field was changed elsewhere. Choose which value to keep.")),
    conflict.nameConflict?paragraph(t("Gespeicherter Name: ","Stored name: ")+entry.config.name+" · "+t("Dein Entwurf: ","Your edit: ")+entry.name):null,
    conflict.assignmentConflict?paragraph(t("Gespeicherte Kamera: ","Stored camera: ")+sourceName(entry.config.source_id)+" · "+t("Dein Entwurf: ","Your edit: ")+sourceName(sourceChoice(record))):null,
    element("div",{className:"source-actions"},button(t("Gespeicherte Werte verwenden","Use stored values"),()=>resolveSourceFields(record,false),{disabled:state.mutation}),
      button(t("Eigene Änderungen behalten","Keep my edited values"),()=>resolveSourceFields(record,true),{disabled:state.mutation})));
}
function activeCameraView() {
  return (state.page==="wizard"&&state.wizard?.step===0)||(state.page==="meter"&&state.tab==="config"&&state.configStep===0&&!!state.record);
}
// Source-list responses can rebuild the workspace while someone is typing.
// Keep focus and selection only for a still-current, state-backed text field.
// Credential inputs are intentionally excluded: they are transient, write-only
// form data, not a draft that an asynchronous refresh may copy or revive.
function sourceListTextOwner(input) {
  if(!activeCameraView()||state.mutation||state.meterAction||state.formError||cameraState.error||
      !(input instanceof HTMLInputElement)||input.type!=="text"||input.disabled||!workspace.contains(input)||
      document.querySelector("dialog[open]"))return null;
  const meterId=state.page==="meter"?state.record.id:null;
  const draft=meterId?calibrationEntries.get(meterId):state.wizard;
  const editor=cameraState.editor;
  if(!draft||(meterId&&(!draft.loaded||state.uncertainSaves.has(meterId)))||editor?.uncertain)return null;
  let value;
  if(input.id==="meter-name")value=draft.name;
  else if(input.id==="camera-name"&&editor&&input.closest(".source-editor"))value=editor.name;
  else if(input.id==="camera-url"&&editor&&input.closest(".source-editor"))value=editor.url;
  else if(input.id==="import-camera-name"&&draft.importCamera)value=draft.importCamera.name;
  else if(input.id==="import-camera-url"&&draft.importCamera)value=draft.importCamera.url;
  else return null;
  if(value!==input.value)return null; // never replay a value from a stale DOM node
  return {page:state.page,meterId,draft,editor};
}
function renderSourceList() {
  if(!activeCameraView())return;
  const previous=document.activeElement,owner=sourceListTextOwner(previous);
  const selection=owner?[previous.selectionStart,previous.selectionEnd,previous.selectionDirection]:null;
  const value=owner?previous.value:null;
  render();
  if(!owner)return;
  const current=document.getElementById(previous.id),next=sourceListTextOwner(current);
  if(!next||next.page!==owner.page||next.meterId!==owner.meterId||next.draft!==owner.draft||
      next.editor!==owner.editor||current.value!==value||!current.getClientRects().length)return;
  current.focus({preventScroll:true});
  if(Number.isInteger(selection[0])&&Number.isInteger(selection[1]))current.setSelectionRange(...selection);
}

async function loadSources() {
  if(cameraState.loading)return;
  cameraState.loading=true;cameraState.error=false;renderSourceList();
  try{
    const result=await request(SOURCES_API);
    if(!result||!Array.isArray(result.sources))throw new Error("invalid camera collection");
    const sources=result.sources.map(sourceRecord);
    if(new Set(sources.map(s=>s.id)).size!==sources.length)throw new Error("duplicate camera");
    cameraState.sources=sources;cameraState.loaded=true;revokeStaleCameraFrames();
  }catch{cameraState.error=true;cameraState.loaded=false;}
  finally{cameraState.loading=false;renderSourceList();}
}
function selectConfigStep(index) {
  if(state.mutation||!Number.isInteger(index)||index<0||index>4)return;
  cameraState.editor=null;state.formError=null;state.configStep=index;writeRoute();render();
  if(index===0&&!cameraState.loaded&&!cameraState.loading)loadSources();
  if(state.record&&!calibrationEntry(state.record.id).loaded)loadCalibration(state.record);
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
    cameraState.capture=null;cameraState.editor=null;revokeStaleCameraFrames();if(existing&&saved.revision!==existing.revision){for(const entry of calibrationEntries.values())if(entry.config?.source_id===saved.id)entry.loaded=false;if(state.page==="meter"&&state.record&&!calibrationEntry(state.record.id).loaded)loadCalibration(state.record,true);}showToast(t("Kameraquelle gespeichert.","Camera source saved."));
  }catch(error){state.formError=error.status&&error.status<500?"camera_save":"camera_uncertain";if(state.formError==="camera_uncertain")editor.uncertain=true;}
  finally{delete desired.username;delete desired.password;state.mutation=false;render();}
}
async function saveAssignment(record) {
  const entry=calibrationEntry(record.id),choice=sourceChoice(record);
  if(!activeCameraView()||state.page==="wizard"||!cameraState.loaded||state.mutation||!entry.loaded||
    (choice!==null&&!cameraState.sources.some(s=>s.id===choice)))return;
  const name=entry.name.trim();
  if(!name||Array.from(name).length>100||/[\p{Cc}\p{Cs}]/u.test(name)){state.formError="name";render();return;}
  if(sourceNeedsReview(record)){state.formError="source_conflict";render();return;}
  if(choice===entry.config.source_id&&name===entry.config.name){showToast(t("Keine Änderungen.","No changes."));return;}
  const assignment=entry.assignmentEdited&&choice!==entry.config.source_id?{source_id:choice,source_revision:selectedSourceRevision(record)}:{};
  const rename=entry.nameEdited&&name!==entry.config.name?{name}:{};
  if(!Object.keys(assignment).length&&!Object.keys(rename).length){showToast(t("Keine Änderungen.","No changes."));return;}
  await saveCalibrationStep(record,entry,{step:"source",...rename,...assignment},t("Kamerazuordnung gespeichert.","Camera assignment saved."));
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
    capture_source_changed:t("Die Kamera hat sich geändert. Prüfe die Quelle erneut und hole ein neues Bild.","The camera changed. Review the source again and capture a new image."),invalid_source:t("Die Kameraquelle ist ungültig. Prüfe die lokale Snapshot-URL.","The camera source is invalid. Check the local snapshot URL.")
  };
  return values[code]??t("Das Bild konnte nicht geladen werden. Versuche es erneut.","Unable to load the image. Try again.");
}
async function imageExchange(path,{method="GET",body,headers={},expectNoContent=false}={}) {
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),15000);
  try{
    const response=await fetch(appUrl(path),{method,signal:controller.signal,mode:"same-origin",credentials:"same-origin",redirect:"error",cache:"no-store",
      headers:{Accept:"image/jpeg, application/json",...headers,...intentHeaders(method)},...(body!==undefined?{body}:{})});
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
    jpegHeaderDimensions(new Uint8Array(await blob.arrayBuffer()));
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
function sameCamera(binding,id,revision){return !!binding&&binding.id===id&&binding.revision===revision;}
function revokeCameraFrames(entry,id,revision){
  if(!entry)return;
  if(cameraState.capture?.binding.entry===entry&&!sameCamera(cameraState.capture.binding,id,revision))cameraState.capture=null;
  if(entry.referenceCapture&&!sameCamera(entry.referenceCapture.binding,id,revision)){
    entry.referenceCapture=null;entry.referenceLoading=false;
  }
  if(entry.pendingImage?.cameraOrigin&&!sameCamera(entry.pendingImage.cameraOrigin,id,revision)){invalidateProposals(entry);
    entry.pendingImage=null;entry.rotationAnchor=null;entry.tentative=null;entry.rotationPreviewUnavailable=false;
    entry.confirmGeometry=false;entry.operation.confirmBaseline=false;entry.referenceError=null;
    if(entry.config){entry.orientation=clone(entry.config.orientation);delete entry.dirty.reference;}
    else{entry.orientation=defaultOrientation();entry.geometry=emptyGeometry();entry.selection={};entry.pointerReviewed?.clear();}
  }
}
function revokeStaleCameraFrames(){
  const entries=[...calibrationEntries.values(),...(state.wizard?[state.wizard]:[])];
  for(const entry of entries){
    const binding=entry.referenceCapture?.binding||entry.pendingImage?.cameraOrigin||
      (cameraState.capture?.binding.entry===entry?cameraState.capture.binding:null);
    if(!binding)continue;
    const source=cameraState.sources.find(s=>s.id===binding.id);
    if(!source||source.revision!==binding.revision)revokeCameraFrames(entry,source?.id??null,source?.revision??null);
  }
}
function bindingCurrent(binding){
  const entry=binding.entry,wizard=!entry.config;
  if(wizard?state.wizard!==entry:!activeConfiguration(entry.id))return false;
  const id=wizard?entry.source_id:binding.saved?entry.config.source_id:cameraState.choices.get(entry.id);
  const revision=wizard?entry.sourceRevision:binding.saved?entry.config.source_revision:entry.sourceRevision;
  if(!sameCamera(binding,id,revision)||entry.sourceReviewRequired||entry.sourceFieldConflict||
    (binding.saved&&entry.assignmentEdited))return false;
  const known=cameraState.sources.find(s=>s.id===id);
  return !known||known.revision===revision;
}
async function verifyCameraBinding(binding){
  if(!bindingCurrent(binding))return false;
  const latest=sourceRecord(await request(sourceUrl(binding.id)));
  if(!sameCamera(binding,latest.id,latest.revision)){
    cameraState.sources=cameraState.sources.map(s=>s.id===latest.id?latest:s);
    revokeCameraFrames(binding.entry,latest.id,latest.revision);
    binding.entry.sourceReviewRequired=true;binding.entry.referenceError="capture_source_changed";if(binding.entry.config)binding.entry.sourceConfigConflict=true;if(state.wizard===binding.entry||activeConfiguration(binding.entry.id))render();return false;
  }
  return bindingCurrent(binding);
}
function captureKey(record,source){return record.id+":"+source.id+":"+source.revision;}
function currentTestFrame(entry,sourceId){
  const capture=cameraState.capture;
  return capture?.image&&capture.binding.entry===entry&&capture.binding.id===sourceId&&bindingCurrent(capture.binding)?capture:null;
}
async function testCamera(record,source) {
  if(!source||!activeCameraView()||!cameraState.loaded||state.mutation||cameraState.editor||sourceNeedsReview(record)||sourceChoice(record)!==source.id)return;
  const key=captureKey(record,source),binding={entry:sourceDraft(record),id:source.id,revision:selectedSourceRevision(record),saved:false};
  if(!sameCamera(binding,source.id,source.revision)||cameraState.capture?.key===key&&cameraState.capture.pending)return;
  const capture={key,binding,pending:true,image:null,error:null};
  cameraState.capture=capture;render();
  try{
    if(!await verifyCameraBinding(binding)||cameraState.capture!==capture)return;
    const image=await imageExchange(sourceUrl(source.id)+"/capture",{method:"POST",body:"{}",headers:{"Content-Type":"application/json"}});
    if(cameraState.capture===capture&&await verifyCameraBinding(binding)&&cameraState.capture===capture)capture.image=image;
  }catch(error){if(cameraState.capture===capture&&bindingCurrent(binding))capture.error=error.code??"camera_connection";}
  finally{capture.pending=false;if(cameraState.capture===capture&&activeCameraView())render();}
}
function captureView(record,source) {
  const capture=source&&cameraState.capture?.key===captureKey(record,source)?cameraState.capture:null;
  return element("div",{className:"source-preview"},
    element("div",{className:"source-preview-head"},element("h2",{},t("Kameratest","Camera test")),
      button(t("Kamera testen","Test camera"),()=>testCamera(record,source),{disabled:!source||!cameraState.loaded||state.mutation||sourceNeedsReview(record)||!!cameraState.editor||!!capture?.pending})),
    element("div",{className:"image-panel"},
      capture?.image?element("img",{src:capture.image.dataUrl,alt:t("Kamera-Testbild","Camera test image")}):
      capture?.pending?paragraph(t("Aufnahme wird geladen…","Loading snapshot…"),"muted"):
      capture?.error?paragraph(cameraErrorText(capture.error),"source-error"):
      paragraph(t("Eine gespeicherte Quelle auswählen und den Test starten.","Select a saved source and start the test."),"muted")),
    paragraph(capture?.image?capture.image.width+" × "+capture.image.height+" px · "+t("Testaufnahme, keine Messung","Test snapshot, not a reading"):t("Die Testaufnahme wird nicht automatisch als Referenz gespeichert.","The test snapshot is not automatically stored as a reference."),"muted small"));
}

function cameraConfiguration(record,guided=false) {
  const choice=sourceChoice(record),source=cameraState.sources.find(s=>s.id===choice);
  const testing=!!(source&&cameraState.capture?.key===captureKey(record,source)&&cameraState.capture.pending);
  const picker=element("select",{id:"camera-source",disabled:state.mutation||cameraState.loading||!cameraState.loaded||!!cameraState.editor,onChange:event=>{
    pinSource(record,event.target.value||null);cameraState.capture=null;state.formError=null;render();
  }},element("option",{value:""},t("Keine Kamera","No camera")),cameraState.sources.map(s=>element("option",{value:s.id},s.name)));
  if(choice&&!source)picker.append(element("option",{value:choice,disabled:true},t("Nicht verfügbare Quelle","Unavailable source")));
  picker.value=choice??"";
  const result=element("div",{className:guided?"guided-source":"source-workspace"},
    element("div",{className:"source-main"},
      element("h2",{},t("Bildquelle","Image source")),
      meterNameField(record),paragraph(t("Kameraquellen können mehreren Zählern zugeordnet werden. Die Kamera wird ausschließlich vom lokalen Dienst abgerufen.","Camera sources can be assigned to multiple meters. Only the local service contacts the camera."),"muted small"),
      cameraState.loading?paragraph(t("Kameraquellen werden geladen…","Loading camera sources…"),"muted"):null,
      cameraState.error?element("div",{className:"notice"},paragraph(t("Kameraquellen konnten nicht geladen werden.","Unable to load camera sources.")),button(t("Erneut versuchen","Retry"),loadSources)):null,
      element("div",{className:"field"},element("label",{for:"camera-source"},t("Kameraquelle","Camera source")),picker),
      source?paragraph(source.url,"muted small"):null,source?paragraph(source.has_credentials?t("Anmeldedaten gespeichert.","Credentials stored."):t("Keine Anmeldedaten gespeichert.","No credentials stored."),"muted small"):null,
      sourceConflictView(record),sourceNeedsReview(record)&&!sourceDraft(record).sourceFieldConflict?element("div",{className:"notice"},paragraph(t("Die gewählte Kamera hat sich geändert. Prüfe sie erneut, bevor du fortfährst.","The selected camera changed. Review it again before continuing.")),button(t("Gewählte Kamera prüfen","Review selected camera"),()=>reviewSelectedCamera(record),{disabled:state.mutation||cameraState.loading||!cameraState.loaded||!!cameraState.editor||!!(choice&&!source)})):null,
      element("div",{className:"source-actions"},
        state.page==="wizard"?null:button(t("Zuordnung speichern","Save assignment"),()=>saveAssignment(record),{className:"primary",disabled:state.mutation||!cameraState.loaded||!calibrationEntry(record.id).loaded||sourceNeedsReview(record)||!!cameraState.editor||testing||state.uncertainSaves.has(record.id)}),
        button(t("Neue Kameraquelle","New camera source"),()=>editSource(),{disabled:state.mutation||!cameraState.loaded||!!cameraState.editor||testing}),
        source?button(t("Kameraquelle bearbeiten","Edit camera source"),()=>editSource(source),{disabled:state.mutation||!!cameraState.editor||testing}):null),
      cameraState.editor?sourceEditorView(cameraState.editor):null),
    guided?null:captureView(record,source));
  return result;
}

const calibrationEntries=new Map();
const configurationUrl=id=>meterUrl(id)+"/configuration";
const defaultOrientation=()=>({quarter_turns:0,fine_millidegrees:0});
const emptyGeometry=()=>({digits:[],dials:[]});
const defaultOperation=()=>({interval_seconds:300,max_rate_m3_per_hour:"",frames_per_attempt:2,retry_count:1,ha_included:false,baseline_m3:"",confirmBaseline:false,enabled:false,rollover_capacity_m3:"",refreshBaseline:false});
const clone=value=>structuredClone(value);
const sameOrientation=(a,b)=>a.quarter_turns===b.quarter_turns&&a.fine_millidegrees===b.fine_millidegrees;
function calibrationEntry(id){
  if(!calibrationEntries.has(id))calibrationEntries.set(id,{id,loaded:false,loading:false,config:null,image:null,pendingImage:null,
    name:"",orientation:defaultOrientation(),geometry:emptyGeometry(),staticAnchors:[],operation:defaultOperation(),selection:{},dirty:{},referenceError:null});
  return calibrationEntries.get(id);
}
function activeConfiguration(id){return state.page==="meter"&&state.tab==="config"&&state.record?.id===id;}
function regionRectValid(rect,frame){
  return rect&&[rect.x,rect.y,rect.width,rect.height].every(Number.isInteger)&&rect.x>=0&&rect.y>=0&&
    rect.width>0&&rect.height>0&&rect.x+rect.width<=coordinateUnit&&rect.y+rect.height<=coordinateUnit&&
    rect.width*frame.width>=coordinateUnit-1e-8&&rect.height*frame.height>=coordinateUnit-1e-8;
}
function regionValid(region,kind,frame){
  return region&&typeof region.id==="string"&&/^[A-Za-z0-9_-]{1,64}$/.test(region.id)&&Number.isInteger(region.exponent)&&
    region.exponent>=-6&&region.exponent<=12&&regionRectValid(region.rect,frame)&&
    (kind==="digits"||dialCalibrationValid(region,frame));
}
function draftRegionsValid(geometry,kind,frame){
  const regions=geometry[kind],ids=new Set([...geometry.digits,...geometry.dials].map(r=>r.id));
  return !!frame&&regions.length<=(kind==="digits"?19:4)&&
    ids.size===geometry.digits.length+geometry.dials.length&&
    regions.every(r=>regionValid(r,kind,frame))&&new Set(regions.map(r=>r.exponent)).size===regions.length;
}
function geometryInPadding(geometry,frame){return !!frame&&[...geometry.digits,...geometry.dials].some(r=>!regionInsideSource(r,frame));}
function completeGeometryValid(geometry,frame){
  const all=[...geometry.digits,...geometry.dials];
  if(!geometry.digits.length||!draftRegionsValid(geometry,"digits",frame)||!draftRegionsValid(geometry,"dials",frame))return false;
  if(geometryInPadding(geometry,frame))return false;if(all.some((r,i)=>i>0&&r.exponent!==all[i-1].exponent-1))return false;
  let max=0n;
  for(let i=0;i<all.length;i++){
    max+=9n*10n**BigInt(all[i].exponent+6);
    for(let j=0;j<i;j++){
      const a=all[i].rect,b=all[j].rect;
      if(Math.min(a.x+a.width,b.x+b.width)>Math.max(a.x,b.x)&&Math.min(a.y+a.height,b.y+b.height)>Math.max(a.y,b.y))return false;
    }
  }
  return max<=maxMillilitres;
}
function configurationRecord(value,id){
  if(!value||typeof value!=="object"||!isId(value.id)||(id&&value.id!==id)||typeof value.name!=="string"||
    !(value.source_id===null||isId(value.source_id))||!(value.source_id===null?value.source_revision===null:Number.isSafeInteger(value.source_revision)&&value.source_revision>=0)||!Number.isSafeInteger(value.revision)||value.revision<0||
    !Number.isSafeInteger(value.geometry_revision)||value.geometry_revision<0||
    !(value.confirmed_geometry_revision===null||Number.isSafeInteger(value.confirmed_geometry_revision))||
    !["unconfigured","needs_confirmation","confirmed"].includes(value.calibration_status)||
    !Array.isArray(value.digits)||!Array.isArray(value.dials)||!value.operation)throw new Error("invalid configuration response");
  const o=value.operation;
  if(!Number.isInteger(o.interval_seconds)||!Number.isInteger(o.frames_per_attempt)||!Number.isInteger(o.retry_count)||
    typeof o.ha_included!=="boolean"||typeof o.baseline_confirmed!=="boolean"||typeof o.enabled!=="boolean"||!(o.rollover_capacity_m3===null||canonicalDecimal(o.rollover_capacity_m3)===o.rollover_capacity_m3)||
    !(o.baseline_m3===null||canonicalDecimal(o.baseline_m3)===o.baseline_m3)||
    !(o.max_rate_m3_per_hour===null||canonicalDecimal(o.max_rate_m3_per_hour)===o.max_rate_m3_per_hour))throw new Error("invalid operation response");
  if(value.reference!==null){
    const ref=value.reference;
    if(!ref||!/^([0-9a-f]{64})$/.test(ref.digest)||!Number.isInteger(ref.width)||!Number.isInteger(ref.height)||
      ref.width<1||ref.height<1||ref.width>4096||ref.height>4096||ref.width*ref.height>4000000)throw new Error("invalid reference identity");
    const frame=orientationFrame(ref,value.orientation);
    if(!draftRegionsValid(value,"digits",frame)||!draftRegionsValid(value,"dials",frame)||!anchorRectsValid(value.static_anchors??[],frame))throw new Error("invalid region response");
  }else if(value.digits.length||value.dials.length||value.static_anchors?.length)throw new Error("regions without a reference");
  else orientationFrame({width:1,height:1},value.orientation);
  return value;
}
function configToMeter(config){return meterRecord({id:config.id,name:config.name,source_id:config.source_id,mode:"demo",baseline_m3:config.operation.baseline_m3,acquisition_enabled:config.operation.enabled});}
function operationFromConfig(config){
  const o=config.operation;
  return {...o,baseline_m3:baselineInput(o.baseline_m3),max_rate_m3_per_hour:baselineInput(o.max_rate_m3_per_hour),rollover_capacity_m3:baselineInput(o.rollover_capacity_m3),confirmBaseline:false,refreshBaseline:false};
}
function applyCalibration(entry,config,changed=null){invalidateProposals(entry);
  const old=entry.config;
  if(old&&(old.source_id!==config.source_id||old.source_revision!==config.source_revision))revokeCameraFrames(entry,config.source_id,config.source_revision);
  const keep=(kind)=>changed!==null&&changed!==kind&&entry.dirty[kind];
  const keepName=keep("source")&&entry.nameEdited,keepAssignment=keep("source")&&entry.assignmentEdited;if(!keepName){entry.name=config.name;entry.nameEdited=false;}
  if(!keep("reference")){entry.orientation=clone(config.orientation);entry.pendingImage=null;entry.tentative=null;entry.rotationPreviewUnavailable=false;}
  if(changed==="reference"||!keep("digits"))entry.geometry.digits=clone(config.digits);
  if(changed==="reference"||!keep("dials"))entry.geometry.dials=clone(config.dials);
  if(changed==="reference"||changed==="source"||!keep("static_anchors")){entry.staticAnchors=clone(config.static_anchors??[]);entry.anchorPreview=null;}
  if(!keep("operation"))entry.operation=operationFromConfig(config);
  if(changed===null)entry.dirty={};else delete entry.dirty[changed];
  if(changed==="reference"){delete entry.dirty.static_anchors;entry.digitRoi=null;delete entry.dirty.digits;delete entry.dirty.dials;entry.adoptedSuggestionIds=new Set();}else if(changed==="digits"||changed==="dials"){for(const region of config[changed])entry.adoptedSuggestionIds?.delete(region.id);}else if(changed==="confirm")entry.adoptedSuggestionIds=new Set();
  if(!config.reference||old?.reference?.digest!==config.reference.digest)entry.image=null;
  entry.config=config;entry.referenceError=null;entry.loaded=true;
  if(!keepAssignment){cameraState.choices.set(config.id,config.source_id);entry.sourceRevision=config.source_revision;entry.sourceReviewRequired=false;entry.assignmentEdited=false;}if(changed==="source"||changed===null){entry.sourceFieldConflict=null;entry.sourceConfigConflict=false;}if(entry.nameEdited||entry.assignmentEdited)entry.dirty.source=true;else delete entry.dirty.source;
  if(state.selectedId===config.id)replaceRecord(configToMeter(config));
}
async function loadBoundReference(entry,force=false){
  const ref=entry.config.reference;
  if(!ref){entry.image=null;return true;}
  if(!force&&entry.image?.etag==='"'+ref.digest+'"')return true;
  try{
    const img=await imageExchange(meterUrl(entry.id)+"/reference");
    if(img.etag!=='"'+ref.digest+'"'||img.width!==ref.width||img.height!==ref.height)throw new Error("reference changed");
    entry.image=img;entry.referenceError=null;return true;
  }catch{entry.image=null;entry.referenceError="reference_readback";return false;}
}
async function loadCalibration(record,preserveDrafts=false){
  const entry=calibrationEntry(record.id);if(entry.loading)return;invalidateProposals(entry);
  entry.loading=true;entry.loaded=false;entry.error=null;if(activeConfiguration(record.id))render();
  try{
    const config=configurationRecord(await request(configurationUrl(record.id)),record.id);
    if(calibrationEntries.get(record.id)!==entry)return;
    if(preserveDrafts&&entry.config&&Object.values(entry.dirty).some(Boolean)){const old=entry.config;const operationChanged=Object.keys(defaultOperation()).filter(k=>k!=="confirmBaseline").some(k=>config.operation[k]!==old.operation[k]);if((entry.dirty.operation&&operationChanged)||((entry.assignmentEdited&&config.source_id!==old.source_id)||(entry.nameEdited&&config.name!==old.name))||config.reference?.digest!==old.reference?.digest||!sameOrientation(config.orientation,old.orientation)||!sameRegions(config.digits,old.digits)||!sameRegions(config.dials,old.dials)){state.uncertainSaves.add(record.id);state.formError="uncertain";return;}applyCalibration(entry,config,"source-review");}else applyCalibration(entry,config);await loadBoundReference(entry,true);
  }catch{entry.error="calibration_load";entry.loaded=false;}
  finally{entry.loading=false;if(calibrationEntries.get(record.id)===entry&&activeConfiguration(record.id))render();}
}
async function saveCalibrationStep(record,entry,body,message){
  if(state.mutation||!entry.loaded||state.uncertainSaves.has(record.id)||!activeConfiguration(record.id))return false;
  state.formError=null;state.mutation=true;render();
  try{
    const update=configurationRecord(await request(configurationUrl(record.id),"PATCH",{expected_revision:entry.config.revision,...body}),record.id);
    if(update.revision<entry.config.revision)throw new Error("configuration revision did not advance");
    if(body.step==="source"&&(("name" in body&&update.name!==body.name)||("source_id" in body&&(update.source_id!==body.source_id||update.source_revision!==body.source_revision))))throw new Error("source not confirmed");
    if(body.step==="reference"&&!sameOrientation(update.orientation,body.orientation))throw new Error("orientation not confirmed");
    if(["digits","dials"].includes(body.step)&&!sameRegions(update[body.step],body[body.step]))throw new Error("regions not confirmed");
    if(body.step==="static_anchors"&&!sameAnchorRects(update.static_anchors,body.static_anchors))throw new Error("anchors not confirmed");
    if(body.step==="operation"&&(Object.entries(body.operation).some(([k,v])=>update.operation[k]!==v)||
      (body.confirm_baseline&&!update.operation.baseline_confirmed)))throw new Error("operation not confirmed");
    applyCalibration(entry,update,body.step);
    if(body.step==="reference"&&(!await loadBoundReference(entry,true)||(body.reference_jpeg_base64&&base64Image(entry.image)!==body.reference_jpeg_base64))){
      entry.loaded=false;state.uncertainSaves.add(record.id);state.formError="reference_readback";return false;
    }
    showToast(message);return true;
  }catch(error){
    if(error.status===409&&body.step==="source"){
      entry.sourceReviewRequired=true;entry.sourceConfigConflict=true;state.formError="source_conflict";loadSources();
    }else if(error.status&&error.status<500&&error.status!==409)state.formError="calibration_invalid";
    else {state.formError="uncertain";state.uncertainSaves.add(record.id);}
    return false;
  }finally{state.mutation=false;render();}
}
function sameRegions(a,b){
  const stable=r=>[r.id,r.exponent,r.rect.x,r.rect.y,r.rect.width,r.rect.height,r.center?.x,r.center?.y,r.zero?.x,r.zero?.y,r.direction];
  return a.length===b.length&&a.every((r,i)=>JSON.stringify(stable(r))===JSON.stringify(stable(b[i])));
}
function meterNameField(record){
  const e=state.page==="wizard"?state.wizard:calibrationEntry(record.id);
  return field(t("Zählername","Meter name"),"meter-name",e.name,v=>{invalidateProposals(e,{pendingOnly:true});e.name=v;if(e.dirty){e.nameEdited=v.trim()!==e.config.name;e.dirty.source=!!(e.nameEdited||e.assignmentEdited);}},{maxlength:400,autocomplete:"off"});
}
const guidedSetup=entry=>!entry.config&&entry.setupMode==="guided";
const guidedCount=entry=>entry.wholePlaces+entry.fractionPlaces;
function guidedRegionLimit(entry,kind){
  return guidedSetup(entry)?kind==="digits"?guidedCount(entry):Math.max(0,Math.min(4,6-entry.fractionPlaces)):kind==="digits"?19:4;
}
function guidedHorizontalOrder(entry){
  // The guided flow promises a single left-to-right digit row. The advanced
  // editor remains available for non-standard displays.
  const digits=entry.geometry.digits;
  return digits.every((r,i)=>i===0||digits[i-1].rect.x+digits[i-1].rect.width<=r.rect.x);
}
function assignGuidedPlaces(entry){
  if(!guidedSetup(entry))return;
  entry.geometry.digits.sort((a,b)=>a.rect.x+a.rect.width/2-b.rect.x-b.rect.width/2);
  entry.geometry.digits.forEach((r,i)=>r.exponent=entry.wholePlaces-1-i);
  entry.geometry.dials.forEach((r,i)=>r.exponent=-entry.fractionPlaces-1-i);
}
function geometryChanged(entry,kind){invalidateProposals(entry,{pendingOnly:true});
  if(guidedSetup(entry)){assignGuidedPlaces(entry);if(kind==="digits"&&entry.guidedRotationReview)entry.guidedRotationReviewed=false;if(kind==="dials"){
    entry.pointerReviewed.delete(entry.selection.dials);
    for(const id of entry.pointerReviewed)if(!entry.geometry.dials.some(r=>r.id===id))entry.pointerReviewed.delete(id);
  }}
  if(entry.dirty)entry.dirty[kind]=true;
  entry.confirmGeometry=false;entry.operation.confirmBaseline=false;entry.rotationAnchor=null;entry.tentative=null;
}
function currentImage(entry){return entry.pendingImage||entry.image;}
function currentFrame(entry){
  const img=currentImage(entry);
  return img?orientationFrame(img,entry.orientation):null;
}
// Suggestions are observations of image structure, not calibrated numeric regions.
// A separate, revision-bound UI state keeps them out of every persistence payload.
function proposalContext(entry){
  const image=currentImage(entry);
  if(!image)return null;
  const config=entry.config;
  const sourceId=config?(cameraState.choices.has(entry.id)?cameraState.choices.get(entry.id):config.source_id):entry.source_id??null;const known=cameraState.sources.find(s=>s.id===sourceId);if(entry.sourceReviewRequired||known&&known.revision!==(entry.sourceRevision??null))return null;
  const stored=!!(config?.reference&&!entry.pendingImage&&image.etag==='"'+config.reference.digest+'"');
  return {image,rawDigest:stored?config.reference.digest:image.etag?.slice(1,-1)??null,
    orientation:clone(entry.orientation),configRevision:config?.revision??null,
    geometryRevision:config?.geometry_revision??null,sourceRevision:entry.sourceRevision??null,
    sourceId,stored,digitRoi:entry.digitRoi?clone(entry.digitRoi):null,
    wheelCount:entry.digitRoi?(guidedSetup(entry)?guidedCount(entry):(entry.proposalWheelCount??Math.max(1,entry.geometry.digits.length||8))):null};
}
function sameProposalContext(a,b){
  return !!a&&!!b&&a.image===b.image&&a.rawDigest===b.rawDigest&&sameOrientation(a.orientation,b.orientation)&&
    a.configRevision===b.configRevision&&a.geometryRevision===b.geometryRevision&&a.sourceRevision===b.sourceRevision&&a.sourceId===b.sourceId&&a.stored===b.stored&&sameAnchorRects(a.digitRoi?[a.digitRoi]:[],b.digitRoi?[b.digitRoi]:[])&&a.wheelCount===b.wheelCount;
}
function proposalEntryActive(entry){
  return state.page==="wizard"?state.wizard===entry:activeConfiguration(entry.id);
}
function invalidateProposals(entry,{pendingOnly=false}={}){
  if(!entry||pendingOnly&&entry.proposals?.status!=="loading")return;
  entry.proposalUnavailable=null;
  entry.proposals?.controller?.abort();
  entry.proposals=null;
}
function activeProposals(entry){
  const p=entry.proposals;
  return p&&sameProposalContext(p.context,proposalContext(entry))?p:null;
}
function proposalResponse(value,context,frame){
  const ref=value?.reference;
  const digest=v=>typeof v==="string"&&/^[0-9a-f]{64}$/.test(v);
  if(!ref||!digest(ref.raw_digest)||!digest(ref.upright_digest)||(context.rawDigest&&ref.raw_digest!==context.rawDigest)||
    !ref.orientation||!sameOrientation(ref.orientation,context.orientation)||
    ref.revision!==(context.stored?context.configRevision:null)||ref.geometry_revision!==(context.stored?context.geometryRevision:null)||
    (context.digitRoi&&(!sameAnchorRects([ref.digit_roi],[context.digitRoi])||ref.wheel_count!==context.wheelCount))||
    !["provisional","partial_or_unknown","manual"].includes(value.status)||!Array.isArray(value.regions)||value.regions.length>64||
    !Array.isArray(value.reasons)||value.reasons.length>64||value.reasons.some(r=>typeof r!=="string"||r.length>80))throw new Error("invalid proposal response");
  const counts={digit:0,dial:0};
  const regions=value.regions.map(r=>{
    if(!r||!["digit","dial"].includes(r.kind)||r.confirmed!==false||!regionRectValid(r.rect,frame)||
      !regionInsideSource({rect:r.rect},frame)||!Number.isInteger(r.structure_score)||r.structure_score<0||r.structure_score>10000)throw new Error("invalid region proposal");
    const c=r.center;
    if(r.kind==="digit"&&c!==null)throw new Error("digit proposal has an unexpected center");
    if(c!==null&&(!c||!Number.isInteger(c.x)||!Number.isInteger(c.y)||
      c.x<=r.rect.x||c.x>=r.rect.x+r.rect.width||c.y<=r.rect.y||c.y>=r.rect.y+r.rect.height))throw new Error("invalid proposed center");
    const index=++counts[r.kind];
    return {key:r.kind+":"+index,index,kind:r.kind,rect:clone(r.rect),center:c?clone(c):null};
  });
  if(value.status==="manual"&&regions.length)throw new Error("manual result has regions");
  return {status:value.status,regions,assisted:value.reasons.includes("assisted_equal_grid")};
}
async function requestProposals(entry){
  const context=proposalContext(entry),frame=currentFrame(entry);
  if(!proposalEntryActive(entry)||state.mutation)return;
  if(!context||!frame||entry.referenceLoading||entry.referenceError){
    entry.proposalUnavailable=entry.referenceLoading?"loading":entry.referenceError||!currentImage(entry)?"reference":"source";
    refreshProposalViews(entry);return;
  }
  entry.proposalUnavailable=null;
  invalidateProposals(entry);
  const controller=new AbortController(),proposal={context,controller,status:"loading",regions:[],used:new Set()};
  entry.proposals=proposal;refreshProposalViews(entry);
  try{
    const path=context.stored?meterUrl(entry.id)+"/proposals":"/api/v1/proposals";
    const body=context.stored?{expected_revision:context.configRevision,reference_digest:context.rawDigest,orientation:context.orientation}:
      {reference_jpeg_base64:base64Image(context.image),orientation:context.orientation};
    if(context.digitRoi){body.digit_roi=context.digitRoi;body.wheel_count=context.wheelCount;}
    const value=await request(path,"POST",body,controller.signal);
    if(entry.proposals!==proposal||!sameProposalContext(context,proposalContext(entry))||!proposalEntryActive(entry))return;
    const parsed=proposalResponse(value,context,frame);
    proposal.status=parsed.status;proposal.regions=parsed.regions;proposal.assisted=parsed.assisted;
  }catch(error){
    if(controller.signal.aborted||entry.proposals!==proposal||!sameProposalContext(context,proposalContext(entry))||!proposalEntryActive(entry))return;
    proposal.status=error.status===409?"stale":error.status===429?"busy":error.status===408?"timeout":"error";
  }finally{if(entry.proposals===proposal&&proposalEntryActive(entry)){proposal.controller=null;refreshProposalViews(entry);}}
}
function availableProposals(entry,kind=null){
  const result=activeProposals(entry);
  if(!result||!["provisional","partial_or_unknown"].includes(result.status))return [];
  return result.regions.filter(r=>!result.used.has(r.key)&&(!kind||r.kind===(kind==="digits"?"digit":"dial")));
}
function proposalMessage(entry){
  const result=activeProposals(entry);
  if(!result&&(entry.proposalUnavailable==="source"||currentImage(entry)&&!proposalContext(entry)))return t("Bildquelle hat sich geändert. Prüfe die Kamera erneut. Du kannst Bereiche manuell markieren.","The image source changed. Review the camera again. You can mark regions manually.");
  if(!result&&entry.proposalUnavailable==="reference")return t("Zuerst ein gültiges Referenzbild wählen. Danach kannst du Bereiche manuell markieren.","Choose a valid reference image first. Then you can mark regions manually.");
  if(!result&&entry.proposalUnavailable==="loading")return t("Bild wird geladen. Versuche es danach erneut.","Loading image. Try again when it is ready.");
  if(!result)return t("Vorschläge sind optional. Bereiche können manuell erstellt werden.","Suggestions are optional. Regions can be added manually.");
  if(result.status==="loading")return t("Lokale Bildanalyse läuft…","Analyzing image locally…");
  if(result.status==="busy")return t("Bildanalyse ausgelastet. Erneut versuchen oder manuell markieren.","Image analysis is busy. Try again or add regions manually.");
  if(result.status==="timeout")return t("Bildanalyse dauerte zu lange. Erneut versuchen oder manuell markieren.","Image analysis timed out. Try again or add regions manually.");
  if(result.status==="stale")return t("Referenz oder Konfiguration geändert. Neu laden und erneut prüfen.","Reference or configuration changed. Reload and review before retrying.");
  if(result.status==="error")return t("Vorschläge konnten nicht erstellt werden. Manuelle Bereiche bleiben möglich.","Unable to generate suggestions. Add regions manually.");
  if(!result.regions.length)return t("Keine verlässlichen Vorschläge. Bereiche manuell hinzufügen.","No reliable suggestions. Add regions manually.");
  if(result.assisted)return t("Vorläufiges gleichmäßiges Raster (kein erkannter Ziffernbereich). Jede Position und Größe vor der Bestätigung prüfen.","Tentative equal grid (not detected digit boundaries). Review every position and size before confirming.");
  const number=availableProposals(entry).length;
  if(number===0)return t("Alle Vorschläge geprüft. Weitere Bereiche können manuell ergänzt werden.","All suggestions reviewed. Add more regions manually if needed.");return number+" "+(number===1?t("vorläufiger Vorschlag. Bereich prüfen.","tentative suggestion. Review the region."):t("vorläufige Vorschläge. Jeden Bereich prüfen.","tentative suggestions. Review every region."))+
    (result.status==="partial_or_unknown"?" "+t("Es können Bereiche fehlen.","Some regions may be missing."):"");
}
function proposalLabel(r){
  return (r.kind==="digit"?t("Ziffernvorschlag","Digit suggestion"):t("Zeigervorschlag","Dial suggestion"))+" "+r.index;
}
function adoptProposals(entry,kind,keys){
  if(state.mutation||entry.referenceLoading||!proposalEntryActive(entry)||(!state.wizard&&entry.dirty.reference))return;
  const result=activeProposals(entry),candidates=availableProposals(entry,kind).filter(r=>keys.includes(r.key));
  if(!result||!candidates.length||entry.geometry[kind].length+candidates.length>guidedRegionLimit(entry,kind))return;
  for(const candidate of candidates){
    const rect=clone(candidate.rect),region={id:idForRegion(),rect,exponent:null};
    if(kind==="dials"){
      region.center=candidate.center?clone(candidate.center):{x:rect.x+Math.floor(rect.width/2),y:rect.y+Math.floor(rect.height/2)};
      // Zero is an editable starting marker, not a detected zero; direction and
      // place must be supplied by the operator before any confirmation.
      region.zero={x:region.center.x,y:rect.y};region.direction="";
    }
    entry.geometry=appendRegion(entry.geometry,kind,region);result.used.add(candidate.key);
    (entry.adoptedSuggestionIds??=new Set()).add(region.id);entry.selection[kind]=region.id;
  }
  geometryChanged(entry,kind);render();
}
function dismissProposal(entry,key){
  const result=activeProposals(entry);if(!result)return;
  result.used.add(key);refreshProposalViews(entry);
}
function proposalControls(entry,kind=null){
  const panel=element("section",{className:"proposal-panel"+(kind?" proposal-region-panel":""),"aria-label":t("Bereichsvorschläge","Region suggestions")});
  const trigger=button(t("Vorschläge","Suggest regions"),()=>requestProposals(entry),{className:"proposal-trigger"});
  const status=paragraph("","muted small proposal-status");status.setAttribute("role","status");
  const list=element("div",{className:"proposal-list"});
  panel.append(trigger);if(kind==="digits")panel.append(digitStripPanel(entry));panel.append(status,list);
  panel.refreshProposalPanel=()=>{
    const result=activeProposals(entry),available=availableProposals(entry,kind);
    trigger.disabled=state.mutation||!!entry.referenceLoading||!!entry.referenceError||!currentImage(entry)||result?.status==="loading";
    status.textContent=proposalMessage(entry);list.replaceChildren();
    if(!kind)return;
    const limit=guidedRegionLimit(entry,kind),remaining=limit-entry.geometry[kind].length;
    if(available.length>1)list.append(button(t("Alle Vorschläge hinzufügen","Add all suggestions"),()=>adoptProposals(entry,kind,available.map(r=>r.key)),{disabled:state.mutation||available.length>remaining}));
    for(const candidate of available){
      list.append(element("div",{className:"proposal-row"},
        button((candidate.kind==="digit"?t("Ziffernvorschlag ","Add digit suggestion "):t("Zeigervorschlag ","Add dial suggestion "))+candidate.index+(language==="de"?" hinzufügen":""),()=>adoptProposals(entry,kind,[candidate.key]),{disabled:state.mutation||remaining<=0}),
        button(t("Verwerfen","Dismiss"),()=>dismissProposal(entry,candidate.key),{className:"quiet","aria-label":t("Vorschlag verwerfen: ","Dismiss ")+proposalLabel(candidate)})));
    }
  };
  panel.refreshProposalPanel();return panel;
}
function refreshProposalViews(entry){
  if(!proposalEntryActive(entry))return;
  document.querySelectorAll(".proposal-panel").forEach(panel=>panel.refreshProposalPanel?.());
  document.querySelectorAll(".calibration-canvas").forEach(svg=>svg.refreshProposals?.());
}
function sameAnchorRects(a=[],b=[]){
  return Array.isArray(a)&&Array.isArray(b)&&a.length===b.length&&a.every((r,i)=>r&&b[i]&&["x","y","width","height"].every(k=>r[k]===b[i][k]));
}
function anchorRectsValid(rows,frame){return Array.isArray(rows)&&rows.length<=4&&rows.every(r=>regionRectValid(r,frame));}
function dragRectImage(entry,rectangles,onDraw,label,{insideSource=false,disabled=false}={}){
  const image=currentImage(entry),frame=currentFrame(entry);
  if(!image||!frame)return paragraph(t("Referenz fehlt.","Reference missing."),"muted small");
  const svg=svgElement("svg",{class:"calibration-canvas roi-selection-canvas",viewBox:"0 0 "+frame.width+" "+frame.height,role:"img","aria-label":label});
  svg.append(svgElement("g",{transform:"matrix("+frame.matrix.join(" ")+")"},svgElement("image",{href:image.dataUrl,x:0,y:0,width:image.width,height:image.height,preserveAspectRatio:"none"})));
  const layer=svgElement("g",{"aria-hidden":"true"});svg.append(layer);
  const paint=(draft=null)=>{layer.replaceChildren();for(const rect of [...rectangles,...(draft?[draft]:[])])layer.append(svgElement("rect",{x:rect.x/coordinateUnit*frame.width,y:rect.y/coordinateUnit*frame.height,width:rect.width/coordinateUnit*frame.width,height:rect.height/coordinateUnit*frame.height,class:"selection-region"}));};
  paint();let gesture=null;
  const point=(e,clampOutside=false)=>pointFromClient({x:e.clientX,y:e.clientY},svg.getBoundingClientRect(),frame,{clampOutside});
  const preview=p=>({x:Math.min(gesture.start.x,p.x),y:Math.min(gesture.start.y,p.y),width:Math.abs(gesture.start.x-p.x),height:Math.abs(gesture.start.y-p.y)});
  svg.addEventListener("pointerdown",e=>{if(disabled||state.mutation||!e.isPrimary||e.button!==0||gesture)return;const start=point(e);if(!start)return;gesture={start,id:e.pointerId};svg.setPointerCapture(e.pointerId);e.preventDefault();});
  svg.addEventListener("pointermove",e=>{if(gesture?.id!==e.pointerId)return;const p=point(e,true);if(p)paint(preview(p));});
  const finish=(e,commit)=>{if(gesture?.id!==e.pointerId)return;const p=point(e,true),rect=p?preview(p):null;gesture=null;if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId);if(commit&&regionRectValid(rect,frame)&&(!insideSource||regionInsideSource({rect},frame)))onDraw(rect);else paint();};
  svg.addEventListener("pointerup",e=>finish(e,true));svg.addEventListener("pointercancel",e=>finish(e,false));svg.addEventListener("lostpointercapture",e=>finish(e,false));
  return svg;
}
function digitStripPanel(entry){
  const details=element("details",{className:"roi-selection-panel",open:entry.roiPanelOpen===true});details.addEventListener("toggle",()=>{entry.roiPanelOpen=details.open;});
  const count=guidedSetup(entry)?guidedCount(entry):(entry.proposalWheelCount??Math.max(1,entry.geometry.digits.length||8));
  const valid=Number.isInteger(count)&&count>=1&&count<=19;
  const draw=rect=>{entry.roiPanelOpen=true;entry.digitRoi=rect;invalidateProposals(entry);render();};
  details.append(element("summary",{},t("Nur Ziffernstreifen vorschlagen","Suggest digit strip only")),
    paragraph(t("Ziehe einen waagerechten Rahmen um alle Walzen einschließlich der Zwischenräume. Die Höhe bestimmt die zunächst gleiche Walzenhöhe. Danach Vorschläge prüfen.","Draw a horizontal rectangle around every wheel and its gaps. Height determines the initial equal wheel height. Then review suggestions."),"small muted"),
    dragRectImage(entry,entry.digitRoi?[entry.digitRoi]:[],draw,t("Ziffernstreifen markieren","Draw digit strip"),{insideSource:true}),
    element("label",{},t("Anzahl Walzen","Wheel count"),guidedSetup(entry)?element("strong",{},String(count)):element("input",{type:"number",min:1,max:19,step:1,value:count,onChange:e=>{entry.proposalWheelCount=Number(e.target.value);invalidateProposals(entry);render();}})),
    element("div",{className:"source-actions"},button(t("Vorschläge im markierten Bereich","Suggest marked strip"),()=>requestProposals(entry),{disabled:!entry.digitRoi||!valid||state.mutation}),button(t("Markierung entfernen","Clear selection"),()=>{entry.digitRoi=null;invalidateProposals(entry);render();},{disabled:!entry.digitRoi||state.mutation})));
  return details;
}
function anchorPreviewKey(entry){return JSON.stringify([entry.orientation,entry.geometry,entry.staticAnchors??[],entry.config?.revision??null]);}
function anchorPreviewReady(entry){const p=entry.anchorPreview;return !!(p?.ready&&p.key===anchorPreviewKey(entry)&&p.image===currentImage(entry));}
async function testStaticAnchors(entry){
  const context=proposalContext(entry),key=anchorPreviewKey(entry);
  if(!context||state.mutation||entry.anchorPreview?.loading)return;
  entry.anchorPreview={key,image:context.image,loading:true};render();
  try{
    const path=context.stored?meterUrl(entry.id)+"/proposals":"/api/v1/proposals";
    const body=context.stored?{expected_revision:context.configRevision,reference_digest:context.rawDigest,orientation:context.orientation}:{reference_jpeg_base64:base64Image(context.image),orientation:context.orientation};
    body.anchor_preview={digits:entry.geometry.digits,dials:entry.geometry.dials,static_anchors:entry.staticAnchors??[]};
    const response=await request(path,"POST",body),ref=response?.reference,p=response?.anchor_preview;
    if(!proposalEntryActive(entry)||key!==anchorPreviewKey(entry)||context.image!==currentImage(entry))return;
    if(!p||typeof p.ready!=="boolean"||!Number.isInteger(p.static_samples)||p.static_samples<0||p.static_samples>448||typeof p.reason!=="string"||!ref||!sameOrientation(ref.orientation,context.orientation)||(context.rawDigest&&ref.raw_digest!==context.rawDigest)||ref.revision!==(context.stored?context.configRevision:null)||ref.geometry_revision!==(context.stored?context.geometryRevision:null))throw new Error("invalid anchor preview");
    entry.anchorPreview={...p,key,image:context.image};
  }catch{if(key===anchorPreviewKey(entry)&&context.image===currentImage(entry))entry.anchorPreview={key,image:context.image,ready:false};}
  finally{if(proposalEntryActive(entry))render();}
}
function staticAnchorPanel(entry,wizard,record){
  const rows=entry.staticAnchors??[],frame=currentFrame(entry),blocked=!!(entry.config&&(entry.dirty.reference||entry.dirty.digits||entry.dirty.dials));
  const setRows=items=>{entry.anchorPanelOpen=true;entry.staticAnchors=items;entry.anchorPreview=null;entry.confirmGeometry=false;entry.operation.confirmBaseline=false;if(entry.dirty)entry.dirty.static_anchors=!sameAnchorRects(items,entry.config.static_anchors??[]);render();};
  const details=element("details",{className:"roi-selection-panel",open:entry.anchorPanelOpen===true||rows.length>0&&entry.anchorPanelOpen!==false});details.addEventListener("toggle",()=>{entry.anchorPanelOpen=details.open;});
  const p=entry.anchorPreview,ready=anchorPreviewReady(entry);
  const contents=element("div",{},element("summary",{},t("Statische Ausrichtungsanker (optional)","Static alignment anchors (optional)")),paragraph(t("Standardmäßig wird das gesamte statische Bild verwendet. Markiere nur dauerhaft unveränderliche, strukturreiche Bereiche, möglichst zwei breite und verteilte Flächen. Glanz, bewegliche Walzen und Rotationsränder liefern keine Anker. Kleine Flächen können die Ausrichtung verschlechtern.","By default the full static image is used. Mark only permanent textured areas, preferably two wide and distributed areas. Glare, moving wheels and rotation padding are not anchors. Small patches can worsen alignment."),"small muted"),
    blocked?paragraph(t("Speichere zuerst Referenz und Ziffern-/Zeigerbereiche.","Save the reference and digit/dial regions first."),"notice"):null,
    dragRectImage(entry,rows,rect=>{if(rows.length<4)setRows([...rows,rect]);},t("Statische Anker markieren","Draw static anchors"),{disabled:blocked||rows.length>=4}),
    paragraph(rows.length?rows.length+" "+t("Anker markiert","anchors selected"):t("Automatische Ausrichtung (keine Anker)","Automatic alignment (no anchors)"),"small muted"),
    element("div",{className:"source-actions"},button(t("Letzten entfernen","Remove last"),()=>setRows(rows.slice(0,-1)),{disabled:blocked||!rows.length||state.mutation}),button(t("Automatische Ausrichtung verwenden","Use automatic alignment"),()=>setRows([]),{disabled:blocked||!rows.length||state.mutation}),
      button(t("Anker am Referenzbild prüfen","Check anchors on reference"),()=>testStaticAnchors(entry),{disabled:blocked||!rows.length||!completeGeometryValid(entry.geometry,frame)||state.mutation||p?.loading})),
    p?.loading?paragraph(t("Statische Struktur wird geprüft…","Checking static texture…"),"muted small"):rows.length?paragraph(ready?t("Referenz und kleine Testverschiebung bestanden: ","Reference and small test shift passed: ")+p.static_samples+" "+t("statische Punkte. Live-Messungen weiterhin prüfen.","static samples. Check live readings too."):p?t("Anker nicht eindeutig oder Vorschau veraltet. Breitere, verteilte Flächen markieren und erneut prüfen.","Anchors ambiguous or preview expired. Mark wider distributed areas and check again."):t("Vor dem Speichern oder Anlegen Anker prüfen.","Check anchors before saving or creating."),ready?"notice":"muted small"):null,
    wizard?null:element("div",{className:"source-actions"},button(t("Anker speichern","Save anchors"),()=>saveCalibrationStep(record,entry,{step:"static_anchors",static_anchors:rows},t("Anker gespeichert. Geometrie erneut bestätigen.","Anchors saved. Confirm geometry again.")),{disabled:blocked||!entry.dirty.static_anchors||!!rows.length&&!ready||state.mutation||state.uncertainSaves.has(record.id)}),button(t("Änderungen verwerfen","Discard changes"),()=>{setRows(clone(entry.config.static_anchors??[]));},{disabled:!entry.dirty.static_anchors||state.mutation})));
  details.append(...contents.childNodes);
  return details;
}
function hasDirtyRegions(entry){return !!(entry.config&&(entry.dirty.digits||entry.dirty.dials||entry.dirty.static_anchors));}
function markReferenceDraft(entry,img){
  if(hasDirtyRegions(entry)){entry.referenceError="save_regions_first";return false;}
  const same=currentImage(entry)?.dataUrl===img.dataUrl;
  if(same){if(entry.pendingImage?.cameraOrigin&&!img.cameraOrigin){invalidateProposals(entry);entry.pendingImage={...img};entry.referenceError=null;return true;}entry.referenceError=null;return false;}
  invalidateProposals(entry);entry.digitRoi=null;entry.staticAnchors=[];entry.anchorPreview=null;entry.adoptedSuggestionIds=new Set();entry.pendingImage=img;entry.referenceError=null;entry.orientation=defaultOrientation();
  entry.rotationAnchor=null;entry.tentative=null;entry.confirmGeometry=false;entry.operation.confirmBaseline=false;entry.pointerReviewed?.clear();
  if(entry.dirty)entry.dirty.reference=true;
  else{entry.geometry=emptyGeometry();entry.selection={};entry.pointerReviewed?.clear();entry.guidedRotationReview=false;entry.guidedRotationReviewed=false;}
  return true;
}
function discardReferenceDraft(entry){
  if(!entry.config||state.mutation||entry.referenceLoading)return;
  invalidateProposals(entry);entry.digitRoi=null;entry.staticAnchors=clone(entry.config.static_anchors??[]);entry.anchorPreview=null;entry.pendingImage=null;entry.orientation=clone(entry.config.orientation);entry.tentative=null;entry.rotationPreviewUnavailable=false;
  entry.referenceError=null;delete entry.dirty.reference;render();
}
function discardRegionDraft(entry,kind){
  if(!entry.config||state.mutation)return;
  invalidateProposals(entry,{pendingOnly:true});entry.geometry[kind]=clone(entry.config[kind]);entry.selection[kind]=entry.geometry[kind][0]?.id;
  delete entry.dirty[kind];entry.confirmGeometry=false;render();
}
async function localReference(entry,file){
  if(!file||hasDirtyRegions(entry))return;invalidateProposals(entry,{pendingOnly:true});let acquired=false;
  entry.referenceError=null;
  if(file.type!=="image/jpeg"){entry.referenceError="upload_type";render();return;}
  if(!file.size||file.size>IMAGE_LIMIT){entry.referenceError=file.size?"image_size":"image_invalid";render();return;}
  entry.referenceLoading=true;render();
  try{
    jpegHeaderDimensions(new Uint8Array(await file.arrayBuffer()));
    const dataUrl=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(file);});
    const img=new Image();img.src=dataUrl;await img.decode();
    if(!img.naturalWidth||!img.naturalHeight||img.naturalWidth>4096||img.naturalHeight>4096||img.naturalWidth*img.naturalHeight>4000000)throw cameraError("image_dimensions");
    acquired=markReferenceDraft(entry,{dataUrl,width:img.naturalWidth,height:img.naturalHeight,name:file.name});
  }catch(error){entry.referenceError=error.code||"image_invalid";}
  finally{entry.referenceLoading=false;if(state.wizard===entry||activeConfiguration(entry.id)){render();if(acquired)requestProposals(entry);}}
}
async function captureReference(entry,record,fromTest=false){
  const wizard=!entry.config,sourceId=wizard?entry.source_id:entry.config.source_id,
    revision=wizard?entry.sourceRevision:entry.config.source_revision;
  if(!sourceId||!Number.isSafeInteger(revision)||entry.referenceLoading||state.mutation||hasDirtyRegions(entry))return;
  const binding={entry,id:sourceId,revision,saved:!wizard};
  const frame=fromTest?currentTestFrame(entry,sourceId):null;
  if(!bindingCurrent(binding)||fromTest&&!frame)return;
  invalidateProposals(entry,{pendingOnly:true});let acquired=false;
  const token={binding};entry.referenceCapture=token;entry.referenceLoading=true;entry.referenceError=null;render();
  try{
    if(!await verifyCameraBinding(binding)||entry.referenceCapture!==token)return;
    const image=frame?frame.image:await imageExchange(sourceUrl(sourceId)+"/capture",{method:"POST",body:"{}",headers:{"Content-Type":"application/json"}});
    if(entry.referenceCapture!==token||!await verifyCameraBinding(binding)||entry.referenceCapture!==token||frame&&cameraState.capture!==frame)return;
    acquired=markReferenceDraft(entry,{...image,cameraOrigin:{id:sourceId,revision}});
  }catch(error){if(entry.referenceCapture===token&&bindingCurrent(binding))entry.referenceError=error.code||"camera_connection";}
  finally{
    if(entry.referenceCapture===token){entry.referenceCapture=null;entry.referenceLoading=false;if(state.wizard===entry||activeConfiguration(record.id)){render();if(acquired)requestProposals(entry);}}
  }
}
function rotateDraft(entry,quarter,fine){
  if(!Number.isInteger(fine)||Math.abs(fine)>45000||!currentImage(entry)||hasDirtyRegions(entry))return false;
  const next={quarter_turns:(quarter+4)%4,fine_millidegrees:fine};
  if(sameOrientation(next,entry.orientation)){
    entry.referenceError=null;
    if(entry.config&&!entry.pendingImage&&sameOrientation(next,entry.config.orientation)){delete entry.dirty.reference;entry.tentative=null;entry.rotationPreviewUnavailable=false;}
    return true;
  }
  const img=currentImage(entry);
  try{
    const nextFrame=orientationFrame(img,next);
    if(entry.config){
      const same=!entry.pendingImage||entry.pendingImage.dataUrl===entry.image?.dataUrl;
      entry.rotationPreviewUnavailable=false;try{entry.tentative=same?reprojectGeometry(entry.config,orientationFrame(img,entry.config.orientation),nextFrame):{geometry:emptyGeometry(),tentative:{}};}catch{entry.tentative={geometry:emptyGeometry(),tentative:{}};entry.rotationPreviewUnavailable=true;}
      if(!entry.pendingImage&&sameOrientation(next,entry.config.orientation)){delete entry.dirty.reference;entry.tentative=null;entry.rotationPreviewUnavailable=false;}else entry.dirty.reference=true;
    }else{
      const anchor=entry.rotationAnchor||{geometry:clone(entry.geometry),frame:currentFrame(entry)};
      const rotated=reprojectGeometry(anchor.geometry,anchor.frame,nextFrame);
      entry.geometry=rotated.geometry;entry.rotationAnchor=anchor;entry.tentative=rotated;
      if(guidedSetup(entry)&&entry.geometry.digits.length){
        assignGuidedPlaces(entry);entry.guidedRotationReview=true;entry.guidedRotationReviewed=false;
      }
    }
    invalidateProposals(entry);entry.digitRoi=null;entry.anchorPreview=null;entry.staticAnchors=entry.config&&!entry.pendingImage&&sameOrientation(next,entry.config.orientation)?clone(entry.config.static_anchors??[]):[];entry.orientation=next;entry.confirmGeometry=false;entry.operation.confirmBaseline=false;entry.pointerReviewed?.clear();entry.referenceError=null;return true;
  }catch{entry.referenceError="rotation_bounds";return false;}
}
function referenceGeometry(entry){
  if(entry.config&&entry.pendingImage&&entry.pendingImage.dataUrl!==entry.image?.dataUrl)return emptyGeometry();
  return entry.tentative?.geometry||entry.geometry;
}
function base64Image(img){return img.dataUrl.slice(img.dataUrl.indexOf(",")+1);}
async function saveReference(record,entry){
  if(!currentImage(entry)||entry.referenceError)return;
  if(entry.dirty.digits||entry.dirty.dials){state.formError="save_regions_first";render();return;}
  const body={step:"reference",orientation:entry.orientation,...(entry.pendingImage?{reference_jpeg_base64:base64Image(entry.pendingImage)}:{})};
  if(!body.reference_jpeg_base64&&sameOrientation(entry.orientation,entry.config.orientation)){showToast(t("Keine Änderungen.","No changes."));return;}
  const saved=await saveCalibrationStep(record,entry,body,body.reference_jpeg_base64?t("Referenzbild gespeichert.","Reference image stored."):t("Drehung gespeichert.","Rotation saved."));if(saved&&body.reference_jpeg_base64)requestProposals(entry);
}
function svgElement(tag,attrs={},...children){
  const node=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [key,value] of Object.entries(attrs))node.setAttribute(key,String(value));
  for(const child of children)node.append(child);
  return node;
}
function canvasGeometry(entry,{kind=null,editable=false,reference=false}={}){
  const image=currentImage(entry),frame=currentFrame(entry);
  if(!image||!frame)return element("div",{className:"image-panel"},paragraph(entry.config?.reference?t("Referenzbild nicht verfügbar.","Reference image unavailable."):t("Kein Referenzbild gespeichert.","No reference image stored."),"muted"));
  const interactive=editable||reference,scope=reference?"reference":kind;
  const viewState=interactive?((entry.previewViews??={})[scope]??={zoom:1,cx:coordinateUnit/2,cy:coordinateUnit/2,mode:""}):{};
  let view=calibrationView(frame,viewState);
  const svg=svgElement("svg",{class:"calibration-canvas",viewBox:[view.x,view.y,view.width,view.height].join(" "),role:editable?"group":"img",
    "aria-label":t("Referenzbild","Reference image"),...(interactive?{tabindex:"0"}:{})});
  svg.append(svgElement("g",{transform:"matrix("+frame.matrix.join(" ")+")"},svgElement("image",{href:image.dataUrl,x:0,y:0,width:image.width,height:image.height,preserveAspectRatio:"none"})));
  const grid=reference&&entry.alignmentGuides!==false?svgElement("g",{class:"alignment-guides","aria-hidden":"true"}):null;
  function paintGuides(){
    if(!grid)return;
    grid.replaceChildren();
    const step=coordinateUnit/8,shift=value=>((value??0)%step+step)%step;
    for(let i=0;i<8;i++){
      const x=(i*step+shift(viewState.guideX))/coordinateUnit*frame.width,y=(i*step+shift(viewState.guideY))/coordinateUnit*frame.height;
      if(x>0)grid.append(svgElement("line",{x1:x,x2:x,y1:0,y2:frame.height}));
      if(y>0)grid.append(svgElement("line",{x1:0,x2:frame.width,y1:y,y2:y}));
    }
  }
  if(grid){paintGuides();svg.append(grid);}
  else if(viewState.mode==="guides")viewState.mode="";
  const proposalsLayer=svgElement("g",{class:"proposal-overlay","aria-hidden":"true"});if(reference||editable)svg.append(proposalsLayer);const layer=svgElement("g",{class:"calibration-overlay"});
  svg.append(layer);
  const px=(p)=>({x:p.x/coordinateUnit*frame.width,y:p.y/coordinateUnit*frame.height});
  function paintProposals(){
    proposalsLayer.replaceChildren();
    for(const r of availableProposals(entry,kind)){
      const top=px(r.rect);
      proposalsLayer.append(svgElement("rect",{x:top.x,y:top.y,width:r.rect.width/coordinateUnit*frame.width,height:r.rect.height/coordinateUnit*frame.height,
        class:"proposal-box","data-proposal-kind":r.kind}));
      if(r.center){const p=px(r.center);proposalsLayer.append(svgElement("circle",{cx:p.x,cy:p.y,r:Math.max(frame.width,frame.height)*.008/view.zoom,class:"proposal-center"}));}
    }
  }
  if(reference||editable){paintProposals();svg.refreshProposals=paintProposals;}
  const selected=()=>entry.selection[kind];
  function paint(override=null){
    layer.replaceChildren();
    const geometry=reference?referenceGeometry(entry):Array.isArray(override)?{...entry.geometry,[kind]:override}:entry.geometry;
    const kinds=kind?[kind]:["digits","dials"];
    for(const k of kinds)for(const original of geometry[k]){
      const r=override?.id===original.id?override:original,rect=r.rect;
      if(![rect.x,rect.y,rect.width,rect.height].every(Number.isFinite)||rect.width<=0||rect.height<=0)continue;
      const top=px(rect),w=rect.width/coordinateUnit*frame.width,h=rect.height/coordinateUnit*frame.height;
      const isSelected=editable&&selected()===r.id;
      const box=svgElement("rect",{x:top.x,y:top.y,width:w,height:h,class:"roi-box"+(isSelected?" selected":""),"data-region-id":r.id,
        ...(editable?{tabindex:"0",role:"button","aria-label":t("Bereich: ","Region overlay: ")+regionLabel(entry,k,r.id),"data-gesture":"move"}:{})});
      layer.append(box);
      if(reference&&entry.tentative?.tentative[r.id]){
        layer.append(svgElement("polygon",{points:entry.tentative.tentative[r.id].map(p=>{const v=px(p);return v.x+","+v.y;}).join(" "),class:"roi-tentative"}));
      }
      if(k==="dials"){
        const c=px(r.center),z=px(r.zero);
        layer.append(svgElement("line",{x1:c.x,y1:c.y,x2:z.x,y2:z.y,class:"dial-zero"}));
        for(const [point,p] of [["center",c],["zero",z]])layer.append(svgElement("circle",{cx:p.x,cy:p.y,r:Math.max(frame.width,frame.height)*.008/view.zoom,class:"dial-point"+(editable&&isSelected?" editable":""),
          ...(editable&&isSelected?{"data-region-id":r.id,"data-gesture":point}:{} )}));
      }
      if(isSelected)layer.append(svgElement("rect",{x:top.x+w-frame.width*.009/view.zoom,y:top.y+h-frame.height*.009/view.zoom,width:frame.width*.018/view.zoom,height:frame.height*.018/view.zoom,class:"roi-resize","data-region-id":r.id,"data-gesture":"resize"}));
    }
  }
  paint();
  let toolbar=null;
  if(interactive){
    let gesture=null;
    // Bounding box excludes CSS border so normalized coordinates correspond to
    // the SVG viewport, not outer CSS box; the viewBox still includes padding.
    const clientPoint=(event,clampOutside=false,box=view)=>{
      const outer=svg.getBoundingClientRect(),css=getComputedStyle(svg);
      const l=parseFloat(css.borderLeftWidth)||0,r=parseFloat(css.borderRightWidth)||0;
      const t=parseFloat(css.borderTopWidth)||0,b=parseFloat(css.borderBottomWidth)||0;
      return pointFromClient({x:event.clientX,y:event.clientY},{left:outer.left+l,top:outer.top+t,width:outer.width-l-r,height:outer.height-t-b},frame,{clampOutside,view:box});
    };
    const zoomLabel=element("output",{className:"calibration-zoom-value","aria-live":"polite"},"100%");
    const zoomIn=button("+",()=>setZoom(Math.min(8,view.zoom*2)),{"aria-label":t("Bild vergr\u00f6\u00dfern","Zoom in"),title:t("Bild vergr\u00f6\u00dfern","Zoom in")});
    const zoomOut=button("\u2212",()=>setZoom(Math.max(1,view.zoom/2)),{"aria-label":t("Bild verkleinern","Zoom out"),title:t("Bild verkleinern","Zoom out")});
    const reset=button(t("Ganzes Bild","Fit image"),()=>{viewState.mode="";updateView({zoom:1,cx:coordinateUnit/2,cy:coordinateUnit/2});});
    const pan=button(t("Bild verschieben","Pan image"),()=>toggleMode("pan"),{"aria-pressed":"false"});
    const moveAll=editable&&kind==="digits"?button(t("Ziffernraster verschieben","Move digit grid"),()=>toggleMode("group"),{"aria-pressed":"false"}):null;
    const moveGuides=grid?button(t("Hilfsraster verschieben","Move alignment guides"),()=>toggleMode("guides"),{"aria-pressed":"false"}):null;
    const resetGuides=grid?button(t("Hilfsraster zur\u00fccksetzen","Reset alignment guides"),()=>{viewState.guideX=0;viewState.guideY=0;paintGuides();}):null;
    const hint=paragraph("", "muted small calibration-mode-hint");
    function updateControls(){
      zoomLabel.textContent=Math.round(view.zoom*100)+"%";
      zoomIn.disabled=state.mutation||view.zoom>=8;zoomOut.disabled=state.mutation||view.zoom<=1;
      reset.disabled=state.mutation||view.zoom===1&&viewState.mode!=="pan";
      pan.disabled=state.mutation||view.zoom===1;
      if(view.zoom===1&&viewState.mode==="pan")viewState.mode="";
      if(moveAll)moveAll.disabled=state.mutation||!entry.geometry.digits.length;
      if(moveGuides)moveGuides.disabled=state.mutation;if(resetGuides)resetGuides.disabled=state.mutation;
      for(const [control,mode] of [[pan,"pan"],[moveAll,"group"],[moveGuides,"guides"]])control?.setAttribute("aria-pressed",String(viewState.mode===mode));
      svg.setAttribute("data-view-mode",viewState.mode||"edit");
      hint.textContent=viewState.mode==="pan"?t("Bild ziehen oder Pfeiltasten verwenden. Markierungen bleiben unver\u00e4ndert.","Drag the image or use arrow keys. Regions stay unchanged."):
        viewState.mode==="group"?t("Ziehen oder Pfeiltasten: alle Ziffernbereiche gemeinsam verschieben.","Drag or use arrow keys to move all digit regions together."):
        viewState.mode==="guides"?t("Ziehen oder Pfeiltasten: nur das Hilfsraster verschieben.","Drag or use arrow keys to move the alignment guides only."):"";
      hint.hidden=!hint.textContent;
    }
    function updateView(next){
      view=calibrationView(frame,{...viewState,...next});Object.assign(viewState,{zoom:view.zoom,cx:view.cx,cy:view.cy});
      svg.setAttribute("viewBox",[view.x,view.y,view.width,view.height].join(" "));paintProposals();paint();updateControls();
    }
    function setZoom(z){
      const active=editable&&entry.geometry[kind].find(r=>r.id===selected());
      const rect=active?.rect,firstZoom=view.zoom===1&&z>1&&rect&&[rect.x,rect.y,rect.width,rect.height].every(Number.isFinite);
      updateView({zoom:z,...(firstZoom?{cx:rect.x+rect.width/2,cy:rect.y+rect.height/2}:{})});
    }
    function toggleMode(mode){
      viewState.mode=viewState.mode===mode?"":mode;
      if(viewState.mode&&editable)entry.drawRegion=null;
      updateControls();
      // The manual-mark control can be activated again independently.
      if(editable){render();document.querySelector(".calibration-canvas[data-view-mode]")?.focus();}else svg.focus();
    }
    toolbar=element("div",{className:"calibration-viewport-tools"},
      element("div",{className:"calibration-viewport-actions","aria-label":t("Bildansicht","Image viewport"),role:"group"},zoomOut,zoomLabel,zoomIn,reset,pan,moveAll,moveGuides,resetGuides),hint);
    updateControls();
    const startGesture=(event,details)=>{gesture={id:event.pointerId,...details};svg.setPointerCapture(event.pointerId);event.preventDefault();};
    const createPreview=(g,point)=>{
      if(g.template){const rect=templateDigitRect(g.template,point.x);return rect?{rect,exponent:nextRegionExponent(entry,kind)}:null;}
      return {rect:{x:Math.min(g.start.x,point.x),y:Math.min(g.start.y,point.y),width:Math.abs(point.x-g.start.x),height:Math.abs(point.y-g.start.y)},exponent:nextRegionExponent(entry,kind)};
    };
    const paintCreation=preview=>{
      paint();if(!preview)return;const rect=preview.rect,top=px(rect);
      layer.append(svgElement("rect",{x:top.x,y:top.y,width:rect.width/coordinateUnit*frame.width,height:rect.height/coordinateUnit*frame.height,class:"roi-box selected"}));
    };
    svg.addEventListener("pointerdown",event=>{
      if(!event.isPrimary||event.button!==0||state.mutation||gesture)return;
      const target=event.target.closest("[data-region-id]"),start=clientPoint(event);
      if(!start)return;
      if(viewState.mode==="pan"&&view.zoom>1){startGesture(event,{start,mode:"pan",view:{...view}});return;}
      if(viewState.mode==="guides"&&grid){startGesture(event,{start,mode:"guides",guideX:viewState.guideX??0,guideY:viewState.guideY??0});return;}
      if(!editable)return;
      if(viewState.mode==="group"&&kind==="digits"&&entry.geometry.digits.length){startGesture(event,{start,mode:"group",regions:clone(entry.geometry.digits),preview:null});return;}
      const region=entry.geometry[kind].find(r=>r.id===target?.getAttribute("data-region-id"));
      if(!region&&entry.drawRegion===kind&&entry.geometry[kind].length<guidedRegionLimit(entry,kind)){
        const template=kind==="digits"&&entry.equalDigitDraft!==false?entry.geometry.digits[0]:null;
        startGesture(event,{start,mode:"create",preview:null,template});
        if(template){gesture.preview=createPreview(gesture,start);paintCreation(gesture.preview);}return;
      }
      if(!region)return;
      entry.selection[kind]=region.id;startGesture(event,{start,region:clone(region),mode:target.getAttribute("data-gesture"),preview:null});paint();
    });
    svg.addEventListener("pointermove",event=>{
      if(!gesture||gesture.id!==event.pointerId)return;
      const g=gesture,point=clientPoint(event,true,g.mode==="pan"?g.view:view);if(!point)return;
      try{
        if(g.mode==="pan"){
          updateView({cx:g.view.cx-(point.x-g.start.x),cy:g.view.cy-(point.y-g.start.y)});return;
        }
        if(g.mode==="guides"){
          viewState.guideX=g.guideX+point.x-g.start.x;viewState.guideY=g.guideY+point.y-g.start.y;paintGuides();return;
        }
        if(g.mode==="group"){
          const moved=moveRegionGroup(g.regions,point.x-g.start.x,point.y-g.start.y,frame);
          if(moved){g.preview=moved;paint(moved);}return;
        }
        if(g.mode==="create"){g.preview=createPreview(g,point);paintCreation(g.preview);return;}
        g.preview=g.mode==="resize"?resizeRegion(g.region,point,Math.ceil(Math.max(coordinateUnit/frame.width,coordinateUnit/frame.height))):
          g.mode==="center"||g.mode==="zero"?setDialPoint(g.region,g.mode,point):moveRegion(g.region,point.x-g.start.x,point.y-g.start.y);
        paint(g.preview);
      }catch{/* Leave the last valid preview. */}
    });
    const finish=(event,commit)=>{
      if(!gesture||gesture.id!==event.pointerId)return;
      const g=gesture,{preview,mode}=g;gesture=null;
      if(svg.hasPointerCapture(event.pointerId))svg.releasePointerCapture(event.pointerId);
      if(mode==="pan"){if(!commit)updateView(g.view);return;}
      if(mode==="guides"){if(!commit){viewState.guideX=g.guideX;viewState.guideY=g.guideY;paintGuides();}return;}
      if(commit&&preview){
        if(mode==="create"){
          if(regionRectValid(preview.rect,frame)&&regionInsideSource(preview,frame)){
            const rect=preview.rect,center={x:rect.x+Math.floor(rect.width/2),y:rect.y+Math.floor(rect.height/2)};
            const newBox={...preview,id:idForRegion(),...(kind==="dials"?{center,zero:{x:center.x,y:rect.y},direction:guidedSetup(entry)?"":"cw"}:{})};
            entry.geometry=appendRegion(entry.geometry,kind,newBox);entry.selection[kind]=newBox.id;geometryChanged(entry,kind);state.formError=null;
          }else state.formError="calibration_invalid";
        }else if(mode==="group"){
          if(preview.some((r,i)=>r.rect.x!==g.regions[i].rect.x||r.rect.y!==g.regions[i].rect.y)){
            entry.geometry={...entry.geometry,[kind]:preview};geometryChanged(entry,kind);
          }
        }else{entry.geometry=replaceRegion(entry.geometry,kind,preview);geometryChanged(entry,kind);}
      }
      render();
    };
    svg.addEventListener("pointerup",event=>finish(event,true));svg.addEventListener("pointercancel",event=>finish(event,false));
    svg.addEventListener("lostpointercapture",event=>finish(event,false));
    svg.addEventListener("keydown",event=>{
      if(state.mutation||gesture)return;
      const id=event.target.getAttribute("data-region-id");
      if(editable&&id&&(event.key==="Enter"||event.key===" ")){event.preventDefault();entry.selection[kind]=id;render();return;}
      const arrows={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]},direction=arrows[event.key];
      if(!direction||!viewState.mode)return;
      event.preventDefault();
      const [x,y]=direction;
      if(viewState.mode==="pan"){updateView({cx:view.cx+x*coordinateUnit/view.zoom/8,cy:view.cy+y*coordinateUnit/view.zoom/8});return;}
      const scale=event.shiftKey?10:1,dx=x*Math.ceil(coordinateUnit/frame.width)*scale,dy=y*Math.ceil(coordinateUnit/frame.height)*scale;
      if(viewState.mode==="guides"){viewState.guideX=(viewState.guideX??0)+dx;viewState.guideY=(viewState.guideY??0)+dy;paintGuides();return;}
      if(viewState.mode==="group"&&kind==="digits"){
        const moved=moveRegionGroup(entry.geometry.digits,dx,dy,frame);
        if(moved&&moved.some((r,i)=>r.rect.x!==entry.geometry.digits[i].rect.x||r.rect.y!==entry.geometry.digits[i].rect.y)){
          entry.geometry={...entry.geometry,digits:moved};geometryChanged(entry,kind);render();document.querySelector(".calibration-canvas[data-view-mode=group]")?.focus();
        }
      }
    });
    if(editable)svg.refreshGeometry=()=>paint();
  }
  return element("div",{className:"calibration-visual"},toolbar,svg,
    paragraph(frame.width+" \u00d7 "+frame.height+" px \u00b7 "+t("Keine Messung","Not a reading"),"muted small"));
}
function referenceView(record,entry){
  const wizard=state.page==="wizard",img=currentImage(entry),sourceId=wizard?entry.source_id:entry.config.source_id,blocked=hasDirtyRegions(entry);
  const refresh=()=>{
    const old=document.querySelector("[data-calibration-preview]");if(old)old.replaceChildren(canvasGeometry(entry,{reference:true}));
    const status=document.querySelector("#rotation-warning");if(status)status.textContent=entry.referenceError?calibrationErrorMessage(entry.referenceError):entry.rotationPreviewUnavailable?t("Vorschau nicht möglich. Beim Speichern werden die Originalbereiche serverseitig geprüft.","Preview unavailable. Saving validates the original regions on the server."):t("Geometrie nach Drehung erneut prüfen.","Review geometry again after rotation.");
    const save=document.querySelector("#save-reference");if(save)save.disabled=state.mutation||blocked||!!entry.referenceError||(!entry.pendingImage&&sameOrientation(entry.orientation,entry.config.orientation));
    const fine=document.querySelector("#fine-angle");if(fine)fine.setAttribute("aria-invalid",String(!!entry.referenceError));
    document.querySelectorAll("[data-fine-delta]").forEach(b=>{const delta=Number(b.dataset.fineDelta);b.disabled=!img||state.mutation||entry.referenceLoading||blocked||(delta<0?entry.orientation.fine_millidegrees<=-45000:entry.orientation.fine_millidegrees>=45000);});
    refreshProposalViews(entry);
  };
  return element("div",{className:"source-workspace reference-workspace"+(guidedSetup(entry)?" guided-reference":"")},
    element("div",{className:"reference-proposals"},element("h2",{},t("Referenz & Ausrichtung","Reference & alignment")),proposalControls(entry)),
    element("div",{"data-calibration-preview":""},canvasGeometry(entry,{reference:true})),
    element("div",{className:"source-main"},
      blocked?paragraph(t("Speichere oder verwirf zuerst die ungespeicherten Ziffern- oder Zeigerbereiche.","Save or discard unsaved digit or dial regions first."),"notice"):null,paragraph(t("Das unveränderte JPEG bleibt erhalten. Gedrehte Vorschau ist vorläufig; gespeicherte Originalbereiche werden neu berechnet und müssen erneut geprüft und bestätigt werden.","The original JPEG is retained. The rotated preview is tentative; saved original regions are recalculated and must be reviewed and confirmed again."),"muted small"),
      element("div",{className:"reference-sources"},button(t("Kamerabild als Referenz laden","Capture reference image"),()=>captureReference(entry,record),{disabled:!sourceId||state.mutation||entry.referenceLoading||blocked||!!entry.assignmentEdited||!!entry.sourceReviewRequired}),
        element("span",{className:"reference-or"},t("oder","or")),element("div",{className:"field"},element("label",{for:"reference-file"},t("JPEG-Referenz hochladen","Upload JPEG reference")),
        element("input",{id:"reference-file",type:"file",accept:"image/jpeg,.jpg,.jpeg",disabled:state.mutation||entry.referenceLoading||blocked,onChange:e=>localReference(entry,e.target.files?.[0])}))),
      entry.pendingImage?.name?paragraph(t("Ausgewählt: ","Selected: ")+entry.pendingImage.name,"muted small"):null,entry.config?.reference&&entry.pendingImage&&entry.pendingImage.dataUrl!==entry.image?.dataUrl?paragraph(t("Beim Speichern einer anderen Referenz werden die bisherigen Bereiche entfernt.","Storing a different reference removes the previous regions."),"notice"):null,
      paragraph(t("Maximal 5 MiB, 4096 Pixel je Seite und 4 Megapixel.","Maximum 5 MiB, 4096 pixels per side and 4 megapixels."),"muted small"),
      wizard&&currentTestFrame(entry,sourceId)?button(t("Kamera-Testbild verwenden","Use camera test image"),()=>captureReference(entry,record,true),{disabled:entry.referenceLoading||state.mutation}):null,
      element("div",{className:"rotation-controls"},element("h3",{},t("Drehung","Rotation")),
      element("div",{className:"source-actions"},
        button("↶ 90°",()=>{rotateDraft(entry,entry.orientation.quarter_turns-1,entry.orientation.fine_millidegrees);render();},{"aria-label":t("90 Grad gegen den Uhrzeigersinn","Rotate 90 degrees counterclockwise"),disabled:!img||state.mutation||entry.referenceLoading||blocked}),
        button("↷ 90°",()=>{rotateDraft(entry,entry.orientation.quarter_turns+1,entry.orientation.fine_millidegrees);render();},{"aria-label":t("90 Grad im Uhrzeigersinn","Rotate 90 degrees clockwise"),disabled:!img||state.mutation||entry.referenceLoading||blocked}),
        button(t("Drehung zurücksetzen","Reset rotation"),()=>{rotateDraft(entry,0,0);render();},{disabled:!img||state.mutation||entry.referenceLoading||blocked})),
      element("div",{className:"source-actions"},[-5,-1,1,5].map(delta=>button((delta>0?"+":"\u2212")+Math.abs(delta)+"\u00b0",()=>{
        rotateDraft(entry,entry.orientation.quarter_turns,Math.max(-45000,Math.min(45000,entry.orientation.fine_millidegrees+delta*1000)));render();
      },{"data-fine-delta":String(delta),"aria-label":delta>0?t(delta+" Grad im Uhrzeigersinn","Rotate "+delta+" degrees clockwise"):t(Math.abs(delta)+" Grad gegen den Uhrzeigersinn","Rotate "+Math.abs(delta)+" degrees counterclockwise"),disabled:!img||state.mutation||entry.referenceLoading||blocked||(delta<0?entry.orientation.fine_millidegrees<=-45000:entry.orientation.fine_millidegrees>=45000)}))),
      checkbox(t("Ausrichtungshilfen anzeigen","Show alignment guides"),"alignment-guides",entry.alignmentGuides!==false,v=>{entry.alignmentGuides=v;refresh();},!img),
      element("div",{className:"field"},element("label",{for:"fine-angle"},t("Feinwinkel (°)","Fine angle (°)")),
        element("input",{id:"fine-angle",type:"number",min:"-45",max:"45",step:"0.001",value:entry.orientation.fine_millidegrees/1000,disabled:!img||state.mutation||entry.referenceLoading||blocked,
          onInput:event=>{const el=event.target;if(el.value!==""&&el.validity.valid){rotateDraft(entry,entry.orientation.quarter_turns,Math.round(Number(el.value)*1000));}else entry.referenceError="fine_angle";refresh();}}))),
      paragraph(entry.referenceError?calibrationErrorMessage(entry.referenceError):entry.referenceLoading?t("Bild wird geladen…","Loading image…"):entry.rotationPreviewUnavailable?t("Vorschau nicht möglich. Beim Speichern werden die Originalbereiche serverseitig geprüft.","Preview unavailable. Saving validates the original regions on the server."):t("Geometrie nach Drehung erneut prüfen.","Review geometry again after rotation."),"muted small"),
      element("p",{id:"rotation-warning",className:"source-error","aria-live":"polite"}),
      wizard?null:element("div",{className:"source-actions"},
        button(entry.pendingImage?t("Referenz speichern","Store reference"):t("Drehung speichern","Save rotation"),()=>saveReference(record,entry),{id:"save-reference",className:"primary",disabled:!img||state.mutation||entry.referenceLoading||blocked||!!entry.referenceError||(!entry.pendingImage&&sameOrientation(entry.orientation,entry.config.orientation))||state.uncertainSaves.has(record.id)}),
        button(t("Änderungen verwerfen","Discard reference changes"),()=>discardReferenceDraft(entry),{disabled:state.mutation||entry.referenceLoading||!entry.dirty.reference}),button(t("Neu laden","Reload reference"),()=>loadCalibration(record),{disabled:state.mutation||entry.referenceLoading||blocked}))));
}
function idForRegion(){
  if(crypto.randomUUID)return crypto.randomUUID();
  const bytes=crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes,b=>b.toString(16).padStart(2,"0")).join("");
}
function regionLabel(entry,kind,id){
  const index=entry.geometry[kind].findIndex(r=>r.id===id)+1;
  return (kind==="digits"?t("Ziffer","Digit"):t("Zeiger","Dial"))+" "+index;
}
function nextRegionExponent(entry,kind){
  const list=entry.geometry[kind];
  const previous=kind==="digits"?(list.at(-1)?.exponent??1):(list.at(-1)?.exponent??entry.geometry.digits.at(-1)?.exponent??0);
  return Math.max(-6,previous-1);
}
function newRegion(entry,kind){
  const frame=currentFrame(entry);if(!frame||entry.geometry[kind].length>=guidedRegionLimit(entry,kind))return;
  const list=entry.geometry[kind],index=list.length;
  const w=Math.min(coordinateUnit,Math.max(Math.ceil(coordinateUnit/frame.width),kind==="digits"?130000:200000));
  const h=Math.min(coordinateUnit,Math.max(Math.ceil(coordinateUnit/frame.height),kind==="digits"?220000:300000));
  const x=Math.min(coordinateUnit-w,100000+index*(w+15000)),y=Math.min(coordinateUnit-h,kind==="digits"?200000:550000);
  const first=kind==="digits"&&entry.equalDigitDraft!==false?list[0]:null,last=list.at(-1);
  const template=first&&templateDigitRect(first,last.rect.x+last.rect.width+Math.round(first.rect.width*.15)+first.rect.width/2);
  const region={id:idForRegion(),rect:template||{x,y,width:w,height:h},exponent:nextRegionExponent(entry,kind),
    ...(kind==="dials"?{center:{x:x+Math.floor(w/2),y:y+Math.floor(h/2)},zero:{x:x+Math.floor(w/2),y},direction:guidedSetup(entry)?"":"cw"}:{})};
  try{entry.geometry=appendRegion(entry.geometry,kind,region);entry.selection[kind]=region.id;geometryChanged(entry,kind);render();}catch{state.formError="calibration_invalid";render();}
}
function placeLabel(exponent){
  if(!Number.isInteger(exponent)||exponent<-6||exponent>12)return "–";
  const n=exponent>=0?10**exponent:10**(exponent+3);
  return new Intl.NumberFormat(language==="de"?"de-AT":"en-US",{maximumFractionDigits:3}).format(n)+(exponent>=0?" m³":" L");
}
function guidedPreview(entry,baseline=null){
  const count=guidedCount(entry)+entry.geometry.dials.length,values=baseline===null?null:baseline.split(".");
  const display=values?(entry.wholePlaces?values[0].padStart(entry.wholePlaces,"0"):"")+(values[1]??"").padEnd(count-entry.wholePlaces,"0"):null;
  const slots=[];for(let i=0;i<count;i++){
    if(i===entry.wholePlaces)slots.push(element("span",{className:"reading-separator"},language==="de"?",":"."));
    const marked=i<guidedCount(entry)?i<entry.geometry.digits.length:entry.pointerReviewed.has(entry.geometry.dials[i-guidedCount(entry)]?.id);
    slots.push(element("span",{className:"reading-slot"+(marked?" marked":""),title:placeLabel(entry.wholePlaces-1-i)},display?.[i]??"–"));
  }
  return element("div",{className:"reading-preview","aria-label":t("Anzeigevorschau","Display preview")},slots,element("span",{className:"small muted"},"m³"));
}
function guidedLayoutPanel(entry,kind){
  const change=(key,n)=>{
    entry[key]=n;assignGuidedPlaces(entry);entry.pointerReviewed.clear();if(entry.guidedRotationReview)entry.guidedRotationReviewed=false;entry.confirmGeometry=false;entry.operation.confirmBaseline=false;state.formError=null;render();
  };
  const countPicker=(key,label,max)=>element("div",{className:"field"},element("label",{for:"place-"+key},label),element("select",{id:"place-"+key,value:String(entry[key]),onChange:e=>change(key,Number(e.target.value)),disabled:state.mutation},
    Array.from({length:max+1},(_,n)=>element("option",{value:String(n),selected:n===entry[key]},String(n)))));
  const marked=entry.geometry.digits.length,expected=guidedCount(entry);
  return element("section",{className:"guided-layout"},element("h2",{},kind==="digits"?t("So ist die Anzeige aufgebaut","Display layout"):t("Zusätzliche Stellen","Additional places")),
    kind==="digits"?element("div",{className:"calibration-fields"},countPicker("wholePlaces",t("Ziffern vor dem Komma","Digits before decimal"),12),countPicker("fractionPlaces",t("Ziffern nach dem Komma","Digits after decimal"),6)):paragraph(t("Zeiger fügen weitere Stellen hinzu. Ohne Zeiger kannst du diesen Schritt überspringen.","Pointers add finer places. You can skip this step if there are none."),"muted small"),
    guidedPreview(entry),paragraph(kind==="digits"?t(marked+" von "+expected+" Ziffern markiert",marked+" of "+expected+" digits marked"):t(entry.geometry.dials.length+" Zeiger markiert",entry.geometry.dials.length+" pointers marked"),"small muted"),
    kind==="digits"&&marked<expected?paragraph(t("Als Nächstes: Ziffer "+(marked+1)+" von links ("+placeLabel(entry.wholePlaces-1-marked)+").","Next: digit "+(marked+1)+" from the left ("+placeLabel(entry.wholePlaces-1-marked)+")."),"notice"):null,
    kind==="digits"&&entry.guidedRotationReview?element("div",{className:"notice"},paragraph(t("Drehung ge\u00e4ndert. Pr\u00fcfe die Reihenfolge der Ziffern von links nach rechts.","Rotation changed. Check the digit order from left to right.")),
      checkbox(t("Ich habe die Ziffernreihenfolge nach der Drehung ge\u00fcft.","I checked the digit order after rotation"),"guided-rotation-review",entry.guidedRotationReviewed,v=>{entry.guidedRotationReviewed=v;entry.confirmGeometry=false;entry.operation.confirmBaseline=false;},marked!==expected||!guidedHorizontalOrder(entry))):null,
    kind==="digits"&&marked>expected?paragraph(t("Entferne überzählige Markierungen oder korrigiere die Anzahl der Stellen.","Remove extra regions or correct the number of places."),"notice error"):null);
}
function regionEditor(entry,kind){
  const frame=currentFrame(entry),list=entry.geometry[kind],guided=guidedSetup(entry);
  if(!frame||(!state.wizard&&(entry.dirty.reference||entry.referenceLoading)))return element("div",{},paragraph(t("Zuerst Referenz und Drehung speichern.","Store the reference and rotation first."),"notice"));
  if(!list.some(r=>r.id===entry.selection[kind]))entry.selection[kind]=list[0]?.id;
  const selected=()=>entry.geometry[kind].find(r=>r.id===entry.selection[kind]);
  const regionButtons=()=>entry.geometry[kind].map(r=>button(regionLabel(entry,kind,r.id)+(guided?" · "+placeLabel(r.exponent):""),()=>{entry.selection[kind]=r.id;render();},{className:"region-item","aria-pressed":String(entry.selection[kind]===r.id),disabled:state.mutation}));
  function edit(value){
    const r=selected();if(!r)return;
    entry.geometry=replaceRegion(entry.geometry,kind,value(r));geometryChanged(entry,kind);
    document.querySelector(".calibration-canvas:not(.roi-selection-canvas)")?.refreshGeometry?.();
    if(guided){
      document.querySelector(".region-list")?.replaceChildren(...regionButtons());
      const place=document.querySelector("#guided-place-value");if(place)place.textContent=(kind==="dials"?t("Wert je Teilstrich: ","Value per division: "):t("Wert je Stelle: ","Value per place: "))+placeLabel(selected()?.exponent);
    }
    if(guided&&kind==="digits"){const check=document.querySelector("#guided-rotation-review");if(check){check.checked=false;check.disabled=state.mutation||entry.geometry.digits.length!==guidedCount(entry)||!guidedHorizontalOrder(entry);}}
    if(guided&&kind==="dials"){const check=document.querySelector("#pointer-reviewed");if(check){check.checked=false;check.disabled=state.mutation||!dialCalibrationValid(selected(),frame);}}
  }
  const exact=(label,id,value,callback,percent=false)=>field(label,id,!Number.isFinite(value)?"":percent?String(Number((value/10000).toFixed(4))):String(value),raw=>{
    const normalized=raw.trim().replace(",",".");
    const pattern=percent?/^-?\d+(?:\.\d{1,4})?$/:/^-?\d+$/;
    let n=NaN;
    if(pattern.test(normalized)){
      if(percent){const sign=normalized.startsWith("-")?-1:1;const [whole,fraction=""]=normalized.replace(/^-/,"").split(".");n=sign*(Number(whole)*10000+Number(fraction.padEnd(4,"0")));}
      else n=Number(normalized);
    }
    callback(Number.isSafeInteger(n)?n:NaN);
  },{type:"text",inputmode:"decimal",autocomplete:"off"});
  const rectField=(name,key,r)=>exact(name,"region-"+key,r.rect[key],n=>edit(old=>({...old,rect:{...old.rect,[key]:n}})),true);
  const pointField=(name,key,axis,r)=>exact(name,"region-"+key+"-"+axis,r[key][axis],n=>edit(old=>({...old,[key]:{...old[key],[axis]:n}})),true);
  const r=selected();
  return element("div",{className:"region-editor-flow"},proposalControls(entry,kind),element("div",{className:"source-workspace region-workspace"},
    element("div",{},element("h2",{},kind==="digits"?t("Ziffernwerk","Roller digits"):t("Analoge Zeiger","Analog dials")),
      paragraph(guided?t("Vorschläge prüfen oder Manuell markieren wählen und einen Rahmen um jede Stelle ziehen. Rahmen lassen sich verschieben und vergrößern.","Review suggestions or choose Mark manually and drag a box around each place. Boxes can be moved and resized."):t("Manuell markieren w\u00e4hlen, um einen Bereich hinzuzuf\u00fcgen. Rahmen ziehen, an der Ecke skalieren oder Position exakt einstellen.","Choose Mark manually to add a region. Drag boxes, resize their corners or use the exact position fields."),"muted small"),
      canvasGeometry(entry,{kind,editable:true}),
      element("div",{className:"calibration-editor-tools"},button(t("Manuell markieren","Mark manually"),()=>{
        entry.drawRegion=entry.drawRegion===kind?null:kind;
        if(entry.previewViews?.[kind])entry.previewViews[kind].mode="";
        render();
      },{className:entry.drawRegion===kind?"primary":"","aria-pressed":String(entry.drawRegion===kind),disabled:state.mutation||list.length>=guidedRegionLimit(entry,kind)}),
      kind==="digits"&&list.length?checkbox(t("Gr\u00f6\u00dfe und H\u00f6he der ersten Ziffer verwenden","Match the first digit size and height"),"equal-digit-template",entry.equalDigitDraft!==false,v=>{entry.equalDigitDraft=v;render();}):null),
      entry.drawRegion===kind?paragraph(kind==="digits"&&list.length&&entry.equalDigitDraft!==false?
        t("Klicke auf die Mitte der n\u00e4chsten Ziffer. Breite und H\u00f6he sind bereits voreingestellt; danach kann jeder Rahmen einzeln angepasst werden.","Click the center of the next digit. Its width and height are preset; you can then edit each box independently."):
        t("Ziehe einen neuen Rahmen im Bild auf.","Drag a new box on the image."),"muted small"):null,
      button(kind==="digits"?t("Ziffer hinzufügen","Add digit"):t("Zeiger hinzufügen","Add dial"),()=>newRegion(entry,kind),{disabled:state.mutation||list.length>=guidedRegionLimit(entry,kind)})),
    element("div",{className:"source-main"},guided?guidedLayoutPanel(entry,kind):null,element("h2",{},guided?t("Markierte Stellen","Marked places"):t("Bereiche","Regions")),
      element("div",{className:"region-list"},regionButtons()),
      r?element("div",{},
        element("div",{className:"source-actions"},
          guided&&kind==="digits"?null:button(t("Nach oben","Move up"),()=>{entry.geometry=reorderRegion(entry.geometry,kind,r.id,-1);geometryChanged(entry,kind);render();},{disabled:state.mutation||list[0].id===r.id}),
          guided&&kind==="digits"?null:button(t("Nach unten","Move down"),()=>{entry.geometry=reorderRegion(entry.geometry,kind,r.id,1);geometryChanged(entry,kind);render();},{disabled:state.mutation||list.at(-1).id===r.id}),
          button(t("Bereich entfernen","Remove region"),()=>{entry.geometry=removeRegion(entry.geometry,kind,r.id);geometryChanged(entry,kind);render();},{disabled:state.mutation,className:"danger"})),
        guided?element("details",{},element("summary",{},t("Position exakt korrigieren","Fine-tune position")),element("div",{className:"calibration-fields"},rectField("X (%)","x",r),rectField("Y (%)","y",r),rectField(t("Breite (%)","Width (%)"),"width",r),rectField(t("Höhe (%)","Height (%)"),"height",r))):
          element("div",{className:"calibration-fields"},rectField("X (%)","x",r),rectField("Y (%)","y",r),rectField(t("Breite (%)","Width (%)"),"width",r),rectField(t("Höhe (%)","Height (%)"),"height",r)),
        guided?element("p",{id:"guided-place-value",className:"muted small"},(kind==="dials"?t("Wert je Teilstrich: ","Value per division: "):t("Wert je Stelle: ","Value per place: "))+placeLabel(r.exponent)):exact(t("Dezimalexponent","Decimal exponent"),"region-exponent",r.exponent,n=>edit(old=>({...old,exponent:n}))),
        entry.adoptedSuggestionIds?.has(r.id)?paragraph(t("Übernommener Vorschlag: Stelle, Mittelpunkt, Nullpunkt und Drehrichtung bei Bedarf prüfen. Keine numerischen Werte wurden erkannt.","Adopted suggestion: review the place and, for dials, center, zero marker and direction. No numeric values were recognized."),"notice"):null,guided?null:paragraph(t("Wert pro Ziffer: 10 hoch Exponent m³ (z. B. −1 = 0,1 m³).","Value per digit: 10 to the exponent m³ (e.g. −1 = 0.1 m³)."),"muted small"),
        kind==="dials"?element("div",{},element("h3",{},t("Zeiger-Kalibrierung","Dial calibration")),
          guided?paragraph(t("Ziehe die weißen Punkte im Bild auf die Mitte und die Nullstellung des Zeigers.","Drag the white points onto the pointer center and zero position in the image."),"muted small"):null,
          element("div",{className:"calibration-fields"},pointField(t("Mitte X (%)","Center X (%)"),"center","x",r),pointField(t("Mitte Y (%)","Center Y (%)"),"center","y",r),
            pointField(t("Nullpunkt X (%)","Zero X (%)"),"zero","x",r),pointField(t("Nullpunkt Y (%)","Zero Y (%)"),"zero","y",r)),
          element("div",{className:"field"},element("label",{for:"dial-direction"},t("Drehrichtung","Direction")),
            element("select",{id:"dial-direction",onChange:e=>edit(old=>({...old,direction:e.target.value})),disabled:state.mutation},
              element("option",{value:"",selected:!r.direction},t("Drehrichtung wählen","Choose direction")),element("option",{value:"cw",selected:r.direction==="cw"},t("Im Uhrzeigersinn","Clockwise")),
              element("option",{value:"ccw",selected:r.direction==="ccw"},t("Gegen Uhrzeigersinn","Counterclockwise")))),
          guided?checkbox(t("Mitte, Nullstellung und Drehrichtung geprüft","Center, zero position and direction checked"),"pointer-reviewed",entry.pointerReviewed.has(r.id),value=>{if(value)entry.pointerReviewed.add(r.id);else entry.pointerReviewed.delete(r.id);entry.confirmGeometry=false;entry.operation.confirmBaseline=false;},!dialCalibrationValid(r,frame)):null):null):
        paragraph(t("Noch kein Bereich.","No regions yet."),"muted"))));
}
function calibrationErrorMessage(code){
  const messages={
    guided_count:t("Markiere genau die angegebene Anzahl an Ziffern.","Mark exactly the selected number of digits."),
    guided_order:t("Die Ziffern m\u00fcssen in einer waagerechten Reihe ohne horizontale \u00dcberlappung liegen. Richte das Bild aus oder korrigiere die Rahmen.","Digits must form a single horizontal row without horizontal overlap. Align the image or adjust the boxes."),
    guided_rotation_review:t("Pr\u00fcfe die Ziffernreihenfolge nach der Drehung.","Review the digit order after rotating the image."),
    guided_pointer:t("Prüfe Mitte, Nullstellung und Drehrichtung jedes Zeigers.","Check the center, zero position and direction of every pointer."),
    geometry_padding:t("Bereiche im leeren Rotationsrand verschieben. Alle Bereiche müssen vollständig im Originalbild liegen.","Move regions out of blank rotation padding. Every region must lie inside the original image."),source_conflict:t("Die gewählte Kamera hat sich geändert. Prüfe sie erneut, bevor du fortfährst.","The selected camera changed. Review it again before continuing."),
    calibration_load:t("Konfiguration konnte nicht geladen werden.","Unable to load configuration."),
    calibration_invalid:t("Ungültige Kalibrierung. Prüfe Bereiche, Reihenfolge und Werte.","Invalid calibration. Check regions, order and values."),
    reference_required:t("Wähle ein gültiges Referenzbild.","Choose a valid reference image."),
    rotation_bounds:t("Drehung würde einen Bereich abschneiden. Passe die Bereiche zuerst an.","Rotation would clip a region. Adjust the regions first."),
    save_regions_first:t("Speichere zuerst die Änderungen der Bereiche.","Save region changes first."),
    geometry_review:t("Prüfe alle Bereiche und bestätige die Geometrie ausdrücklich.","Review all regions and explicitly confirm geometry."),
    baseline_geometry_incomplete:t("Der Ausgangswert ist erst nach vollständiger Geometrie erneut bestätigbar.","The baseline requires complete geometry before confirmation."),baseline_source_changed:t("Die Bildquelle hat sich geändert. Bestätige den Ausgangswert erneut.","The image source changed. Confirm the baseline again."),baseline_missing:t("Ein bestätigter Ausgangswert ist erforderlich.","A confirmed baseline is required."),
    baseline_resolution:t("Der Ausgangswert passt nicht zur konfigurierten Auflösung.","The baseline does not match the configured resolution."),
    baseline_range:t("Der Ausgangswert liegt außerhalb des darstellbaren Bereichs.","The baseline is outside the configured display range."),
    fine_angle:t("Feinwinkel zwischen −45° und 45° eingeben.","Enter a fine angle between −45° and 45°."),
    baseline_review:t("Gib einen exakten Ausgangswert ein und bestätige ihn ausdrücklich.","Enter an exact baseline and explicitly confirm it."),
    operation_invalid:t("Prüfe Intervall, Durchfluss, Bildanzahl und Wiederholungen.","Check interval, maximum rate, frame count and retries."),
    upload_type:t("Wähle ein JPEG-Bild aus.","Select a JPEG image."),
    reference_readback:t("Referenz konnte nicht bestätigt werden. Lade sie erneut.","Reference could not be verified. Reload it.")
  };
  return messages[code]||cameraErrorText(code);
}
function baselineCompatibility(entry,baseline){
  if(baseline===null)return "baseline_missing";
  if(!completeGeometryValid(entry.geometry,currentFrame(entry)))return "geometry_review";
  const places=[...entry.geometry.digits,...entry.geometry.dials].map(r=>10n**BigInt(r.exponent+6));
  const [whole,fraction=""]=baseline.split(".");
  const units=BigInt(whole)*1000000n+BigInt(fraction.padEnd(6,"0"));
  if(units%places.at(-1)!==0n)return "baseline_resolution";
  if(units>places.reduce((sum,p)=>sum+9n*p,0n))return "baseline_range";
  return null;
}
function operationData(entry,requireComplete=false){
  const o=entry.operation,raw=o.baseline_m3.trim(),rate=o.max_rate_m3_per_hour.trim();
  const capacityRaw=o.rollover_capacity_m3.trim(),capacity=capacityRaw===""?null:canonicalDecimal(capacityRaw.replace(",","."));
  const baseline=raw===""?null:canonicalDecimal(raw.replace(",","."));
  const maxRate=rate===""?null:canonicalDecimal(rate.replace(",","."));
  const interval=Number(o.interval_seconds),frames=Number(o.frames_per_attempt),retries=Number(o.retry_count);
  if(raw!==""&&baseline===null)return {error:"baseline"};
  if((rate!==""&&(maxRate===null||maxRate==="0"))||requireComplete&&!maxRate||
     !Number.isInteger(interval)||interval<30||interval>86400||!Number.isInteger(frames)||frames<2||frames>10||
     String(o.retry_count).trim()===""||!Number.isInteger(retries)||retries<0||retries>5)return {error:"operation_invalid"};
  if((requireComplete||o.confirmBaseline)&&(baseline===null||!o.confirmBaseline))return {error:"baseline_review"};if(o.confirmBaseline){const error=baselineCompatibility(entry,baseline);if(error)return {error};}
  if(capacityRaw!==''&&(capacity===null||capacity==='0'||!completeGeometryValid(entry.geometry,currentFrame(entry))))return {error:'operation_invalid'};
  if(capacity!==null){const [w,f='']=capacity.split('.');const ml=BigInt(w)*1000000n+BigInt(f.padEnd(6,'0'));const places=[...entry.geometry.digits,...entry.geometry.dials].map(r=>10n**BigInt(r.exponent+6));if(ml!==9n*places.reduce((a,b)=>a+b,0n)+places.at(-1))return {error:'operation_invalid'};}
  if(o.enabled&&(o.confirmBaseline||o.refreshBaseline||baseline!==entry.config?.operation.baseline_m3||!entry.config?.source_id||!entry.config?.operation.baseline_confirmed||entry.config?.calibration_status!=='confirmed'||entry.config?.operation.baseline_confirmation_error||!maxRate||entry.dirty?.source||entry.dirty?.reference||entry.dirty?.digits||entry.dirty?.dials))return {error:'operation_invalid'};
  return {operation:{interval_seconds:interval,max_rate_m3_per_hour:maxRate,frames_per_attempt:frames,retry_count:retries,ha_included:!!o.ha_included,baseline_m3:baseline,enabled:!requireComplete&&!!o.enabled,rollover_capacity_m3:capacity},confirm_baseline:!!o.confirmBaseline,...(o.refreshBaseline&&o.confirmBaseline?{refresh_baseline:true}:{})};
}
function checkbox(label,id,checked,change,disabled=false){
  return element("label",{className:"calibration-check",for:id},element("input",{id,type:"checkbox",checked,disabled:state.mutation||disabled,onChange:e=>change(e.target.checked)}),label);
}
function guidedOperationView(entry){
  const o=entry.operation,frame=currentFrame(entry),validGeometry=completeGeometryValid(entry.geometry,frame);
  const places=[...entry.geometry.digits,...entry.geometry.dials];
  const max=validGeometry?places.reduce((sum,r)=>sum+9n*10n**BigInt(r.exponent+6),0n):null;
  const decimalMl=ml=>{const whole=String(ml/1000000n),fraction=String(ml%1000000n).padStart(6,"0").replace(/0+$/,"");return whole+(fraction?"."+fraction:"")};
  const localized=ml=>decimalMl(ml).replace(".",language==="de"?",":".");
  const help=validGeometry?t("Zulässiger Bereich: 0 bis "+localized(max)+" m³. Kleinste Stelle: "+placeLabel(places.at(-1).exponent)+". Maximal "+Math.max(0,-places.at(-1).exponent)+" Nachkommastellen.","Allowed range: 0 to "+localized(max)+" m³. Smallest place: "+placeLabel(places.at(-1).exponent)+". At most "+Math.max(0,-places.at(-1).exponent)+" decimal places."):"";
  const refresh=()=>{
    const raw=o.baseline_m3.trim(),baseline=canonicalDecimal(raw.replace(",","."));
    let error=raw?baseline===null?"baseline":baselineCompatibility(entry,baseline):null;
    const message=document.querySelector("#guided-baseline-status");
    if(message)message.textContent=error?formErrorMessage(error):raw?t("Wert passt zu den gewählten Stellen.","Value fits the selected places."):"";
    const preview=document.querySelector("#manual-preview");if(preview)preview.replaceChildren(guidedPreview(entry,raw&&!error?baseline:null));
    const box=document.querySelector("#confirm-baseline");if(box){box.disabled=state.mutation||!validGeometry||!!error||!raw;if(box.disabled){box.checked=false;o.confirmBaseline=false;}}
  };
  const panel=element("section",{className:"form-area"},element("h2",{},t("Aktueller Zählerstand","Current meter reading")),
    paragraph(t("Lies den aktuellen Wert direkt vom Zähler ab. Er ist der manuelle Ausgangspunkt, keine automatische Messung.","Read the current value directly from the meter. It is the manual starting point, not an automatic reading.")),
    field(t("Manueller Ausgangswert (m³)","Manual baseline (m³)"),"op-baseline_m3",o.baseline_m3,v=>{o.baseline_m3=v;o.confirmBaseline=false;const box=document.querySelector("#confirm-baseline");if(box)box.checked=false;refresh();},{inputmode:"decimal",maxlength:32}),
    paragraph(help,"small muted"),element("p",{id:"guided-baseline-status",className:"small","aria-live":"polite"}),
    paragraph(t("Mit „Geprüft & anlegen“ bestätigst du Bildbereiche, Stellenwerte und den manuell abgelesenen Ausgangswert.","“Reviewed & create” explicitly confirms image regions, place values and the manually read baseline."),"notice"),
    operationFieldHelp(field(t("Maximaler Durchfluss (m³/h)","Maximum rate (m³/h)"),"op-max_rate_m3_per_hour",o.max_rate_m3_per_hour,v=>{o.max_rate_m3_per_hour=v;},{inputmode:"decimal",maxlength:32,placeholder:t("z. B. 5","e.g. 5")}),t("Maximaler Durchfluss","Maximum rate"),t("Bekannte Grenze laut Datenblatt. Beispielwert 5 m³/h, bitte prüfen.","Known limit from your meter specification. Example: 5 m³/h; verify your meter.")),
    paragraph(t("Bekannten maximalen Durchfluss zur Plausibilitätsprüfung eintragen. Du kannst ihn später im Betrieb ändern.","Enter the known maximum flow rate for plausibility checks. You can change it later under Operation."),"small muted"),
    paragraph(t("Geplante Messungen und Home Assistant bleiben bis zur ausdrücklichen Aktivierung aus.","Scheduled measurements and Home Assistant publication remain off until explicitly enabled."),"notice"));
  queueMicrotask(()=>{if(panel.isConnected)refresh();});return panel;
}
function operationFieldHelp(fieldNode,label,help){
  const helpId=fieldNode.querySelector("input").id+"-help";
  const tip=element("span",{id:helpId,className:"field-tooltip",role:"tooltip"},help);
  const control=button("i",()=>{}, {className:"field-help","aria-label":t("Info: ","About: ")+label,"aria-describedby":helpId,title:help});
  const labelNode=fieldNode.querySelector("label"),row=element("div",{className:"field-label-row"});labelNode.before(row);row.append(labelNode,element("span",{className:"field-help-wrap"},control,tip));
  return fieldNode;
}
function operationView(entry,wizard=false){
  const o=entry.operation;
  const baselineChanged=()=>!wizard&&(o.baseline_m3.trim()!==""&&canonicalDecimal(o.baseline_m3.trim().replace(",","."))===null||
    (o.baseline_m3.trim()===""?null:canonicalDecimal(o.baseline_m3.trim().replace(",",".")))!==entry.config.operation.baseline_m3);
  const reviewAllowed=()=>completeGeometryValid(entry.geometry,currentFrame(entry))&&!entry.dirty?.reference&&!entry.dirty?.digits&&!entry.dirty?.dials;
  const draftReviewText=()=>o.refreshBaseline?t("Neuer Ausgangswert für das Speichern bestätigt.","Fresh baseline confirmed for saving."):
    o.confirmBaseline?t("Ausgangswert für das Speichern bestätigt.","Baseline confirmed for saving."):
    baselineChanged()?t("Ungespeicherter Entwurf, nicht bestätigt.","Unsaved draft, not confirmed."):t("Keine neue Bestätigung.","No new confirmation.");
  const updateReview=()=>{
    if(wizard)return;
    const review=document.querySelector("#review-baseline");if(review)review.setAttribute("aria-pressed",String(o.confirmBaseline&&!o.refreshBaseline));
    const status=document.querySelector("#baseline-review-status");if(status)status.textContent=draftReviewText();
    const marker=document.querySelector("#baseline-draft-marker");if(marker)marker.textContent=baselineChanged()||o.confirmBaseline||o.refreshBaseline?t(" · Ungespeichert"," · Unsaved"):"";
  };
  const change=(key,value)=>{invalidateProposals(entry,{pendingOnly:true});o[key]=value;if(entry.dirty)entry.dirty.operation=true;if(key==="baseline_m3"){o.confirmBaseline=false;const box=document.querySelector("#confirm-baseline");if(box)box.checked=false;}if(key==="baseline_m3"||key==="confirmBaseline"&&!value){o.refreshBaseline=false;const fresh=document.querySelector("#refresh-baseline");if(fresh)fresh.setAttribute("aria-pressed","false");}if(key==="baseline_m3"||key==="confirmBaseline"&&value||key==="refreshBaseline"&&value){o.enabled=false;const enabled=document.querySelector("#enable-acquisition");if(enabled)enabled.checked=false;}updateReview();};
  const fieldsHelp={
    interval_seconds:t("Abstand zwischen Messversuchen. Standard 300 s = 5 Minuten.","Time between measurement attempts. Default 300 s = 5 minutes."),
    max_rate_m3_per_hour:t("Bekannte Plausibilitätsgrenze laut Datenblatt des Zählers. Beispiel: 5 m³/h, nicht automatisch übernommen.","Known plausibility limit from the meter specification. Example: 5 m³/h, not automatically selected."),
    frames_per_attempt:t("Anzahl unabhängiger Bilder je Versuch. Standard: 2.","Number of independent images per attempt. Default: 2."),
    retry_count:t("Maximale Wiederholungen nach einem fehlerhaften Versuch. Standard: 1.","Maximum retries after a failed attempt. Default: 1."),
    rollover_capacity_m3:t("Nur die exakt bekannte Überlaufgrenze des Zählwerks eingeben. Leer lassen, um Überläufe nicht automatisch zu berücksichtigen.","Enter only the exactly known rollover capacity of the display. Leave blank to disallow rollovers.")
  };
  const fieldFor=(label,key,opts={})=>{
    const f=field(label,"op-"+key,String(o[key]),v=>change(key,v),opts);
    return fieldsHelp[key]?operationFieldHelp(f,label,fieldsHelp[key]):f;
  };
  const baselineField=()=>fieldFor(t("Manueller Ausgangswert (m³)","Manual baseline (m³)"),"baseline_m3",{inputmode:"decimal",maxlength:32});
  const baselinePanel=()=>{
    const draftMarker=element("span",{id:"baseline-draft-marker"},baselineChanged()||o.confirmBaseline||o.refreshBaseline?t(" · Ungespeichert"," · Unsaved"):"");
    const panel=element("details",{className:"baseline-editor",open:!!(entry.baselinePanelOpen||baselineChanged()||o.confirmBaseline||o.refreshBaseline)},
      element("summary",{id:"baseline-editor-summary"},t("Manuellen Ausgangswert bearbeiten und prüfen","Edit and review manual baseline"),draftMarker),
      baselineField(),
      paragraph(t("Direkt vom Zähler ablesen. Ein Ausgangswert ist keine automatische Messung.","Read directly from the meter. A baseline is not an automatic reading."),"muted small"),
      button(t("Ausgangswert für das Speichern bestätigen","Confirm baseline for saving"),()=>{
        if(state.mutation||!reviewAllowed())return;
        if(o.confirmBaseline&&!o.refreshBaseline){change("confirmBaseline",false);render();return;}
        const raw=o.baseline_m3.trim(),baseline=canonicalDecimal(raw.replace(",","."));
        const error=raw&&baseline===null?"baseline":baselineCompatibility(entry,baseline);
        if(error){state.formError=error;render();return;}
        change("refreshBaseline",false);change("confirmBaseline",true);state.formError=null;render();
      },{id:"review-baseline","aria-pressed":String(o.confirmBaseline&&!o.refreshBaseline),disabled:state.mutation||!reviewAllowed()}),
      element("p",{id:"baseline-review-status",className:"muted small","aria-live":"polite"},draftReviewText()),
      element("div",{className:"baseline-reset"},
      button(t("Neuen Ausgangswert bestätigen","Confirm fresh manual baseline"),()=>{
        if(state.mutation||!reviewAllowed())return;
        if(o.refreshBaseline){change("refreshBaseline",false);change("confirmBaseline",false);render();return;}
        const raw=o.baseline_m3.trim(),baseline=canonicalDecimal(raw.replace(",","."));
        const error=raw&&baseline===null?"baseline":baselineCompatibility(entry,baseline);
        if(error){state.formError=error;render();return;}
        change("refreshBaseline",true);change("confirmBaseline",true);state.formError=null;render();
      },{id:"refresh-baseline","aria-pressed":String(o.refreshBaseline),disabled:state.mutation||!completeGeometryValid(entry.geometry,currentFrame(entry))||!!(entry.dirty?.reference||entry.dirty?.digits||entry.dirty?.dials)}),
      element("p",{id:"baseline-reset-status",className:"muted small"},t("Nur bei einem bewusst neu gesetzten Ausgangspunkt verwenden (z. B. Zählertausch). Erst Speichern übernimmt ihn; bisherige Messungen bleiben unverändert.","Use only for an intentional fresh starting point (e.g. meter replacement). Save stores it; previous readings remain unchanged."))));
    panel.addEventListener("toggle",()=>{if(panel.isConnected)entry.baselinePanelOpen=panel.open;});
    return panel;
  };
  return element("div",{className:"form-area"},
    element("h2",{},wizard?t("Ausgangswert & Plausibilität","Baseline & plausibility"):t("Betrieb","Operation")),
    wizard?[baselineField(),paragraph(entry.importCamera?t("Importierter Ausgangswert ist kein aktueller Messwert. Lies ihn direkt vom Zähler ab und bestätige den aktuellen Wert.","An imported baseline is not a current reading. Read the meter directly and confirm the current value."):t("Exakter manueller Wert, keine automatische Messung.","Exact manual value, not an automatic reading."),"muted small"),
      checkbox(t("Ausgangswert bestätigen","Confirm baseline"),"confirm-baseline",o.confirmBaseline,v=>change("confirmBaseline",v),!reviewAllowed())]:
      element("section",{className:"baseline-summary"},element("h3",{},t("Manueller Ausgangswert","Manual baseline")),
        paragraph(t("Gespeicherter Ausgangswert: ","Stored baseline: ")+displayVolume(entry.config.operation.baseline_m3),"small"),
        baselinePanel()),
    !wizard&&entry.config.operation.baseline_m3!==null?paragraph(entry.config.operation.baseline_confirmed&&!entry.config.operation.baseline_confirmation_error&&completeGeometryValid(entry.config,entry.image?orientationFrame(entry.image,entry.config.orientation):null)?t("Gespeicherter Ausgangswert bestätigt.","Stored baseline confirmed."):t("Manueller Ausgangswert gespeichert, für die aktuelle Kalibrierung nicht bestätigt.","Manual baseline stored, not confirmed for the current calibration."),"muted small"):null,!wizard&&entry.config.operation.baseline_confirmation_error?paragraph(calibrationErrorMessage(entry.config.operation.baseline_confirmation_error),"source-error"):null,
    element("h3",{},t("Zeitplanung & Plausibilität","Schedule & plausibility")),
    element("div",{className:"calibration-fields"},
      fieldFor(t("Intervall (s)","Interval (s)"),"interval_seconds",{type:"number",min:30,max:86400,step:1}),
      fieldFor(t("Maximaler Durchfluss (m³/h)","Maximum rate (m³/h)"),"max_rate_m3_per_hour",{inputmode:"decimal",maxlength:32}),
      fieldFor(t("Bilder je Versuch","Frames per attempt"),"frames_per_attempt",{type:"number",min:2,max:10,step:1}),
      fieldFor(t("Wiederholungen","Retries"),"retry_count",{type:"number",min:0,max:5,step:1})),
    fieldFor(t("Überlaufgrenze (m³, leer = aus)","Rollover capacity (m³, empty = off)"),"rollover_capacity_m3",{inputmode:"decimal",maxlength:32}),
    paragraph(t("Überlauf nur bei exakt bekannter Grenze des Zählwerks aktivieren.","Allow rollover only with the exact known display wrap capacity."),"muted small"),
    !wizard?checkbox(t("Geplante Messungen aktivieren","Enable scheduled measurements"),"enable-acquisition",o.enabled,v=>change("enabled",v),!entry.config.source_id||entry.config.calibration_status!=="confirmed"||!entry.config.operation.baseline_confirmed||!!entry.config.operation.baseline_confirmation_error):null,
    !wizard?paragraph(t("Messwerte werden nur bei bestätigter Geometrie, unterstütztem Modell, ausreichender Zeitkontinuität und bestandenen Prüfungen übernommen. Unklare Versuche bleiben Diagnosen.","Readings are accepted only with confirmed geometry, a supported model, sufficient clock continuity and all checks passed. Uncertain attempts remain diagnostic."),"muted small"):null,
    checkbox(t("In Home Assistant aufnehmen","Include in Home Assistant"),"include-ha",o.ha_included,v=>change("ha_included",v),!!entry.importCamera),
    paragraph(t("Die Aufnahme allein veröffentlicht nichts. MQTT wird separat aktiviert; nur nachgewiesene bestätigte V2-Messwerte einer geeigneten aktuellen Konfiguration werden veröffentlicht.","Inclusion alone publishes nothing. MQTT is enabled separately; only proven confirmed V2 readings from a currently eligible configuration are published."),"muted small"));
}
async function confirmGeometry(record,entry){
  if(state.mutation||!entry.loaded||!entry.image||entry.dirty.reference||entry.dirty.digits||entry.dirty.dials||entry.dirty.static_anchors||
    state.uncertainSaves.has(record.id)||!completeGeometryValid(entry.geometry,currentFrame(entry)))return;
  state.mutation=true;state.formError=null;render();
  try{
    const before=entry.config,confirmed=configurationRecord(await request(configurationUrl(record.id)+"/confirm","POST",
      {expected_revision:before.revision,reference_digest:before.reference.digest}),record.id);
    if(confirmed.revision<=before.revision||confirmed.calibration_status!=="confirmed"||
      confirmed.confirmed_geometry_revision!==confirmed.geometry_revision||confirmed.reference.digest!==before.reference.digest)throw new Error("unconfirmed calibration");
    applyCalibration(entry,confirmed,"confirm");showToast(t("Geometrie bestätigt.","Geometry confirmed."));
  }catch(error){if(error.status&&error.status<500&&error.status!==409)state.formError="calibration_invalid";else{state.formError="uncertain";state.uncertainSaves.add(record.id);}}
  finally{state.mutation=false;render();}
}
function geometryReview(entry,wizard,record){
  const frame=currentFrame(entry),padding=geometryInPadding(entry.geometry,frame);const valid=completeGeometryValid(entry.geometry,frame),dirty=entry.dirty&&(entry.dirty.reference||entry.dirty.digits||entry.dirty.dials||entry.dirty.static_anchors);
  return element("div",{className:"section geometry-review"},
    element("h2",{},t("Kalibrierung prüfen","Review calibration")),
    canvasGeometry(entry),paragraph(padding?t("Bereiche im leeren Rotationsrand verschieben. Alle Bereiche müssen vollständig im Originalbild liegen.","Move regions out of blank rotation padding. Every region must lie inside the original image."):valid?t("Prüfe alle Ziffern- und Zeigerbereiche im Referenzbild.","Review every digit and dial region in the reference image."):
      t("Geometrie unvollständig oder ungültig. Ziffern und Zeiger müssen aufeinanderfolgende Stellen ohne Überlappung im Originalbild haben.","Geometry is incomplete or invalid. Digits and dials must have consecutive places without overlap inside the original image."),"muted small"),
    staticAnchorPanel(entry,wizard,record),
    wizard?(guidedSetup(entry)?null:checkbox(t("Geometrie bestätigen","Confirm geometry"),"confirm-geometry",entry.confirmGeometry,v=>{entry.confirmGeometry=v;},!valid)):
      element("div",{className:"source-actions"},paragraph(dirty?t("Speichere zuerst alle Geometrieänderungen.","Save all geometry changes first."):
        entry.config.calibration_status==="confirmed"?t("Geometrie bestätigt.","Geometry confirmed."):t("Geometrie noch nicht bestätigt.","Geometry not yet confirmed."),"muted small"),
        button(t("Geometrie bestätigen","Confirm geometry"),()=>confirmGeometry(record,entry),{disabled:state.mutation||!valid||dirty||!entry.image||entry.config.calibration_status==="confirmed"||state.uncertainSaves.has(record.id)})));
}
function configStepper(index,onStep,disabled=false,wizard=false){
  const steps=[t("Bildquelle","Image source"),t("Referenz","Reference"),t("Ziffernwerk","Roller digits"),t("Zeiger","Analog dials"),t("Betrieb","Operation")];
  const nav=element("nav",{className:"stepper","aria-label":t("Konfigurationsschritte","Configuration steps")},
    steps.map((label,i)=>button("",()=>onStep(i),{disabled:state.mutation||disabled||(wizard&&i>index+1),"aria-current":i===index?"step":"false"})));
  [...nav.children].forEach((node,i)=>node.append(element("span",{},String(i+1))," "+steps[i]));return nav;
}
function diagnosticView(record,entry){
  const config=entry.config;
  const eligible=()=>entry.loaded&&entry.config===config&&!!entry.image&&!entry.referenceError&&!entry.referenceLoading&&!entry.pendingImage&&
    !entry.dirty.source&&!entry.dirty.reference&&!entry.dirty.digits&&!entry.dirty.dials&&!entry.sourceReviewRequired&&!state.uncertainSaves.has(record.id)&&!state.mutation;
  return element("div",{className:"diagnostic-workspace"},element("div",{className:"diagnostic-reference"},canvasGeometry(entry)),recognitionDiagnostic({config,language,eligible:eligible(),request,
    isCurrent:()=>eligible()&&activeConfiguration(record.id)&&state.configStep===4}));
}
function configView(record){
  const entry=calibrationEntry(record.id),step=state.configStep,uncertain=state.uncertainSaves.has(record.id);
  const stepper=configStepper(step,selectConfigStep);
  if(entry.loading||!entry.loaded)return element("div",{className:"content"},stepper,
    paragraph(entry.loading?t("Konfiguration wird geladen…","Loading configuration…"):calibrationErrorMessage(entry.error||entry.referenceError||"calibration_load"),"muted"),
    !entry.loading?button(t("Neu laden","Reload configuration"),()=>loadCalibration(record),{disabled:uncertain}):null);
  const saveButton=action=>element("div",{className:"form-footer existing-calibration-footer"},button(t("Speichern","Save"),action,{className:"primary",disabled:state.mutation||uncertain}));
  let content;
  if(step===0)content=cameraConfiguration(record);
  else if(step===1)content=referenceView(record,entry);
  else if(step===2||step===3){
    const kind=step===2?"digits":"dials";
    content=[regionEditor(entry,kind),button(t("Änderungen verwerfen","Discard changes"),()=>discardRegionDraft(entry,kind),{disabled:state.mutation||!entry.dirty[kind]}),saveButton(()=>{
      if(!draftRegionsValid(entry.geometry,kind,currentFrame(entry))||entry.dirty.reference||entry.referenceLoading){state.formError="calibration_invalid";render();return;}
      if(!entry.dirty[kind]){showToast(t("Keine Änderungen.","No changes."));return;}
      saveCalibrationStep(record,entry,{step:kind,[kind]:entry.geometry[kind]},t("Änderungen gespeichert.","Changes saved."));
    })];
    }else content=[operationView(entry),geometryReview(entry,false,record),diagnosticView(record,entry),resumeReview({config:entry.config,language,request,
    isCurrent:()=>activeConfiguration(record.id)&&state.configStep===4,
    eligible:()=>!state.mutation&&!state.uncertainSaves.has(record.id)&&entry.loaded&&!entry.config.operation.enabled&&entry.config.calibration_status==="confirmed"&&entry.config.operation.baseline_confirmed&&!!entry.config.reference&&!!entry.config.source_id&&!Object.values(entry.dirty).some(Boolean)}),saveButton(()=>{
    const data=operationData(entry);if(data.error){state.formError=data.error;render();return;}
    saveCalibrationStep(record,entry,{step:"operation",...data},t("Änderungen gespeichert.","Changes saved."));
  })];
  return element("div",{className:"content"},stepper,content);
}
function loadCurrentConfiguration(){
  if(state.tab!=="config"||!state.record)return;
  const entry=calibrationEntry(state.record.id);if(entry.config&&(entry.config.name!==state.record.name||entry.config.source_id!==state.record.source_id||entry.config.operation.baseline_m3!==state.record.baseline_m3))entry.loaded=false;if(!entry.loaded)loadCalibration(state.record);
  if(state.configStep===0&&!cameraState.loaded&&!cameraState.loading)loadSources();
}
function selectTab(tab,focus=false,routeMode="push") {
  if(state.mutation)return;if(tab!=="config"&&state.record)invalidateProposals(calibrationEntries.get(state.record.id),{pendingOnly:true});
  state.tab=tab;state.formError=null;if(tab!=="config")cameraState.editor=null;writeRoute(routeMode);render();
  loadCurrentConfiguration();
  if(focus)document.getElementById("tab-"+tab)?.focus();
}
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
    const retry=state.error==="detail"&&state.selectedId?()=>selectMeter(state.selectedId,{tab:state.tab,step:state.configStep,routeMode:"replace"}):loadMeters;
    return element("div",{className:"detail empty-area"},
      element("h1",{},t("Zähler konnten nicht geladen werden","Unable to load meters")),
      paragraph(t("Versuche es erneut.","Try again."),"muted"),button(t("Erneut versuchen","Retry"),retry));
  }
  const record=state.record;
  if(!record)return element("div",{className:"detail empty-area"},element("h1",{},t("Keine Zähler","No meters")),button(t("Zähler anlegen","Create meter"),()=>openWizard(),{className:"primary"}));
  const badge=learningBadge(language);
  const tabs=[["overview",t("Übersicht","Overview")],["config",t("Konfiguration","Configuration")],["history",t("Verlauf","History")],["learning",[t("Trainingsdaten","Training data"),badge]]];
  if(state.tab!=="learning")stopLearningBadge=watchLearningBadge({meterId:record.id,language,resourceUrl:appUrl,badge,isCurrent:()=>state.page==="meter"&&state.record?.id===record.id&&state.tab!=="learning"});
  const dataRefresh=state.tab==="overview"||state.tab==="history"?meterDataRefresh(record,state.tab):null;
  return element("div",{className:"detail meter-detail"},
    element("header",{className:"detail-head meter-title-head"},element("div",{className:"meter-title"},element("div",{className:"meter-title-line"},element("h1",{},record.name),dataRefresh?.control),paragraph(meterStatus(record),record.acquisition_enabled===true?"meter-active":"")),meterTitleActions(record)),
    element("div",{className:"tabs",role:"tablist","aria-label":t("Zähleransicht","Meter view")},tabs.map(([key,label])=>button(label,()=>selectTab(key,true),{id:"tab-"+key,role:"tab","aria-controls":"meter-panel","aria-selected":String(state.tab===key),tabindex:state.tab===key?"0":"-1",disabled:state.mutation,onKeyDown:event=>tabKey(event,tabs,key)}))),
    element("div",{id:"meter-panel",role:"tabpanel",tabindex:"0","aria-labelledby":"tab-"+state.tab},state.tab==="overview"?overviewView(record,dataRefresh?.options):state.tab==="history"?historyView(record,dataRefresh?.options):state.tab==="learning"?learningPanel({meterId:record.id,language,resourceUrl:appUrl,badge,isCurrent:()=>state.page==="meter"&&state.record?.id===record.id&&state.tab==="learning",onSettings:()=>openLearningSettings()}):configView(record)));
}
function openWizard(routeMode="push",fromRoute=false){
  if((!fromRoute&&(state.loading||state.error))||state.mutation)return;if(state.page==="integration")clearHaSettings();if(state.record)invalidateProposals(calibrationEntries.get(state.record.id),{pendingOnly:true});
  ++loadSequence;selectionController?.abort();state.loading=false;state.error=null;
  cameraState.editor=null;cameraState.capture=null;
  state.wizard={id:"wizard",step:0,name:"",source_id:null,sourceRevision:null,sourceReviewRequired:false,image:null,pendingImage:null,
    orientation:defaultOrientation(),geometry:emptyGeometry(),staticAnchors:[],operation:defaultOperation(),selection:{},confirmGeometry:false,
    setupMode:"guided",wholePlaces:5,fractionPlaces:3,pointerReviewed:new Set(),drawRegion:null,guidedRotationReview:false,guidedRotationReviewed:false,
    previousHash:stateHash(),uncertain:false};
  state.page="wizard";state.formError=null;writeRoute(routeMode);render();
  if(!cameraState.loading)loadSources();
}
function cancelWizard(){
  if(state.mutation||!state.wizard)return;
  const previousHash=state.wizard.previousHash;exitWizard();
  history.replaceState(null,"",previousHash);applyRoute();
}
function wizardBack(){
  if(!state.mutation&&state.wizard&&state.wizard.step>0){
    state.wizard.step=guidedSetup(state.wizard)&&state.wizard.step===2?0:state.wizard.step-1;state.formError=null;cameraState.editor=null;render();
  }
}
function wizardStepError(draft,index){
  if(index===0){
    const name=draft.name.trim();
    if(!name||Array.from(name).length>100||/[\p{Cc}\p{Cs}]/u.test(name))return "name";
    if(draft.importCamera){
      const camera=draft.importCamera,cameraName=camera.name.trim();
      if(!cameraName||Array.from(cameraName).length>100||/[\p{Cc}\p{Cs}]/u.test(cameraName))return "camera_name";
      if(normalizeCameraUrl(camera.url.trim())===null)return "camera_url";
      return null;
    }
    if(cameraState.editor)return "camera_save";if(sourceNeedsReview(draft))return "source_conflict";
    if(draft.source_id&&!cameraState.sources.some(s=>s.id===draft.source_id))return "camera_save";
    if(guidedSetup(draft)&&(!currentImage(draft)||draft.referenceLoading||draft.referenceError))return "reference_required";
  }else if(index===1){
    if(!currentImage(draft)||draft.referenceLoading||draft.referenceError)return "reference_required";
  }else if(index===2){
    if(guidedSetup(draft)){
      if(!guidedCount(draft)||draft.geometry.digits.length!==guidedCount(draft))return "guided_count";
      if(!guidedHorizontalOrder(draft))return "guided_order";
      if(draft.guidedRotationReview&&!draft.guidedRotationReviewed)return "guided_rotation_review";
    }
    if(!draft.geometry.digits.length||!draftRegionsValid(draft.geometry,"digits",currentFrame(draft)))return "calibration_invalid";
  }else if(index===3){
    const frame=currentFrame(draft);if(!draftRegionsValid(draft.geometry,"digits",frame)||!draftRegionsValid(draft.geometry,"dials",frame))return "calibration_invalid";if(geometryInPadding(draft.geometry,frame))return "geometry_padding";if(!completeGeometryValid(draft.geometry,frame))return "calibration_invalid";
    if(guidedSetup(draft)&&draft.geometry.dials.some(r=>!draft.pointerReviewed.has(r.id)))return "guided_pointer";
  }
  return null;
}
async function advanceWizard(){
  const draft=state.wizard;
  if(!draft||state.mutation||draft.uncertain)return;
  const error=wizardStepError(draft,draft.step);
  if(error){state.formError=error;render();return;}
  if(draft.step<4){draft.name=draft.name.trim();draft.step=guidedSetup(draft)&&draft.step===0?2:draft.step+1;draft.drawRegion=null;state.formError=null;cameraState.editor=null;render();return;}
  const invalid=[0,1,2,3].map(i=>wizardStepError(draft,i)).find(Boolean);
  if(draft.staticAnchors?.length&&!anchorPreviewReady(draft)){state.formError="calibration_invalid";render();return;}
  if(invalid||!draft.confirmGeometry){if(invalid==="source_conflict"){draft.step=0;draft.confirmGeometry=false;draft.operation.confirmBaseline=false;}state.formError=invalid||"geometry_review";render();return;}
  const operation=operationData(draft,true);
  if(operation.error){state.formError=operation.error;render();return;}
  const desired={name:draft.name,source_id:draft.source_id,source_revision:draft.sourceRevision,reference_jpeg_base64:base64Image(currentImage(draft)),
    orientation:draft.orientation,digits:draft.geometry.digits,dials:draft.geometry.dials,...(draft.staticAnchors?.length?{static_anchors:draft.staticAnchors}:{}),operation:{...operation.operation,...(guidedSetup(draft)||draft.importCamera?{enabled:false,ha_included:false}:{})},confirm_calibration:true,confirm_baseline:true};
  if(draft.importCamera){await finishImportedWizard(draft,desired);return;}
  state.mutation=true;state.formError=null;render();
  try{
    const confirmed=configurationRecord(await request(API+"/setup","POST",desired));
    if(confirmed.name!==desired.name||confirmed.source_id!==desired.source_id||confirmed.source_revision!==desired.source_revision||!sameOrientation(confirmed.orientation,desired.orientation)||
      !sameRegions(confirmed.digits,desired.digits)||!sameRegions(confirmed.dials,desired.dials)||!sameAnchorRects(confirmed.static_anchors,desired.static_anchors)||
      Object.entries(desired.operation).some(([k,v])=>confirmed.operation[k]!==v)||
      confirmed.calibration_status!=="confirmed"||confirmed.confirmed_geometry_revision!==confirmed.geometry_revision||
      !confirmed.operation.baseline_confirmed||state.meters.some(m=>m.id===confirmed.id))throw new Error("unconfirmed setup");
    const stored=await imageExchange(meterUrl(confirmed.id)+"/reference");if(!confirmed.reference||stored.etag!=='"'+confirmed.reference.digest+'"'||base64Image(stored)!==desired.reference_jpeg_base64)throw new Error("setup reference not confirmed");const created=configToMeter(confirmed);state.meters=[...state.meters,created];state.record=created;state.selectedId=created.id;
    state.page="meter";state.tab="overview";state.configStep=4;state.wizard=null;cameraState.capture=null;writeRoute("replace");
    showToast(t("Zähler hinzugefügt.","Meter added."));
  }catch(error){
    if(error.status===409&&draft.source_id!==null){
      draft.sourceReviewRequired=true;draft.confirmGeometry=false;draft.operation.confirmBaseline=false;
      draft.step=0;state.formError="source_conflict";loadSources();
    }else if(error.status&&error.status<500)state.formError="create";
    else {state.formError="create_uncertain";draft.uncertain=true;}
  }finally{state.mutation=false;render();}
}
function confirmGuidedSetup(draft){
  if(state.wizard!==draft||!guidedSetup(draft)||draft.step!==4||state.mutation||draft.uncertain)return;
  const invalid=[0,1,2,3].map(i=>wizardStepError(draft,i)).find(Boolean);
  if(invalid){if(invalid==="source_conflict")draft.step=0;draft.confirmGeometry=false;draft.operation.confirmBaseline=false;state.formError=invalid;render();return;}
  const raw=draft.operation.baseline_m3.trim(),baseline=canonicalDecimal(raw.replace(",","."));
  const baselineError=raw&&baseline===null?"baseline":baselineCompatibility(draft,baseline);
  if(baselineError){draft.confirmGeometry=false;draft.operation.confirmBaseline=false;state.formError=baselineError;render();return;}
  draft.confirmGeometry=true;
  draft.operation.confirmBaseline=true;
  const operation=operationData(draft,true);
  if(operation.error){draft.confirmGeometry=false;draft.operation.confirmBaseline=false;state.formError=operation.error;render();return;}
  // The explicitly named final action is the only guided confirmation path.
  // Preserve all revision and reference read-back checks in advanceWizard().
  advanceWizard();
}
function wizardView(){
  const draft=state.wizard,step=draft.step;
  const guided=guidedSetup(draft),indices=[0,2,3,4],visibleIndex=indices.indexOf(step);
  const steps=guided?element("nav",{className:"stepper","aria-label":t("Konfigurationsschritte","Configuration steps")},[t("Bild","Image"),t("Ziffern","Digits"),t("Zeiger","Pointers"),t("Prüfen","Review")].map((label,i)=>button("",()=>{if(i<=visibleIndex){draft.step=indices[i];state.formError=null;cameraState.editor=null;render();}else if(i===visibleIndex+1)advanceWizard();},{disabled:state.mutation||draft.uncertain||i>visibleIndex+1,"aria-current":i===visibleIndex?"step":"false"}))):configStepper(step,i=>{if(i<=step){draft.step=i;state.formError=null;cameraState.editor=null;render();}else if(i===step+1)advanceWizard();},draft.uncertain,true);
  if(guided)[...steps.children].forEach((node,i)=>node.append(element("span",{},String(i+1))," "+[t("Bild","Image"),t("Ziffern","Digits"),t("Zeiger","Pointers"),t("Prüfen","Review")][i]));
  const guidance=guided?[
    [t("Bild und Ausrichtung","Image and alignment"),t("W\u00e4hle deine Kamera oder lade ein Referenzbild hoch. Drehe es so, dass die Ziffern in einer waagerechten Reihe liegen.","Choose a camera or upload a reference image. Rotate it until the digits form a horizontal row.")],
    [t("Ziffern markieren","Mark digits"),t("Stelle die Anzahl der Stellen ein, pr\u00fcfe Vorschl\u00e4ge oder markiere die Ziffern im Bild von links nach rechts.","Set the number of places, review suggestions or mark the digits from left to right.")],
    [t("Optionale Zeiger","Optional pointers"),t("Nur bei analogen Zeigern weitere Bereiche markieren. Bei einem reinen Ziffernwerk kannst du diesen Schritt \u00fcberspringen.","Mark additional regions only if the meter has analog pointers. Skip this step for a digits-only display.")],
    [t("Kalibrierung pr\u00fcfen","Review calibration"),t("Kontrolliere die Bildbereiche und den manuell abgelesenen Ausgangswert. Die Messung bleibt bis zur Aktivierung aus.","Check the regions and the manually read initial value. Measurement stays off until activated.")]
  ][visibleIndex]:null;
  const content=step===0?(draft.importCamera?importCameraView(draft):guided?element("div",{className:"source-workspace guided-reference-step"},cameraConfiguration(draft,true),referenceView(draft,draft)):cameraConfiguration(draft)):step===1?referenceView(draft,draft):step===2?regionEditor(draft,"digits"):
    step===3?regionEditor(draft,"dials"):guided?element("div",{className:"source-workspace"},element("div",{},geometryReview(draft,true,draft),element("div",{id:"manual-preview"},guidedPreview(draft)),paragraph(t("Vorschau der eingegebenen Stellen. Keine automatische Erkennung.","Preview of entered places. Not automatic recognition."),"muted small")),guidedOperationView(draft)):[operationView(draft,true),geometryReview(draft,true,draft)];
  return element("div",{className:"wizard"},
    element("header",{className:"detail-head"},element("h1",{},t("Wasserzähler einrichten","Set up water meter")),
      paragraph(t("Lokale Einrichtung · keine automatische Erfassung","Local setup · no automatic capture"),"muted")),
    element("div",{className:"content"},steps,step===0?element("div",{className:"source-actions"},button(t("Konfiguration importieren","Import configuration"),importPortable,{className:"quiet",disabled:state.mutation||draft.uncertain||draft.referenceLoading}),draft.importCamera?null:button(guided?t("Erweiterte Einrichtung","Advanced setup"):t("Geführte Einrichtung","Guided setup"),()=>{draft.setupMode=guided?"advanced":"guided";draft.confirmGeometry=false;draft.operation.confirmBaseline=false;draft.operation.ha_included=false;if(!guided)assignGuidedPlaces(draft);state.formError=null;render();},{className:"quiet",disabled:state.mutation||draft.geometry.digits.length>0||draft.geometry.dials.length>0})):null,guidance?element("section",{className:"wizard-guidance"},
          element("p",{className:"small muted"},t("Schritt ","Step ")+(visibleIndex+1)+t(" von 4"," of 4")),
          element("strong",{},guidance[0]),paragraph(guidance[1],"small")):null,content,
      element("div",{className:"form-footer"},button(t("Abbrechen","Cancel"),cancelWizard,{className:"quiet",disabled:state.mutation}),
        button(t("Zurück","Back"),wizardBack,{disabled:state.mutation||step===0}),
        button(step===4?(guided?t("Geprüft & anlegen","Reviewed & create"):t("Zähler hinzufügen","Add meter")):guided&&step===3&&!draft.geometry.dials.length?t("Zeiger überspringen","Skip pointers"):t("Weiter","Continue"),step===4&&guided?()=>confirmGuidedSetup(draft):advanceWizard,
          {className:"primary",disabled:state.mutation||draft.uncertain||draft.referenceLoading}))));
}
const HA_API='/api/v1/home-assistant';
const haStatuses={disabled:['Deaktiviert','Disabled'],cleanup_pending:['Bereinigung ausstehend','Cleanup pending'],pending:['Erfolgreiche Übermittlung ausstehend','Waiting for successful delivery'],ready:['Letzte Übermittlung bestätigt','Last delivery acknowledged'],offline:['Broker nicht erreichbar','Broker offline'],delivery_uncertain:['Übermittlung nicht bestätigt','Delivery uncertain'],blocked:['Übermittlung blockiert','Delivery blocked'],unauthorized:['Übermittlung nicht autorisiert','Delivery not authorized']};
function brokerUrl(value){
  if(typeof value!=='string'||value.length>256||value!==value.trim())return null;
  const match=/^(mqtts?):\/\/(\[[0-9A-Fa-f:]+\]|[0-9.]+)(?::([0-9]{1,5}))?\/?$/.exec(value);if(!match)return null;
  const [,scheme,host,port]=match,number=port===undefined?(scheme==='mqtts'?8883:1883):Number(port);
  if(number<1||number>65535)return null;
  let canonical;
  if(host.startsWith('[')){
    try{canonical=new URL('http://'+host).hostname;if(!/^\[f[cd][0-9a-f]{2}:/i.test(canonical))return null;}catch{return null;}
  }else{
    const octets=host.split('.');if(octets.length!==4||octets.some(x=>! /^(?:0|[1-9][0-9]{0,2})$/.test(x)||Number(x)>255))return null;
    const [a,b]=octets.map(Number);if(!(a===10||a===172&&b>=16&&b<=31||a===192&&b===168))return null;canonical=host;
  }
  return scheme+'://'+canonical+(number===(scheme==='mqtts'?8883:1883)?'':':'+number);
}
function haRecord(value){
  if(!value||typeof value!=='object'||Array.isArray(value)||!Number.isSafeInteger(value.revision)||value.revision<0||typeof value.enabled!=='boolean'||typeof value.has_credentials!=='boolean'||
    !(value.url===null||brokerUrl(value.url)===value.url)||((value.enabled||value.has_credentials)&&value.url===null)||!Number.isSafeInteger(value.cleanup_pending)||value.cleanup_pending<0||!Object.hasOwn(haStatuses,value.status))throw new Error('invalid MQTT settings');
  const {revision,enabled,url,has_credentials,cleanup_pending,status}=value;return {revision,enabled,url,has_credentials,cleanup_pending,status};
}
function clearHaSecrets(entry=haState){if(entry.draft){entry.draft.username='';entry.draft.password='';}}
function clearHaSettings(){clearHaSecrets();haState={loading:false,record:null,draft:null,error:null,blocked:false};}
function applyHaRecord(entry,record){clearHaSecrets(entry);entry.record=record;entry.draft={enabled:record.enabled,url:record.url??'',credentialMode:'keep',username:'',password:''};entry.error=null;entry.blocked=false;}
async function loadHaSettings(){
  if(state.page!=='integration'||haState.loading||state.mutation)return;
  const entry=haState;entry.loading=true;entry.error=null;clearHaSecrets(entry);render();
  try{const record=haRecord(await request(HA_API));if(haState!==entry||state.page!=='integration')return;applyHaRecord(entry,record);}
  catch{if(haState===entry){entry.error='load';entry.blocked=true;}}
  finally{if(haState===entry){entry.loading=false;if(state.page==='integration')render();}}
}
function mqttCredential(value,max){return typeof value==='string'&&Array.from(value).length>=1&&Array.from(value).length<=max&&!/[\p{Cc}\p{Cs}]/u.test(value);}
async function saveHaSettings(){
  const entry=haState,d=entry.draft,r=entry.record;
  if(state.page!=='integration'||state.mutation||entry.loading||entry.blocked||!d||!r)return;
  const raw=d.url.trim(),url=raw?brokerUrl(raw):null;
  const reject=code=>{entry.error=code;render();};
  if((raw&&!url)||(!url&&(d.enabled||d.credentialMode==='replace')))return reject('url');
  if(r.has_credentials&&d.credentialMode==='keep'&&url!==r.url)return reject('authority');
  if(d.credentialMode==='replace'&&(!mqttCredential(d.username,128)||!mqttCredential(d.password,256)))return reject('credentials');
  if(!url&&r.has_credentials&&d.credentialMode!=='clear')return reject('authority');
  const body={expected_revision:r.revision,enabled:d.enabled,url};
  if(d.credentialMode==='replace'){body.username=d.username;body.password=d.password;}
  else if(d.credentialMode==='clear'){body.username=null;body.password=null;}
  const expectedCredentials=d.credentialMode==='replace'||(d.credentialMode==='keep'&&r.has_credentials);
  entry.error=null;state.mutation=true;render();
  try{
    const updated=haRecord(await request(HA_API,'PATCH',body));
    if(updated.revision<r.revision||updated.enabled!==body.enabled||updated.url!==body.url||updated.has_credentials!==expectedCredentials)throw new Error('unconfirmed MQTT settings');
    applyHaRecord(entry,updated);showToast(t('MQTT-Einstellungen gespeichert.','MQTT settings saved.'));
  }catch(error){
    clearHaSecrets(entry);
    if(error.status===409){entry.error='conflict';entry.blocked=true;}
    else if(error.status===422||error.status===400)entry.error='invalid';
    else{entry.error='uncertain';entry.blocked=true;}
  }finally{state.mutation=false;if(haState===entry&&state.page==='integration')render();}
}
function integrationView() {
  const entry=haState,r=entry.record,d=entry.draft;
  const messages={load:t('MQTT-Einstellungen konnten nicht geladen werden.','MQTT settings could not be loaded.'),url:t('Gib eine private MQTT-Broker-IP ohne Anmeldedaten oder Pfad ein.','Enter a private MQTT broker IP address without credentials or path.'),authority:t('Bei einem Brokerwechsel müssen gespeicherte Anmeldedaten ersetzt oder entfernt werden.','Changing the broker requires replacing or clearing stored credentials.'),credentials:t('Gib einen gültigen Benutzernamen und ein Passwort ein.','Enter a valid username and password.'),invalid:t('MQTT-Einstellungen ungültig. Prüfe Adresse und Anmeldedaten.','Invalid MQTT settings. Check the address and credentials.'),conflict:t('MQTT-Einstellungen wurden geändert. Lade den gespeicherten Stand neu und prüfe ihn.','MQTT settings changed. Reload and review the stored settings.'),uncertain:t('Speichern nicht bestätigt. Lade den gespeicherten Stand neu, bevor du es erneut versuchst.','Save not confirmed. Reload the stored settings before trying again.')};
  if(!r&&!entry.loading&&!entry.error)queueMicrotask(()=>{if(haState===entry&&state.page==='integration')loadHaSettings();});
  const refresh=button(t('Gespeicherte Einstellungen neu laden','Reload stored settings'),loadHaSettings,{disabled:entry.loading||state.mutation});
  const info=element('div',{className:'ha-settings-status'},paragraph(entry.loading?t('Einstellungen werden geladen…','Loading settings…'):entry.error?messages[entry.error]:'',entry.error?'source-error':'muted small'));
  info.setAttribute('role','status');
  let settings=null;
  if(r&&d){
    const locked=entry.blocked||entry.loading||state.mutation;
    const disarm=()=>{d.enabled=false;const box=document.querySelector('#ha-enabled');if(box)box.checked=false;};
    const credentials=element('select',{id:'ha-credentials',disabled:locked,onChange:event=>{d.credentialMode=event.target.value;clearHaSecrets(entry);disarm();render();}},
      element('option',{value:'keep'},r.has_credentials?t('Gespeicherte Anmeldedaten behalten','Keep stored credentials'):t('Ohne Anmeldedaten','No credentials')),
      element('option',{value:'replace'},t('Anmeldedaten eingeben / ersetzen','Enter / replace credentials')),
      element('option',{value:'clear'},t('Anmeldedaten entfernen','Clear credentials')));credentials.value=d.credentialMode;
    const locale=haStatuses[r.status][language==='de'?0:1];
    settings=element('div',{className:'form-area ha-settings'},
      element('section',{className:'section'},element('h2',{},t('Gespeicherter Status','Stored status')),element('p',{className:'readout-label'},locale),
        paragraph(t('Der Status zeigt die letzte bekannte Übermittlung, keine dauerhafte Verbindung.','Status reflects the last known delivery, not a continuous connection.'),'muted small'),
        r.cleanup_pending?paragraph(t('Ausstehende Bereinigung: ','Pending cleanup items: ')+r.cleanup_pending,'notice'):null),
      element('section',{className:'section'},element('h2',{},t('MQTT-Broker','MQTT broker')),
        field(t('MQTT-Broker-URL','MQTT broker URL'),'ha-url',d.url,v=>{d.url=v;if((v.trim()?brokerUrl(v.trim()):null)!==r.url)disarm();},{disabled:locked,maxlength:256,placeholder:'mqtt://192.168.1.20',autocomplete:'off',spellcheck:'false'}),
        paragraph(t('Private IP-Adresse mit mqtt:// oder mqtts://, optional Port. Kein Pfad, Hostname oder Zugangsdaten in der URL. mqtt:// ist unverschlüsselt; mqtts:// prüft das Zertifikat für die IP-Adresse.','Private IP address with mqtt:// or mqtts:// and optional port. No path, hostname or credentials in the URL. mqtt:// is unencrypted; mqtts:// verifies the certificate for the IP address.'),'muted small'),
        element('div',{className:'field'},element('label',{for:'ha-credentials'},t('Anmeldedaten','Credentials')),credentials),
        r.has_credentials?paragraph(t('Anmeldedaten gespeichert; sie werden nicht angezeigt.','Credentials are stored; they are not displayed.'),'muted small'):null,
        d.credentialMode==='replace'?[field(t('MQTT-Benutzername','MQTT username'),'ha-username',d.username,v=>{d.username=v;disarm();},{disabled:locked,maxlength:128,autocomplete:'off'}),field(t('MQTT-Passwort','MQTT password'),'ha-password',d.password,v=>{d.password=v;disarm();},{type:'password',disabled:locked,maxlength:256,autocomplete:'new-password'})]:null,
        checkbox(t('Home Assistant MQTT aktivieren','Enable Home Assistant MQTT'),'ha-enabled',d.enabled,v=>{d.enabled=v;},locked),
        paragraph(t('Global deaktiviert, bis du es ausdrücklich aktivierst und speicherst. Bei Änderungen am Broker oder den Anmeldedaten wird die Freigabe zurückgesetzt. Nur ausdrücklich aufgenommene Zähler mit geeigneten bestätigten Messungen werden veröffentlicht.','Globally disabled until explicitly enabled and saved. Editing the broker or credentials resets the draft authorization. Only explicitly included meters with eligible confirmed readings are published.'),'muted small'),
        paragraph(t('Nur die freigegebene V2-Messrichtlinie für acht bestätigte Walzen ohne Zeiger kann nach bestandenen Prüfungen Messwerte veröffentlichen. Aktivieren speichert nur die Freigabe; es garantiert keine Home-Assistant-Entitäten oder neue Ausgabe.','Only the approved V2 measurement policy for eight confirmed rollers without dials can publish readings after all checks pass. Enabling saves authorization only; it does not guarantee Home Assistant entities or new output.'),'notice'),
        element('div',{className:'form-footer ha-actions'},refresh,button(t('MQTT-Einstellungen speichern','Save MQTT settings'),saveHaSettings,{className:'primary',disabled:locked}))));
  }
  return element('div',{className:'detail'},element('header',{className:'detail-head'},element('h1',{},'Home Assistant Integration'),paragraph(t('Optional · lokale MQTT-Ausgabe','Optional · local MQTT output'))),element('div',{className:'content'},info,settings??refresh));
}
function renderFormAlert() {
  const inConfig=state.page==="meter"&&state.tab==="config"&&!!state.record;
  const inWizard=state.page==="wizard"&&!!state.wizard;
  const uncertain=inConfig&&state.uncertainSaves.has(state.record.id);
  const uncertainCreate=inWizard&&state.wizard.uncertain;
  const error=uncertain?(state.formError==="reference_readback"?"reference_readback":"uncertain"):uncertainCreate?"create_uncertain":(inConfig||inWizard)?state.formError:null;
  const key=error?language+":"+error:"";
  if(formAlert.dataset.key===key)return;
  formAlert.dataset.key=key;
  formAlert.classList.toggle("show",!!error);
  formAlert.replaceChildren(...(error?[element("p",{},formErrorMessage(error)),
    ...(uncertain||uncertainCreate?[button(t("Neu laden und prüfen","Reload and review"),()=>location.reload())]:[])]:[]));
}

function render() {
  const detailKey=[state.page,state.selectedId,state.tab,state.tab==="config"?state.configStep:null,state.wizard?.step??null].join(":");
  const currentScroller=()=>workspace.querySelector("#meter-panel")||workspace.querySelector(".wizard,.detail");
  const previous=currentScroller();
  const previousScroll=previous?.dataset.viewKey===detailKey?previous.scrollTop:0;
  renderHeader();
  workspace.setAttribute("aria-busy",String(state.loading||state.mutation));
  workspace.querySelector(".reading-panel")?.disposeRefresh?.();
  workspace.querySelector(".learning-panel,.learning-settings")?.disposeLearning?.();
  stopLearningBadge?.();stopLearningBadge=null;
  workspace.replaceChildren(state.page==="wizard"&&state.wizard?wizardView():element("div",{className:"layout"},meterNavigation(),state.page==="integration"?integrationView():state.page==="learning-settings"?learningSettings({meters:state.meters,language,resourceUrl:appUrl,isCurrent:()=>state.page==="learning-settings",onOpenMeter:id=>selectMeter(id,{tab:"learning"})}):detailView()));
  const detail=currentScroller();if(detail){detail.dataset.viewKey=detailKey;detail.scrollTop=previousScroll;}
  const dialog=meterActionDialog();if(dialog){workspace.append(dialog);dialog.showModal();}
  renderFormAlert();
}
workspace.addEventListener("click",event=>{if(event.target.closest(".meter-menu"))return;for(const panel of workspace.querySelectorAll(".meter-menu-panel"))panel.hidden=true;for(const trigger of workspace.querySelectorAll(".meter-menu-trigger"))trigger.setAttribute("aria-expanded","false");});
window.addEventListener("hashchange",()=>{applyRoute();});
loadMeters();
