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
async function withPanel({language='en',history=false,reading=snapshot(hint,hint),missingImage=false,manualResult=202,manualReading=null,manualAnchor=undefined,manualResponse=undefined,paused=false,configuration={id:meter,revision:7,operation:{enabled:true}},configurationDelay=0,readingDelay=0,clock=false,modelStatus=null,historyData=null,historyDelay=0,seriesData=null,seriesDelay=0,ignoreChartAbort=false,width=360,ingress=true},fn){
  const prefix=ingress?'/api/hassio_ingress/synthetic-reading':'',requests=[];let current=reading,model=modelStatus,currentHistory=historyData??{meter_id:meter,readings:[accepted],attempts:[hint,failed]},currentSeries=seriesData??{meter_id:meter,points:[]},seriesDelayMs=seriesDelay;
  const script=await fs.readFile(path.join(__dirname,'../../web/reading-history.mjs'));
  const chartScript=await fs.readFile(path.join(__dirname,'../../web/reading-chart.mjs'));
  const iconScript=await fs.readFile(path.join(__dirname,'../../web/ui-icons.mjs'));
  const recognitionScript=await fs.readFile(path.join(__dirname,'../../web/recognition-diagnostic.mjs'));
  const style=await fs.readFile(path.join(__dirname,'../../web/styles.css'));
  const server=http.createServer((req,res)=>{
    const url=new URL(req.url,'http://localhost');requests.push({path:url.pathname,method:req.method,body:null});
    const local=url.pathname.slice(prefix.length);
    if(!url.pathname.startsWith(prefix+'/')){res.writeHead(404);return res.end();}
    if(local==='/ui-icons.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(iconScript);}
    if(local==='/reading-chart.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(chartScript);}
    if(local==='/reading-history.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(script);}
    if(local==='/recognition-diagnostic.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(recognitionScript);}
    if(local==='/api/v1/recognition-engine'&&model!==null){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(model));}
    if(local==='/styles.css'){res.writeHead(200,{'Content-Type':'text/css'});return res.end(style);}
    if(local==='/'){res.writeHead(200,{'Content-Type':'text/html'});return res.end(`<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1"><link rel=stylesheet href=./styles.css><link rel=icon href="data:,"><button id=refresh-test>Refresh displayed data test</button><main id=meter-panel></main><script type=module>import {readingPanel} from './reading-history.mjs';const resourceUrl=p=>new URL('.'+p,location.href).href;document.querySelector('main').append(readingPanel({meterId:'${meter}',language:'${language}',history:${history},paused:${paused},resourceUrl,registerRefresh:refresh=>document.querySelector('#refresh-test').addEventListener('click',refresh),onRefreshState:state=>{const el=document.querySelector('#refresh-test');el.disabled=state.pending||state.blocked;el.dataset.last=state.lastSuccessMs??'';el.dataset.pending=String(state.pending);el.dataset.failed=String(state.failed);},request:async(p,method='GET',data,signal)=>{const r=await fetch(resourceUrl(p),{method,cache:'no-store',signal:${ignoreChartAbort}&&p.endsWith('/reading-series')?undefined:signal,...(data?{body:JSON.stringify(data)}:{})});if(!r.ok){const e=new Error('test response');e.status=r.status;throw e;}return r.json()}}));</script>`);}
    if(local.endsWith('/configuration')&&req.method==='GET'){return setTimeout(()=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(configuration));},configurationDelay);}
    if(local.endsWith('/request-now')&&req.method==='POST'){let body='';req.on('data',v=>body+=v);return req.on('end',()=>{requests.findLast(x=>x.path===url.pathname).body=JSON.parse(body);const anchor=manualAnchor===undefined?current.latest_attempt?.observation_id??null:manualAnchor;if(manualReading)current=manualReading;res.writeHead(manualResult,{'Content-Type':'application/json'});res.end(JSON.stringify(manualResponse===undefined?{meter_id:meter,status:'scheduled',anchor_observation_id:anchor}:manualResponse));});}
    if(local.endsWith('/reading')){return setTimeout(()=>{res.writeHead(current===null?503:200,{'Content-Type':'application/json'});res.end(JSON.stringify(current));},readingDelay);}
    if(local.endsWith('/reading-series')){const value=currentSeries;const timer=setTimeout(()=>{if(!res.destroyed){res.writeHead(200,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(value));}},seriesDelayMs);res.once('close',()=>clearTimeout(timer));return;}
    if(local.endsWith('/history')){return setTimeout(()=>{res.writeHead(currentHistory===null?503:200,{'Content-Type':'application/json'});res.end(JSON.stringify(currentHistory));},historyDelay);}
    if(local.includes('/diagnostic/')&&!missingImage){res.writeHead(200,{'Content-Type':'image/png'});return res.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZsAAAAASUVORK5CYII=','base64'));}
    res.writeHead(404);res.end();
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});
  try{const page=await browser.newPage({viewport:{width,height:720}});if(clock)await page.clock.install({time:new Date('2040-01-01T00:00:00Z')});await page.goto(`http://127.0.0.1:${server.address().port}${prefix}/`);await fn(page,requests,value=>current=value,value=>model=value,value=>currentHistory=value,value=>currentSeries=value,value=>seriesDelayMs=value);}
  finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
}
test('overview opens its latest recognition image without click, separates candidate and accepted values and refreshes read-only',async()=>{
  await withPanel({clock:true},async(page,requests,setReading)=>{
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    await page.getByText('Time basis not qualified for confirmed readings',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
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
    await page.getByText('12.34 m³',{exact:true}).waitFor();
    assert.equal(await page.getByText('1234.56 m³',{exact:true}).count(),0);
    await page.getByRole('button',{name:'Refresh',exact:true}).waitFor();
    assert.equal(await page.locator('.history-row').count(),3);
    assert(await page.locator('.history-date').count()>=1);
    const failedSummary=page.locator('.history-row > summary').filter({hasText:'Failed'});
    await failedSummary.locator('.history-reason').filter({hasText:/^Camera timed out$/}).waitFor();
    const rejectedSummary=page.locator('.history-row > summary').filter({hasText:'12.345678 m³'});
    await rejectedSummary.locator('.history-reason').filter({hasText:/^Time basis not qualified for confirmed readings$/}).waitFor();
    const confirmedSummary=page.locator('.history-row > summary').filter({hasText:'12.34 m³'});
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
    assert.equal(await page.getByRole('button',{name:'Update reading now'}).getAttribute('aria-busy'),'false');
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
    await page.getByText('Time basis not qualified for confirmed readings',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
    const action=page.getByRole('button',{name:'Update reading now'});await action.click();
    await page.getByText('Camera timed out',{exact:true}).waitFor();
    assert.equal(await action.isDisabled(),true,'the regular attempt at the server anchor must not finish polling');
    await page.getByText('Requested. Waiting for a newer stored attempt.',{exact:true}).waitFor();
    assert.equal(await page.getByText(/New attempt displayed/).count(),0);
    setReading(snapshot(requested,requested));
    await page.locator('img[src$="'+requested.observation_id+'/diagnostic/overlay"]').waitFor();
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
    await page.getByText('Time basis not qualified for confirmed readings',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
  });
});

const futureSchedule=(state,remaining=90000,wall=1798637000000)=>({state,next_attempt_at_ms:wall,next_attempt_in_ms:remaining});
const inactiveSchedule=state=>({state,next_attempt_at_ms:null,next_attempt_in_ms:null});
test('scheduler-only refresh retains photo mode, shows only server-provided local time, and never mutates',async()=>{
  const base={...snapshot(hint,hint),last_accepted:accepted,schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,clock:true},async(page,requests,setReading)=>{
    const schedule=page.locator('.schedule-status');await schedule.getByText('Next reading',{exact:true}).waitFor();
    await schedule.getByText('Scheduled',{exact:true}).waitFor();
    assert.equal(await schedule.locator('.schedule-state').getAttribute('aria-live'),'polite');
    const expected=await page.evaluate(ms=>new Intl.DateTimeFormat('en-GB',{dateStyle:'medium',timeStyle:'short'}).format(ms),base.schedule.next_attempt_at_ms);
    assert.equal(await schedule.locator('.schedule-time').innerText(),expected);assert.doesNotMatch(await schedule.innerText(),/1 min 30 sec|server clock/i);
    await page.getByRole('button',{name:'Original',exact:true}).click();
    setReading({...base,schedule:futureSchedule('retry_wait',5000,null)});await page.clock.runFor(30000);
    await schedule.getByText('Waiting to retry',{exact:true}).waitFor();
    assert.equal(await schedule.locator('.schedule-time').innerText(),'Time unavailable');
    assert.equal(await page.locator('.last-attempt').count(),0);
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
      await page.getByText('12.34 m³',{exact:true}).waitFor();
      await page.getByText('Time basis not qualified for confirmed readings',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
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
    assert.equal(await schedule.getByText('Paused',{exact:true}).isVisible(),false);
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


test('compact accepted overview is localized, actual duration is matched, and technical status lives outside overview',async()=>{
  const policy='own-window-rollover-v2-static-burst-v1';
  const acceptedAttempt={...hint,observation_id:accepted.observation_id,status:'accepted',reason:'coherent_complete_burst',candidate_raw_m3:accepted.raw_m3,optical_hint_m3:null,quality_ppm:null,consecutive_failures:0,duration_ms:1437,model_score_ppm:934567};
  const reading={...snapshot(acceptedAttempt,acceptedAttempt),last_accepted:{...accepted,operational_policy_id:policy},schedule:futureSchedule('scheduled')};
  for(const [language,width,ingress] of [['de',360,true],['en',1200,false]])await withPanel({reading,language,width,ingress,clock:true},async(page,requests,setReading)=>{
    const de=language==='de';
    await page.getByRole('heading',{name:de?'Letzte Messung':'Last reading',exact:true}).waitFor();
    await page.locator('.reading-success').filter({hasText:de?'Erfolgreiche Messung (Dauer 1437 ms)':'Successful reading (Duration 1437 ms)'}).waitFor();
    await page.getByText(de?'12,34 m³':'12.34 m³',{exact:true}).waitFor();
    assert.match(await page.locator('.reading-summary').innerText(),de?/Messzeitpunkt:/:/Reading time:/);
    assert.equal(await page.locator('.last-attempt,.operational-model-status,.reading-summary .optical-block').count(),0);
    assert.equal(await page.getByText(de?'Messstatus':'Reading status',{exact:true}).count(),0);
    assert.doesNotMatch(await page.locator('.reading-summary').innerText(),/Raw meter display|Rohstand am Zähler|Measurement policy|Messrichtlinie/);
    const img=page.getByRole('img',{name:de?'Erkennungs-Markierungen':'Recognition overlay'});await img.waitFor();
    assert.match(await img.getAttribute('src'),new RegExp(accepted.observation_id+'/diagnostic/overlay$'));
    assert.equal(await page.locator('.photo-block figcaption').count(),0);
    assert(await page.locator('.photo-caption .history-status.is-confirmed').isVisible());
    const imageBox=await img.boundingBox(),captionBox=await page.locator('.photo-caption').boundingBox();assert(captionBox.y>=imageBox.y+imageBox.height);
    assert(await page.locator('.photo-caption').innerText());
    assert.equal(await page.getByText(de?'Optischer Vorschlag (nicht bestätigt): 12,345678 m³':'Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
    setReading({...reading,latest_attempt:{...failed,duration_ms:7777},latest_diagnostic:acceptedAttempt});await page.clock.runFor(30000);
    await page.getByText(de?'Letzte bestätigte Messung unverändert':'Last confirmed reading unchanged',{exact:true}).waitFor();
    await page.locator('.attempt-status').filter({hasText:de?'Fehlgeschlagene Messung (Dauer 7777 ms)':'Failed reading attempt (Duration 7777 ms)'}).waitFor();
    assert.equal(await page.locator('.reading-success').count(),0);assert.doesNotMatch(await page.locator('.reading-summary').innerText(),/1437/);
    await page.getByRole('heading',{name:de?'Vorheriges gespeichertes Bild':'Previous retained image'}).waitFor();
    assert(await page.locator('.photo-caption .history-status.is-confirmed').isVisible());
    const later={...hint,duration_ms:9999};
    setReading({...reading,latest_attempt:later,latest_diagnostic:later});await page.clock.runFor(30000);
    await page.locator('img[src$="'+later.observation_id+'/diagnostic/overlay"]').waitFor();
    await page.locator('.attempt-status').filter({hasText:de?'Diagnose, nicht bestätigt (Dauer 9999 ms)':'Diagnostic, not confirmed (Duration 9999 ms)'}).waitFor();
    assert.equal(await page.locator('.reading-success').count(),0);assert.doesNotMatch(await page.locator('.reading-summary').innerText(),/1437|7777/);
    await page.getByText(de?'12,34 m³':'12.34 m³',{exact:true}).waitFor();
    assert(await page.locator('.photo-caption .history-status.is-diagnostic').isVisible());
    const unmatched={...acceptedAttempt,observation_id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',duration_ms:999};
    setReading({...reading,latest_attempt:unmatched,latest_diagnostic:unmatched});await page.clock.runFor(30000);
    await page.locator('.attempt-status').filter({hasText:de?'Bestätigter Versuch (Messwert nicht verfügbar)':'Accepted attempt (reading unavailable)'}).waitFor();
    assert.equal(await page.locator('.reading-success').count(),0);
    await page.getByText(de?'12,34 m³':'12.34 m³',{exact:true}).waitFor();
    assert.equal(requests.filter(x=>x.method==='POST'||x.path.endsWith('/recognition-engine')).length,0);
  });
});
test('history uses native disclosure chevrons and displays only a meaningful native raw model score',async()=>{
  const policy='own-window-rollover-v2-static-burst-v1',proven={...accepted,operational_policy_id:policy};
  const a={...hint,observation_id:accepted.observation_id,status:'accepted',reason:'coherent_complete_burst',optical_hint_m3:null,quality_ppm:null,consecutive_failures:0,model_score_ppm:934567,duration_ms:1234};
  await withPanel({history:true,historyData:{meter_id:meter,readings:[proven],attempts:[a,{...hint,model_score_ppm:999999},failed]}},async(page)=>{
    const score=page.locator('.history-model-score');await score.waitFor();assert.equal(await score.innerText(),'Model score 93.46 / 100');assert.match(await score.getAttribute('title'),/not a calibrated probability/);
    assert.equal(await score.count(),1);
    const row=page.locator('.history-row').filter({hasText:'12.34 m³'}),summary=row.locator('summary'),chevron=summary.locator('.history-chevron');
    assert(await chevron.isVisible());assert.equal(await chevron.getAttribute('aria-hidden'),'true');
    const before=await chevron.evaluate(el=>getComputedStyle(el).transform);await summary.focus();await page.keyboard.press('Enter');
    assert.equal(await row.getAttribute('open'),'');assert.notEqual(await chevron.evaluate(el=>getComputedStyle(el).transform),before);
    await row.getByText('Lowest raw digit-model score; not a calibrated probability or safety guarantee.',{exact:true}).waitFor();
    await page.keyboard.press('Space');assert.equal(await row.getAttribute('open'),null);
    assert.equal(await page.locator('.history-row').count(),3);
  });
});
test('manual update has an internal accessible spinner from request until newer stored attempt, without re-triggering',async()=>{
  const base={...snapshot(hint,hint),schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,configurationDelay:250},async(page,requests,setReading)=>{
    const button=page.getByRole('button',{name:'Update reading now'});await button.waitFor();await page.emulateMedia({reducedMotion:'reduce'});
    const idleIcon=button.locator('.reading-reload-icon'),slot=button.locator('.reading-action-icon');assert(await idleIcon.isVisible());const idleBox=await slot.boundingBox();
    await button.click();assert(await button.isDisabled());assert.equal(await button.getAttribute('aria-busy'),'true');
    const spinner=button.locator('.reading-spinner');assert(await spinner.isVisible());assert.equal(await idleIcon.isVisible(),false);assert.equal(await spinner.evaluate(el=>getComputedStyle(el).animationName),'none');const busyBox=await slot.boundingBox();assert.deepEqual([busyBox.width,busyBox.height],[idleBox.width,idleBox.height]);
    await page.getByText('Requested. Waiting for a newer stored attempt.',{exact:true}).waitFor();
    assert(await button.isDisabled());assert.equal(await button.getAttribute('aria-busy'),'true');
    setReading({...snapshot(failed,hint),schedule:futureSchedule('scheduled')});
    await page.getByText('Camera timed out',{exact:true}).waitFor();await page.locator('.reading-now button:not([disabled])').waitFor();
    assert.equal(await button.getAttribute('aria-busy'),'false');assert.equal(await spinner.isVisible(),false);assert(await idleIcon.isVisible());assert.equal(requests.filter(x=>x.method==='POST').length,1);
  });
});

test('today shows time alone, another day date and time, and older attempts have no invented duration or score',async()=>{
  const actual={...hint,observation_id:accepted.observation_id,status:'accepted',reason:'coherent_complete_burst',candidate_raw_m3:accepted.raw_m3,optical_hint_m3:null,quality_ppm:null,consecutive_failures:0};
  const base={...snapshot(actual,actual),last_accepted:accepted,schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,clock:true},async(page,requests,setReading)=>{
    await page.locator('.reading-success').filter({hasText:'Successful reading'}).waitFor();
    assert.doesNotMatch(await page.locator('.reading-success').innerText(),/Duration| ms/);
    const dates=await page.evaluate(()=>{const today=new Date();today.setHours(15,20,0,0);const tomorrow=new Date(today);tomorrow.setDate(today.getDate()+1);return {today:today.getTime(),tomorrow:tomorrow.getTime(),time:new Intl.DateTimeFormat('en-GB',{timeStyle:'short'}).format(today),date:new Intl.DateTimeFormat('en-GB',{dateStyle:'medium',timeStyle:'short'}).format(tomorrow)}});
    setReading({...base,schedule:futureSchedule('scheduled',12000,dates.today)});await page.clock.runFor(30000);
    await page.locator('.schedule-time').getByText(dates.time,{exact:true}).waitFor();
    setReading({...base,schedule:futureSchedule('scheduled',12000,dates.tomorrow)});await page.clock.runFor(30000);
    await page.locator('.schedule-time').getByText(dates.date,{exact:true}).waitFor();
    assert.equal(requests.filter(r=>r.method==='POST').length,0);
  });
});


test('history periodically refreshes visible data, retaining expanded rows, revealed images, filter and visible anchor',async()=>{
  const extra=Array.from({length:20},(_,i)=>({...hint,observation_id:`eeeeeeee-eeee-4eee-8eee-${String(i).padStart(12,'0')}`,has_diagnostic:false,reason:'clock_unverified',optical_hint_m3:null,completed_at_ms:hint.completed_at_ms+(i-10)*60000}));
  const base={meter_id:meter,readings:[accepted],attempts:[hint,failed,...extra]};
  const firstPoint={observed_at_ms:accepted.observed_at_ms,raw_m3:accepted.raw_m3,break_before:false};
  await withPanel({history:true,historyData:base,seriesData:{meter_id:meter,points:[firstPoint]},clock:true},async(page,requests,setReading,setModel,setHistory,setSeries)=>{
    const refresh=page.locator('#refresh-test'),filter=page.getByLabel('Filter history');await filter.waitFor();
    const chart=page.locator('.reading-chart');await chart.getByRole('button',{name:'All',exact:true}).click();await chart.locator('.reading-chart-announcement').getByText(/12\.34 m/).waitFor({state:'attached'});
    const first=await refresh.getAttribute('data-last');assert(Number(first)>0);
    await filter.selectOption('diagnostic');
    const row=page.locator('.history-row').filter({hasText:'12.345678 m³'}),summary=row.locator('summary');await summary.click();await row.getByRole('button',{name:'Show diagnostic images'}).click();await row.getByRole('img',{name:'Recognition overlay'}).waitFor();
    await row.evaluate(el=>{window.savedHistoryRow=el;window.savedHistoryImage=el.querySelector('img');el.scrollIntoView({block:'start'});});
    const before=await row.evaluate(el=>el.getBoundingClientRect().top),imageGets=requests.filter(r=>r.path.includes('/diagnostic/')).length;
    const newer={...hint,observation_id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',optical_hint_m3:'12.345679',completed_at_ms:hint.completed_at_ms+999999};
    const latestAccepted={...accepted,observation_id:'ffffffff-ffff-4fff-8fff-ffffffffffff',raw_m3:'12.347',observed_at_ms:accepted.observed_at_ms+300000};
    setSeries({meter_id:meter,points:[firstPoint,{observed_at_ms:latestAccepted.observed_at_ms,raw_m3:latestAccepted.raw_m3,break_before:false}]});
    setHistory({...base,readings:[latestAccepted,...base.readings],attempts:[newer,...base.attempts]});await page.clock.runFor(30000);
    await chart.locator('.reading-chart-announcement').getByText(/12\.347 m/).waitFor({state:'attached'});assert.equal(await chart.getByRole('button',{name:'All',exact:true}).getAttribute('aria-pressed'),'true');
    await page.locator('.history-row').filter({hasText:'12.345679 m³'}).waitFor();
    assert.equal(await filter.inputValue(),'diagnostic');assert.equal(await row.getAttribute('open'),'');
    assert(await row.evaluate(el=>el===window.savedHistoryRow&&el.querySelector('img')===window.savedHistoryImage));
    assert(Math.abs(await row.evaluate(el=>el.getBoundingClientRect().top)-before)<=4,'visible anchor retained after newer row insertion');
    assert.equal(requests.filter(r=>r.path.includes('/diagnostic/')).length,imageGets,'unchanged revealed images must not be refetched');
    assert(Number(await refresh.getAttribute('data-last'))>Number(first));
    const count=requests.filter(r=>r.path.endsWith('/history')).length,visibleTime=Number(await refresh.getAttribute('data-last'));
    await page.evaluate(()=>{window.hiddenFixture=true;Object.defineProperty(document,'hidden',{configurable:true,get:()=>window.hiddenFixture});});
    await page.clock.runFor(30000);assert.equal(requests.filter(r=>r.path.endsWith('/history')).length,count);
    await page.evaluate(()=>{window.hiddenFixture=false;});await page.clock.runFor(30000);await page.waitForFunction(prior=>Number(document.querySelector('#refresh-test').dataset.last)>prior,visibleTime);
    assert.equal(requests.filter(r=>r.path.endsWith('/history')).length,count+1);
    assert(requests.every(r=>r.method==='GET'));
  });
});
test('history stale refresh preserves data and timestamp, manual indicator retries once without duplicate requests',async()=>{
  const base={meter_id:meter,readings:[accepted],attempts:[hint,failed]};
  await withPanel({history:true,historyData:base,historyDelay:220,clock:true},async(page,requests,setReading,setModel,setHistory)=>{
    const refresh=page.locator('#refresh-test');await page.getByText('12.34 m³',{exact:true}).waitFor();const before=await refresh.getAttribute('data-last');
    setHistory(null);await page.clock.runFor(30000);await page.waitForFunction(()=>document.querySelector('#refresh-test').dataset.failed==='true');
    assert.equal(await refresh.getAttribute('data-last'),before);await page.getByText('12.34 m³',{exact:true}).waitFor();
    setHistory(base);const n=requests.filter(r=>r.path.endsWith('/history')).length;
    await refresh.click();assert(await refresh.isDisabled());assert(await page.getByRole('button',{name:'Refresh',exact:true}).isDisabled());
    await refresh.evaluate(el=>el.click());await page.getByRole('button',{name:'Refresh',exact:true}).evaluate(el=>el.click());
    await page.waitForFunction(()=>document.querySelector('#refresh-test').dataset.failed==='false'&&document.querySelector('#refresh-test').dataset.pending==='false');
    assert(Number(await refresh.getAttribute('data-last'))>Number(before));assert.equal(requests.filter(r=>r.path.endsWith('/history')).length,n+1);
  });
});
test('manual measurement blocks unrelated refresh and timestamps only successful view readbacks',async()=>{
  const base={...snapshot(hint,hint),schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,configurationDelay:250},async(page,requests,setReading)=>{
    const refresh=page.locator('#refresh-test');await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    const before=Number(await refresh.getAttribute('data-last'));assert(before>0);await page.getByRole('button',{name:'Update reading now'}).click();assert(await refresh.isDisabled());
    await refresh.evaluate(el=>el.click());await page.getByText('Requested. Waiting for a newer stored attempt.',{exact:true}).waitFor();
    setReading({...snapshot(failed,hint),schedule:futureSchedule('scheduled')});await page.getByText('Camera timed out',{exact:true}).waitFor();
    await page.locator('#refresh-test:not([disabled])').waitFor();assert(Number(await refresh.getAttribute('data-last'))>before);assert.equal(requests.filter(r=>r.method==='POST').length,1);
  });
});


test('failed overview refresh leaves prior accepted data visible as stale and disables new measurement until valid retry',async()=>{
  const base={...snapshot(hint,hint),last_accepted:accepted,schedule:futureSchedule('scheduled')};
  await withPanel({reading:base,clock:true},async(page,requests,setReading)=>{
    const refresh=page.locator('#refresh-test'),manual=page.getByRole('button',{name:'Update reading now'});await page.getByText('12.34 m³',{exact:true}).waitFor();const before=await refresh.getAttribute('data-last');
    setReading(null);await page.clock.runFor(30000);await page.getByText('Refresh failed. Showing previously fetched data.',{exact:true}).waitFor();
    assert.equal(await refresh.getAttribute('data-last'),before);await page.getByText('12.34 m³',{exact:true}).waitFor();assert(await manual.isDisabled());
    setReading(base);await refresh.click();await page.locator('.reading-now button:not([disabled])').waitFor();assert(Number(await refresh.getAttribute('data-last'))>Number(before));assert.equal(requests.filter(r=>r.method==='POST').length,0);
    setReading({...base,schedule:inactiveSchedule('running')});await page.clock.runFor(30000);await page.locator('.schedule-state').getByText('Running',{exact:true}).waitFor();assert.equal(await manual.getAttribute('aria-busy'),'true');
    setReading(null);await page.clock.runFor(30000);await page.getByText('Refresh failed. Showing previously fetched data.',{exact:true}).waitFor();assert.equal(await manual.getAttribute('aria-busy'),'false');assert(await manual.isDisabled());
  });
});


test('chart-only deadline releases a stalled adapter and preserves truthful History refresh and recovery',async()=>{
  const base={meter_id:meter,readings:[accepted],attempts:[hint,failed]},first={observed_at_ms:accepted.observed_at_ms,raw_m3:accepted.raw_m3,break_before:false};
  // Deliberately ignore the chart signal in this synthetic adapter. A timeout
  // must still release its own UI gate even before an old transport responds.
  await withPanel({history:true,historyData:base,seriesData:{meter_id:meter,points:[first]},seriesDelay:60000,ignoreChartAbort:true,clock:true},async(page,requests,setReading,setModel,setHistory,setSeries,setDelay)=>{
    const chart=page.locator('.reading-chart'),refresh=page.locator('#refresh-test');await page.getByText('12.34 m³',{exact:true}).waitFor();
    const headerTime=Number(await refresh.getAttribute('data-last'));assert(headerTime>0);await chart.getByRole('button',{name:'All',exact:true}).click();
    await page.clock.runFor(12000);await chart.getByText('Reading trend unavailable.',{exact:true}).waitFor();
    assert.equal(await refresh.getAttribute('data-failed'),'false');assert.equal(Number(await refresh.getAttribute('data-last')),headerTime);assert.equal(await chart.locator('.reading-chart-selected').count(),0);
    setDelay(0);const recovery=page.waitForResponse(r=>r.url().endsWith('/reading-series'));await refresh.click();await recovery;await chart.locator('.reading-chart-announcement').getByText(/12\.34 m/).waitFor({state:'attached'});assert.equal(await chart.locator('.reading-chart-status').innerText(),'Only one reading in this range.');
    setDelay(60000);const next={observed_at_ms:first.observed_at_ms+300000,raw_m3:'12.347',break_before:false};setSeries({meter_id:meter,points:[first,next]});await refresh.click();await page.locator('#refresh-test:not([disabled])').waitFor();
    await page.clock.runFor(12000);await chart.getByText('Graph refresh failed. Showing previously fetched readings.',{exact:true}).waitFor();assert.match(await chart.locator('.reading-chart-announcement').innerText(),/12\.34 m/);assert.equal(await refresh.getAttribute('data-failed'),'false');
    setDelay(0);await refresh.click();await chart.locator('.reading-chart-announcement').getByText(/12\.347 m/).waitFor({state:'attached'});assert.equal(await chart.locator('.reading-chart-status').innerText(),'');assert(requests.every(r=>r.method==='GET'));
  });
});


test('failed alignment keeps original separate and never shows it as recognition',async()=>{
  const attempt={...hint,reason:'unresolved_region',recognition_image_unavailable:true,optical_hint_m3:null};
  await withPanel({reading:snapshot(attempt,attempt)},async(page,requests)=>{
    await page.getByText('No reliably aligned recognition image is available.',{exact:false}).waitFor();
    assert.equal(await page.getByRole('img',{name:'Recognition overlay'}).count(),0);
    assert.equal(requests.filter(x=>x.path.endsWith('/diagnostic/overlay')).length,0);
    await page.getByRole('button',{name:'Original',exact:true}).click();
    await page.getByRole('img',{name:'Original image'}).waitFor();
    assert.equal(requests.filter(x=>x.path.endsWith('/diagnostic/original')).length,1);
  });
});

test('history timing segments total 100 percent and collapse from bottom of card',async()=>{
  const attempt={...hint,duration_ms:1000,stage_timings_ms:{camera:200,preparation:300,recognition:100,unmeasured:400}};
  await withPanel({history:true,historyData:{meter_id:meter,readings:[],attempts:[attempt,failed]}},async(page)=>{
    const row=page.locator('.history-row').filter({hasText:'12.345678 m³'});
    await row.locator(':scope > summary').click();
    const widths=await row.locator('.history-timing-part').evaluateAll(parts=>parts.map(p=>p.style.width));
    assert.deepEqual(widths,['20%','30%','10%','40%']);
    assert.equal(await row.getByRole('img',{name:/Breakdown of total duration:/}).count(),1);
    assert(await row.getByText('Camera 200 ms',{exact:true}).isVisible());
    assert(await row.getByRole('button',{name:'Collapse details'}).isVisible());
    await row.getByRole('button',{name:'Collapse details'}).click();
    assert.equal(await row.getAttribute('open'),null);
    assert.equal(await page.locator('.history-row').count(),2);
  });
});
