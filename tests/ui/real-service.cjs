const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const http = require("node:http");
const {createHash} = require("node:crypto");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { chromium } = require("playwright-core");
const root = path.resolve(__dirname, "../..");

// Own a temporary SQLite database and our own loopback-only process. Never
// connect to a user's running deployment, camera or broker.
async function startService(database, fixturePort) {
  // The optional TEST-ONLY seam maps exactly one synthetic private address
  // to our process-local HTTP fixture. It never allows a real LAN connection.
  // Production config validation is unchanged; the actual HTTPX reader,
  // JPEG validation, credentials, API, SQLite and browser are exercised.
  const fixtureScript=`
import importlib, sys, uvicorn
from reader.camera import CameraPolicy, CameraError
module = importlib.import_module("reader.app")
real_fetch = module.fetch_jpeg
port = int(sys.argv[1])
assert 1 <= port <= 65535
async def test_fetch(source, policy, *, timeout_seconds):
    if source["url"] != "http://192.168.10.8/snapshot.jpg":
        raise CameraError("invalid_source", "Unexpected synthetic camera target", 422)
    policy.normalize_url(source["url"])
    return await real_fetch({**source, "url": f"http://127.0.0.1:{port}/snapshot.jpg"},
        CameraPolicy(allow_loopback_for_tests=True), timeout_seconds=timeout_seconds)
module.fetch_jpeg = test_fetch
uvicorn.run(module.create_app(), host="127.0.0.1", port=0, proxy_headers=False, access_log=False)
`;
  const args=fixturePort===undefined?[
    "-m", "uvicorn", "reader.app:app", "--host", "127.0.0.1", "--port", "0",
    "--no-proxy-headers", "--no-access-log"
  ]:["-c",fixtureScript,String(fixturePort)];
  const child = spawn(process.env.WMR_TEST_PYTHON || "python",args,
    {cwd:root,env:{...process.env,WMR_DATABASE:database,WMR_ALLOWED_HOSTS:""},stdio:["ignore","pipe","pipe"]});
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
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(await page.getByText("12.345678 m³",{exact:true}).count(),0);
    assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
    await page.getByLabel("Select water meter").selectOption(unicodeMeter.id);
    await page.getByRole("heading",{name:"Kitchen",exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel("Meter name").fill("Synthetic browser meter");
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:syntheticJpeg(400,300,[40,90,120])});
    await page.getByRole("img",{name:"Reference image"}).waitFor();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Digits before decimal").selectOption("0");
    await page.getByLabel("Digits after decimal").selectOption("6");
    for(let i=0;i<6;i++)await page.getByRole("button",{name:"Add digit",exact:true}).click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Skip pointers",exact:true}).click();
    await page.getByLabel("Manual baseline (m³)").fill("0.000001");
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByRole("button",{name:"Reviewed & create",exact:true}).click();
    await page.getByRole("heading",{name:"Synthetic browser meter",exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    assert.equal(await page.getByLabel("Manual baseline (m³)").inputValue(),"0.000001");
    await page.locator('#baseline-editor-summary').click();
    await page.getByLabel("Manual baseline (m³)").fill("9223372036854.775807");
    await page.getByRole("button",{name:"Save",exact:true}).click();
    await page.getByText("Changes saved.",{exact:true}).waitFor();
    const payload=await (await fetch(service.origin+"/api/v1/meters")).json();
    const meter=payload.meters.find(m=>m.name==="Synthetic browser meter");
    assert.equal(meter?.mode,"demo");
    assert.equal(meter?.baseline_m3,"9223372036854.775807");
    const config=await (await fetch(service.origin+"/api/v1/meters/"+meter.id+"/configuration")).json();
    assert.deepEqual(config.digits.map(x=>x.exponent),[-1,-2,-3,-4,-5,-6]);
    await service.stop();
    service=await startService(database);
    await page.goto(service.origin+"/");
    await page.getByLabel("Select water meter").selectOption(meter.id);
    await page.getByRole("heading",{name:"Synthetic browser meter",exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(await page.getByText("9223372036854.775807 m³",{exact:true}).count(),0);
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth)<=321);
  }finally{
    if(browser)await browser.close();
    if(service)await service.stop();
    await fs.rm(directory,{recursive:true,force:true});
  }
});

function syntheticJpeg(width,height,color,orientation=1) {
  return execFileSync(process.env.WMR_TEST_PYTHON||"python",["-c",
    "import sys; from PIL import Image; exif=Image.Exif(); exif[274]=int(sys.argv[6]); Image.new('RGB',(int(sys.argv[1]),int(sys.argv[2])),tuple(map(int,sys.argv[3:6]))).save(sys.stdout.buffer,'JPEG',exif=exif)",
    String(width),String(height),...color.map(String),String(orientation)],{cwd:root,timeout:10000});
}

