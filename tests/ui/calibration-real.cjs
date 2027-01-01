const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");

const root = path.resolve(__dirname, "../..");
const python = process.env.WMR_TEST_PYTHON || "python";
const meterName = "Synthetic calibrated meter";
const baseline = "12.3";

// No network camera, no private photo. A deliberately asymmetric 640x480 raw
// JPEG, tagged EXIF orientation 6 (90 degrees clockwise), has an upright
// 480x640 reference. Raw bytes must remain intact while calibration rotates.
function syntheticReference() {
  const script = [
    "import sys",
    "from PIL import Image, ImageDraw",
    "image = Image.new('RGB', (640, 480), (215, 216, 205))",
    "draw = ImageDraw.Draw(image)",
    "draw.rectangle((0,0,180,120), fill=(25,85,145))",
    "draw.rectangle((300,100,620,220), fill=(25,25,25))",
    "draw.ellipse((250,260,420,430), fill=(235,235,235), outline=(50,50,50), width=4)",
    "draw.line((335,345,395,300), fill=(180,20,20), width=7)",
    "exif=Image.Exif()",
    "exif[274]=6",
    "image.save(sys.stdout.buffer, 'JPEG', quality=90, exif=exif)"
  ].join("\n");
  return execFileSync(python, ["-c", script], { cwd: root, timeout: 10000 });
}

async function startService(database) {
  // Defense in depth: the test service has no authorized outbound network.
  // Forbid every Python IP socket connection, even if a future regression
  // bypasses the browser's capture-route block. Incoming Uvicorn sockets
  // are unaffected; its HTTP server binds/listens on loopback only.
  const launcher=[
    "import asyncio, socket, uvicorn",
    "def deny_outbound(*args, **kwargs):",
    "    raise PermissionError('outbound connections forbidden in calibration test')",
    "with asyncio.Runner() as runner:",
    "    # Windows initializes its private loopback self-pipe on loop creation.",
    "    # Install the outbound guard before loading the application.",
    "    socket.socket.connect = deny_outbound",
    "    socket.socket.connect_ex = deny_outbound",
    "    server = uvicorn.Server(uvicorn.Config('reader.app:app', host='127.0.0.1', port=0, proxy_headers=False, access_log=False))",
    "    runner.run(server.serve())"
  ].join("\n");
  const child=spawn(python,["-c",launcher],{
    cwd:root,env:{...process.env,WMR_DATABASE:database,WMR_ALLOWED_HOSTS:""},stdio:["ignore","pipe","pipe"]
  });
  let log="",spawnError;
  child.on("error",error=>{spawnError=error;});
  for(const stream of [child.stdout,child.stderr])stream.on("data",chunk=>{log=(log+String(chunk)).slice(-8192);});
  const stopped=new Promise(resolve=>child.once("close",resolve));
  let stopping;
  const stop=()=>stopping??=(async()=>{if(child.exitCode===null&&!spawnError)child.kill();await stopped;})();
  try{
    const deadline=Date.now()+15000;
    while(Date.now()<deadline){
      if(spawnError||child.exitCode!==null)throw new Error("synthetic service startup failed: "+(spawnError||log));
      const port=/Uvicorn running on http:\/\/127\.0\.0\.1:(\d+)/.exec(log)?.[1];
      if(port){
        const origin="http://127.0.0.1:"+port;
        try{const response=await fetch(origin+"/healthz",{signal:AbortSignal.timeout(1000)});if(response.ok)return {origin,stop};}catch{/* startup pending */}
      }
      await delay(50);
    }
    throw new Error("synthetic service readiness timeout: "+log);
  }catch(error){await stop();throw error;}
}
async function withService(width,run) {
  const tmp=path.resolve(os.tmpdir()),directory=await fs.mkdtemp(path.join(tmp,"wmr-calibration-test-"));
  const database=path.join(directory,"calibration.sqlite3");
  let service,browser;
  try{
    service=await startService(database);
    browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE}:{})});
    const page=await browser.newPage({viewport:{width,height:900},locale:"en-US",colorScheme:"light"});
    page.setDefaultTimeout(7500);
    const errors=[],external=[],writes=[];
    page.on("pageerror",error=>errors.push(String(error)));
    page.on("request",request=>{
      if(request.url().startsWith(service.origin+"/api/")&&request.method()!=="GET")writes.push({method:request.method(),path:new URL(request.url()).pathname});
    });
    await page.route("**/*",route=>{
      const url=route.request().url();
      if(url.startsWith(service.origin+"/")){
        // Never forward a capture request, even if a future UI regression
        // tries one. The request listener records it for the failure below.
        if(/^\/api\/v1\/sources\/[^/]+\/capture(?:\/|$)/.test(new URL(url).pathname))return route.abort();
        return route.continue();
      }
      if(!(process.platform==="win32"&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==="1"&&new URL(url).hostname==="me.kis.v2.scr.kaspersky-labs.com"))external.push(url);
      return route.abort();
    });
    const get=async endpoint=>{const response=await fetch(service.origin+endpoint);assert.equal(response.status,200,endpoint);return response.json();};
    const getReference=async id=>{const response=await fetch(service.origin+"/api/v1/meters/"+encodeURIComponent(id)+"/reference");assert.equal(response.status,200);return {headers:response.headers,bytes:Buffer.from(await response.arrayBuffer())};};
    const restart=async()=>{await service.stop();service=await startService(database);await page.goto(service.origin+"/");};
    const overflow=async()=>assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1,"unexpected horizontal overflow");
    await page.goto(service.origin+"/");
    await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    const mutate=async(method,endpoint,body,expectedStatus)=>{const response=await fetch(service.origin+endpoint,{method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});assert.equal(response.status,expectedStatus,endpoint);return response.json();};
    await run({page,get,getReference,restart,overflow,writes,mutate});
    await overflow();
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    assert(!writes.some(w=>w.path.includes("/capture")),"setup must not capture automatically");
  }finally{
    if(browser)await browser.close();
    if(service)await service.stop();
    const resolved=path.resolve(directory);
    if(path.dirname(resolved)!==tmp||!path.basename(resolved).startsWith("wmr-calibration-test-"))throw new Error("unexpected test cleanup path");
    await fs.rm(resolved,{recursive:true,force:true});
  }
}

