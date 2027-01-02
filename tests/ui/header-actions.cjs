const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const web=path.resolve(__dirname,'../../web');
const testJpeg=Buffer.from("/9j/4AAQSkZJRgABAQAAAQABAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAADAAQDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAB//EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AJ3AIYvf/9k=","base64");
const {createHash}=require('node:crypto');
const sourceId='44444444-4444-4444-8444-444444444444';
const reference={digest:createHash('sha256').update(testJpeg).digest('hex'),width:4,height:3};
const id='11111111-1111-4111-8111-111111111111';
async function withHeader({ingress=false,width=1200,locale='en-US',clock=false,longName=false,unknown=false,resumeBlock=null,failConfig=false,mutationFailure=null,delayReference=0},run){
  const prefix=ingress||process.env.WMR_TEST_INGRESS==='1'?'/api/hassio_ingress/synthetic-header':'';
  let config={id,name:longName?'Wasserzähler '+ 'Lang'.repeat(20):'Main meter',source_id:sourceId,source_revision:0,revision:0,geometry_revision:1,confirmed_geometry_revision:1,calibration_status:'confirmed',reference,orientation:{quarter_turns:0,fine_millidegrees:0},digits:[{id:'one',exponent:0,rect:{x:0,y:0,width:500000,height:1000000}}],dials:[],operation:{interval_seconds:300,max_rate_m3_per_hour:'2',frames_per_attempt:3,retry_count:2,ha_included:false,baseline_m3:'0',baseline_confirmed:true,enabled:!resumeBlock,rollover_capacity_m3:null},resolution_ml:'1000000'};
  if(resumeBlock==='geometry'){config.calibration_status='needs_confirmation';config.confirmed_geometry_revision=null;}
  if(resumeBlock==='source'){config.source_id=null;config.source_revision=null;config.calibration_status='needs_confirmation';config.confirmed_geometry_revision=null;}
  if(resumeBlock==='reference'){config.reference=null;config.digits=[];config.calibration_status='unconfigured';config.confirmed_geometry_revision=null;config.resolution_ml=null;}
  if(resumeBlock==='digits'){config.digits=[];config.calibration_status='unconfigured';config.confirmed_geometry_revision=null;config.resolution_ml=null;}
  if(resumeBlock==='baseline'){config.operation.baseline_confirmed=false;}
  if(resumeBlock==='rate'){config.operation.max_rate_m3_per_hour=null;}
  if(resumeBlock==='revision'){config.confirmed_geometry_revision=0;}
  let live=null,referenceDelay=delayReference;const mutations=[],escaped=[],requests=[];
  const record=()=>({id,name:config.name,source_id:config.source_id,mode:'demo',baseline_m3:config.operation.baseline_m3,...(unknown?{}:{acquisition_enabled:config.operation.enabled})});
  const server=http.createServer(async(req,res)=>{
    const url=new URL(req.url,'http://127.0.0.1');const reply=(status,data)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(data));};
    if(prefix&&!url.pathname.startsWith(prefix+'/')){escaped.push(url.pathname);return reply(404,{error:'outside ingress'});}
    const route=url.pathname.slice(prefix.length);requests.push({method:req.method,route});
    res.setHeader('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
    if(req.method!=='GET'){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));
      mutations.push({method:req.method,route,body,intent:req.headers['x-wmr-intent']});
      if(mutationFailure&&route.endsWith('/acquisition'))return reply(mutationFailure,{error:'injected failure'});
      if(!config||req.headers['x-wmr-intent']!=='same-origin'||body.expected_revision!==config.revision)return reply(409,{error:'stale or invalid'});
      if(req.method==='PATCH'&&route.endsWith('/configuration')&&body.step==='source'){config={...config,name:body.name,revision:config.revision+1};return reply(200,config);}
      if(req.method==='PATCH'&&route.endsWith('/acquisition')&&typeof body.enabled==='boolean'){config={...config,operation:{...config.operation,enabled:body.enabled},revision:config.revision+1};live=body.enabled?'scheduled':'paused';return reply(200,config);}
      if(req.method==='DELETE'&&route===`/api/v1/meters/${id}`&&body.confirm_delete===true){config=null;res.writeHead(204);return res.end();}
      return reply(404,{error:'unsupported mutation'});
    }
    if(route==='/api/v1/meters')return reply(200,{meters:config?[record()]:[]});
    if(route===`/api/v1/meters/${id}`&&config)return reply(200,record());
    if(route===`/api/v1/meters/${id}/configuration`&&config)return failConfig?reply(503,{error:'unavailable'}):reply(200,config);
    if(route===`/api/v1/meters/${id}/reference`&&config?.reference){if(referenceDelay){const wait=referenceDelay;referenceDelay=0;await new Promise(resolve=>setTimeout(resolve,wait));}res.writeHead(200,{'Content-Type':'image/jpeg','Content-Length':testJpeg.length,'ETag':'"'+reference.digest+'"'});return res.end(testJpeg);}
    if(route===`/api/v1/meters/${id}/reading`&&config){const schedule=live?{state:live,next_attempt_at_ms:live==='scheduled'?1798636900000:null,next_attempt_in_ms:live==='scheduled'?90000:null}:undefined;return reply(200,{meter_id:id,last_accepted:null,latest_attempt:null,manual_baseline_m3:null,manual_baseline_confirmed:false,manual_event_id:null,resume_required:false,...(schedule?{schedule}:{})});}
    if(route===`/api/v1/meters/${id}/learning/status`&&config)return reply(200,{meter_id:id,enabled:false,revision:0,pending_count:0,usage:{meter_count:0,max_meter_count:200,total_image_bytes:0,max_total_image_bytes:67108864,full:false}});
    if(route==='/api/v1/sources')return reply(200,{sources:[{id:sourceId,name:'Synthetic camera',url:'http://192.168.10.7/snapshot.jpg',has_credentials:false,revision:0}]});
    const asset=route==='/'?'index.html':route.slice(1);
    if(['index.html','app.js','styles.css','calibration-geometry.mjs','reading-history.mjs','reading-chart.mjs','ui-icons.mjs','recognition-diagnostic.mjs','learning.mjs'].includes(asset)){res.writeHead(200,{'Content-Type':asset.endsWith('.html')?'text/html':asset.endsWith('.css')?'text/css':'text/javascript'});return res.end(await fs.readFile(path.join(web,asset)));}
    return reply(404,{error:'not found'});
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  let browser;
  try{browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});const page=await browser.newPage({viewport:{width,height:900},locale});page.setDefaultTimeout(5000);const origin=`http://127.0.0.1:${server.address().port}`,errors=[],external=[];
    await page.route('**/*',route=>{if(route.request().url().startsWith(origin+'/'))return route.continue();if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&new URL(route.request().url()).hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(route.request().url());return route.abort();});
    page.on('pageerror',e=>errors.push(String(e)));if(clock)await page.clock.install();await page.goto(origin+prefix+'/');
    await run({page,mutations,requests,changeGeometry:()=>{config={...config,revision:config.revision+1,geometry_revision:config.geometry_revision+1,confirmed_geometry_revision:null,calibration_status:"needs_confirmation",operation:{...config.operation,enabled:false}};},setLive:enabled=>{live=enabled?'scheduled':'paused';config={...config,revision:config.revision+1,operation:{...config.operation,enabled}};}});
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);assert.deepEqual(escaped,[]);assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1);
  }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
}
const focused=page=>page.evaluate(()=>document.activeElement?.dataset.meterAction);
test('selected title has explicit guarded actions; cancellation restores the same header control',async()=>{
  await withHeader({},async({page,mutations})=>{
    const actions=page.locator('.meter-title-actions');await actions.waitFor();
    const rename=actions.getByRole('button',{name:'Rename meter',exact:true});const acquisition=actions.getByRole('button',{name:'Pause scheduled measurements',exact:true});const remove=actions.getByRole('button',{name:'Delete meter',exact:true});
    await rename.click();const dialog=page.getByRole('dialog');await dialog.getByLabel('Meter name').waitFor();await dialog.getByRole('button',{name:'Cancel',exact:true}).click();assert.equal(await focused(page),'rename');
    await acquisition.click();await dialog.getByText('Scheduled local measurement attempts will be paused. Stored readings remain unchanged.',{exact:true}).waitFor();await page.keyboard.press('Escape');assert.equal(await focused(page),'acquisition');
    await remove.click();await dialog.getByRole('button',{name:'Delete permanently',exact:true}).waitFor();await dialog.getByRole('button',{name:'Cancel',exact:true}).click();assert.equal(await focused(page),'delete');assert.equal(mutations.length,0);
    await rename.click();await dialog.getByLabel('Meter name').fill('Renamed meter');await dialog.getByRole('button',{name:'Rename',exact:true}).click();await page.getByRole('heading',{name:'Renamed meter',exact:true}).waitFor();
    await acquisition.click();await dialog.getByRole('button',{name:'Pause',exact:true}).click();const resume=actions.getByRole('button',{name:'Resume scheduled measurements',exact:true});await resume.waitFor();
    await resume.click();await dialog.getByRole('button',{name:'Resume',exact:true}).click();await acquisition.waitFor();
    await remove.click();await dialog.getByRole('button',{name:'Delete permanently',exact:true}).click();await page.getByRole('heading',{name:'No meters',exact:true}).waitFor();
    assert.deepEqual(mutations.map(m=>[m.method,m.route,m.body,m.intent]),[
      ['PATCH',`/api/v1/meters/${id}/configuration`,{expected_revision:0,step:'source',name:'Renamed meter'},'same-origin'],
      ['PATCH',`/api/v1/meters/${id}/acquisition`,{expected_revision:1,enabled:false},'same-origin'],
      ['PATCH',`/api/v1/meters/${id}/acquisition`,{expected_revision:2,enabled:true},'same-origin'],
      ['DELETE',`/api/v1/meters/${id}`,{expected_revision:3,confirm_delete:true},'same-origin']]);
  });
});
test('German mobile ingress header wraps long title and reflects live pause/resume while sidebar menu remains available',async()=>{
  await withHeader({ingress:true,width:360,locale:'de-DE',longName:true,clock:true},async({page,mutations,setLive})=>{
    const actions=page.locator('.meter-title-actions');await actions.getByRole('button',{name:'Geplante Messungen pausieren',exact:true}).waitFor();
    await actions.getByRole('button',{name:'Geplante Messungen pausieren',exact:true}).focus();
    setLive(false);await page.clock.runFor(30000);
    await actions.getByRole('button',{name:'Geplante Messungen fortsetzen',exact:true}).waitFor();assert.equal(await focused(page),'acquisition');
    await page.locator('.mobile-nav .meter-menu-trigger').click();await page.getByRole('button',{name:'Fortsetzen',exact:true}).waitFor();await page.keyboard.press('Escape');
    await actions.getByRole('button',{name:'Geplante Messungen fortsetzen',exact:true}).click();await page.getByRole('dialog').getByRole('button',{name:'Fortsetzen',exact:true}).waitFor();await page.getByRole('dialog').getByRole('button',{name:'Abbrechen',exact:true}).click();assert.equal(await focused(page),'acquisition');assert.equal(mutations.length,0);
    assert(await actions.evaluate(el=>Array.from(el.querySelectorAll('button')).every(b=>b.getBoundingClientRect().right<=window.innerWidth)));
  });
});
test('unavailable acquisition state disables title pause/resume without a guessed mutation',async()=>{
  await withHeader({unknown:true},async({page,mutations})=>{
    const control=page.locator('.meter-title-actions').getByRole('button',{name:'Acquisition status unavailable',exact:true});await control.waitFor();assert(await control.isDisabled());assert.equal(mutations.length,0);
  });
});

