const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const {meter,observation,other,calibration,acquisition,evidence,sheet,contextPolicy,partialPolicy,rollerPolicy}=require('../attempt-evidence-fixture.cjs');

const attempt={observation_id:observation,status:'rejected',reason:'burst_reading_disagreement',candidate_raw_m3:'12.3',quality_ppm:null,optical_hint_m3:null,consecutive_failures:1,completed_at_ms:1798636800000,has_diagnostic:false,has_digit_evidence:true};
const legacy={...attempt,observation_id:other,completed_at_ms:1798636700000,reason:'camera_timeout',status:'failed',candidate_raw_m3:null};delete legacy.has_digit_evidence;
const accepted={observation_id:observation,raw_m3:'12.3',total_m3:'12.3',observed_at_ms:1798636800000,calibration_revision:calibration,acquisition_revision:acquisition};

async function withPage({language='en',width=360,ingress=true,metadata=evidence(),metadataStatus=200,invalidSheet=false,acceptedReading=false,mode='disagreement',historyView=true,contextual=false,latestFailed=false,partial=false,completeIndex=1,retained=true,roller=false,rollerIndex=0,bootstrap=false,shadow=null,pipelineImage=null,pipelineDigest=null}={},run){
  const prefix=ingress?'/api/hassio_ingress/synthetic-digit-evidence':'';
  const base='/api/v1/meters/'+meter+'/attempts/'+observation+'/digit-evidence';
  const requests=[],external=[];let newest=false;
  const files={};
  for(const name of ['reading-history.mjs','reading-chart.mjs','ui-icons.mjs','recognition-diagnostic.mjs','calibration-geometry.mjs','attempt-evidence.mjs','styles.css'])files['/'+name]=await fs.readFile(path.join(__dirname,'../../web',name));
  const bootstrapPolicy='own-window-rollover-v2-static-burst-manual-bootstrap-v1';
  const event=bootstrap?{...accepted,operational_policy_id:bootstrapPolicy,manual_bootstrap:true}:roller?{...accepted,operational_policy_id:rollerPolicy,roller_corroboration:true}:partial?{...accepted,operational_policy_id:partialPolicy,partial_corroboration:true}:contextual?{...accepted,operational_policy_id:contextPolicy,context_assisted:true}:accepted;
  const historyAttempt=bootstrap?{...attempt,status:'accepted',reason:'manual_bootstrap_burst',candidate_raw_m3:null,manual_bootstrap:true,bootstrap_weak_score_ppm:885900,bootstrap_strong_score_ppm:952100,bootstrap_capture_index:1,model_score_ppm:null}:roller?{...attempt,status:'accepted',reason:'roller_corroborated_burst',candidate_raw_m3:null,roller_corroboration:true,roller_raw_score_ppm:921234,roller_last_score_ppm:970001,roller_observation_index:rollerIndex,roller_sources:[rollerIndex===0?2:1,3,3,3,3,3,3,rollerIndex===0?1:2],model_score_ppm:null,has_digit_evidence:retained}:partial?{...attempt,status:'accepted',reason:'coherent_complete_burst',partial_corroboration:true,partial_raw_score_ppm:921234,complete_last_score_ppm:970001,complete_capture_index:completeIndex,model_score_ppm:null,has_digit_evidence:retained}:contextual?{...attempt,status:'accepted',reason:'coherent_complete_burst',context_assisted:true,context_raw_score_ppm:731058,model_score_ppm:null}:acceptedReading?{...attempt,status:'accepted',reason:'coherent_complete_burst'}:{...attempt,reason:mode==='incomplete'?'unresolved_region':attempt.reason};
  const visibleAttempt=shadow?{...historyAttempt,has_v3_shadow:true,has_diagnostic:true,...(shadow.fallback_pilot?{has_fallback_pilot:true}:{})}:historyAttempt;
  const server=http.createServer((req,res)=>{
    const url=new URL(req.url,'http://localhost');requests.push({path:url.pathname,method:req.method});
    if(!url.pathname.startsWith(prefix+'/')){res.writeHead(404);return res.end();}
    const local=url.pathname.slice(prefix.length);
    if(files[local]){res.writeHead(200,{'Content-Type':local.endsWith('.css')?'text/css':'text/javascript'});return res.end(files[local]);}
    if(local==='/'){res.writeHead(200,{'Content-Type':'text/html'});return res.end(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,"><link rel="stylesheet" href="./styles.css"><button id="refresh-history">Refresh fixture history</button><main></main><script type="module">import {readingPanel} from './reading-history.mjs';const resourceUrl=p=>new URL('.'+p,location.href).href;document.querySelector('main').append(readingPanel({meterId:'${meter}',language:'${language}',history:${historyView},resourceUrl,registerRefresh:load=>document.querySelector('#refresh-history').onclick=load,request:async(p,method='GET')=>{const r=await fetch(resourceUrl(p),{method});if(!r.ok)throw Error('fixture');return r.json()}}));</script>`);}
    if(local.endsWith('/reading-series')){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify({meter_id:meter,points:[]}));}
    if(local.endsWith('/history')){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify({meter_id:meter,readings:acceptedReading||contextual||partial||roller||bootstrap?[event]:[],attempts:newest?[{...legacy,observation_id:'cccccccc-cccc-4ccc-8ccc-cccccccccccc',completed_at_ms:1798636900000},visibleAttempt,legacy]:[visibleAttempt,legacy]}));}
    if(local.endsWith('/reading')){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify({meter_id:meter,last_accepted:event,latest_attempt:latestFailed?legacy:historyAttempt,manual_baseline_m3:'0',manual_baseline_confirmed:true,manual_event_id:1,resume_required:false}));}
    if(local===base.replace('/digit-evidence','/v3-shadow')&&shadow){res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(shadow));}
    if(local===base&&req.method==='GET'){
      res.writeHead(metadataStatus,{'Content-Type':'application/json'});
      return res.end(JSON.stringify(metadata));
    }
    if(local.startsWith(base.replace('/digit-evidence','/v3-shadow')+'/')&&local.endsWith('/pipeline')&&pipelineImage&&req.method==='GET'){
      res.writeHead(200,{'Content-Type':'image/jpeg','ETag':'\"'+pipelineDigest+'\"'});return res.end(pipelineImage);
    }
    if((local.startsWith(base+'/')||local.startsWith(base.replace('/digit-evidence','/v3-shadow')+'/'))&&local.endsWith('/sheet')&&req.method==='GET'){
      res.writeHead(200,{'Content-Type':'image/jpeg'});
      return res.end(invalidSheet?Buffer.from('not a jpeg'):sheet);
    }
    res.writeHead(404);res.end();
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  let browser;
  try{
    browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});
    const page=await browser.newPage({viewport:{width,height:800}});
    const origin='http://127.0.0.1:'+server.address().port;
    await page.route('**/*',route=>{
      const url=route.request().url();
      if(url.startsWith(origin+'/')||url.startsWith('data:'))return route.continue();
      if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&new URL(url).hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(url);
      return route.abort();
    });
    await page.goto(origin+prefix+'/');
    await run({page,requests,base:prefix+base,prefix,addNewest:()=>{newest=true;}});
    assert.deepEqual(external,[]);
    assert(requests.every(r=>r.method==='GET'&&r.path.startsWith(prefix+'/')));
    assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1,'unexpected horizontal overflow');
  }finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
}