const action=(page,name)=>page.getByRole("button",{name,exact:true});
async function activeStep(page,name) {
  assert.equal(await action(page,name).getAttribute("aria-current"),"step");
}
async function field(page,label,value) {
  const locator=page.getByLabel(label,{exact:true});
  const tag=await locator.evaluate(node=>node.tagName);
  if(tag==="SELECT") await locator.selectOption(String(value));
  else {await locator.fill(String(value));await page.keyboard.press("Tab");}
}
async function chooseImage(page,bytes) {
  await page.getByLabel("Upload JPEG reference",{exact:true}).setInputFiles({name:"synthetic-exif.jpg",mimeType:"image/jpeg",buffer:bytes});
}
async function next(page,step) {
  await action(page,"Continue").click();await activeStep(page,step);
}
async function blockedNext(page,step){
  const nextButton=action(page,"Continue");
  if(await nextButton.isEnabled())await nextButton.click();
  await activeStep(page,step);
}
async function selectMeter(page,id,name){
  const mobile=page.getByLabel("Select water meter",{exact:true});
  if(await mobile.isVisible())await mobile.selectOption(id);
  else await page.getByRole("button",{name:new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g,"\\$&"))}).first().click();
  await page.getByRole("heading",{name,exact:true}).waitFor();
}
const regionRect=async(page,x,y,width,height)=>{
  await field(page,"X (%)",x);await field(page,"Y (%)",y);
  await field(page,"Width (%)",width);await field(page,"Height (%)",height);
};
const configPath=id=>"/api/v1/meters/"+encodeURIComponent(id)+"/configuration";
async function waitConfig(get,id,predicate){
  const deadline=Date.now()+7500;
  do {
    const config=await get(configPath(id));
    if(predicate(config))return config;
    await delay(25);
  }while(Date.now()<deadline);
  assert.fail("Persisted configuration did not reach expected state");
}
const rect=(x,y,width,height)=>({x,y,width,height});

test("interrupted five-step setup keeps the demo collection unchanged and does not persist the selected image or regions",{timeout:90000},async()=>{
  await withService(320,async({page,get,overflow,writes})=>{
    const before=(await get("/api/v1/meters")).meters;
    await action(page,"New meter").click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await activeStep(page,"1 Image source");
    await field(page,"Meter name","Interrupted synthetic setup");
    await next(page,"2 Reference");
    await blockedNext(page,"2 Reference");
    await chooseImage(page,syntheticReference());
    await next(page,"3 Roller digits");
    await action(page,"Add digit").click();
    await regionRect(page,10,15,15,20);
    await field(page,"Decimal exponent",0);
    await overflow();
    await action(page,"Cancel").click();
    await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    assert.deepEqual((await get("/api/v1/meters")).meters,before);
    assert.deepEqual(writes,[{method:"POST",path:"/api/v1/proposals"}],"only a transient proposal may run; no partial meter, reference or geometry");
  });
});

