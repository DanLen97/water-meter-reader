const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { chromium } = require("playwright-core");
const root = path.resolve(__dirname, "../..");

// Own a temporary SQLite database and our own loopback-only process. Never
// connect to a user's running deployment, camera or broker.
async function startService(database) {
  const child = spawn(process.env.WMR_TEST_PYTHON || "python", [
    "-m", "uvicorn", "reader.app:app", "--host", "127.0.0.1", "--port", "0",
    "--no-proxy-headers", "--no-access-log"
  ], {cwd:root,env:{...process.env,WMR_DATABASE:database,WMR_ALLOWED_HOSTS:""},stdio:["ignore","pipe","pipe"]});
  let log="", spawnError;
  child.on("error", error=>{spawnError=error;});
  for(const stream of [child.stdout,child.stderr]) stream.on("data", chunk=>{log=(log+String(chunk)).slice(-8192);});
  const stopped = new Promise(resolve=>child.once("close",resolve));
  const stop = async()=>{
    if(child.exitCode===null&&!spawnError){child.kill();}
    await stopped;
  };
  try {
    const deadline=Date.now()+15000;
    while(Date.now()<deadline) {
      if(spawnError||child.exitCode!==null)throw new Error(`synthetic service failed: ${spawnError||log}`);
      const port=/Uvicorn running on http:\/\/127\.0\.0\.1:(\d+)/.exec(log)?.[1];
      if(port){
        const origin=`http://127.0.0.1:${port}`;
        try{const response=await fetch(origin+"/healthz",{signal:AbortSignal.timeout(1000)});if(response.ok)return {origin,stop};}catch{/* startup still pending */}
      }
      await delay(50);
    }
    throw new Error(`synthetic service readiness timeout: ${log}`);
  }catch(error){await stop();throw error;}
}

test("real app serves the private demo workspace and persists browser-created configuration across process restart",{timeout:60000},async()=>{
  const directory=await fs.mkdtemp(path.join(os.tmpdir(),"wmr-ui-test-"));
  const database=path.join(directory,"demo.sqlite3");
  let service,browser;
  try{
    service=await startService(database);
    // Direct API clients must not be able to persist a name that breaks the
    // browser's canonical record validation for the entire meter list.
    const unicodeResponse=await fetch(service.origin+"/api/v1/meters",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name:"\ufeff\u2003Kitchen\u00a0\ufeff",baseline_m3:null})
    });
    assert.equal(unicodeResponse.status,201);
    const unicodeMeter=await unicodeResponse.json();
    assert.equal(unicodeMeter.name,"Kitchen");
    browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE}:{})});
    const page=await browser.newPage({viewport:{width:320,height:900},locale:"en-US",colorScheme:"dark"});
    page.setDefaultTimeout(5000);
    const errors=[],external=[];
    page.on("pageerror",error=>errors.push(String(error)));
    await page.route("**/*",route=>{
      const url=route.request().url();
      if(url.startsWith(service.origin+"/"))return route.continue();
      if(!(process.platform==="win32"&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==="1"&&new URL(url).hostname==="me.kis.v2.scr.kaspersky-labs.com"))external.push(url);
      return route.abort();
    });
    const response=await page.goto(service.origin+"/");
    assert(response?.ok());
    assert.match(response.headers()["content-security-policy"],/script-src 'self'/);
    await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    await page.getByText("12.345678 m³",{exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
    await page.getByLabel("Select water meter").selectOption(unicodeMeter.id);
    await page.getByRole("heading",{name:"Kitchen",exact:true}).waitFor();
    await page.getByText("Not set",{exact:true}).waitFor();
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByLabel("Meter name").fill("Synthetic browser meter");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Manual demo baseline (m³)").fill("0.000001");
    await page.getByRole("button",{name:"Add demo meter",exact:true}).click();
    await page.getByRole("heading",{name:"Synthetic browser meter",exact:true}).waitFor();
    await page.getByText("0.000001 m³",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByLabel("Manual demo baseline (m³)").fill("9223372036854.775807");
    await page.getByRole("button",{name:"Save",exact:true}).click();
    await page.getByText("Changes saved.",{exact:true}).waitFor();
    const payload=await (await fetch(service.origin+"/api/v1/meters")).json();
    const meter=payload.meters.find(m=>m.name==="Synthetic browser meter");
    assert.equal(meter?.mode,"demo");
    assert.equal(meter?.baseline_m3,"9223372036854.775807");
    await service.stop();
    service=await startService(database);
    await page.goto(service.origin+"/");
    await page.getByLabel("Select water meter").selectOption(meter.id);
    await page.getByRole("heading",{name:"Synthetic browser meter",exact:true}).waitFor();
    await page.getByText("9223372036854.775807 m³",{exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth)<=321);
  }finally{
    if(browser)await browser.close();
    if(service)await service.stop();
    await fs.rm(directory,{recursive:true,force:true});
  }
});
