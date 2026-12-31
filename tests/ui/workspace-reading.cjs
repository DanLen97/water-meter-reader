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
async function withPanel({language='en',history=false,reading=snapshot(hint,hint),missingImage=false,manualResult=202,manualReading=null,manualAnchor=undefined,manualResponse=undefined,paused=false,configuration={id:meter,revision:7,operation:{enabled:true}},configurationDelay=0},fn){
  const prefix='/api/hassio_ingress/synthetic-reading',requests=[];let current=reading;
  const script=await fs.readFile(path.join(__dirname,'../../web/reading-history.mjs'));
  const style=await fs.readFile(path.join(__dirname,'../../web/styles.css'));
  const server=http.createServer((req,res)=>{
    const url=new URL(req.url,'http://localhost');requests.push({path:url.pathname,method:req.method,body:null});
    const local=url.pathname.slice(prefix.length);
    if(!url.pathname.startsWith(prefix+'/')){res.writeHead(404);return res.end();}
    if(local==='/reading-history.mjs'){res.writeHead(200,{'Content-Type':'text/javascript'});return res.end(script);}
    if(local==='/styles.css'){res.writeHead(200,{'Content-Type':'text/css'});return res.end(style);}
    if(local==='/'){res.writeHead(200,{'Content-Type':'text/html'});return res.end(`<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1"><link rel=stylesheet href=./styles.css><link rel=icon href="data:,"><main></main><script type=module>import {readingPanel} from './reading-history.mjs';const resourceUrl=p=>new URL('.'+p,location.href).href;document.querySelector('main').append(readingPanel({meterId:'${meter}',language:'${language}',history:${history},paused:${paused},resourceUrl,request:async(p,method='GET',data)=>{const r=await fetch(resourceUrl(p),{method,...(data?{body:JSON.stringify(data)}:{})});if(!r.ok){const e=new Error('test response');e.status=r.status;throw e;}return r.json()}}));</script>`);}
    if(local.endsWith('/configuration')&&req.method==='GET'){return setTimeout(()=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(configuration));},configurationDelay);}
    if(local.endsWith('/request-now')&&req.method==='POST'){let body='';req.on('data',v=>body+=v);return req.on('end',()=>{requests.findLast(x=>x.path===url.pathname).body=JSON.parse(body);const anchor=manualAnchor===undefined?current.latest_attempt?.observation_id??null:manualAnchor;if(manualReading)current=manualReading;res.writeHead(manualResult,{'Content-Type':'application/json'});res.end(JSON.stringify(manualResponse===undefined?{meter_id:meter,status:'scheduled',anchor_observation_id:anchor}:manualResponse));});}
    if(local.endsWith('/reading')){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(current));}
    if(local.endsWith('/history')){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify({meter_id:meter,readings:[accepted],attempts:[hint,failed]}));}
    if(local.includes('/diagnostic/')&&!missingImage){res.writeHead(200,{'Content-Type':'image/png'});return res.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZsAAAAASUVORK5CYII=','base64'));}
    res.writeHead(404);res.end();
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});
  try{const page=await browser.newPage({viewport:{width:360,height:720}});await page.goto(`http://127.0.0.1:${server.address().port}${prefix}/`);await fn(page,requests,value=>current=value);}
  finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
}
test('overview opens its latest recognition image without click, separates candidate and accepted values and refreshes read-only',async()=>{
  await withPanel({},async(page,requests,setReading)=>{
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
    assert.equal(await page.locator('.readout').filter({hasText:'12.345678'}).count(),0);
    assert.equal(await page.getByText('99.99 m³',{exact:true}).count(),0);
    let img=page.getByRole('img',{name:'Recognition overlay'});await img.waitFor();
    assert.match(await img.getAttribute('src'),new RegExp(hint.observation_id+'/diagnostic/overlay$'));
    await page.getByRole('button',{name:'Original',exact:true}).click();
    img=page.getByRole('img',{name:'Original image'});await img.waitFor();
    assert.match(await img.getAttribute('src'),new RegExp(hint.observation_id+'/diagnostic/original$'));
    setReading(snapshot(failed,hint));await page.getByRole('button',{name:'Refresh reading status'}).click();
    await page.getByRole('heading',{name:'Previous retained image'}).waitFor();
    await page.getByText('Camera timed out',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).count(),0);
    assert(requests.every(x=>x.method==='GET'&&x.path.startsWith('/api/hassio_ingress/synthetic-reading/')));
  });
});
test('history groups dated scroll rows and expands diagnostic details without promotion',async()=>{
  await withPanel({history:true},async(page)=>{
    await page.getByText('1234.56 m³',{exact:true}).waitFor();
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