test("complete wizard stores only explicitly confirmed EXIF-upright geometry and exact baseline, with independent saves and rotation persistence",{timeout:180000},async()=>{
  await withService(1200,async({page,get,getReference,restart,overflow,writes})=>{
    const image=syntheticReference(),digest=createHash("sha256").update(image).digest("hex");
    const before=(await get("/api/v1/meters")).meters.length;
    await action(page,"New meter").click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await field(page,"Meter name",meterName);
    await next(page,"2 Reference");
    await chooseImage(page,image);
    const preview=page.getByRole("img",{name:"Reference image",exact:true});
    await preview.waitFor();
    assert.equal(await preview.getAttribute("viewBox"),"0 0 480 640");
    await action(page,"Rotate 90 degrees clockwise").click();
    assert.equal(await preview.getAttribute("viewBox"),"0 0 640 480");
    await action(page,"Rotate 90 degrees counterclockwise").click();
    assert.equal(await preview.getAttribute("viewBox"),"0 0 480 640");
    await next(page,"3 Roller digits");
    await blockedNext(page,"3 Roller digits");
    await action(page,"Add digit").click();
    await regionRect(page,10,15,15,20);await field(page,"Decimal exponent",1);
    await action(page,"Add digit").click();
    await regionRect(page,30,15,15,20);await field(page,"Decimal exponent",0);
    await action(page,"Move up").click();await action(page,"Move down").click();
    await action(page,"Add digit").click();await action(page,"Remove region").click();
    await next(page,"4 Analog dials");
    await action(page,"Add dial").click();
    await regionRect(page,55,55,25,25);await field(page,"Decimal exponent",-1);
    await field(page,"Center X (%)",67.5);await field(page,"Center Y (%)",67.5);
    await field(page,"Zero X (%)",67.5);await field(page,"Zero Y (%)",56);
    await field(page,"Direction","cw");
    await next(page,"5 Operation");
    await field(page,"Manual baseline (m³)",baseline);
    await field(page,"Interval (s)",300);
    await field(page,"Maximum rate (m³/h)","2.5");
    assert.equal(await page.getByLabel("Frames per attempt",{exact:true}).inputValue(),"2");
    assert.equal(await page.getByLabel("Retries",{exact:true}).inputValue(),"1");
    await field(page,"Frames per attempt",3);
    await field(page,"Retries",2);
    await page.getByRole("checkbox",{name:"Include in Home Assistant",exact:true}).uncheck();
    const finish=action(page,"Add meter");
    if(await finish.isEnabled())await finish.click();
    await activeStep(page,"5 Operation");
    assert.equal((await get("/api/v1/meters")).meters.length,before);
    assert.deepEqual(writes,[{method:"POST",path:"/api/v1/proposals"}],"only a transient proposal may run before explicit confirmation");
    await page.getByRole("checkbox",{name:"Confirm geometry",exact:true}).check();
    await page.getByRole("checkbox",{name:"Confirm baseline",exact:true}).check();
    await finish.click();
    await page.getByRole("heading",{name:meterName,exact:true}).waitFor();
    const list=(await get("/api/v1/meters")).meters;
    assert.equal(list.length,before+1);
    const meter=list.find(m=>m.name===meterName);
    assert(meter);
    assert.deepEqual(writes,[{method:"POST",path:"/api/v1/proposals"},{method:"POST",path:"/api/v1/meters/setup"}]);
    let config=await get(configPath(meter.id));
    assert.deepEqual(config.reference,{digest,width:480,height:640});
    assert.deepEqual(config.orientation,{quarter_turns:0,fine_millidegrees:0});
    assert.deepEqual(config.digits.map(x=>({rect:x.rect,exponent:x.exponent})),[
      {rect:rect(100000,150000,150000,200000),exponent:1},
      {rect:rect(300000,150000,150000,200000),exponent:0}
    ]);
    assert.deepEqual(config.dials.map(x=>({rect:x.rect,exponent:x.exponent,center:x.center,zero:x.zero,direction:x.direction})),[
      {rect:rect(550000,550000,250000,250000),exponent:-1,center:{x:675000,y:675000},zero:{x:675000,y:560000},direction:"cw"}
    ]);
    assert.equal(config.operation.baseline_m3,baseline);
    assert.equal(config.operation.baseline_confirmed,true);
    assert.equal(config.operation.interval_seconds,300);
    assert.equal(config.operation.max_rate_m3_per_hour,"2.5");
    assert.equal(config.operation.frames_per_attempt,3);
    assert.equal(config.operation.retry_count,2);
    assert.equal(config.operation.ha_included,false);
    assert.equal(config.resolution_ml,"100000");
    assert.equal(config.confirmed_geometry_revision,config.geometry_revision);
    assert.equal(config.calibration_status,"confirmed");
    const verifyRaw=async()=>{
      const reference=await getReference(meter.id);
      assert.equal(reference.headers.get("etag"),'"'+digest+'"');
      assert.equal(reference.headers.get("x-wmr-image-width"),"480");
      assert.equal(reference.headers.get("x-wmr-image-height"),"640");
      assert.deepEqual(reference.bytes,image);
    };
    await verifyRaw();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await action(page,"5 Operation").click();
    await field(page,"Interval (s)",420);
    await action(page,"Save").click();
    await activeStep(page,"5 Operation");
    await page.getByRole("button",{name:"Save",exact:true}).waitFor();
    config=await waitConfig(get,meter.id,c=>c.operation.interval_seconds===420);
    assert.equal(config.operation.baseline_m3,baseline);
    assert.equal(config.confirmed_geometry_revision,config.geometry_revision);
    await action(page,"2 Reference").click();
    await action(page,"Rotate 90 degrees clockwise").click();
    await action(page,"Save rotation").click();
    await activeStep(page,"2 Reference");
    config=await waitConfig(get,meter.id,c=>c.orientation.quarter_turns===1);
    assert.deepEqual(config.orientation,{quarter_turns:1,fine_millidegrees:0});
    assert.notEqual(config.confirmed_geometry_revision,config.geometry_revision);
    assert.equal(config.calibration_status,"needs_confirmation");
    assert.deepEqual(config.digits.map(d=>d.rect),[
      rect(650000,100000,200000,150000),rect(650000,300000,200000,150000)
    ]);
    assert.deepEqual(config.dials[0].rect,rect(200000,550000,250000,250000));
    assert.deepEqual(config.dials[0].center,{x:325000,y:675000});
    assert.deepEqual(config.dials[0].zero,{x:440000,y:675000});
    await verifyRaw();
    await restart();
    await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    await selectMeter(page,meter.id,meterName);
    await page.getByRole("tab",{name:"Configuration"}).click();
    await action(page,"2 Reference").click();
    await activeStep(page,"2 Reference");
    await preview.waitFor();
    assert.equal(await preview.getAttribute("viewBox"),"0 0 640 480");
    const restored=await get(configPath(meter.id));
    assert.deepEqual(restored.orientation,config.orientation);
    assert.deepEqual(restored.digits,config.digits);
    assert.deepEqual(restored.dials,config.dials);
    assert.notEqual(restored.confirmed_geometry_revision,restored.geometry_revision);
    assert.equal(restored.calibration_status,"needs_confirmation");
    await verifyRaw();
    await action(page,"3 Roller digits").click();
    await page.locator(".region-list").getByRole("button",{name:"Digit 1",exact:true}).click();
    assert.equal(Number(await page.getByLabel("X (%)",{exact:true}).inputValue()),65);
    assert.equal(Number(await page.getByLabel("Y (%)",{exact:true}).inputValue()),10);
    // Exercise both real pointer hit targets on the rotated image, then use
    // exact fields for the literal stored geometry (mouse pixels are discrete).
    const moving=page.locator('.calibration-canvas [data-gesture="move"][aria-label="Region overlay: Digit 1"]');
    await moving.scrollIntoViewIfNeeded();
    let box=await moving.boundingBox();assert(box&&box.width>15);
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width/2-8,box.y+box.height/2,{steps:4});
    await page.mouse.up();
    assert(Number(await page.getByLabel("X (%)",{exact:true}).inputValue())<65);
    const resize=page.locator('.calibration-canvas [data-gesture="resize"]');
    await resize.scrollIntoViewIfNeeded();box=await resize.boundingBox();assert(box);
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width/2-8,box.y+box.height/2,{steps:4});
    await page.mouse.up();
    assert(Number(await page.getByLabel("Width (%)",{exact:true}).inputValue())<20);
    await field(page,"X (%)",64);
    await field(page,"Y (%)",10);
    await field(page,"Width (%)",19);
    await field(page,"Height (%)",15);
    await action(page,"Save").click();
    await activeStep(page,"3 Roller digits");
    config=await waitConfig(get,meter.id,c=>c.digits[0].rect.x===640000);
    assert.deepEqual(config.digits[0].rect,rect(640000,100000,190000,150000));
    assert.equal(config.operation.baseline_m3,baseline);
    assert.equal(config.calibration_status,"needs_confirmation");
    await action(page,"4 Analog dials").click();
    await page.locator(".region-list").getByRole("button",{name:"Dial 1",exact:true}).click();
    await field(page,"Direction","ccw");
    await action(page,"Save").click();
    await activeStep(page,"4 Analog dials");
    config=await waitConfig(get,meter.id,c=>c.dials[0].direction==="ccw");
    assert.equal(config.dials[0].direction,"ccw");
    assert.notEqual(config.confirmed_geometry_revision,config.geometry_revision);
    await action(page,"5 Operation").click();
    assert.equal(await page.getByLabel("Manual baseline (m³)",{exact:true}).inputValue(),baseline);
    await action(page,"Confirm geometry").click();
    config=await waitConfig(get,meter.id,c=>c.calibration_status==="confirmed");
    assert.equal(config.confirmed_geometry_revision,config.geometry_revision);
    assert.equal(config.operation.baseline_m3,baseline);
    await action(page,"2 Reference").click();
    await field(page,"Fine angle (°)",17);
    await action(page,"Save rotation").click();
    await activeStep(page,"2 Reference");
    config=await waitConfig(get,meter.id,c=>c.orientation.fine_millidegrees===17000);
    assert.deepEqual(config.orientation,{quarter_turns:1,fine_millidegrees:17000});
    assert.equal(config.calibration_status,"needs_confirmation");
    assert.notEqual(config.confirmed_geometry_revision,config.geometry_revision);
    await verifyRaw();
    await page.reload();
    await page.getByRole("heading",{name:meterName,exact:true}).waitFor();
    await activeStep(page,"2 Reference");
    assert.equal(Number(await page.getByLabel("Fine angle (°)",{exact:true}).inputValue()),17);
    await preview.waitFor();
    assert.equal(await preview.getAttribute("viewBox"),"0 0 753 647");
    assert.deepEqual((await get(configPath(meter.id))).orientation,config.orientation);
    await verifyRaw();
    // The source step is also independently saveable, without assigning a
    // real camera or forcing navigation. Only rename this synthetic meter.
    await action(page,"1 Image source").click();
    await field(page,"Meter name",meterName+" renamed");
    await action(page,"Save assignment").click();
    await activeStep(page,"1 Image source");
    await page.getByRole("heading",{name:meterName+" renamed",exact:true}).waitFor();
    const renamed=await get(configPath(meter.id));
    assert.equal(renamed.name,meterName+" renamed");
    assert.equal(renamed.source_id,null);
    assert.equal(renamed.operation.baseline_m3,baseline);
    await verifyRaw();
    await overflow();
  });
});