test('retained V2 digit evidence is lazy, displays both captures and differentiates the actual conflicting position',async()=>{
  for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])await withPage({language,width,ingress},async({page,requests,base})=>{
    const row=page.locator('.history-row').first();await row.waitFor();assert.equal(await row.getAttribute('open'),null);
    assert.equal(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length,0);
    await row.locator(':scope > summary').click();
    const disclosure=row.locator('.digit-evidence-disclosure');
    assert.equal(await disclosure.getAttribute('open'),null);
    assert.equal(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length,0);
    await disclosure.locator('summary').click();
    await row.locator('.digit-evidence-frame').nth(1).waitFor();
    assert.equal(await row.locator('.digit-evidence-card').count(),16);
    assert.equal(await row.locator('.digit-evidence-card-failed').count(),2);
    assert.equal(await row.locator('.digit-evidence-card-failed .digit-evidence-value').allTextContents().then(x=>x.join(',')),'3,7');
    await row.locator('.digit-evidence-crop img').last().waitFor();
    assert.equal(await row.locator('.digit-evidence-crop img').count(),16);
    assert.equal(await row.locator('.digit-evidence-crop img').nth(7).evaluate(img=>img.style.left),'-700%');
    const before=requests.filter(r=>r.path===base||r.path.startsWith(base+'/'));
    assert.deepEqual(before.map(r=>r.path),[base,base+'/0/sheet',base+'/1/sheet']);
    assert(await row.getByText(language==='de'?'Rohscores sind keine kalibrierten Wahrscheinlichkeiten.':'Raw scores are not calibrated accuracy probabilities.',{exact:false}).isVisible());
    assert(await row.getByText(language==='de'?'Rohziffer weicht in der Serie ab.':'Raw digit differs across burst.',{exact:true}).first().isVisible());
    await row.locator(':scope > summary').click();
    await page.waitForFunction(()=>document.querySelector('.digit-evidence-body').childElementCount===0);
    const old=page.locator('.history-row').last();await old.locator(':scope > summary').click();
    assert(await old.getByText(language==='de'?'Keine gespeicherten Zifferndetails verfügbar.':'No retained digit evidence available.',{exact:true}).isVisible());
    assert.equal(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length,3);
  });
});

test('incomplete frame shows actual low score, ambiguous center and below-gate center; bad sheet does not conceal text',async()=>{
  await withPage({metadata:evidence('incomplete'),mode:'incomplete',invalidSheet:true},async({page,requests,base})=>{
    const row=page.locator('.history-row').first();await row.locator(':scope > summary').click();
    await row.locator('.digit-evidence-disclosure summary').click();
    const frame=row.locator('.digit-evidence-frame').nth(1);await frame.waitFor();
    assert(await frame.getByText('Raw score: 82 / 100',{exact:true}).isVisible());
    assert(await frame.getByText('Raw score below threshold',{exact:false}).isVisible());
    assert(await frame.getByText('Wheel center ambiguous',{exact:false}).isVisible());
    assert(await frame.getByText('Center score below threshold.',{exact:true}).isVisible());
    const required=frame.getByText('Detected wheel centers: 7 / 8 required',{exact:true});assert(await required.isVisible());assert.match(await required.getAttribute('class'),/digit-evidence-failed/);
    await frame.getByText('Crop unavailable.',{exact:true}).last().waitFor();
    assert.equal(await frame.locator('.digit-evidence-card-failed').count(),3);
    assert.equal(await frame.locator('.digit-evidence-crop img').count(),0);
    assert(requests.some(r=>r.path===base+'/1/sheet'));
  });
});

