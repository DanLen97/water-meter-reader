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
     !(value.baseline_m3 === null || canonicalDecimal(value.baseline_m3) === value.baseline_m3)) {
    throw new Error("invalid meter response");
  }
  return {id:value.id,name:value.name,mode:"demo",baseline_m3:value.baseline_m3};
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
const state = {meters:[],selectedId:null,record:null,page:"meter",tab:"overview",loading:true,error:null,mutation:false,drafts:new Map(),uncertainSaves:new Set(),formError:null,wizard:null};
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
  state.selectedId=id;state.record=null;state.error=null;state.loading=true;state.page="meter";state.tab="overview";state.formError=null;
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
  state.loading=false;state.error=null;state.page="integration";render();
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
function configView(record) {
  const draft=draftFor(record);
  const uncertain=state.uncertainSaves.has(record.id);
  const steps=[t("Bildquelle","Image source"),t("Referenz","Reference"),t("Ziffernwerk","Roller digits"),t("Zeiger","Analog dials"),t("Betrieb","Operation")];
  const stepper=element("nav",{className:"stepper","aria-label":t("Konfigurationsschritte","Configuration steps")},
    steps.map((label,i)=>button("",()=>{},{disabled:i!==4,"aria-current":i===4?"step":"false",title:i!==4?t("Noch nicht verfügbar","Not yet available"):label})));
  [...stepper.children].forEach((node,i)=>node.append(element("span",{},String(i+1)),steps[i]));
  const form=element("form",{className:"form-area",novalidate:"",onSubmit:event=>{event.preventDefault();saveConfiguration(record,draft);}},
    element("h2",{},t("Demo-Konfiguration","Demo configuration")),
    paragraph(t("Bildquelle, Kalibrierung und automatische Erkennung sind in dieser Version noch nicht verfügbar.","Image source, calibration and automatic recognition are not available in this version yet."),"muted small"),
    meterFields(draft),
    element("div",{className:"form-footer"},element("button",{type:"submit",className:"primary",disabled:state.mutation||uncertain},state.mutation?t("Speichert…","Saving…"):t("Speichern","Save"))));
  return element("div",{className:"content"},stepper,form);
}

function selectTab(tab,focus=false) { if(state.mutation)return;state.tab=tab;state.formError=null;render();if(focus)document.getElementById("tab-"+tab)?.focus(); }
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
      paragraph(t("Dieser Zähler dient nur zur lokalen Demonstration. Es werden weder Kamerabilder erfasst noch Messwerte veröffentlicht.","This meter is for local demonstration only. No camera images are captured and no readings are published."),"muted small"),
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