test("stale camera source revision rejects setup atomically until explicit review without dropping wizard draft",{timeout:90000},async()=>{
  await withService(320,async({page,get,mutate,overflow,writes})=>{
    const before=(await get("/api/v1/meters")).meters;
    // These are synthetic source records only. Neither endpoint is contacted.
    const source=await mutate("POST","/api/v1/sources",{name:"Synthetic uncontacted source",url:"http://192.168.10.11/snapshot.jpg"},201);
    const sourcePath="/api/v1/sources/"+encodeURIComponent(source.id);
    assert.equal(source.revision,0);
    await action(page,"New meter").click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    const name="Synthetic source revision review";
    await field(page,"Meter name",name);
    await field(page,"Camera source",source.id);
    await next(page,"2 Reference");
    const image=syntheticReference();
    await chooseImage(page,image);
    await next(page,"3 Roller digits");
    await action(page,"Add digit").click();
    await regionRect(page,10,15,15,20);
    await field(page,"Decimal exponent",0);
    await next(page,"4 Analog dials");
    await next(page,"5 Operation");
    await field(page,"Manual baseline (m³)","2");
    await field(page,"Maximum rate (m³/h)","2.5");
    await page.getByRole("checkbox",{name:"Confirm geometry",exact:true}).check();
    await page.getByRole("checkbox",{name:"Confirm baseline",exact:true}).check();
    const changed=await mutate("PATCH",sourcePath,{url:"http://192.168.10.12/snapshot.jpg"},200);
    assert.equal(changed.revision,1);
    const conflict=page.waitForResponse(r=>r.request().method()==="POST"&&new URL(r.url()).pathname==="/api/v1/meters/setup");
    await action(page,"Add meter").click();
    assert.equal((await conflict).status(),409);
    await action(page,"Review selected camera").waitFor();
    await activeStep(page,"1 Image source");
    assert.deepEqual((await get("/api/v1/meters")).meters,before);
    assert.equal(await page.getByLabel("Meter name",{exact:true}).inputValue(),name);
    await action(page,"Review selected camera").click();
    await next(page,"2 Reference");
    await page.getByRole("img",{name:"Reference image",exact:true}).waitFor();
    await next(page,"3 Roller digits");
    await page.locator(".region-list").getByRole("button",{name:"Digit 1",exact:true}).click();
    assert.equal(Number(await page.getByLabel("X (%)",{exact:true}).inputValue()),10);
    await next(page,"4 Analog dials");
    await next(page,"5 Operation");
    assert.equal(await page.getByLabel("Manual baseline (m³)",{exact:true}).inputValue(),"2");
    await page.getByRole("checkbox",{name:"Confirm geometry",exact:true}).check();
    await page.getByRole("checkbox",{name:"Confirm baseline",exact:true}).check();
    await action(page,"Add meter").click();
    await page.getByRole("heading",{name,exact:true}).waitFor();
    const meter=(await get("/api/v1/meters")).meters.find(m=>m.name===name);
    assert(meter);
    const config=await get(configPath(meter.id));
    assert.equal(config.source_id,source.id);
    assert.equal(config.source_revision,1);
    assert.equal(config.reference.digest,createHash("sha256").update(image).digest("hex"));
    assert.deepEqual(config.digits.map(x=>({rect:x.rect,exponent:x.exponent})),[{rect:rect(100000,150000,150000,200000),exponent:0}]);
    assert.equal(config.operation.baseline_m3,"2");
    assert.equal(config.operation.baseline_confirmed,true);
    assert.equal(config.calibration_status,"confirmed");
    assert.deepEqual(writes,[{method:"POST",path:"/api/v1/proposals"},{method:"POST",path:"/api/v1/meters/setup"},{method:"POST",path:"/api/v1/meters/setup"}]);
    await overflow();
  });
});