test('pruned, wrong-identity or malformed evidence never fetches a crop or invents a digit',async()=>{
  for(const [metadata,metadataStatus] of [[evidence(),404],[{...evidence(),meter_id:other},200],[{...evidence(),observation_id:other},200],[{...evidence(),frames:[{...evidence().frames[0],digits:[]}]},200],[{oversize:'x'.repeat(132000)},200]])await withPage({metadata,metadataStatus},async({page,requests,base})=>{
    const row=page.locator('.history-row').first();await row.locator(':scope > summary').click();
    await row.locator('.digit-evidence-disclosure summary').click();
    await row.getByText('No retained digit evidence available.',{exact:true}).waitFor();
    assert.equal(await row.locator('.digit-evidence-card').count(),0);
    assert.deepEqual(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).map(x=>x.path),[base]);
  });
});

test('accepted row shows only its exact retained evidence, not an independent crop-based reading',async()=>{
  await withPage({metadata:evidence('complete'),acceptedReading:true},async({page,requests,base})=>{
    const row=page.locator('.history-row').first();await row.locator(':scope > summary').click();
    await row.locator('.digit-evidence-disclosure summary').click();
    await row.locator('.digit-evidence-crop img').last().waitFor();
    assert.equal(await row.locator('.digit-evidence-card-failed').count(),0);
    assert.equal(await row.getByText('12.3 m³',{exact:true}).count(),1);
    assert(await row.getByText('The V2 model evaluates the whole digit strip.',{exact:false}).isVisible());
    assert.equal(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length,3);
  });
});

test('read-only history refresh preserves open retained digit evidence across insertion and does not reload existing sheets',async()=>{
  await withPage({width:1200,ingress:true},async({page,requests,base,addNewest})=>{
    const row=page.locator('.history-row').first();
    await row.locator(':scope > summary').click();
    const disclosure=row.locator('.digit-evidence-disclosure');
    await disclosure.locator('summary').click();
    await disclosure.locator('.digit-evidence-crop img').last().waitFor();
    await row.evaluate(el=>el.dataset.fixtureRetained='yes');
    const before=requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length;
    addNewest();
    await page.locator('#refresh-history').click();
    await page.waitForFunction(()=>document.querySelectorAll('.history-row').length===3);
    const retained=page.locator('.history-row[data-fixture-retained="yes"]');
    assert.equal(await retained.getAttribute('open'),'');
    assert.equal(await retained.locator('.digit-evidence-disclosure').getAttribute('open'),'');
    assert.equal(await retained.locator('.digit-evidence-crop img').count(),16);
    assert.equal(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length,before);
    await page.getByLabel('Filter history').selectOption('confirmed');
    await page.getByLabel('Filter history').selectOption('all');
    assert.equal(await retained.locator('.digit-evidence-disclosure').getAttribute('open'),null);
    assert.equal(requests.filter(r=>r.path===base||r.path.startsWith(base+'/')).length,before);
  });
});

test('contextual accepted history marks only the actual assisted roller and frame and preserves its low raw score',async()=>{
  for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])await withPage({language,width,ingress,contextual:true,metadata:evidence('context')},async({page,requests,base})=>{
    const row=page.locator('.history-row').first();await row.waitFor();
    assert(await row.getByText(language==='de'?'Plausibilitätsgestützt':'Context-assisted',{exact:true}).isVisible());
    assert(await row.getByText(language==='de'?'Rohscore min. 73,1058 / 100':'Min. raw score 73.1058 / 100',{exact:true}).isVisible());
    assert.equal(requests.filter(r=>r.path===base).length,0);
    await row.locator(':scope > summary').click();await row.locator('.digit-evidence-disclosure summary').click();
    const card=row.locator('.digit-evidence-card-assisted');await card.waitFor();
    assert.equal(await card.count(),1);
    assert(await card.getByText(language==='de'?'Rohscore: 73,1058 / 100':'Raw score: 73.1058 / 100',{exact:true}).isVisible());
    assert(await card.getByText(language==='de'?'Schwelle ≥ 90 / 100':'Gate ≥ 90 / 100',{exact:true}).isVisible());
    assert.equal(await row.locator('.digit-evidence-card-failed').count(),0);
    assert.equal(await row.locator('.digit-evidence-frame').nth(1).locator('.digit-evidence-complete').count(),0);
    await row.locator('.digit-evidence-crop img').last().waitFor();
  });
});
test('overview retains last confirmed contextual provenance without attributing its score to a newer failure',async()=>{
  for(const language of ['en','de'])for(const latestFailed of [false,true])await withPage({historyView:false,contextual:true,latestFailed,width:320,language},async({page})=>{
    const de=language==='de',markerText=de?'Plausibilitätsgestützt':'Context-assisted';
    const scoreText=de?'Niedrigster Rohscore: 73,1058 / 100':'Minimum raw score: 73.1058 / 100';
    await page.getByText(de?'12,3 m³':'12.3 m³',{exact:true}).waitFor();
    assert.equal(await page.getByText(de?'physikalisch m�glichen �nderungen':'The confirmed previous reading and physically possible changes',{exact:false}).count(),0);
    if(latestFailed){
      assert(await page.getByText(de?'Fehlgeschlagene Messung':'Failed reading attempt',{exact:false}).isVisible());
      const marker=page.getByText((de?'Letzte bestätigte Messung: ':'Last confirmed: ')+markerText,{exact:true});assert(await marker.isVisible());
      assert.match(await marker.getAttribute('title'),de?/keine kalibrierte Wahrscheinlichkeit/:/not a calibrated probability/);
      assert.equal(await page.getByText(markerText,{exact:true}).count(),0);
      assert.equal(await page.getByText(scoreText,{exact:true}).count(),0);
    }else{
      assert(await page.getByText(de?'Erfolgreiche Messung':'Successful reading',{exact:false}).isVisible());
      const marker=page.getByText(markerText,{exact:true});assert(await marker.isVisible());
      assert.match(await marker.getAttribute('title'),de?/keine kalibrierte Wahrscheinlichkeit/:/not a calibrated probability/);
      assert(await page.getByText(scoreText,{exact:true}).isVisible());
    }
  });
});

