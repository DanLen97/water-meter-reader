const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const web=path.resolve(__dirname,'../../web');
const id='11111111-1111-4111-8111-111111111111',digest='a'.repeat(64);
const config={id,revision:7,geometry_revision:3,confirmed_geometry_revision:3,calibration_status:'confirmed',reference:{digest,width:500,height:400},digits:[{id:'d1',exponent:1},{id:'d2',exponent:0}],dials:[]};
const reply={meter_id:id,revision:7,reference_digest:digest,engine:'stock',regions:[
  {id:'d1',kind:'digit',status:'candidate',reason:'settled_candidate',candidate:0,raw_candidate:0,confidence:0.91,crop_jpeg_base64:null,polarity:'dark_on_light',phase:null},
  {id:'d2',kind:'digit',status:'uncertain',reason:'partial_or_clipped',candidate:null,raw_candidate:null,confidence:null,crop_jpeg_base64:null,polarity:'dark_on_light',phase:null}
]};
async function fixture(fn,width=320,options={}){
  const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE}:{})});
  try{
    const page=await browser.newPage({viewport:{width,height:900}}),calls=[],errors=[],external=[];
    page.on('pageerror',err=>errors.push(String(err)));
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if(url.origin!=='http://wmr.test'){
        if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&url.hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(url.href);
        return route.abort();
      }
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><main id="test"></main>'});
      if(url.pathname==='/recognition-diagnostic.mjs')return route.fulfill({contentType:'text/javascript',body:await fs.readFile(path.join(web,'recognition-diagnostic.mjs'))});
      if(url.pathname===`/api/v1/meters/${id}/configuration/test-recognition`){
        calls.push({method:route.request().method(),body:route.request().postDataJSON()});
        if(options.delay)await new Promise(r=>setTimeout(r,options.delay));
        return route.fulfill({status:options.status||200,contentType:'application/json',body:JSON.stringify(options.reply||reply)});
      }
      return route.abort();
    });
    await page.goto('http://wmr.test/');
    await page.evaluate(async({config,language,eligible})=>{
      const {recognitionDiagnostic}=await import('/recognition-diagnostic.mjs');
      const request=async(url,method,body)=>{const response=await fetch(url,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(!response.ok){const e=new Error('request failed');e.status=response.status;throw e;}return response.json();};
      document.querySelector('#test').append(recognitionDiagnostic({config,language,eligible,request,isCurrent:()=>document.querySelector('#test')!==null}));
    },{config:options.config||config,language:options.language||'en',eligible:options.eligible??true});
    const engine=page.locator('#recognition-engine');
    assert.equal(await engine.inputValue(),'phase');
    if(await engine.isEnabled())await engine.selectOption('stock');
    assert.deepEqual(calls,[],'selection never runs recognition');
    await fn(page,calls);
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  }finally{await browser.close();}
}
test('explicit diagnostic test shows leading zero candidate and uncertain roller independently; never auto-requests',async()=>{
  await fixture(async(page,calls)=>{
    assert.deepEqual(calls,[]);
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Candidate: 0',{exact:true}).waitFor();
    await page.getByText('Partial or clipped digit',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:/save|accept|publish/i}).count(),0);
    assert.deepEqual(calls,[{method:'POST',body:{expected_revision:7,reference_digest:digest,engine:'stock'}}]);
  });
});

test('dirty or unconfirmed geometry keeps recognition disabled without a request',async()=>{
  await fixture(async(page,calls)=>{
    const control=page.getByRole('button',{name:'Test recognition',exact:true});
    assert.equal(await control.isEnabled(),false);
    await page.getByText('Store and confirm geometry first.',{exact:true}).waitFor();
    assert.deepEqual(calls,[]);
  },320,{eligible:false});
});
test('mismatched revision or malformed region evidence does not expose any candidate',async()=>{
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Recognition test unavailable.',{exact:true}).waitFor();
    assert.equal(await page.getByText('Candidate: 0',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },400,{reply:{...reply,revision:8}});
});
test('a stale response cannot populate a detached configuration panel',async()=>{
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.evaluate(()=>document.querySelector('#test').replaceChildren('Another meter'));
    await page.waitForTimeout(500);
    assert.equal(await page.getByText('Candidate: 0',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },320,{delay:300});
});
test('a saved-reference conflict requests explicit reload, not another automatic attempt',async()=>{
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Erkennung testen',exact:true}).click();
    await page.getByText('Konfiguration geändert. Gespeicherte Konfiguration neu laden.',{exact:true}).waitFor();
    assert.equal(calls.length,1);
    assert.equal(await page.getByText('Kandidat: 0',{exact:true}).count(),0);
    assert.equal(await page.getByRole('button',{name:'Erkennung testen',exact:true}).isEnabled(),false);
  },320,{language:'de',status:409});
});

test('dial diagnostic shows calibrated zero, detected angle and boundary uncertainty without an invented digit or score',async()=>{
  const dialConfig={...config,dials:[{id:'p1',exponent:-1}]};
  const dialReply={...reply,regions:[...reply.regions,{id:'p1',kind:'dial',status:'uncertain',reason:'boundary_ambiguous',candidate:null,confidence:null,crop_jpeg_base64:null,angle_deg:359.4,zero_angle_deg:0,uncertainty_deg:2.1,phase_deg:359.4,clockwise:true}]};
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    const dial=page.getByRole('article').filter({has:page.getByRole('heading',{name:'Dial 1',exact:true})});
    await dial.getByText('Near digit boundary (including 9 to 0)',{exact:true}).waitFor();
    await dial.getByText('Detected angle: 359.4°',{exact:true}).waitFor();
    await dial.getByText('Calibrated zero: 0°',{exact:true}).waitFor();
    await dial.getByText('Angle uncertainty: 2.1°',{exact:true}).waitFor();
    assert.equal(await dial.getByText(/Candidate: [0-9]/).count(),0);
    assert.equal(await dial.getByText(/Recognition score/).count(),0);
    assert.equal(calls.length,1);
  },400,{config:dialConfig,reply:dialReply});
});

test('quality-rejected raw OCR digit is diagnostic evidence only and has a bounded local crop',async()=>{
  const jpeg='/9j/4AAQSkZJRgABAQAAAQABAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAADAAQDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAB//EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AJ3AIYvf/9k=';
  // The actual backend emits re-encoded JPEG thumbnails. Test a bounded fixture
  // as a local data URL, never a camera or arbitrary network URL.
  const raw={...reply,regions:[reply.regions[0],{...reply.regions[1],reason:'image_quality',raw_candidate:9,confidence:0.93,crop_jpeg_base64:jpeg}]};
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    const digit=page.getByRole('article').filter({has:page.getByRole('heading',{name:'Digit 2',exact:true})});
    await digit.getByText('Raw OCR (not a candidate): 9',{exact:true}).waitFor();
    await digit.getByText('Insufficient image quality',{exact:true}).waitFor();
    assert.equal(await digit.getByText('Candidate: 9',{exact:true}).count(),0);
    const crop=digit.getByRole('img',{name:'Diagnostic crop'});
    assert.match(await crop.getAttribute('src'),/^data:image\/jpeg;base64,/);
    await crop.evaluate(img=>img.decode());
    assert.deepEqual(await crop.evaluate(img=>[img.naturalWidth,img.naturalHeight]),[4,3]);
    assert.equal(calls.length,1);
  },400,{reply:raw});
});