test("real local camera API and browser persist source and independent reference without any real-network capture",{timeout:60000},async()=>{
  const directory=await fs.mkdtemp(path.join(os.tmpdir(),"wmr-camera-ui-test-"));
  const database=path.join(directory,"demo.sqlite3");
  let service,browser,fixture;
  const captured=syntheticJpeg(4,3,[32,90,150],6),reference=syntheticJpeg(5,4,[180,60,30],6);
  const received=[];let healthy=true;
  const authorization="Basic "+Buffer.from("fixture-user:fixture-password").toString("base64");
  try{
    fixture=http.createServer((request,response)=>{
      received.push({path:request.url,method:request.method,auth:request.headers.authorization});
      if(!healthy||request.url!=="/snapshot.jpg"||request.headers.authorization!==authorization){response.writeHead(401);response.end();return;}
      response.writeHead(200,{"Content-Type":"image/jpeg","Content-Length":captured.length});response.end(captured);
    });
    await new Promise((resolve,reject)=>{fixture.once("error",reject);fixture.listen(0,"127.0.0.1",resolve);});
    const port=fixture.address().port;
    service=await startService(database,port);
    browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE}:{})});
    const page=await browser.newPage({viewport:{width:320,height:900},locale:"en-US",colorScheme:"light"});
    page.setDefaultTimeout(5000);const errors=[],external=[];
    page.on("pageerror",error=>errors.push(String(error)));
    await page.route("**/*",route=>{
      const url=route.request().url();if(url.startsWith(service.origin+"/"))return route.continue();
      if(!(process.platform==="win32"&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==="1"&&new URL(url).hostname==="me.kis.v2.scr.kaspersky-labs.com"))external.push(url);
      return route.abort();
    });
    await page.goto(service.origin+"/");
    await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    const meter=(await (await fetch(service.origin+"/api/v1/meters")).json()).meters[0];
    assert.equal(meter.source_id,null);
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByRole("button",{name:"New camera source"}).click();
    await page.getByLabel("Camera name").fill("Controlled camera");
    await page.getByLabel("Snapshot URL").fill("http://192.168.10.8/snapshot.jpg");
    await page.getByLabel("Credentials",{exact:true}).selectOption("replace");
    await page.getByLabel("Camera username").fill("fixture-user");
    await page.getByLabel("Camera password").fill("fixture-password");
    await page.getByRole("button",{name:"Save camera source"}).click();
    await page.getByText("Camera source saved.",{exact:true}).waitFor();
    await page.getByRole("button",{name:"Save camera source"}).waitFor({state:"hidden"});
    const publicResponse=await fetch(service.origin+"/api/v1/sources");
    const publicText=await publicResponse.text();const source=JSON.parse(publicText).sources[0];
    assert.deepEqual(source,{id:source.id,name:"Controlled camera",url:"http://192.168.10.8/snapshot.jpg",has_credentials:true,revision:0});
    assert(!publicText.includes("fixture-password")&&!publicText.includes("fixture-user"));
    assert.equal(await page.locator("input[type=password]").count(),0);
    const picker=page.getByLabel("Camera source",{exact:true});
    await picker.selectOption(source.id);
    await page.getByRole("button",{name:"Save assignment"}).click();
    await page.getByText("Camera assignment saved.",{exact:true}).waitFor();
    assert.equal(received.length,0,"no automatic camera capture");
    await page.getByRole("button",{name:"Test camera",exact:true}).click();
    const cameraImage=page.getByRole("img",{name:"Camera test image"});
    await cameraImage.waitFor();assert.equal(await cameraImage.evaluate(img=>img.naturalWidth),3);
    assert.equal(await cameraImage.evaluate(img=>img.naturalHeight),4);
    assert.deepEqual(received,[{path:"/snapshot.jpg",method:"GET",auth:authorization}]);
    const refPath=`/api/v1/meters/${meter.id}/reference`;
    assert.equal((await fetch(service.origin+refPath)).status,404,"capture must not create reference");
    healthy=false;await page.getByRole("button",{name:"Test camera",exact:true}).click();
    await page.getByText("Camera authentication failed. Check the stored credentials.",{exact:true}).waitFor();
    assert.equal(await cameraImage.count(),0);assert.equal(received.length,2);
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByText("No reference image stored.",{exact:true}).waitFor();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"independent-synthetic.jpg",mimeType:"image/jpeg",buffer:reference});
    assert.equal((await fetch(service.origin+refPath)).status,404,"selection is not storage");
    await page.getByRole("button",{name:"Store reference",exact:true}).click();
    await page.getByText("Reference image stored.",{exact:true}).waitFor();
    const stored=page.getByRole("img",{name:"Reference image"});await stored.waitFor();
    assert.equal(await stored.getAttribute("viewBox"),"0 0 4 5");
    const verifyReference=async()=>{
      const result=await fetch(service.origin+refPath);assert.equal(result.status,200);
      assert.equal(result.headers.get("etag"),`"${createHash("sha256").update(reference).digest("hex")}"`);
      assert.equal(result.headers.get("x-wmr-image-width"),"4");assert.equal(result.headers.get("x-wmr-image-height"),"5");
      assert.deepEqual(Buffer.from(await result.arrayBuffer()),reference);
    };
    await verifyReference();
    assert.equal((await fetch(service.origin+refPath,{method:"POST",headers:{"Content-Type":"image/jpeg","X-WMR-Upload":"1"},body:Buffer.from("invalid")})).status,422);
    await verifyReference();
    await page.getByRole("tab",{name:"Overview"}).click();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(await page.getByText("12.345678 m³",{exact:true}).count(),0);
    await service.stop();service=await startService(database,port);
    await page.goto(service.origin+"/");
    await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByRole("option",{name:"Controlled camera",exact:true}).waitFor({state:"attached"});
    assert.equal(await picker.inputValue(),source.id);
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();await stored.waitFor();
    assert.equal(await stored.getAttribute("viewBox"),"0 0 4 5");await verifyReference();
    assert.equal(received.length,2,"restart/reference never captures automatically");
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth)<=321);
  }finally{
    if(browser)await browser.close();if(service)await service.stop();
    if(fixture)await new Promise(resolve=>fixture.close(resolve));
    await fs.rm(directory,{recursive:true,force:true});
  }
});