test('partial history distinguishes full and partial captures and shows no missing last digit score',async()=>{
  for(const [language,width,ingress,completeIndex] of [['en',1200,false,0],['de',320,true,1]])await withPage({language,width,ingress,partial:true,completeIndex,metadata:evidence(completeIndex===0?'partial-second':'partial-first')},async({page,requests,base})=>{
    const de=language==='de',row=page.locator('.history-row').first();await row.waitFor();
    assert(await row.getByText(de?'Teilbestätigung':'Partial corroboration',{exact:true}).isVisible());
    assert(await row.getByText(de?'Min. Rohscore (15 Ziffern): 92,1234 / 100':'Min. raw score (15 digits): 92.1234 / 100',{exact:true}).isVisible());
    assert.equal(requests.filter(r=>r.path===base).length,0);
    await row.locator(':scope > summary').click();
    const completeLabel=(de?'Vollständige Aufnahme ':'Complete capture ')+(completeIndex+1)+(de?' · letzte Walze: 97,0001 / 100':' · last roller: 97.0001 / 100');
    assert(await row.getByText(completeLabel,{exact:true}).isVisible());
    await row.locator('.digit-evidence-disclosure summary').click();
    const card=row.locator('.digit-evidence-frame').nth(1-completeIndex).locator('.digit-evidence-card').nth(7);
    await card.waitFor();
    const partialFrame=row.locator('.digit-evidence-frame').nth(1-completeIndex);
    const count=partialFrame.getByText(de?'Erkannte Walzenmitten: 7 / 8 \u00b7 Teilbest\u00e4tigung':'Detected wheel centers: 7 / 8 \u00b7 partial corroboration',{exact:true});
    assert(await count.isVisible());assert.match(await count.getAttribute('class'),/partial-corroboration-marker/);
    assert.equal(await partialFrame.locator('p.digit-evidence-failed').filter({hasText:'7 / 8'}).count(),0);
    assert(await row.locator('.digit-evidence-frame').nth(completeIndex).getByText(de?'Erkannte Walzenmitten: 8 / 8 erforderlich':'Detected wheel centers: 8 / 8 required',{exact:true}).isVisible());
    assert.equal(await card.locator('.digit-evidence-value').textContent(),'—');
    assert(await card.getByText(de?'Walzenmitte fehlt · Ziffer nicht beobachtet':'Wheel center absent · digit not observed',{exact:true}).isVisible());
    assert(await card.getByText(de?'Rohscore: —':'Raw score: —',{exact:true}).isVisible());
    assert(await card.getByText(de?'Mitten-Score: —':'Center score: —',{exact:true}).isVisible());
    const full=row.locator('.digit-evidence-frame').nth(completeIndex).locator('.digit-evidence-card').nth(7);
    assert(await full.getByText(de?'Schwelle ≥ 95 / 100':'Gate ≥ 95 / 100',{exact:true}).isVisible());
    assert(await full.getByText(de?'Rohscore: 97,0001 / 100':'Raw score: 97.0001 / 100',{exact:true}).isVisible());
    assert.equal(await row.locator('.digit-evidence-card-failed').count(),0);
    await row.locator('.digit-evidence-crop img').last().waitFor();
  });
});
test('partial provenance survives optional evidence pruning; later failure displays only prior marker and no stale proof scores',async()=>{
  for(const language of ['en','de'])for(const latestFailed of [false,true])await withPage({language,historyView:false,partial:true,retained:false,latestFailed,width:320},async({page,requests,base})=>{
    const de=language==='de',markerText=de?'Teilbestätigung':'Partial corroboration';
    const min=de?'Min. Rohscore (15 Ziffern): 92,1234 / 100':'Min. raw score (15 digits): 92.1234 / 100';
    const full=de?'Vollständige Aufnahme 2 · letzte Walze: 97,0001 / 100':'Complete capture 2 · last roller: 97.0001 / 100';
    const marker=page.getByText(latestFailed?(de?'Letzte bestätigte Messung: ':'Last confirmed: ')+markerText:markerText,{exact:true});
    await marker.waitFor();
    assert.match(await marker.getAttribute('title'),de?/keine kalibrierten Wahrscheinlichkeiten/:/not calibrated probabilities/);
    assert(await page.getByText(de?'12,3 m³':'12.3 m³',{exact:true}).isVisible());
    assert(await page.getByText(latestFailed?(de?'Fehlgeschlagene Messung':'Failed reading attempt'):(de?'Erfolgreiche Messung':'Successful reading'),{exact:false}).isVisible());
    if(latestFailed){assert.equal(await page.getByText(min,{exact:true}).count(),0);assert.equal(await page.getByText(full,{exact:true}).count(),0);}
    else{assert(await page.getByText(min,{exact:true}).isVisible());assert(await page.getByText(full,{exact:true}).isVisible());}
    assert.equal(requests.filter(r=>r.path===base).length,0);
  });
});

