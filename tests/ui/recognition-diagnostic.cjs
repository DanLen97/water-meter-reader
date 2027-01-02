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
    const page=await browser.newPage({viewport:{width,height:900}}),calls=[],metadataCalls=[],errors=[],external=[];
    page.on('pageerror',err=>errors.push(String(err)));
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if(url.origin!=='http://wmr.test'){
        if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&url.hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(url.href);
        return route.abort();
      }
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><main id="test"></main>'});
      if(url.pathname==='/ui-icons.mjs')return route.fulfill({contentType:'text/javascript',body:await fs.readFile(path.join(web,'ui-icons.mjs'))});
      if(url.pathname==='/recognition-diagnostic.mjs')return route.fulfill({contentType:'text/javascript',body:await fs.readFile(path.join(web,'recognition-diagnostic.mjs'))});
      if(url.pathname==='/api/v1/recognition-engine'){
        metadataCalls.push(route.request().method());
        if(options.metadataDelay)await new Promise(r=>setTimeout(r,options.metadataDelay));
        return route.fulfill({status:options.metadataStatus??(options.metadata?200:404),contentType:'application/json',body:JSON.stringify(options.metadata||{detail:'not found'})});
      }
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
    if(await engine.isEnabled()&&options.defaultEngine!=='phase')await engine.selectOption('stock');
    assert.deepEqual(calls,[],'selection never runs recognition');
    await fn(page,calls,metadataCalls);
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  }finally{await browser.close();}
}
async function openDiagnosticDetails(page){
  const details=page.locator('.recognition-details');
  await details.waitFor();
  assert.equal(await details.getAttribute('open'),null,'details are collapsed by default');
  await details.locator('summary').click();
  assert.notEqual(await details.getAttribute('open'),null);
}
test('explicit diagnostic test shows leading zero candidate and uncertain roller independently; never auto-requests',async()=>{
  await fixture(async(page,calls)=>{
    assert.deepEqual(calls,[]);
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await openDiagnosticDetails(page);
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
    assert.equal(await page.locator('.optical-error .optical-status-icon').getAttribute('data-icon'),'warning');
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
    await openDiagnosticDetails(page);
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
    await openDiagnosticDetails(page);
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
const modelId='own-window-rollover-v2';
const metadata={phase:{available:true,model_id:modelId,diagnostic_only:true},stock:{available:true,diagnostic_only:true}};
const phaseMasses=Array.from({length:100},(_,i)=>i===20?.97:0);
const phaseEvidence={status:'settled_candidate',reason:'observed_settled',candidate:2,adjacent:null,phase_tenth:20,raw_phase_tenth:20,
  group_mass:.97,missing_mass:.03,masses:phaseMasses,experimental_candidate:null,experimental_adjacent:null,experimental_phase_tenth:null};
const uncertainEvidence={status:'uncertain',reason:'window_center_ambiguous',candidate:null,adjacent:null,phase_tenth:null,raw_phase_tenth:null,
  group_mass:null,missing_mass:null,masses:null,experimental_candidate:null,experimental_adjacent:null,experimental_phase_tenth:null};
const phaseReply={...reply,engine:'phase',model_id:modelId,diagnostic_only:true,regions:[
  {id:'d1',kind:'digit',status:'candidate',reason:phaseEvidence.reason,candidate:2,confidence:.97,raw_candidate:null,polarity:null,phase:phaseEvidence,crop_jpeg_base64:null},
  {id:'d2',kind:'digit',status:'uncertain',reason:uncertainEvidence.reason,candidate:null,confidence:null,raw_candidate:null,polarity:null,phase:uncertainEvidence,crop_jpeg_base64:null}
]};

test('available own local phase model status and exact result identity are visible without auto inference or HA publication',async()=>{
  await fixture(async(page,calls,metadataCalls)=>{
    await page.getByText('Local phase model available',{exact:true}).waitFor();
    await page.getByText('Model: '+modelId,{exact:true}).waitFor();
    await page.getByText('This saved-reference test is diagnostic only. It accepts no reading and publishes nothing to Home Assistant.',{exact:true}).waitFor();
    assert.deepEqual(metadataCalls,['GET']);assert.deepEqual(calls,[]);
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Result model: '+modelId,{exact:true}).waitFor();
    await openDiagnosticDetails(page);
    await page.getByText('Candidate: 2',{exact:true}).waitFor();
    await page.getByText('Window center ambiguous',{exact:true}).waitFor();
    assert.deepEqual(calls,[{method:'POST',body:{expected_revision:7,reference_digest:digest,engine:'phase'}}]);
    assert.equal(await page.getByRole('button',{name:/accept|publish|activate/i}).count(),0);
  },320,{metadata,reply:phaseReply,defaultEngine:'phase'});
});
test('known missing phase model requires explicit stock choice without changing selected engine automatically',async()=>{
  await fixture(async(page,calls,metadataCalls)=>{
    await page.getByText('Lokales Phasenmodell nicht verfügbar',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('Erkennungsmodell').inputValue(),'phase');
    assert.equal(await page.getByRole('button',{name:'Erkennung testen',exact:true}).isEnabled(),false);
    assert.deepEqual(calls,[]);assert.deepEqual(metadataCalls,['GET']);
    await page.getByLabel('Erkennungsmodell').selectOption('stock');
    assert.deepEqual(calls,[]);
    await page.getByRole('button',{name:'Erkennung testen',exact:true}).click();
    await openDiagnosticDetails(page);
    await page.getByText('Kandidat: 0',{exact:true}).waitFor();
    assert.equal(calls[0].body.engine,'stock');
  },320,{language:'de',metadata:{...metadata,phase:{available:false,model_id:null,diagnostic_only:true}},reply:{...reply,model_id:null,diagnostic_only:true},defaultEngine:'phase'});
});
test('missing old-backend metadata gives a truthful unknown status and preserves explicit stock test',async()=>{
  await fixture(async(page,calls,metadataCalls)=>{
    await page.getByText('Model status unavailable',{exact:true}).waitFor();
    assert.deepEqual(metadataCalls,['GET']);assert.deepEqual(calls,[]);
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await openDiagnosticDetails(page);
    await page.getByText('Candidate: 0',{exact:true}).waitFor();
    assert.equal(calls.length,1);
  });
});
test('response claiming non-diagnostic qualification fails closed instead of presenting a candidate',async()=>{
  await fixture(async(page,calls)=>{
    await page.getByText('Local phase model available',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Recognition test unavailable.',{exact:true}).waitFor();
    assert.equal(await page.getByText('Candidate: 2',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },400,{metadata,reply:{...phaseReply,diagnostic_only:false},defaultEngine:'phase'});
});

test('phase result with different model identity fails closed',async()=>{
  await fixture(async(page,calls)=>{
    await page.getByText('Local phase model available',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Recognition test unavailable.',{exact:true}).waitFor();
    assert.equal(await page.getByText('Candidate: 2',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },400,{metadata,reply:{...phaseReply,model_id:'different-model'},defaultEngine:'phase'});
});
test('metadata loading and malformed model metadata do not authorize a phase request',async()=>{
  await fixture(async(page,calls)=>{
    const test=page.getByRole('button',{name:'Test recognition',exact:true});
    await page.getByText('Loading model status.',{exact:true}).waitFor();
    assert.equal(await test.isEnabled(),false);
    await page.getByText('Model status unavailable',{exact:true}).waitFor();
    assert.equal(await test.isEnabled(),false);
    assert.deepEqual(calls,[]);
    await page.getByLabel('Recognition engine').selectOption('stock');
    await test.click();
    await openDiagnosticDetails(page);
    await page.getByText('Candidate: 0',{exact:true}).waitFor();
    assert.equal(calls[0].body.engine,'stock');
  },320,{metadata:{...metadata,phase:{...metadata.phase,diagnostic_only:false}},metadataDelay:750,reply:{...reply,model_id:null,diagnostic_only:true},defaultEngine:'phase'});
});


for(const metadataStatus of [404,405]){
  test('legacy backend cannot authorize phase test, but stock remains explicit ('+metadataStatus+')',async()=>{
    await fixture(async(page,calls,metadataCalls)=>{
      await page.getByText('Model status unavailable',{exact:true}).waitFor();
      await page.getByText('Phase test disabled: model identity could not be verified. Select stock comparison manually.',{exact:true}).waitFor();
      const test=page.getByRole('button',{name:'Test recognition',exact:true});
      const engine=page.getByLabel('Recognition engine');
      assert.equal(await engine.inputValue(),'phase');
      assert.equal(await test.isEnabled(),false);
      assert.deepEqual(metadataCalls,['GET']);assert.deepEqual(calls,[]);
      await engine.selectOption('stock');
      assert.deepEqual(calls,[]);
      await test.click();
      await openDiagnosticDetails(page);
      await page.getByText('Candidate: 0',{exact:true}).waitFor();
      assert.equal(await page.getByText('Result model: '+modelId,{exact:true}).count(),0);
      assert.equal(calls[0].body.engine,'stock');
    },320,{metadataStatus,defaultEngine:'phase'});
  });
}
test('verified model metadata cannot authorize a legacy phase response missing identity',async()=>{
  const {model_id,diagnostic_only,...legacyPhaseReply}=phaseReply;
  await fixture(async(page,calls)=>{
    await page.getByText('Local phase model available',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Recognition test unavailable.',{exact:true}).waitFor();
    assert.equal(await page.getByText('Candidate: 2',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },320,{metadata,reply:legacyPhaseReply,defaultEngine:'phase'});
});


const phaseWithRawHint={...phaseReply,regions:[phaseReply.regions[0],{...phaseReply.regions[1],raw_candidate:7,raw_confidence:.985}]};
for(const language of ['en','de']){
  test('uncertain phase raw optical hint stays separate from a candidate ('+language+')',async()=>{
    await fixture(async(page,calls)=>{
      const de=language==='de';
      await page.getByRole('button',{name:de?'Erkennung testen':'Test recognition',exact:true}).click();
      await openDiagnosticDetails(page);
      const digit=page.getByRole('article').filter({has:page.getByRole('heading',{name:de?'Ziffer 2':'Digit 2',exact:true})});
      await digit.getByText(de?'Kein eindeutiger Kandidat':'No definite candidate',{exact:true}).waitFor();
      await digit.getByText(de?'Modell-Rohhinweis (kein bestätigter Messwert): 7':'Raw model hint (not an accepted reading): 7',{exact:true}).waitFor();
      await digit.getByText(de?'Modell-Rohscore (unkalibriert): 0,985 / 1':'Raw model confidence (uncalibrated score): 0.985 / 1',{exact:true}).waitFor();
      assert.equal(await digit.getByText(de?'Kandidat: 7':'Candidate: 7',{exact:true}).count(),0);
      assert.equal(await page.getByText(de?'Kandidat: 2':'Candidate: 2',{exact:true}).count(),1);
      assert.equal(calls.length,1);
    },320,{metadata,reply:phaseWithRawHint,defaultEngine:'phase',language});
  });
}
test('malformed raw optical confidence prevents rendering misleading evidence',async()=>{
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Recognition test unavailable.',{exact:true}).waitFor();
    assert.equal(await page.getByText('Raw model hint (not an accepted reading): 7',{exact:true}).count(),0);
    assert.equal(await page.getByText('Candidate: 2',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },320,{metadata,reply:{...phaseWithRawHint,regions:[phaseWithRawHint.regions[0],{...phaseWithRawHint.regions[1],raw_confidence:1.03}]},defaultEngine:'phase'});
});


test('raw optical hint does not resolve a rollover between adjacent digits',async()=>{
  const transition={...uncertainEvidence,status:'transition_candidate',reason:'observed_adjacent_transition',adjacent:[9,0],phase_tenth:95,raw_phase_tenth:95,group_mass:.95,missing_mass:.02};
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await openDiagnosticDetails(page);
    const digit=page.getByRole('article').filter({has:page.getByRole('heading',{name:'Digit 2',exact:true})});
    await digit.getByText('No definite candidate',{exact:true}).waitFor();
    await digit.getByText('Raw model hint (not an accepted reading): 0',{exact:true}).waitFor();
    await digit.getByText('Adjacent digits: 9 → 0 (unresolved)',{exact:true}).waitFor();
    assert.equal(await digit.getByText('Candidate: 0',{exact:true}).count(),0);
    assert.equal(calls.length,1);
  },320,{metadata,reply:{...phaseReply,regions:[phaseReply.regions[0],{...phaseReply.regions[1],reason:transition.reason,confidence:.95,raw_candidate:0,raw_confidence:.93,phase:transition}]},defaultEngine:'phase'});
});

test('complete strict optical test has a green-only diagnostic result and lowest raw score, never acceptance',async()=>{
  const complete={...phaseReply,regions:[
    {...phaseReply.regions[0],raw_candidate:2,raw_confidence:.97},
    {...phaseReply.regions[0],id:'d2',raw_candidate:2,raw_confidence:.92}
  ]};
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Optical test succeeded',{exact:true}).waitFor();
    assert.equal(await page.locator('.optical-success .optical-status-icon').getAttribute('data-icon'),'optical-hint');
    await page.getByText('92 / 100',{exact:true}).waitFor();
    await page.getByText('Lowest optical model score (uncalibrated), not a probability.',{exact:true}).waitFor();
    await page.getByText('Not a confirmed reading.',{exact:true}).waitFor();
    await openDiagnosticDetails(page);
    assert.equal(await page.getByText('Candidate: 2',{exact:true}).count(),2);
    assert.equal(calls.length,1);
  },320,{metadata,reply:complete,defaultEngine:'phase'});
});
test('a high raw optical score does not color uncertain phase evidence green',async()=>{
  const mixed={...phaseWithRawHint,regions:[{...phaseWithRawHint.regions[0],raw_candidate:2,raw_confidence:.99},phaseWithRawHint.regions[1]]};
  await fixture(async(page,calls)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Optical test: uncertain',{exact:true}).waitFor();
    assert.equal(await page.locator('.optical-success').count(),0);
    assert.equal(await page.locator('.optical-uncertain .optical-status-icon').getAttribute('data-icon'),'warning');
    await page.getByText('98.5 / 100',{exact:true}).waitFor();
    await page.getByText('Not a confirmed reading.',{exact:true}).waitFor();
    await openDiagnosticDetails(page);
    await page.getByText('Raw model hint (not an accepted reading): 7',{exact:true}).waitFor();
    assert.equal(await page.getByText('Candidate: 7',{exact:true}).count(),0);
  },320,{metadata,reply:mixed,defaultEngine:'phase'});
});

test('a complete phase digit score explicitly excludes analog dials',async()=>{
  const withDial={...config,dials:[{id:'p1',exponent:-1}]};
  const mixed={...phaseReply,regions:[
    {...phaseReply.regions[0],raw_candidate:2,raw_confidence:.97},
    {...phaseReply.regions[0],id:'d2',raw_candidate:2,raw_confidence:.92},
    {id:'p1',kind:'dial',status:'uncertain',reason:'boundary_ambiguous',candidate:null,confidence:null,crop_jpeg_base64:null}
  ]};
  await fixture(async(page)=>{
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Lowest raw digit-model score (uncalibrated; excludes dials), not a probability.',{exact:true}).waitFor();
    assert.equal(await page.locator('.optical-success').count(),0);
    assert.equal(await page.locator('.optical-uncertain').count(),1);
  },320,{metadata,config:withDial,reply:mixed,defaultEngine:'phase'});
});
