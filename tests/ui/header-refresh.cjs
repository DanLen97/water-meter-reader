const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const web=path.resolve(__dirname,'../../web');
const id='11111111-1111-4111-8111-111111111111';
async function withRefresh({ingress=false,width=1200,locale='en-US',clock=false,longName=false,unknown=false,readDelay=0,manualDelay=0},run){
  const prefix=ingress||process.env.WMR_TEST_INGRESS==='1'?'/api/hassio_ingress/synthetic-header':'';
  let config={id,name:longName?'Wasserzähler '+ 'Lang'.repeat(20):'Main meter',source_id:null,source_revision:null,revision:0,geometry_revision:0,confirmed_geometry_revision:null,calibration_status:'unconfigured',reference:null,orientation:{quarter_turns:0,fine_millidegrees:0},digits:[],dials:[],operation:{interval_seconds:300,max_rate_m3_per_hour:null,frames_per_attempt:3,retry_count:2,ha_included:false,baseline_m3:null,baseline_confirmed:false,enabled:true,rollover_capacity_m3:null},resolution_ml:null};
  let live=null,failRead=false;const mutations=[],escaped=[],requests=[];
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
      if(req.method==='POST'&&route.endsWith('/reading/request-now'))return setTimeout(()=>reply(409,{error:'busy'}),manualDelay);
      if(req.method==='PATCH'&&route.endsWith('/configuration')&&body.step==='source'){config={...config,name:body.name,revision:config.revision+1};return reply(200,config);}
      if(req.method==='PATCH'&&route.endsWith('/acquisition')&&typeof body.enabled==='boolean'){config={...config,operation:{...config.operation,enabled:body.enabled},revision:config.revision+1};live=body.enabled?'scheduled':'paused';return reply(200,config);}
      if(req.method==='DELETE'&&route===`/api/v1/meters/${id}`&&body.confirm_delete===true){config=null;res.writeHead(204);return res.end();}
      return reply(404,{error:'unsupported mutation'});
    }
    if(route==='/api/v1/meters')return reply(200,{meters:config?[record()]:[]});
    if(route===`/api/v1/meters/${id}`&&config)return reply(200,record());
    if(route===`/api/v1/meters/${id}/configuration`&&config)return reply(200,config);
    if(route===`/api/v1/meters/${id}/reading`&&config){const schedule=live?{state:live,next_attempt_at_ms:live==='scheduled'?1798636900000:null,next_attempt_in_ms:live==='scheduled'?90000:null}:undefined;const last_accepted={observation_id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',raw_m3:'1',total_m3:'1',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};return setTimeout(()=>reply(failRead?503:200,{meter_id:id,last_accepted,latest_attempt:null,manual_baseline_m3:null,manual_baseline_confirmed:false,manual_event_id:null,resume_required:false,...(schedule?{schedule}:{})}),readDelay);}
    if(route===`/api/v1/meters/${id}/reading-series`&&config)return reply(200,{meter_id:id,points:[]});
    if(route===`/api/v1/meters/${id}/history`&&config)return setTimeout(()=>reply(failRead?503:200,{meter_id:id,readings:[],attempts:[]}),readDelay);
    if(route===`/api/v1/meters/${id}/learning/status`&&config)return reply(200,{meter_id:id,enabled:false,revision:0,pending_count:0,usage:{meter_count:0,max_meter_count:200,total_image_bytes:0,max_total_image_bytes:67108864,full:false}});
    if(route==='/api/v1/sources')return reply(200,{sources:[]});
    const asset=route==='/'?'index.html':route.slice(1);
    if(['index.html','app.js','styles.css','calibration-geometry.mjs','reading-history.mjs','reading-chart.mjs','ui-icons.mjs','recognition-diagnostic.mjs','learning.mjs'].includes(asset)){res.writeHead(200,{'Content-Type':asset.endsWith('.html')?'text/html':asset.endsWith('.css')?'text/css':'text/javascript'});return res.end(await fs.readFile(path.join(web,asset)));}
    return reply(404,{error:'not found'});
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  let browser;
  try{browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});const page=await browser.newPage({viewport:{width,height:900},locale});page.setDefaultTimeout(5000);const origin=`http://127.0.0.1:${server.address().port}`,errors=[],external=[];
    await page.route('**/*',route=>{if(route.request().url().startsWith(origin+'/'))return route.continue();if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&new URL(route.request().url()).hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(route.request().url());return route.abort();});
    page.on('pageerror',e=>errors.push(String(e)));if(clock)await page.clock.install({time:new Date("2040-01-02T03:04:05Z")});await page.goto(origin+prefix+'/');
    await run({page,mutations,requests,setReadFailure:value=>failRead=value,setLive:enabled=>{live=enabled?'scheduled':'paused';config={...config,revision:config.revision+1,operation:{...config.operation,enabled}};}});
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);assert.deepEqual(escaped,[]);assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1);
  }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
}