test('per-roller history shows actual local invalid and missing positions and source markers, never fake complete captures',async()=>{
  for(const [language,width,ingress,rollerIndex] of [['en',1200,false,0],['de',320,true,1]])await withPage({language,width,ingress,roller:true,rollerIndex,metadata:evidence(rollerIndex===0?'roller-first':'roller-second')},async({page})=>{
    const de=language==='de',row=page.locator('.history-row').first();await row.waitFor();
    assert(await row.getByText(de?'Walzenbestätigung':'Per-roller corroboration',{exact:true}).isVisible());
    assert(await row.getByText(de?'Min. Rohscore: 92,1234 / 100':'Min. raw score: 92.1234 / 100',{exact:true}).isVisible());
    await row.locator(':scope > summary').click();await row.locator('.digit-evidence-disclosure summary').click();
    const frames=row.locator('.digit-evidence-frame');await frames.nth(1).waitFor();
    assert.equal(await frames.locator('.digit-evidence-complete').count(),0);
    const invalid=frames.nth(rollerIndex).locator('.digit-evidence-card').nth(0);
    const absent=frames.nth(1-rollerIndex).locator('.digit-evidence-card').nth(7);
    for(const card of [invalid,absent]){
      assert.equal(await card.locator('.digit-evidence-value').textContent(),'\u2014');
      assert(await card.getByText(de?'Rohscore: \u2014':'Raw score: \u2014',{exact:true}).isVisible());
    }
    assert(await invalid.getByText(de?'Walzenmitte außerhalb der gültigen Rasterzelle':'Wheel center outside valid grid cell',{exact:true}).isVisible());
    assert(await frames.nth(rollerIndex).getByText(de?'Detektierte Peaks: 8 / 8':'Detected peaks: 8 / 8',{exact:true}).isVisible());
    const matched=frames.nth(rollerIndex).getByText(de?'G\u00fcltig zugeordnete Walzenmitten: 7 / 8 \u00b7 Walzenbest\u00e4tigung':'Valid matched wheel centers: 7 / 8 \u00b7 per-roller corroboration',{exact:true});
    assert(await matched.isVisible());assert.match(await matched.getAttribute('class'),/partial-corroboration-marker/);
    assert(await absent.getByText(de?'Walzenmitte nicht zugeordnet':'Wheel center unmatched',{exact:true}).isVisible());
    assert.equal(await frames.getByText(de?'Sicher beobachtet · einzige Quelle für diese Walze':'Securely observed · sole source for this roller',{exact:true}).count(),2);
    await row.locator('.digit-evidence-crop img').last().waitFor();
  });
});
test('per-roller overview retains prior marker after newer failed attempt without stale score',async()=>{
  await withPage({historyView:false,roller:true,latestFailed:true,width:320},async({page})=>{
    await page.getByText('Last confirmed: Per-roller corroboration',{exact:true}).waitFor();
    assert(await page.getByText('Failed reading attempt',{exact:false}).isVisible());
    assert.equal(await page.getByText('Min. raw score: 92.1234 / 100',{exact:true}).count(),0);
  });
});

test('a rejected frame with local invalid offset reports peaks separately from valid center count',async()=>{
  const data=evidence('roller-first');data.policy_id=require('../attempt-evidence-fixture.cjs').policy;
  for(const frame of data.frames)for(const d of frame.digits)if(d.reason==='roller_single_source')d.reason='raw_digit';
  await withPage({metadata:data,mode:'incomplete'},async({page})=>{
    const row=page.locator('.history-row').first();await row.locator(':scope > summary').click();await row.locator('.digit-evidence-disclosure summary').click();
    const frame=row.locator('.digit-evidence-frame').first();await frame.waitFor();
    assert(await frame.getByText('Detected peaks: 8 / 8',{exact:true}).isVisible());
    const matched=frame.getByText('Valid matched wheel centers: 7 / 8 required',{exact:true});
    assert(await matched.isVisible());assert.match(await matched.getAttribute('class'),/digit-evidence-failed/);
  });
});

test('initial optical bootstrap clearly stays local and retains the actual weak tail',async()=>{
  const data=evidence('complete');data.policy_id='own-window-rollover-v2-static-burst-manual-bootstrap-v1';
  data.frames[0].frame_reason='incomplete';data.frames[0].digits[7].reason='low_raw_score';data.frames[0].digits[7].raw_score_ppm=885900;
  data.frames[1].digits[7].raw_score_ppm=952100;
  for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])await withPage({language,width,ingress,bootstrap:true,metadata:data},async({page})=>{
    const de=language==='de',row=page.locator('.history-row').first();
    await row.waitFor();assert(await row.getByText(de?'Optische Erstmessung (lokal)':'Initial optical bootstrap (local)',{exact:true}).isVisible());
    await row.locator(':scope > summary').click();await row.locator('.digit-evidence-disclosure summary').click();
    const card=row.locator('.digit-evidence-frame').first().locator('.digit-evidence-card').nth(7);await card.waitFor();
    assert.equal(await card.locator('.digit-evidence-value').textContent(),'7');
    assert(await card.getByText(de?'Rohscore: 88,59 / 100':'Raw score: 88.59 / 100',{exact:true}).isVisible());
    assert.equal(await row.locator('.digit-evidence-frame').first().locator('.digit-evidence-complete').count(),0);
  });
});