test("marked digit strip yields unconfirmed editable grid in local UI",{timeout:90000},async()=>{
  await withService(1100,async({page,get,writes})=>{
    const before=(await get("/api/v1/meters")).meters;
    await action(page,"New meter").click();await action(page,"Advanced setup").click();
    await page.locator('#camera-source:not([disabled])').waitFor();await field(page,"Meter name","Synthetic strip");
    await next(page,"2 Reference");await chooseImage(page,syntheticReference());await next(page,"3 Roller digits");
    await page.getByText("Suggest digit strip only",{exact:true}).click();
    const svg=page.getByRole("img",{name:"Draw digit strip",exact:true});await svg.scrollIntoViewIfNeeded();
    const points=await svg.evaluate(node=>{const box=node.getBoundingClientRect(),v=node.viewBox.baseVal,scale=Math.min(box.width/v.width,box.height/v.height),w=v.width*scale,h=v.height*scale;return [[.15,.25],[.85,.45]].map(f=>({x:box.left+(box.width-w)/2+f[0]*w,y:box.top+(box.height-h)/2+f[1]*h}));});
    await page.mouse.move(points[0].x,points[0].y);await page.mouse.down();await page.mouse.move(points[1].x,points[1].y,{steps:10});await page.mouse.up();
    await field(page,"Wheel count",4);await action(page,"Suggest marked strip").click();
    await page.getByText(/Tentative equal grid/).waitFor();await action(page,"Add all suggestions").click();
    assert.equal(await page.locator(".region-list button").count(),4);
    await action(page,"Cancel").click();await page.getByRole("heading",{name:"Demo meter",exact:true}).waitFor();
    assert.deepEqual((await get("/api/v1/meters")).meters,before);
    assert(writes.every(w=>w.path==="/api/v1/proposals"));
  });
});