const refreshLabel='Refresh displayed data';
test('header refresh reports actual successful readback, handles failed refresh, and is only a guarded GET',async()=>{
  await withRefresh({clock:true,readDelay:500},async({page,mutations,requests,setReadFailure})=>{
    const refresh=page.getByRole('button',{name:refreshLabel,exact:true});await refresh.waitFor();assert(await refresh.isDisabled());
    await refresh.locator('time').waitFor();await page.locator('.meter-data-refresh:not([disabled])').waitFor();
    const first=await refresh.locator('time').getAttribute('datetime');assert.match(first,/^2040-01-02T03:04:/);
    await page.getByText('1 m³',{exact:true}).waitFor();
    const actions=page.locator('.meter-title-actions button');assert.equal(await actions.locator('svg[aria-hidden=true]').count(),3);
    assert.equal(await refresh.locator('svg[aria-hidden=true]').count(),1);
    const oldReads=requests.filter(r=>r.route.endsWith('/reading')).length;
    await page.clock.runFor(1000);await refresh.click();assert(await refresh.isDisabled());
    await page.locator('.meter-data-refresh:not([disabled])').waitFor();assert.notEqual(await refresh.locator('time').getAttribute('datetime'),first);
    assert.equal(requests.filter(r=>r.route.endsWith('/reading')).length,oldReads+1);
    const latest=await refresh.locator('time').getAttribute('datetime');setReadFailure(true);await refresh.click();
    await refresh.getByText(/Refresh failed/).waitFor();assert.equal(await refresh.locator('time').getAttribute('datetime'),latest);assert.equal(await refresh.isDisabled(),false);
    setReadFailure(false);await refresh.click();await page.locator('.meter-data-refresh:not([disabled])').waitFor();await refresh.getByText(/Data fetched/).waitFor();
    assert.equal(mutations.length,0);
    await page.getByRole('tab',{name:'History',exact:true}).click();await refresh.locator('time').waitFor();
    const historyReads=requests.filter(r=>r.route.endsWith('/history')).length;await refresh.click();await page.locator('.meter-data-refresh:not([disabled])').waitFor();assert.equal(requests.filter(r=>r.route.endsWith('/history')).length,historyReads+1);
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();assert.equal(await refresh.count(),0);assert.equal(mutations.length,0);
  });
});
test('German mobile ingress header refresh text and icons fit with long meter name and no acquisition',async()=>{
  await withRefresh({ingress:true,width:360,locale:'de-DE',longName:true,clock:true},async({page,mutations,requests})=>{
    const refresh=page.getByRole('button',{name:'Angezeigte Daten aktualisieren',exact:true});await refresh.locator('time').waitFor();
    assert.match(await refresh.innerText(),/Daten abgerufen/);await refresh.click();await page.locator('.meter-data-refresh:not([disabled])').waitFor();
    assert.equal(mutations.length,0);assert.equal(requests.filter(r=>r.route.endsWith('/reading')).length,2);
    assert(await page.locator('.meter-title-head').evaluate(el=>Array.from(el.querySelectorAll('button')).every(b=>b.getBoundingClientRect().right<=window.innerWidth)));
  });
});


test('header refresh is blocked during explicit measurement request and restores read-only retry afterwards',async()=>{
  await withRefresh({manualDelay:1000},async({page,mutations})=>{
    const refresh=page.getByRole('button',{name:refreshLabel,exact:true});await refresh.locator('time').waitFor();
    const action=page.getByRole('button',{name:'Update reading now',exact:true});await action.click();
    await refresh.getByText('Data refresh blocked',{exact:true}).waitFor();assert(await refresh.isDisabled());
    await page.locator('.meter-data-refresh:not([disabled])').waitFor();
    assert.deepEqual(mutations.map(m=>[m.method,m.route,m.body]),[['POST',`/api/v1/meters/${id}/reading/request-now`,{expected_revision:0}]]);
    await refresh.click();await page.locator('.meter-data-refresh:not([disabled])').waitFor();assert.equal(mutations.length,1);
  });
});


test('read-only refresh never overwrites an unsaved configuration draft or starts a configuration timer',async()=>{
  await withRefresh({clock:true,ingress:true},async({page,mutations,requests})=>{
    const refresh=page.getByRole('button',{name:refreshLabel,exact:true});await refresh.locator('time').waitFor();
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();await page.getByRole('button',{name:'1 Image source',exact:true}).click();
    const name=page.getByLabel('Meter name',{exact:true});await name.waitFor();await name.fill('Unsaved meter draft');
    assert.equal(await refresh.count(),0);const n=requests.filter(r=>r.route.endsWith('/reading')||r.route.endsWith('/history')||r.route.endsWith('/configuration')).length;
    await page.clock.runFor(60000);assert.equal(requests.filter(r=>r.route.endsWith('/reading')||r.route.endsWith('/history')||r.route.endsWith('/configuration')).length,n);
    assert.equal(await name.inputValue(),'Unsaved meter draft');
    await page.getByRole('tab',{name:'Overview',exact:true}).click();await refresh.locator('time').waitFor();const overviewUrl=page.url();await refresh.click();await page.locator('.meter-data-refresh:not([disabled])').waitFor();assert.equal(page.url(),overviewUrl);
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();await name.waitFor();assert.equal(await name.inputValue(),'Unsaved meter draft');assert.equal(mutations.length,0);
  });
});