test('V3 shadow comparison stays lazy, separate from V2, and unconfirmed in German and English',async()=>{
 const wheels=Array.from({length:8},(_,i)=>({candidate:i===7?null:7,raw_class:7,score_ppm:i===7?810000:950000,reason:i===7?'below_threshold':'visible_digit',exponent:4-i}));
 const shadow={schema:'wmr-v3-calibrated-wheel-shadow-v1',model_sha256:'91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308',meter_id:meter,observation_id:observation,reference_digest:'c'.repeat(64),calibration_revision:calibration,acquisition_revision:acquisition,geometry_revision:1,frames:[{sequence:42,capture_digest:'a'.repeat(64),reason:'incomplete',wheels},{sequence:43,capture_digest:'b'.repeat(64),reason:'alignment_failed',wheels:[]}]};
 for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])for(const threshold of [undefined,850000])await withPage({language,width,ingress,shadow:threshold===undefined?shadow:{...shadow,threshold_ppm:threshold}},async({page,requests,base})=>{
   const shadowPath=base.replace('/digit-evidence','/v3-shadow');
   const row=page.locator('.history-row').first();await row.waitFor();
   assert.equal(requests.filter(r=>r.path===shadowPath).length,0);
   await row.locator(':scope > summary').click();
   const disclosure=row.locator('.v3-shadow-disclosure');await disclosure.waitFor();
   assert.equal(requests.filter(r=>r.path===shadowPath).length,0);
   assert((await disclosure.locator('summary').innerText()).includes(language==='de'?'nicht bestätigt':'unconfirmed'));
   await disclosure.locator('summary').click();
   await disclosure.getByText(language==='de'?'77777,77? m³':'77777.77? m³',{exact:false}).waitFor();
   assert(await disclosure.getByText((language==='de'?'optische Schwelle ':'optical threshold ')+(threshold===undefined?90:85)+'/100.',{exact:false}).isVisible());
   assert(await disclosure.getByText(language==='de'?'77777,777 m³':'77777.777 m³',{exact:false}).isVisible());
   assert.equal(await disclosure.locator('.digit-evidence-card').count(),8);
   assert.equal(await disclosure.locator('.digit-evidence-card-failed').count(),1);
   assert(await disclosure.getByText(language==='de'?'Ausrichtung nicht bestanden':'Alignment failed',{exact:true}).isVisible());
   assert(await disclosure.locator('.digit-evidence-card-failed').getByText(language==='de'?'Unter Schwelle':'Below threshold',{exact:false}).isVisible());
   assert.equal(requests.filter(r=>r.path===shadowPath).length,1);
   assert.equal(requests.filter(r=>r.path===base).length,0);
   assert(await row.getByText(language==='de'?'Zifferndiagnose pro Aufnahme (V2)':'Digit evidence by capture (V2)',{exact:true}).isVisible());
   await row.locator(':scope > summary').click();
   await page.waitForFunction(()=>document.querySelector('.v3-shadow-disclosure .digit-evidence-body').childElementCount===0);
 });
});


test('R3 shadow shows actual 85 threshold and fixed independent quality rejection',async()=>{
 const wheels=Array.from({length:8},(_,i)=>({candidate:i===7?null:7,raw_class:7,score_ppm:870000,quality_known_ppm:i===7?960000:990000,reason:i===7?'quality_rejected':'visible_digit',exponent:4-i}));
 const shadow={schema:'wmr-v3-target-r3-shadow-v1',model_id:'own-target-wheel-v3-r3-experimental',recipe_id:'reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1',model_sha256:'a'.repeat(64),quality_model_sha256:'b'.repeat(64),manifest_sha256:'c'.repeat(64),quality_threshold_ppm:970000,threshold_ppm:850000,meter_id:meter,observation_id:observation,reference_digest:'d'.repeat(64),calibration_revision:calibration,acquisition_revision:acquisition,geometry_revision:1,frames:[{sequence:42,capture_digest:'e'.repeat(64),reason:'incomplete',wheels}]};
 for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])await withPage({language,width,ingress,shadow},async({page,requests,base})=>{
   const row=page.locator('.history-row').first();await row.waitFor();await row.locator(':scope > summary').click();
   const disclosure=row.locator('.v3-shadow-disclosure');await disclosure.locator('summary').click();
   await disclosure.getByText(language==='de'?'77777,77? m³':'77777.77? m³',{exact:false}).waitFor();
   assert(await disclosure.getByText(language==='de'?'optische Schwelle 85/100.':'optical threshold 85/100.',{exact:false}).isVisible());
   assert(await disclosure.getByText(language==='de'?'V3 R3 · unabhängige Qualitätsprüfung: 97/100':'V3 R3 · independent quality check: 97/100',{exact:true}).isVisible());
   const failed=disclosure.locator('.digit-evidence-card-failed');assert.equal(await failed.count(),1);
   assert(await failed.getByText(language==='de'?'Qualitätsprüfung nicht bestanden':'Quality check failed',{exact:false}).isVisible());
   assert(await failed.getByText(language==='de'?'Qualität: 96 / 100':'Quality: 96 / 100',{exact:true}).isVisible());
   assert.equal(requests.filter(r=>r.path===base.replace('/digit-evidence','/v3-shadow')).length,1);
 });
});


