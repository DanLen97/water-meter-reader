const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const meter='11111111-1111-4111-8111-111111111111';
const hint={observation_id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',status:'rejected',reason:'clock_unverified',candidate_raw_m3:null,optical_hint_m3:'12.345678',quality_ppm:null,consecutive_failures:1,completed_at_ms:1798636800000,has_diagnostic:true};
const failed={...hint,observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',status:'failed',reason:'camera_timeout',optical_hint_m3:null,completed_at_ms:1798636860000,has_diagnostic:false};
const accepted={observation_id:'cccccccc-cccc-4ccc-8ccc-cccccccccccc',raw_m3:'12.34',total_m3:'1234.56',observed_at_ms:1798636740000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
function snapshot(attempt,diagnostic){return {meter_id:meter,last_accepted:null,latest_attempt:attempt,latest_diagnostic:diagnostic,manual_baseline_m3:'99.99',manual_baseline_confirmed:false,manual_event_id:null,resume_required:false};}
async function withPanel({language='en',history=false,reading=snapshot(hint,hint),missingImage=false,manualResult=202,manualReading=null,manualAnchor=undefined,manualResponse=undefined,paused=false,configuration={id:meter,revision:7,operation:{enabled:true}},configurationDelay=0,readingDelay=0,clock=false,modelStatus=null},fn){
  const prefix='/api/hassio_ingress/synthetic-reading',requests=[];let current=reading,model=modelStatus;
  const script=await fs.readFile(path.join(__dirname,'../../web/reading-history.mjs'));
  const recognitionScript=await fs.readFile(path.join(__dirname,'../../web/recognition-diagnostic.mjs'));
  const style=await fs.readFile(path.join(__dirname,'../../web/styles.css'));
  const server=http.createServer((req,res)=>{
    const url=new URL(req.url,'http://localhost');requests.push({path:url.pathname,method:req.method,body:null});
    const local=url.pathname.slice(prefix.length);
    if(!url.pathname.startsWith(prefix+'/')){res.writeHead(404);return res.end();}
    if(local==='/reading-history.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(script);}
    if(local==='/recognition-diagnostic.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(recognitionScript);}
    if(local==='/api/v1/recognition-engine'&&model!==null){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(model));}
    if(local==='/styles.css'){res.writeHead(200,{'Content-Type':'text/css'});return res.end(style);}
    if(local==='/'){res.writeHead(200,{'Content-Type':'text/html'});return res.end(`<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1"><link rel=stylesheet href=./styles.css><link rel=icon href="data:,"><main></main><script type=module>import {readingPanel} from './reading-history.mjs';const resourceUrl=p=>new URL('.'+p,location.href).href;document.querySelector('main').append(readingPanel({meterId:'${meter}',language:'${language}',history:${history},paused:${paused},resourceUrl,request:async(p,method='GET',data)=>{const r=await fetch(resourceUrl(p),{method,...(data?{body:JSON.stringify(data)}:{})});if(!r.ok){const e=new Error('test response');e.status=r.status;throw e;}return r.json()}}));</script>`);}
    if(local.endsWith('/configuration')&&req.method==='GET'){return setTimeout(()=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(configuration));},configurationDelay);}
    if(local.endsWith('/request-now')&&req.method==='POST'){let body='';req.on('data',v=>body+=v);return req.on('end',()=>{requests.findLast(x=>x.path===url.pathname).body=JSON.parse(body);const anchor=manualAnchor===undefined?current.latest_attempt?.observation_id??null:manualAnchor;if(manualReading)current=manualReading;res.writeHead(manualResult,{'Content-Type':'application/json'});res.end(JSON.stringify(manualResponse===undefined?{meter_id:meter,status:'scheduled',anchor_observation_id:anchor}:manualResponse));});}
    if(local.endsWith('/reading')){return setTimeout(()=>{res.writeHead(current===null?503:200,{'Content-Type':'application/json'});res.end(JSON.stringify(current));},readingDelay);}
    if(local.endsWith('/history')){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify({meter_id:meter,readings:[accepted],attempts:[hint,failed]}));}
    if(local.includes('/diagnostic/')&&!missingImage){res.writeHead(200,{'Content-Type':'image/png'});return res.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZsAAAAASUVORK5CYII=','base64'));}
    res.writeHead(404);res.end();
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});
  try{const page=await browser.newPage({viewport:{width:360,height:720}});if(clock)await page.clock.install({time:new Date('2040-01-01T00:00:00Z')});await page.goto(`http://127.0.0.1:${server.address().port}${prefix}/`);await fn(page,requests,value=>current=value,value=>model=value);}
  finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
}
test('overview opens its latest recognition image without click, separates candidate and accepted values and refreshes read-only',async()=>{
  await withPanel({clock:true},async(page,requests,setReading)=>{
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
    assert.equal(await page.locator('.readout').filter({hasText:'12.345678'}).count(),0);
    assert.equal(await page.getByText('99.99 m³',{exact:true}).count(),0);
    let img=page.getByRole('img',{name:'Recognition overlay'});await img.waitFor();
    assert.match(await img.getAttribute('src'),new RegExp(hint.observation_id+'/diagnostic/overlay$'));
    await page.getByRole('button',{name:'Original',exact:true}).click();
    img=page.getByRole('img',{name:'Original image'});await img.waitFor();
    assert.match(await img.getAttribute('src'),new RegExp(hint.observation_id+'/diagnostic/original$'));
    assert.equal(await page.getByRole('button',{name:'Refresh reading status'}).count(),0);
    setReading(snapshot(failed,hint));await page.clock.runFor(30000);
    await page.getByRole('heading',{name:'Previous retained image'}).waitFor();
    await page.getByText('Camera timed out',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
    assert(requests.every(x=>x.method==='GET'&&x.path.startsWith('/api/hassio_ingress/synthetic-reading/')));
  });
});
test('history groups dated scroll rows and expands diagnostic details without promotion',async()=>{
  await withPanel({history:true},async(page)=>{
    await page.getByText('1234.56 m³',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Refresh',exact:true}).waitFor();
    assert.equal(await page.locator('.history-row').count(),3);
    assert(await page.locator('.history-date').count()>=1);
    const failedSummary=page.locator('.history-row > summary').filter({hasText:'Failed'});
    await failedSummary.locator('.history-reason').filter({hasText:/^Camera timed out$/}).waitFor();
    const rejectedSummary=page.locator('.history-row > summary').filter({hasText:'12.345678 m³'});
    await rejectedSummary.locator('.history-reason').filter({hasText:/^Time basis not qualified for confirmed readings$/}).waitFor();
    const confirmedSummary=page.locator('.history-row > summary').filter({hasText:'1234.56 m³'});
    await confirmedSummary.locator('.history-status.is-confirmed').filter({hasText:'Accepted'}).waitFor();
    assert.equal(await confirmedSummary.locator('.history-reason').innerText(),'');
    assert.equal(await page.locator('.history-row[open]').count(),0);
    await page.getByLabel('Filter history').selectOption('confirmed');
    assert.equal(await page.locator('.history-row').count(),1);
    await page.getByLabel('Filter history').selectOption('all');
    assert.equal(await page.getByRole('img').count(),0);
    const row=page.locator('.history-row').filter({hasText:'12.345678 m³'});
    await row.locator('summary').click();
    await row.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
    await row.getByRole('button',{name:'Show diagnostic images'}).click();
    await row.getByRole('img',{name:'Recognition overlay'}).waitFor();
    assert.match(await row.getByRole('img',{name:'Recognition overlay'}).getAttribute('src'),new RegExp(hint.observation_id+'/diagnostic/overlay$'));
  });
});
test('German overview handles a missing retained image without fabricating a reading',async()=>{
  await withPanel({language:'de',missingImage:true},async(page)=>{
    await page.getByText('Noch keine bestätigte Messung',{exact:true}).waitFor();
    await page.getByText('Bild nicht mehr verfügbar.',{exact:true}).waitFor();
    assert.equal(await page.locator('.readout').filter({hasText:'12,345678'}).count(),0);
  });
});

test('manual request uses the expected configuration revision and waits for a new attempt without promoting it',async()=>{
  await withPanel({manualReading:snapshot(failed,hint)},async(page,requests)=>{
    const action=page.getByRole('button',{name:'Update reading now'});await action.click();
    await page.getByText('Camera timed out',{exact:true}).waitFor();
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    assert.deepEqual(requests.filter(x=>x.method==='POST').map(x=>x.body),[{expected_revision:7}]);
    assert.deepEqual(requests.filter(x=>/\/(configuration|request-now)$/.test(x.path)).map(x=>x.method),['GET','POST']);
    assert.equal(requests.filter(x=>x.method==='POST').length,1);
  });
});
test('a rejected manual request is not retried and paused meters cannot request an attempt',async()=>{
  await withPanel({manualResult:409},async(page,requests)=>{
    await page.getByRole('button',{name:'Update reading now'}).click();
    await page.getByText(/Request unavailable/).waitFor();
    assert.equal(requests.filter(x=>x.method==='POST').length,1);
  });
  await withPanel({paused:true},async(page,requests)=>{
    const button=page.getByRole('button',{name:'Update reading now'});await button.waitFor();assert(await button.isDisabled());
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
});

test('retained diagnostic identity is validated independently of unqualified wall-clock ordering',async()=>{
  const {readingSnapshot}=await import('../../web/reading-history.mjs');
  assert.equal(readingSnapshot(snapshot(failed,hint),meter).latest_diagnostic.observation_id,hint.observation_id);
  assert.throws(()=>readingSnapshot(snapshot(hint,{...hint,observation_id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd'}),meter));
  const priorByInsertion={...hint,completed_at_ms:failed.completed_at_ms+1};
  assert.equal(readingSnapshot(snapshot(failed,priorByInsertion),meter).latest_diagnostic.completed_at_ms,priorByInsertion.completed_at_ms);
  assert.throws(()=>readingSnapshot(snapshot(failed,{...hint,has_diagnostic:false}),meter));
  assert.throws(()=>readingSnapshot(snapshot(hint,{...hint,optical_hint_m3:'14'}),meter));
});

test('manual request fetches fresh configuration and rejects wrong identity, disabled and invalid revision',async()=>{
  for(const configuration of [{id:meter,revision:31,operation:{enabled:false}},{id:'other',revision:31,operation:{enabled:true}},{id:meter,revision:-1,operation:{enabled:true}}]){
    await withPanel({configuration},async(page,requests)=>{
      await page.getByRole('button',{name:'Update reading now'}).click();
      await page.getByText(/Request unavailable/).waitFor();
      assert.equal(requests.filter(x=>x.method==='POST').length,0);
    });
  }
  await withPanel({configuration:{id:meter,revision:43,operation:{enabled:true}},manualReading:snapshot(failed,hint)},async(page,requests)=>{
    await page.getByRole('button',{name:'Update reading now'}).click();await page.getByText('Camera timed out',{exact:true}).waitFor();
    assert.deepEqual(requests.filter(x=>x.method==='POST').map(x=>x.body),[{expected_revision:43}]);
  });
});
test('leaving the current reading view while configuration is fetching prevents acquisition request',async()=>{
  await withPanel({configurationDelay:350},async(page,requests)=>{
    const response=page.waitForResponse(r=>r.url().endsWith('/configuration'));
    await page.getByRole('button',{name:'Update reading now'}).click();
    await page.locator('main').evaluate(el=>el.replaceChildren());
    await response;await page.waitForTimeout(100);
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
});


test('regressed wall time does not hide a prior retained image or promote its hint',async()=>{
  const priorByInsertion={...hint,completed_at_ms:failed.completed_at_ms+1};
  await withPanel({reading:snapshot(failed,priorByInsertion)},async(page,requests)=>{
    await page.getByRole('heading',{name:'Previous retained image'}).waitFor();
    await page.getByText('Camera timed out',{exact:true}).waitFor();
    await page.getByRole('img',{name:'Recognition overlay',exact:true}).waitFor();
    assert(requests.some(r=>r.path.includes(priorByInsertion.observation_id+'/diagnostic/overlay')));
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
  });
});


test('manual scheduling uses the committed server anchor, not a stale overview snapshot',async()=>{
  const requested={...hint,observation_id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',optical_hint_m3:'12.345679',completed_at_ms:1798636900000};
  // A normal attempt finishes after the browser's last GET but before the
  // guarded POST scheduling instant. The server anchors that committed row.
  await withPanel({reading:snapshot(hint,hint),manualReading:snapshot(failed,hint),manualAnchor:failed.observation_id},async(page,requests,setReading)=>{
    await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
    const action=page.getByRole('button',{name:'Update reading now'});await action.click();
    await page.getByText('Camera timed out',{exact:true}).waitFor();
    assert.equal(await action.isDisabled(),true,'the regular attempt at the server anchor must not finish polling');
    await page.getByText('Requested. Waiting for a newer stored attempt.',{exact:true}).waitFor();
    assert.equal(await page.getByText(/New attempt displayed/).count(),0);
    setReading(snapshot(requested,requested));
    await page.getByText('Optical hint (not confirmed): 12.345679 m³',{exact:true}).waitFor();
    await page.getByText('Requested. A newer stored attempt is displayed; it is not confirmed as the requested attempt.',{exact:true}).waitFor();
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    assert.equal(await action.isDisabled(),false);
    assert.equal(requests.filter(x=>x.method==='POST').length,1);
    assert(requests.filter(x=>x.path.endsWith('/reading')).length>=3);
  });
});

test('manual scheduling fails closed for absent or malformed server anchor',async()=>{
  for(const manualResponse of [{meter_id:meter,status:'scheduled'},{meter_id:meter,status:'scheduled',anchor_observation_id:'not-an-id'},{meter_id:meter,status:'scheduled',anchor_observation_id:{}},{meter_id:'wrong',status:'scheduled',anchor_observation_id:null}])await withPanel({manualResponse,manualReading:snapshot(failed,hint)},async(page,requests)=>{
    await page.getByRole('button',{name:'Update reading now'}).click();
    await page.getByText('Request not confirmed. Check the reading status before retrying.',{exact:true}).waitFor();
    assert.equal(requests.filter(x=>x.method==='POST').length,1);
    assert.equal(requests.filter(x=>x.path.endsWith('/reading')).length,1,'malformed acknowledgement cannot authorize polling for a result');
    await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
  });
});

const futureSchedule=(state,remaining=90000,wall=1798637000000)=>({state,next_attempt_at_ms:wall,next_attempt_in_ms:remaining});
const inactiveSchedule=state=>({state,next_attempt_at_ms:null,next_attempt_in_ms:null});
test('scheduler-only refresh retains photo mode and expanded attempt, uses server duration, and never mutates',async()=>{
  const base={...snapshot(hint,hint),last_accepted:accepted,schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,clock:true},async(page,requests,setReading)=>{
    const schedule=page.locator('.schedule-status');await schedule.getByText('Next planned measurement attempt',{exact:true}).waitFor();
    await schedule.getByText('Scheduled',{exact:true}).waitFor();
    assert.equal(await schedule.locator('.schedule-state').getAttribute('aria-live'),'polite');
    assert.match(await schedule.innerText(),/1 min 30 sec/);assert.match(await schedule.innerText(),/server clock.*approximate/i);
    await page.getByRole('button',{name:'Original',exact:true}).click();await page.locator('.last-attempt > summary').click();
    setReading({...base,schedule:futureSchedule('retry_wait',5000,null)});await page.clock.runFor(30000);
    await schedule.getByText('Waiting to retry',{exact:true}).waitFor();
    assert.match(await schedule.innerText(),/5 sec/);assert.match(await schedule.innerText(),/clock unavailable/i);
    assert.equal(await page.locator('.last-attempt').getAttribute('open'),'');
    assert.equal(await page.getByRole('button',{name:'Original',exact:true}).getAttribute('aria-pressed'),'true');
    assert.equal(await page.getByRole('button',{name:'Refresh reading status'}).count(),0);
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
    for(const [state,label] of [['corroboration_wait','Waiting for corroboration'],['due','Due'],['running','Running'],['paused','Paused'],['unavailable','Unavailable']]){
      setReading({...base,schedule:state==='corroboration_wait'?futureSchedule(state,3000):inactiveSchedule(state)});await page.clock.runFor(30000);
      await schedule.getByText(label,{exact:true}).waitFor();
      if(state==='paused')assert(await page.getByRole('button',{name:'Update reading now'}).isDisabled());
    }
  });
});
test('missing or malformed schedule remains unavailable without hiding existing measurement evidence',async()=>{
  const base={...snapshot(hint,hint),last_accepted:accepted};
  await withPanel({reading:base,clock:true},async(page,requests,setReading)=>{
    const schedule=page.locator('.schedule-status');await schedule.getByText('Unavailable',{exact:true}).waitFor();
    for(const malformed of [futureSchedule('scheduled',0),futureSchedule('scheduled',-1),futureSchedule('retry_wait',2,'not-an-epoch'),futureSchedule('paused'),{state:'unknown',next_attempt_at_ms:null,next_attempt_in_ms:null}]){
      const response=page.waitForResponse(r=>r.url().endsWith('/reading'));setReading({...base,schedule:malformed});await page.clock.runFor(30000);await response;
      await schedule.getByText('Unavailable',{exact:true}).waitFor();
      await page.getByText('1234.56 m³',{exact:true}).waitFor();
      await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
    }
  });
});

test('automatic retry recovers an unavailable reading without an overview refresh button',async()=>{
  await withPanel({reading:null,clock:true},async(page,requests,setReading)=>{
    await page.getByText('Reading data could not be loaded. An automatic status retry follows.',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Refresh reading status'}).count(),0);
    setReading({...snapshot(hint,hint),schedule:futureSchedule('scheduled')});await page.clock.runFor(30000);
    await page.locator('.schedule-status').getByText('Scheduled',{exact:true}).waitFor();
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
});


test('manual button is visibly disabled during automatic readback and restored only if scheduler permits',async()=>{
  const base={...snapshot(hint,hint),schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,clock:true,readingDelay:1500},async(page,requests,setReading)=>{
    const manual=page.getByRole('button',{name:'Update reading now'});await manual.waitFor();assert.equal(await manual.isDisabled(),false);
    const next=page.waitForRequest(r=>r.url().endsWith('/reading'));await page.clock.runFor(30000);await next;
    assert.equal(await manual.isDisabled(),true);
    const response=page.waitForResponse(r=>r.url().endsWith('/reading'));await response;
    await page.locator('.reading-now button:not([disabled])').waitFor();
    setReading({...base,schedule:inactiveSchedule('paused')});await page.clock.runFor(30000);
    await page.locator('.schedule-status').getByText('Paused',{exact:true}).waitFor();assert(await manual.isDisabled());
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
});


test('recognized live scheduler state overrides stale paused metadata and disables impossible manual requests',async()=>{
  const base=snapshot(hint,hint);
  await withPanel({paused:true,reading:{...base,schedule:inactiveSchedule('paused')},clock:true},async(page,requests,setReading)=>{
    const manual=page.getByRole('button',{name:'Update reading now'}),schedule=page.locator('.schedule-status');
    await schedule.getByText('Paused',{exact:true}).waitFor();assert(await manual.isDisabled());
    setReading({...base,schedule:futureSchedule('scheduled')});await page.clock.runFor(30000);
    await schedule.getByText('Scheduled',{exact:true}).waitFor();
    await page.locator('.reading-now button:not([disabled])').waitFor();
    assert.equal(await page.locator('.attempt-status').getByText('Scheduled measurements paused',{exact:true}).isVisible(),false);
    for(const [state,label] of [['running','Running'],['due','Due'],['retry_wait','Waiting to retry'],['corroboration_wait','Waiting for corroboration'],['unavailable','Unavailable'],['paused','Paused']]){
      setReading({...base,schedule:['retry_wait','corroboration_wait'].includes(state)?futureSchedule(state):inactiveSchedule(state)});await page.clock.runFor(30000);
      await schedule.getByText(label,{exact:true}).waitFor();assert(await manual.isDisabled(),state+' cannot accept a normal manual request');
    }
    setReading({...base,schedule:futureSchedule('scheduled')});await page.clock.runFor(30000);
    await schedule.getByText('Scheduled',{exact:true}).waitFor();await page.locator('.reading-now button:not([disabled])').waitFor();
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
    assert.equal(await page.getByRole('button',{name:'Refresh reading status'}).count(),0);
  });
});

test('known live availability never bypasses fresh configuration validation; missing legacy schedule falls back safely',async()=>{
  const base=snapshot(hint,hint);
  await withPanel({paused:true,reading:{...base,schedule:futureSchedule('scheduled')},configuration:{id:meter,revision:7,operation:{enabled:false}}},async(page,requests)=>{
    const manual=page.getByRole('button',{name:'Update reading now'});await manual.click();
    await page.getByText(/Request unavailable/).waitFor();assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
  await withPanel({paused:false,reading:base,clock:true},async(page,requests,setReading)=>{
    const manual=page.getByRole('button',{name:'Update reading now'});await manual.waitFor();assert.equal(await manual.isDisabled(),false,'older backend falls back to initial enabled configuration');
    setReading({...base,schedule:{state:'scheduled',next_attempt_at_ms:null,next_attempt_in_ms:0}});await page.clock.runFor(30000);
    await page.locator('.schedule-status').getByText('Unavailable',{exact:true}).waitFor();assert(await manual.isDisabled(),'malformed advertised status cannot authorize a manual action');
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
});


test('exact V2 operational policy and proven accepted image are distinct from optical hints',async()=>{
  const policy='own-window-rollover-v2-static-burst-v1';
  const capability={phase:{available:true,model_id:'own-window-rollover-v2',diagnostic_only:true},
    stock:{available:true,diagnostic_only:true},
    operational:{available:true,model_id:'own-window-rollover-v2',policy_id:policy,clock_policy:'local-clock-continuity-v1',clock_ready:false,scope:'eight_confirmed_rollers'}};
  const acceptedAttempt={...hint,observation_id:accepted.observation_id,status:'accepted',reason:'coherent_complete_burst',candidate_raw_m3:accepted.raw_m3,optical_hint_m3:null,quality_ppm:null,consecutive_failures:0};
  const reading={...snapshot(acceptedAttempt,acceptedAttempt),last_accepted:{...accepted,operational_policy_id:policy},schedule:futureSchedule('scheduled')};
  await withPanel({reading,modelStatus:capability,clock:true},async(page,requests,setReading,setModel)=>{
    await page.locator('.operational-model-status').filter({hasText:/warming up or interrupted/}).waitFor();
    await page.getByText('Measurement policy: '+policy,{exact:true}).waitFor();
    await page.getByText('1234.56 m³',{exact:true}).waitFor();
    assert.match(await page.getByRole('img',{name:'Recognition overlay'}).getAttribute('src'),new RegExp(accepted.observation_id+'/diagnostic/overlay$'));
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
    setModel({...capability,operational:{...capability.operational,clock_ready:true}});
    await page.clock.runFor(30000);await page.locator('.operational-model-status').filter({hasText:/clock continuity ready/}).waitFor();
    setModel({...capability,phase:{available:false,model_id:null,diagnostic_only:true},operational:{...capability.operational,available:false}});
    await page.clock.runFor(30000);await page.locator('.operational-model-status').filter({hasText:/No new V2 readings possible/}).waitFor();
    await page.getByText('1234.56 m³',{exact:true}).waitFor();
    assert.equal(requests.filter(x=>x.method==='POST').length,0);
  });
});