test("optional static anchors preview, save and reconfirm in local UI",{timeout:90000},async()=>{
  await withService(1100,async({page,get,mutate})=>{
    const image=execFileSync(python,["-c","import sys;sys.path.insert(0,'tests');from test_alignment import frame;frame().save(sys.stdout.buffer,'JPEG',quality=96)"],{cwd:root,timeout:10000});
    const cfg=await mutate("POST","/api/v1/meters/setup",{name:"Synthetic anchors",source_id:null,source_revision:null,reference_jpeg_base64:image.toString("base64"),orientation:{quarter_turns:0,fine_millidegrees:0},digits:[{id:"digit-one",rect:rect(100000,200000,200000,100000),exponent:0}],dials:[{id:"dial-tenth",rect:rect(400000,600000,200000,200000),exponent:-1,center:{x:500000,y:700000},zero:{x:500000,y:600000},direction:"cw"}],operation:{interval_seconds:300,max_rate_m3_per_hour:"1.25",frames_per_attempt:3,retry_count:2,ha_included:false,baseline_m3:"2.3"},confirm_calibration:true,confirm_baseline:true},201);
    await page.reload();await selectMeter(page,cfg.id,cfg.name);await page.getByRole("tab",{name:"Configuration"}).click();await action(page,"5 Operation").click();
    await page.getByText("Static alignment anchors (optional)",{exact:true}).click();
    const drag=async(a,b)=>{
      const target=page.getByRole("img",{name:"Draw static anchors",exact:true});await target.scrollIntoViewIfNeeded();
      const points=await target.evaluate((node,[a,b])=>{const box=node.getBoundingClientRect(),v=node.viewBox.baseVal,scale=Math.min(box.width/v.width,box.height/v.height),w=v.width*scale,h=v.height*scale;return [a,b].map(f=>({x:box.left+(box.width-w)/2+f[0]*w,y:box.top+(box.height-h)/2+f[1]*h}));},[a,b]);
      await page.mouse.move(points[0].x,points[0].y);await page.mouse.down();await page.mouse.move(points[1].x,points[1].y,{steps:10});await page.mouse.up();
    };
    await drag([.002,.002],[.998,.65]);await drag([.002,.65],[.5,.998]);
    await action(page,"Check anchors on reference").click();await page.getByText(/Reference and small test shift passed/).waitFor();await action(page,"Save anchors").click();
    const saved=await waitConfig(get,cfg.id,c=>c.static_anchors?.length===2);assert.equal(saved.calibration_status,"needs_confirmation");assert.equal(saved.operation.enabled,false);
    await action(page,"Confirm geometry").click();const confirmed=await waitConfig(get,cfg.id,c=>c.calibration_status==="confirmed");assert.equal(confirmed.static_anchors.length,2);
  });
});