test('target R3 profile shows actual per-wheel threshold in DE and EN',async()=>{
 const wheels=Array.from({length:8},(_,i)=>({candidate:i===7?null:7,raw_class:7,score_ppm:i===5||i===6?730000:870000,quality_known_ppm:i===7?960000:990000,reason:i===7?'quality_rejected':'visible_digit',exponent:4-i}));
 const shadow={schema:'wmr-v3-target-r3-shadow-v1',model_id:'own-target-wheel-v3-r3-experimental',recipe_id:'reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1',model_sha256:'a'.repeat(64),quality_model_sha256:'b'.repeat(64),manifest_sha256:'c'.repeat(64),quality_threshold_ppm:970000,threshold_ppm:850000,threshold_profile:'target-6-7-70',wheel_thresholds_ppm:[850000,850000,850000,850000,850000,700000,700000,850000],meter_id:meter,observation_id:observation,reference_digest:'d'.repeat(64),calibration_revision:calibration,acquisition_revision:acquisition,geometry_revision:1,frames:[{sequence:42,capture_digest:'e'.repeat(64),reason:'incomplete',wheels}]};
 for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])await withPage({language,width,ingress,shadow},async({page})=>{
  const row=page.locator('.history-row').first();await row.waitFor();await row.locator(':scope > summary').click();
  const disclosure=row.locator('.v3-shadow-disclosure');await disclosure.locator('summary').click();
  await disclosure.getByText(language==='de'?'Walzen 6 und 7: 70/100.':'Rollers 6 and 7: 70/100.',{exact:false}).waitFor();
  const cards=disclosure.locator('.digit-evidence-card');assert.equal(await cards.count(),8);
  for(let i=0;i<8;i++){const text=(language==='de'?'Optische Schwelle: ':'Optical threshold: ')+(i===5||i===6?'70':'85')+'/100';assert(await cards.nth(i).getByText(text,{exact:true}).isVisible());}
  assert.equal(await disclosure.locator('.digit-evidence-card-failed').count(),1);
 });
});

test('local fallback pilot is clearly separated from V2, shows both burst times and never displays an accepted reading',async()=>{
 const {pilotShadow}=require('../fallback-pilot-fixture.cjs');
 for(const [language,status] of [['de','qualified'],['en','provisional'],['en','rejected'],['de','optical_only']])await withPage({
   language,width:language==='de'?360:1200,mode:'incomplete',shadow:pilotShadow(meter,observation,other,status)},async({page,requests,base})=>{
   const row=page.locator('.history-row').first();await row.waitFor();await row.locator(':scope > summary').click();
   const disclosure=row.locator('.v3-shadow-disclosure');
   assert.equal(requests.filter(r=>r.path===base.replace('/digit-evidence','/v3-shadow')).length,0);
   await disclosure.locator('summary').click();
   const title=status==='qualified'?'Pilot-Kandidat: zeitlich qualifiziert':status==='optical_only'?'Pilot-Kandidat: nur optisch übereinstimmend':status==='provisional'?'Pilot candidate: provisional':'Pilot: rejected';
   await disclosure.getByRole('heading',{name:title,exact:true}).waitFor();
   assert(await disclosure.getByText(language==='de'?'Nur lokale Diagnose – kein bestätigter Messwert, keine Weitergabe an Home Assistant.':'Local diagnostic only – not a confirmed reading, no Home Assistant output.',{exact:true}).isVisible());
   if(status!=='rejected'){
     assert(await disclosure.getByText(language==='de'?'1,234 m³':'1.234 m³',{exact:true}).isVisible());
     assert.equal(await disclosure.getByText(language==='de'?/^Bildserie /:/^Burst /).count(),['qualified','optical_only'].includes(status)?4:2);
   }
   assert.equal(await row.locator(':scope > summary').getByText(/1[,.]234/).count(),0);
   assert.equal(await page.locator('.history-status').filter({hasText:language==='de'?'Erfolgreich':'Accepted'}).count(),0);
 });
});

test('independent R3 agreement remains optical-only even with V2 centre rejection',async()=>{
 const {pilotShadow}=require('../fallback-pilot-fixture.cjs');
 for(const language of ['de','en']){
  const shadow=pilotShadow(meter,observation,other,'rejected');shadow.fallback_pilot.reason='v2_missing_regions';
  await withPage({language,width:language==='de'?360:1200,mode:'incomplete',shadow},async({page})=>{
   const row=page.locator('.history-row').first();await row.waitFor();await row.locator(':scope > summary').click();
   const disclosure=row.locator('.v3-shadow-disclosure');await disclosure.locator('summary').click();
   const summary=disclosure.locator('.r3-burst-diagnostic');await summary.waitFor();
   assert(await summary.getByText(language==='de'?'R3 Bildserie – unabhängig von V2':'R3 burst – independent of V2',{exact:true}).isVisible());
   assert(await summary.getByText(language==='de'?'Rohziffern stimmen überein; optische Prüfungen nicht vollständig bestanden':'Raw digits agree; some optical checks failed',{exact:false}).isVisible());
   assert(await summary.getByText(language==='de'?'Unter Rohscore-Schwelle, Walzen: 7, 8':'Below raw-score threshold, rollers: 7, 8',{exact:true}).isVisible());
   assert(await disclosure.getByText(language==='de'?'V2-Walzen nicht eindeutig erkannt':'V2 rollers not uniquely detected',{exact:true}).isVisible());
   assert.equal(await row.locator(':scope > summary').getByText(/00001[,.]234/).count(),0);
   assert.equal(await page.locator('.history-status').filter({hasText:language==='de'?'Erfolgreich':'Accepted'}).count(),0);
  });
 }
});


