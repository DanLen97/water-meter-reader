const { test } = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");

const web = path.resolve(__dirname, "../../web");
const initial = {id:"11111111-1111-4111-8111-111111111111",name:"Hauptwasserzähler",mode:"demo",baseline_m3:"124.683"};
async function fixture(options={}) {
  const meterRecords = new Map(options.empty?[]:[[initial.id,{...initial}]]);
  const calls = []; let failPatch=false,uncertainPatch=false,failCreate=false,failList=!!options.failList,mismatchDetail=!!options.mismatchDetail;
  const server = http.createServer(async (req,res)=>{
    const reply = (status,value)=>{res.writeHead(status,{"Content-Type":"application/json"});res.end(JSON.stringify(value));};
    const url = new URL(req.url,"http://127.0.0.1");
    res.setHeader("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
    if (url.pathname === "/api/v1/meters" && req.method === "GET") {if(failList){failList=false;return reply(503,{detail:"temporary failure"});}return reply(200,{meters:[...meterRecords.values()]});}
    if (url.pathname === "/api/v1/meters" && req.method === "POST") {
      const chunks=[];for await(const chunk of req)chunks.push(chunk);
      const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      if(failCreate){failCreate=false;return reply(422,{detail:"simulated rejection"});}
      const record={id:"22222222-2222-4222-8222-222222222222",mode:"demo",...body};meterRecords.set(record.id,record);return reply(201,record);
    }
    if (url.pathname.startsWith("/api/v1/meters/") && req.method === "PATCH") {
      const id=decodeURIComponent(url.pathname.slice("/api/v1/meters/".length));
      const chunks=[]; for await(const chunk of req)chunks.push(chunk);
      const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      if(failPatch){failPatch=false;return reply(422,{detail:"simulated rejection"});}
      const previous=meterRecords.get(id);if(!previous)return reply(404,{detail:"not found"});
      const updated={...previous,...body};meterRecords.set(id,updated);if(uncertainPatch){uncertainPatch=false;return reply(503,{detail:"simulated uncertain result"});}return reply(200,updated);
    }
    if (url.pathname.startsWith("/api/v1/meters/") && req.method === "GET") {
      const meter=meterRecords.get(decodeURIComponent(url.pathname.slice("/api/v1/meters/".length)));
      if(mismatchDetail&&meter){mismatchDetail=false;return reply(200,{...meter,id:"33333333-3333-4333-8333-333333333333"});}
      return meter?reply(200,meter):reply(404,{error:"not_found"});
    }
    const assets={"/":"index.html","/index.html":"index.html","/app.js":"app.js","/styles.css":"styles.css"};
    const asset=assets[url.pathname];
    if(asset){try {const data=await fs.readFile(path.join(web,asset));res.writeHead(200,{"Content-Type":asset.endsWith(".js")?"text/javascript":asset.endsWith(".css")?"text/css":"text/html"});return res.end(data);}catch{return reply(404,{error:"asset_not_found"});}}
    reply(404,{error:"not_found"});
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  return {server,origin:"http://127.0.0.1:"+server.address().port,meterRecords,calls,setFailPatch:()=>{failPatch=true},setUncertainPatch:()=>{uncertainPatch=true},setFailCreate:()=>{failCreate=true},close:()=>new Promise(resolve=>server.close(resolve))};
}
async function withPage(width,language,run,fixtureOptions={}){
  const f=await fixture(fixtureOptions);
  const options={headless:true};
  if(process.env.PLAYWRIGHT_EXECUTABLE)options.executablePath=process.env.PLAYWRIGHT_EXECUTABLE;
  const browser=await chromium.launch(options);
  try{
    const page=await browser.newPage({viewport:{width,height:900},locale:language,colorScheme:"light"});
    page.setDefaultTimeout(5000); const errors=[],external=[];
    page.on("pageerror",error=>errors.push(String(error)));
    await page.route("**/*",route=>{if(route.request().url().startsWith(f.origin+"/"))return route.continue();/* Windows antivirus may inject this URL into an HTTP document. Abort it too; only omit the known host from application-initiated URL assertions. */ if(!(process.platform==="win32"&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==="1"&&new URL(route.request().url()).hostname==="me.kis.v2.scr.kaspersky-labs.com"))external.push(route.request().url());return route.abort();});
    await page.goto(f.origin+"/");
    await run({page,...f});
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1,"unexpected horizontal overflow");
  }finally{await browser.close();await f.close();}
}
test("loads persisted demo meter and shows exact baseline without inventing a reading",async()=>{
  await withPage(1200,"de-DE",async({page})=>{
    await page.getByRole("heading",{name:"Hauptwasserzähler",exact:true}).waitFor();
    assert.match(await page.getByText("124,683 m³",{exact:true}).first().innerText(),/124,683/);
    await page.getByText("Noch keine bestätigte Messung",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Verlauf",exact:true}).click();
    await page.getByText("Keine Messungen vorhanden.",{exact:true}).waitFor();
  });
});


test("edits a demo baseline exactly, stays in configuration, and keeps a failed draft",async()=>{
  await withPage(320,"de-DE",async({page,calls,setFailPatch})=>{
    await page.getByRole("tab",{name:"Konfiguration"}).click();
    const name=page.getByLabel("Zählername");
    const baseline=page.getByLabel("Manueller Demo-Ausgangswert (m³)");
    await name.fill("Test Wasser");
    await baseline.fill("9223372036854,775808");
    const saveButton=page.getByRole("button",{name:"Speichern",exact:true});
    const originalPosition=await saveButton.boundingBox();
    await saveButton.click();
    await page.getByText("Gib einen gültigen nichtnegativen Dezimalwert mit höchstens sechs Nachkommastellen ein.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    assert.deepEqual(await saveButton.boundingBox(),originalPosition,"validation must not move form controls");
    await baseline.fill("9223372036854,775807");
    setFailPatch();
    await page.getByRole("button",{name:"Speichern",exact:true}).click();
    await page.getByText("Speichern fehlgeschlagen. Die Änderungen bleiben erhalten.",{exact:true}).waitFor();
    assert.equal(await baseline.inputValue(),"9223372036854,775807");
    await page.getByRole("button",{name:"Speichern",exact:true}).click();
    await page.getByText("Änderungen gespeichert.",{exact:true}).waitFor();
    assert.deepEqual(calls.map(c=>c.body),[
      {name:"Test Wasser",baseline_m3:"9223372036854.775807"},
      {name:"Test Wasser",baseline_m3:"9223372036854.775807"}
    ]);
    assert.equal(await page.getByRole("tab",{name:"Konfiguration"}).getAttribute("aria-selected"),"true");
    assert.equal(await name.inputValue(),"Test Wasser");
    await page.reload();
    await page.getByRole("heading",{name:"Test Wasser",exact:true}).waitFor();
    await page.getByText("9223372036854,775807 m³",{exact:true}).waitFor();
  });
});


test("new demo meter is created only after the required wizard steps, with no HTML injection",async()=>{
  await withPage(320,"en-US",async({page,calls,setFailCreate})=>{
    const malicious="<img src=x onerror=alert(1)>";
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByText("Enter a meter name of 1–100 characters.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByLabel("Meter name").fill(malicious);
    await page.getByRole("button",{name:"Cancel",exact:true}).click();
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByLabel("Meter name").fill(malicious);
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Manual demo baseline (m³)").fill("0.000001");
    await page.getByRole("button",{name:"Back",exact:true}).click();
    assert.equal(await page.getByLabel("Meter name").inputValue(),malicious);
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.getByLabel("Manual demo baseline (m³)").inputValue(),"0.000001");
    assert.equal(calls.length,0);
    setFailCreate();
    await page.getByRole("button",{name:"Add demo meter",exact:true}).click();
    await page.getByText("Creation failed. Your setup is retained.",{exact:true}).waitFor();
    assert.equal(await page.getByLabel("Manual demo baseline (m³)").inputValue(),"0.000001");
    await page.getByRole("button",{name:"Add demo meter",exact:true}).click();
    await page.getByRole("heading",{name:malicious,exact:true}).waitFor();
    assert.equal(await page.locator("img").count(),0);
    assert.deepEqual(calls.map(c=>c.body),[
      {name:malicious,baseline_m3:"0.000001"},
      {name:malicious,baseline_m3:"0.000001"}
    ]);
    await page.reload();
    await page.getByLabel("Select water meter").selectOption("22222222-2222-4222-8222-222222222222");
    await page.getByRole("heading",{name:malicious,exact:true}).waitFor();
    await page.getByText("0.000001 m³",{exact:true}).waitFor();
  });
});


test("recovers list and mismatched detail responses, with accessible preferences and no integration calls",async()=>{
  await withPage(400,"fr-FR",async({page,calls})=>{
    await page.getByRole("heading",{name:"Unable to load meters"}).waitFor();
    await page.getByRole("button",{name:"Retry",exact:true}).click();
    await page.getByRole("heading",{name:"Unable to load meters"}).waitFor();
    await page.getByRole("button",{name:"Retry",exact:true}).click();
    await page.getByRole("heading",{name:"Hauptwasserzähler",exact:true}).waitFor();
    await page.getByLabel("Language").selectOption("de");
    await page.getByRole("tab",{name:"Übersicht"}).waitFor();
    await page.getByRole("button",{name:"Design wechseln"}).click();
    assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
    await page.reload();
    await page.getByRole("tab",{name:"Übersicht"}).waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
    await page.getByRole("button",{name:"Home Assistant Integration"}).click();
    await page.getByText("MQTT wird in dieser Version noch nicht unterstützt. Es werden keine Verbindungen aufgebaut.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByLabel("Wasserzähler auswählen").selectOption(initial.id);
    await page.getByRole("heading",{name:"Hauptwasserzähler",exact:true}).waitFor();
  },{failList:true,mismatchDetail:true});
});


test("an empty installation can add a demo meter without fabricating a baseline or reading",async()=>{
  await withPage(1200,"en-US",async({page,calls})=>{
    await page.getByRole("heading",{name:"No meters",exact:true}).waitFor();
    await page.getByRole("button",{name:"Create demo meter",exact:true}).click();
    await page.getByLabel("Meter name").fill("Uncalibrated");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"Add demo meter",exact:true}).click();
    await page.getByRole("heading",{name:"Uncalibrated",exact:true}).waitFor();
    assert.deepEqual(calls.map(c=>c.body),[{name:"Uncalibrated",baseline_m3:null}]);
    await page.getByText("Not set",{exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Overview"}).focus();
    await page.keyboard.press("ArrowRight");
    assert.equal(await page.getByRole("tab",{name:"Configuration"}).getAttribute("aria-selected"),"true");
    assert.equal(await page.getByLabel("Manual demo baseline (m³)").inputValue(),"");
    await page.keyboard.press("End");
    await page.getByRole("tab",{name:"History"}).click();
    await page.getByText("No readings available.",{exact:true}).waitFor();
  },{empty:true});
});

test("uncertain save requires reloading and checking the stored state before another save",async()=>{
  await withPage(320,"en-US",async({page,calls,setUncertainPatch})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByLabel("Meter name").fill("Possibly saved");
    setUncertainPatch();
    await page.getByRole("button",{name:"Save",exact:true}).click();
    await page.getByText("Save could not be confirmed. Check the stored configuration before retrying.",{exact:true}).waitFor();
    assert.equal(await page.getByRole("button",{name:"Save",exact:true}).isDisabled(),true);
    await page.getByRole("tab",{name:"Overview"}).click();
    await page.getByRole("tab",{name:"Configuration"}).click();
    assert.equal(await page.getByRole("button",{name:"Save",exact:true}).isDisabled(),true);
    assert.equal(calls.length,1);
    await page.getByRole("button",{name:"Reload and review"}).click();
    await page.getByRole("heading",{name:"Possibly saved",exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    assert.equal(await page.getByRole("button",{name:"Save",exact:true}).isDisabled(),false);
  });
});