test("precision zoom, pan, first-digit template and grid translation use native coordinates in guided and existing calibration",{timeout:180000},async()=>{
  await withService(1100,async({page,get,overflow,writes})=>{
    const name="Synthetic precision editor",image=syntheticReference();
    const before=(await get("/api/v1/meters")).meters.length;
    await action(page,"New meter").click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await field(page,"Meter name",name);
    await chooseImage(page,image);
    const canvas=page.locator(".calibration-canvas:not(.roi-selection-canvas)");
    await canvas.waitFor();
    assert.equal(await canvas.getAttribute("viewBox"),"0 0 480 640");
    await page.getByText("Step 1 of 4",{exact:true}).waitFor();
    await action(page,"Zoom in").click();
    assert.equal(await canvas.getAttribute("viewBox"),"120 160 240 320");
    await action(page,"Pan image").click();
    await page.keyboard.press("ArrowRight");
    assert.equal(await canvas.getAttribute("viewBox"),"150 160 240 320");
    const screen=async(x,y)=>{await canvas.scrollIntoViewIfNeeded();return canvas.evaluate((svg,coords)=>{
      const p=svg.createSVGPoint();p.x=480*coords[0];p.y=640*coords[1];const mapped=p.matrixTransform(svg.getScreenCTM());return {x:mapped.x,y:mapped.y};
    },[x,y]);};
    const drag=async(x,y,x2,y2)=>{const a=await screen(x,y),b=await screen(x2,y2);await page.mouse.move(a.x,a.y);await page.mouse.down();await page.mouse.move(b.x,b.y,{steps:5});await page.mouse.up();};
    const click=async(x,y)=>{const p=await screen(x,y);await page.mouse.click(p.x,p.y);};
    await drag(.55,.5,.60,.5);
    const panned=Number((await canvas.getAttribute("viewBox")).split(" ")[0]);
    assert(panned<150&&panned>120,"pan must translate the view, not geometry");
    await action(page,"Fit image").click();
    assert.equal(await canvas.getAttribute("viewBox"),"0 0 480 640");
    const firstLine=canvas.locator(".alignment-guides line").first();
    const lineX=await firstLine.getAttribute("x1");
    await action(page,"Move alignment guides").click();await page.keyboard.press("ArrowRight");
    assert.notEqual(await firstLine.getAttribute("x1"),lineX);
    await action(page,"Reset alignment guides").click();
    assert.equal(await firstLine.getAttribute("x1"),lineX);
    await action(page,"Move alignment guides").click();
    await next(page,"2 Digits");
    await page.getByText("Step 2 of 4",{exact:true}).waitFor();
    await field(page,"Digits before decimal",2);await field(page,"Digits after decimal",0);
    await action(page,"Zoom in").click();await action(page,"Zoom in").click();
    assert.equal(await canvas.getAttribute("viewBox"),"180 240 120 160");
    const boxes=()=>canvas.locator("rect.roi-box[data-region-id]").evaluateAll(nodes=>nodes.map(n=>({id:n.getAttribute("data-region-id"),x:Number(n.getAttribute("x")),y:Number(n.getAttribute("y")),w:Number(n.getAttribute("width")),h:Number(n.getAttribute("height"))})));
    await action(page,"Mark manually").click();await drag(.40,.42,.46,.54);
    assert.equal((await boxes()).length,1);
    const first=(await boxes())[0];
    assert(Math.abs(first.x-192)<2&&Math.abs(first.y-268.8)<2&&Math.abs(first.w-28.8)<2&&Math.abs(first.h-76.8)<2,"zoomed drag must map to full-image coordinates");
    assert.equal(await page.getByRole("checkbox",{name:"Match the first digit size and height"}).isChecked(),true);
    await click(.55,.51);
    let rows=await boxes();assert.equal(rows.length,2);
    assert.equal(rows[1].w,rows[0].w);assert.equal(rows[1].h,rows[0].h);assert.equal(rows[1].y,rows[0].y);
    assert(Math.abs(rows[1].x+rows[1].w/2-264)<2);
    // Zoom, pan and template marking do not write configuration until reviewed.
    assert.equal((await get("/api/v1/meters")).meters.length,before);
    assert(!writes.some(w=>w.path.includes("/meters/setup")));
    await action(page,"Move digit grid").click();
    await page.keyboard.press("ArrowRight");
    const shifted=await boxes();
    for(let i=0;i<rows.length;i++){
      assert(Math.abs(shifted[i].x-rows[i].x-1)<.01,"one keyboard arrow moves one native pixel");
      assert.equal(shifted[i].y,rows[i].y);assert.equal(shifted[i].w,rows[i].w);assert.equal(shifted[i].h,rows[i].h);
    }
    await drag(.47,.59,.48,.60);
    const dragged=await boxes();
    for(let i=0;i<shifted.length;i++){
      assert(Math.abs(dragged[i].x-shifted[i].x-4.8)<2&&Math.abs(dragged[i].y-shifted[i].y-6.4)<2,"group drag maps native coordinates");
      assert.equal(dragged[i].w,shifted[i].w);assert.equal(dragged[i].h,shifted[i].h);
    }
    await action(page,"Move digit grid").click();
    await action(page,"Fit image").click();
    assert.deepEqual(await boxes(),dragged);
    await next(page,"3 Pointers");await action(page,"Skip pointers").click();await activeStep(page,"4 Review");
    await field(page,"Manual baseline (m\u00b3)",12);await field(page,"Maximum rate (m\u00b3/h)",2);
    await action(page,"Reviewed & create").click();await page.getByRole("heading",{name,exact:true}).waitFor();
    const meter=(await get("/api/v1/meters")).meters.find(m=>m.name===name);assert(meter);
    const persisted=await get(configPath(meter.id));assert.equal(persisted.digits.length,2);
    assert.equal(persisted.digits[0].rect.width,persisted.digits[1].rect.width);
    assert.equal(persisted.digits[0].rect.height,persisted.digits[1].rect.height);
    assert.equal(persisted.digits[0].rect.y,persisted.digits[1].rect.y);
    assert.equal(persisted.operation.enabled,false);
    // Existing meters also use the manual image editor, with independent saves.
    await page.getByRole("tab",{name:"Configuration"}).click();await action(page,"3 Roller digits").click();await canvas.waitFor();
    await action(page,"Digit 2").click();await action(page,"Remove region").click();
    await action(page,"Zoom in").click();await action(page,"Mark manually").click();
    await click(.62,.50);rows=await boxes();assert.equal(rows.length,2);
    assert.equal(rows[1].w,rows[0].w);assert.equal(rows[1].h,rows[0].h);assert.equal(rows[1].y,rows[0].y);
    await field(page,"Height (%)",10);
    rows=await boxes();assert.notEqual(rows[1].h,rows[0].h,"each rectangle remains independently editable");
    // Free drawing remains an explicit alternative to a matched-size template.
    await page.getByRole("checkbox",{name:"Match the first digit size and height"}).uncheck();
    await drag(.60,.62,.65,.66);
    const free=await boxes();assert.equal(free.length,3);assert.notEqual(free[2].w,free[0].w);assert.notEqual(free[2].h,free[0].h);
    await action(page,"Remove region").click();
    assert.deepEqual((await get(configPath(meter.id))).digits,persisted.digits);
    await action(page,"Save").click();
    const saved=await waitConfig(get,meter.id,c=>c.geometry_revision>persisted.geometry_revision);
    assert.equal(saved.digits.length,2);assert.equal(saved.digits[0].id,persisted.digits[0].id);
    assert.equal(saved.digits[1].rect.height,100000);assert.equal(saved.operation.enabled,false);
    await overflow();
  });
});