test('R3 crops are shown per exact retained frame, lazy, and malformed or missing images remain unavailable',async()=>{
  const {pilotShadow}=require('../fallback-pilot-fixture.cjs');
  for(const [language,width,mode] of [['de',360,'valid'],['en',1200,'forged'],['en',360,'invalid-image']]){
    const shadow=pilotShadow(meter,observation,other,'rejected');
    shadow.visual_artifacts={schema:'wmr-v3-visual-artifacts-v1',frames:shadow.frames.map((f,i)=>({frame_index:i,
      sequence:f.sequence,capture_digest:f.capture_digest,stage:'aligned_region_contact_sheet',width:640,height:96,media_type:'image/jpeg'}))};
    if(mode==='forged')shadow.visual_artifacts.frames[0].capture_digest='f'.repeat(64);
    await withPage({language,width,mode:'incomplete',shadow,invalidSheet:mode==='invalid-image'},async({page,requests,base})=>{
      const row=page.locator('.history-row').first();await row.waitFor();await row.locator(':scope > summary').click();
      const disclosure=row.locator('.v3-shadow-disclosure'),sheetBase=base.replace('/digit-evidence','/v3-shadow');
      assert.equal(requests.filter(r=>r.path.startsWith(sheetBase+'/')).length,0);
      await disclosure.locator('summary').click();
      await disclosure.locator('.digit-evidence-card').last().waitFor();
      if(mode==='valid'){
        await disclosure.locator('.digit-evidence-crop img').nth(15).waitFor();
        assert.equal(await disclosure.locator('.digit-evidence-crop img').count(),16);
        assert.equal(await disclosure.locator('.digit-evidence-crop img').nth(7).evaluate(img=>img.style.left),'-700%');
        assert.deepEqual(requests.filter(r=>r.path.startsWith(sheetBase+'/')).map(x=>x.path),[sheetBase+'/0/sheet',sheetBase+'/1/sheet']);
      }else{
        await disclosure.getByText('Crop unavailable.',{exact:true}).last().waitFor();
        assert.equal(await disclosure.locator('.digit-evidence-crop img').count(),0);
        assert.equal(await disclosure.locator('.digit-evidence-card').count(),16);
        if(mode==='forged')assert.equal(requests.filter(r=>r.path.startsWith(sheetBase+'/')).length,0);
      }
      await row.getByRole('button',{name:language==='de'?'Details zuklappen':'Collapse details'}).click();
      assert.equal(await row.getAttribute('open'),null);
    });
  }
});


test('R3 image pipeline renders validated per-stage previews and exact scores from one lazy local image',async()=>{
 const {pilotShadow}=require('../fallback-pilot-fixture.cjs'),{image,digest,artifact}=require('../r3-pipeline-fixture.cjs');
 for(const [language,width,mode] of [['de',360,'complete'],['en',1200,'alignment_failed'],['de',360,'invalid_digest'],['en',360,'forged_stage']]){
  const shadow=pilotShadow(meter,observation,other,'rejected');
  if(mode==='alignment_failed')shadow.frames[0]={...shadow.frames[0],reason:'alignment_failed',wheels:[]};
  shadow.pipeline_artifacts=[artifact(shadow.frames[0],0)];
  if(mode==='forged_stage')shadow.pipeline_artifacts[0].stages[0].rect=[0,0,1,1];
  await withPage({language,width,mode:'incomplete',shadow,pipelineImage:image,pipelineDigest:mode==='invalid_digest'?'f'.repeat(64):digest},async({page,requests,base})=>{
   const row=page.locator('.history-row').first();await row.waitFor();await row.locator(':scope > summary').click();
   const v3=row.locator('.v3-shadow-disclosure');await v3.locator(':scope > summary').click();
   const pipelinePath=base.replace('/digit-evidence','/v3-shadow')+'/0/pipeline';
   if(mode==='forged_stage'){
     await v3.getByText('No retained image pipeline.',{exact:true}).first().waitFor();
     assert.equal(await v3.locator('.r3-pipeline-disclosure').count(),0);
     assert.equal(requests.filter(r=>r.path===pipelinePath).length,0);return;
   }
   const panel=v3.locator('.r3-pipeline-disclosure');await panel.waitFor();
   assert.equal(requests.filter(r=>r.path===pipelinePath).length,0);
   await panel.locator(':scope > summary').click();
   if(mode==='invalid_digest'){
     await panel.getByText('Gespeicherte Bildpipeline nicht verfügbar.',{exact:true}).waitFor();
     assert.equal(await panel.locator('img').count(),0);return;
   }
   await panel.locator('.r3-pipeline-view img').last().waitFor();
   const n=mode==='alignment_failed'?2:8;
   assert.equal(await panel.locator('.r3-pipeline-view img').count(),n);
   await page.waitForFunction(()=>[...document.querySelectorAll('.r3-pipeline-view img')].every(i=>i.complete&&i.naturalWidth===768&&i.naturalHeight===864));
   assert.equal(requests.filter(r=>r.path===pipelinePath).length,1);
   assert.equal(await panel.locator('.r3-pipeline-score').count(),mode==='alignment_failed'?0:8);
   if(mode==='alignment_failed')assert(await panel.getByText('Recognition did not run: alignment failed.',{exact:true}).isVisible());
   await panel.locator(':scope > summary').click();await page.waitForFunction(()=>document.querySelector('.r3-pipeline-body').childElementCount===0);
  });
 }
});