test('paused meter with changed roller geometry explains the prerequisite and opens Operation without mutation',async()=>{
  await withHeader({ingress:true,width:360,locale:'de-DE',resumeBlock:'geometry'},async({page,mutations})=>{
    await page.locator('.meter-title-actions').getByRole('button',{name:'Geplante Messungen fortsetzen',exact:true}).click();
    const dialog=page.getByRole('dialog');
    await dialog.getByText('Die aktuelle Geometrie ist noch nicht bestätigt. Prüfe und bestätige sie im Schritt Betrieb.',{exact:true}).waitFor();
    assert(await dialog.getByRole('button',{name:'Fortsetzen',exact:true}).isDisabled());
    await dialog.getByRole('button',{name:'Zum Betrieb',exact:true}).click();
    await page.getByRole('tab',{name:'Konfiguration',exact:true}).waitFor();
    await page.getByRole('button',{name:'5 Betrieb',exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'5 Betrieb',exact:true}).getAttribute('aria-current'),'step');
    assert.equal(await page.getByRole('dialog').count(),0);
    await page.getByRole('button',{name:'Geometrie bestätigen',exact:true}).waitFor();
    assert.equal(mutations.length,0);
  });
});
test('other known stored prerequisites block Resume and link to their configuration step',async()=>{
  for(const [block,reason,link,step] of [
    ['source','No camera source is assigned. Select and save a camera source first.','Open image source','1 Image source'],
    ['reference','No reference image is stored. Add and save a reference image first.','Open reference','2 Reference'],
    ['digits','No roller digit regions are configured. Define and save them first.','Open roller digits','3 Roller digits'],
    ['baseline','The manual baseline is not confirmed for the current calibration. Review and confirm it in Operation.','Open Operation','5 Operation'],
    ['rate','No valid maximum flow rate is stored. Set and save it in Operation.','Open Operation','5 Operation'],
    ['revision','The current geometry is not confirmed. Review and confirm it in Operation.','Open Operation','5 Operation']
  ])await withHeader({width:400,resumeBlock:block},async({page,mutations})=>{
    await page.locator('.meter-title-actions').getByRole('button',{name:'Resume scheduled measurements',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByText(reason,{exact:true}).waitFor();
    assert(await dialog.getByRole('button',{name:'Resume',exact:true}).isDisabled());
    await dialog.getByRole('button',{name:link,exact:true}).click();
    const active=page.getByRole('button',{name:step,exact:true});await active.waitFor();assert.equal(await active.getAttribute('aria-current'),'step');
    assert.equal(mutations.length,0);
  });
});
test('unknown configuration and stale or uncertain eligible Resume retain existing guards',async()=>{
  await withHeader({resumeBlock:'eligible',failConfig:true},async({page,mutations})=>{
    await page.locator('.meter-title-actions').getByRole('button',{name:'Resume scheduled measurements',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByText('Unable to load meter configuration.',{exact:true}).waitFor();
    assert.equal(await dialog.getByRole('button',{name:'Resume',exact:true}).count(),0);assert.equal(mutations.length,0);
  });
  for(const [status,message] of [[409,'Change unavailable: check configuration, operation or Home Assistant. Reload the meter list before retrying.'],[503,'Change not confirmed. Reload the meter list and check the stored state.']])await withHeader({resumeBlock:'eligible',mutationFailure:status},async({page,mutations})=>{
    await page.locator('.meter-title-actions').getByRole('button',{name:'Resume scheduled measurements',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByRole('button',{name:'Resume',exact:true}).click();
    await dialog.getByText(message,{exact:true}).waitFor();assert.equal(await dialog.getByRole('button',{name:'Resume',exact:true}).count(),0);
    assert.deepEqual(mutations.map(m=>m.body),[{expected_revision:0,enabled:true}]);
  });
});

test('sidebar Resume uses fresh persisted prerequisites rather than previously loaded calibration and navigates to current review',async()=>{
  await withHeader({resumeBlock:'eligible'},async({page,mutations,requests,changeGeometry})=>{
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    const confirm=page.getByRole('button',{name:'Confirm geometry',exact:true});await confirm.waitFor();assert(await confirm.isDisabled());
    const before=requests.filter(r=>r.method==='GET'&&r.route.endsWith('/configuration')).length;
    changeGeometry();
    await page.locator('.desktop-nav .meter-menu-trigger').click();
    await page.locator('.desktop-nav .meter-menu-panel').getByRole('button',{name:'Resume',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByText('The current geometry is not confirmed. Review and confirm it in Operation.',{exact:true}).waitFor();
    assert(await dialog.getByRole('button',{name:'Resume',exact:true}).isDisabled());assert(requests.filter(r=>r.method==='GET'&&r.route.endsWith('/configuration')).length>before);
    await dialog.getByRole('button',{name:'Open Operation',exact:true}).click();
    await page.getByText('Geometry not yet confirmed.',{exact:true}).waitFor();
    assert(await confirm.isEnabled());assert.equal(mutations.length,0);
  });
});

test('direct prerequisite navigation supersedes a previously pending calibration reference read',async()=>{
  await withHeader({resumeBlock:'eligible',delayReference:900},async({page,mutations,changeGeometry})=>{
    const firstRead=page.waitForRequest(r=>r.url().endsWith(`/api/v1/meters/${id}/reference`));
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();const oldRequest=await firstRead;
    const firstResponse=page.waitForResponse(r=>r.request()===oldRequest);
    changeGeometry();
    await page.locator('.meter-title-actions').getByRole('button',{name:'Resume scheduled measurements',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByText('The current geometry is not confirmed. Review and confirm it in Operation.',{exact:true}).waitFor();
    await dialog.getByRole('button',{name:'Open Operation',exact:true}).click();
    await page.getByText('Geometry not yet confirmed.',{exact:true}).waitFor();
    await (await firstResponse).finished();
    assert(await page.getByRole('button',{name:'Confirm geometry',exact:true}).isEnabled());assert.equal(mutations.length,0);
  });
});