// Keep this actual browser/API test globally disabled throughout. The
// dedicated MQTT protocol tests cover explicitly qualified synthetic output.
test("real local Home Assistant settings persist masked credentials while disabled",{timeout:60000},async()=>{
  const directory=await fs.mkdtemp(path.join(os.tmpdir(),"wmr-mqtt-ui-test-"));
  const database=path.join(directory,"demo.sqlite3");
  let service,browser;
  try{
    service=await startService(database);
    browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE}:{})});
    const page=await browser.newPage({viewport:{width:320,height:900},locale:"en-US",colorScheme:"dark"});
    page.setDefaultTimeout(5000);
    const errors=[],external=[];
    page.on("pageerror",error=>errors.push(String(error)));
    await page.route("**/*",route=>{
      const url=route.request().url();if(url.startsWith(service.origin+"/"))return route.continue();
      if(!(process.platform==="win32"&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==="1"&&new URL(url).hostname==="me.kis.v2.scr.kaspersky-labs.com"))external.push(url);
      return route.abort();
    });
    const read=async()=>{
      const response=await fetch(service.origin+"/api/v1/home-assistant");
      assert(response.ok);
      const text=await response.text();
      assert(!text.includes("synthetic-user")&&!text.includes("synthetic-secret"));
      return JSON.parse(text);
    };
    const open=async()=>{
      await page.goto(service.origin+"/");
      await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
      await page.getByRole("button",{name:"Home Assistant Integration"}).click();
      await page.getByLabel("Enable Home Assistant MQTT").waitFor();
      assert.equal(await page.getByLabel("Enable Home Assistant MQTT").isChecked(),false);
    };
    await open();
    assert.deepEqual(await read(),{revision:0,enabled:false,url:null,has_credentials:false,cleanup_pending:0,status:"disabled"});
    await page.getByLabel("MQTT broker URL").fill("mqtt://192.168.10.8:1883");
    await page.getByLabel("Credentials").selectOption("replace");
    await page.getByLabel("MQTT username").fill("synthetic-user");
    await page.getByLabel("MQTT password").fill("synthetic-secret");
    await page.getByRole("button",{name:"Save MQTT settings"}).click();
    await page.getByText("MQTT settings saved.",{exact:true}).waitFor();
    assert.deepEqual(await read(),{revision:1,enabled:false,url:"mqtt://192.168.10.8",has_credentials:true,cleanup_pending:0,status:"disabled"});
    assert.equal(await page.getByLabel("MQTT password").count(),0);
    await service.stop();service=await startService(database);await open();
    assert.equal(await page.getByLabel("MQTT broker URL").inputValue(),"mqtt://192.168.10.8");
    assert.equal(await page.getByLabel("MQTT password").count(),0);
    await page.getByLabel("Credentials").selectOption("clear");
    await page.getByRole("button",{name:"Save MQTT settings"}).click();
    await page.getByText("MQTT settings saved.",{exact:true}).waitFor();
    assert.deepEqual(await read(),{revision:2,enabled:false,url:"mqtt://192.168.10.8",has_credentials:false,cleanup_pending:0,status:"disabled"});
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  }finally{
    if(browser)await browser.close();
    if(service)await service.stop();
    await fs.rm(directory,{recursive:true,force:true});
  }
});
