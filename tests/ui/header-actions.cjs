const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const web=path.resolve(__dirname,'../../web');
const id='11111111-1111-4111-8111-111111111111';
async function withHeader({ingress=false,width=1200,locale='en-US',clock=false,longName=false,unknown=false},run){
  const prefix=ingress||process.env.WMR_TEST_INGRESS==='1'?'/api/hassio_ingress/synthetic-header':'';
  let config={id,name:longName?'Wasserzähler '+ 'Lang'.repeat(20):'Main meter',source_id:null,source_revision:null,revision:0,geometry_revision:0,confirmed_geometry_revision:null,calibration_status:'unconfigured',reference:null,orientation:{quarter_turns:0,fine_millidegrees:0},digits:[],dials:[],operation:{interval_seconds:300,max_rate_m3_per_hour:null,frames_per_attempt:3,retry_count:2,ha_included:false,baseline_m3:null,baseline_confirmed:false,enabled:true,rollover_capacity_m3:null},resolution_ml:null};
  let live=null;const mutations=[],escaped=[],requests=[];
  const record=()=>({id,name:config.name,source_id:null,mode:'demo',baseline_m3:null,...(unknown?{}:{acquisition_enabled:config.operation.enabled})});
  const server=http.createServer(async(req,res)=>{
    const url=new URL(req.url,'http://127.0.0.1');const reply=(status,data)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(data));};
    if(prefix&&!url.pathname.startsWith(prefix+'/')){escaped.push(url.pathname);return reply(404,{error:'outside ingress'});}
    const route=url.pathname.slice(prefix.length);requests.push({method:req.method,route});
    res.setHeader('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
    if(req.method!=='GET'){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));
      mutations.push({method:req.method,route,body,intent:req.headers['x-wmr-intent']});
      if(!config||req.headers['x-wmr-intent']!=='same-origin'||body.expected_revision!==config.revision)return reply(409,{error:'stale or invalid'});
      if(req.method==='PATCH'&&route.endsWith('/configuration')&&body.step==='source'){config={...config,name:body.name,revision:config.revision+1};return reply(200,config);}
      if(req.method==='PATCH'&&route.endsWith('/acquisition')&&typeof body.enabled==='boolean'){config={...config,operation:{...config.operation,enabled:body.enabled},revision:config.revision+1};live=body.enabled?'scheduled':'paused';return reply(200,config);}
      if(req.method==='DELETE'&&route===`/api/v1/meters/${id}`&&body.confirm_delete===true){config=null;res.writeHead(204);return res.end();}
      return reply(404,{error:'unsupported mutation'});
    }
    if(route==='/api/v1/meters')return reply(200,{meters:config?[record()]:[]});
    if(route===`/api/v1/meters/${id}`&&config)return reply(200,record());
    if(route===`/api/v1/meters/${id}/configuration`&&config)return reply(200,config);
    if(route===`/api/v1/meters/${id}/reading`&&config){const schedule=live?{state:live,next_attempt_at_ms:live==='scheduled'?1798636900000:null,next_attempt_in_ms:live==='scheduled'?90000:null}:undefined;return reply(200,{meter_id:id,last_accepted:null,latest_attempt:null,manual_baseline_m3:null,manual_baseline_confirmed:false,manual_event_id:null,resume_required:false,...(schedule?{schedule}:{})});}
    if(route===`/api/v1/meters/${id}/learning/status`&&config)return reply(200,{meter_id:id,enabled:false,revision:0,pending_count:0,usage:{meter_count:0,max_meter_count:200,total_image_bytes:0,max_total_image_bytes:67108864,full:false}});
    if(route==='/api/v1/sources')return reply(200,{sources:[]});
    const asset=route==='/'?'index.html':route.slice(1);
    if(['index.html','app.js','styles.css','calibration-geometry.mjs','reading-history.mjs','reading-chart.mjs','recognition-diagnostic.mjs','learning.mjs'].includes(asset)){res.writeHead(200,{'Content-Type':asset.endsWith('.html')?'text/html':asset.endsWith('.css')?'text/css':'text/javascript'});return res.end(await fs.readFile(path.join(web,asset)));}
    return reply(404,{error:'not found'});
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  let browser;
  try{browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});const page=await browser.newPage({viewport:{width,height:900},locale});page.setDefaultTimeout(5000);const origin=`http://127.0.0.1:${server.address().port}`,errors=[],external=[];
    await page.route('**/*',route=>{if(route.request().url().startsWith(origin+'/'))return route.continue();if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&new URL(route.request().url()).hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(route.request().url());return route.abort();});
    page.on('pageerror',e=>errors.push(String(e)));if(clock)await page.clock.install();await page.goto(origin+prefix+'/');
    await run({page,mutations,requests,setLive:enabled=>{live=enabled?'scheduled':'paused';config={...config,revision:config.revision+1,operation:{...config.operation,enabled}};}});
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
