const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {createHash}=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const {sheet:jpeg}=require('../attempt-evidence-fixture.cjs');
const cropped=require('../learning-preview-fixture.cjs');const croppedDigest=createHash('sha256').update(cropped).digest('hex');
const web=path.resolve(__dirname,'../../web');
const meter='11111111-1111-4111-8111-111111111111',other='22222222-2222-4222-8222-222222222222';
const ids=['aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa','bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb','cccccccc-cccc-4ccc-8ccc-cccccccccccc','dddddddd-dddd-4ddd-8ddd-dddddddddddd'];
const digest=createHash('sha256').update(jpeg).digest('hex');
const example=(i,add={})=>({id:ids[i],status:'pending',revision:0,attempt_status:'rejected',attempt_reason:'unresolved_region',attempt_completed_at_ms:1798636800000-i*1000,sha256:digest,width:640,height:96,suggested_raw_m3:null,label_m3:null,resolution_m3:'0.001',...add});
const records=[{id:meter,name:'Main meter',mode:'demo',baseline_m3:null,source_id:null,acquisition_enabled:false},{id:other,name:'Garden meter',mode:'demo',baseline_m3:null,source_id:null,acquisition_enabled:true}];
function exifRotated(bytes){
  // Synthetic EXIF APP1, little-endian TIFF orientation 6 (90° clockwise).
  const exif=Buffer.from('45786966000049492a0008000000010012010300010000000600000000000000','hex');
  const app1=Buffer.alloc(4);app1[0]=255;app1[1]=225;app1.writeUInt16BE(exif.length+2,2);
  return Buffer.concat([bytes.subarray(0,2),app1,exif,bytes.subarray(2)]);
}
const initialRows=()=>[example(0,{suggested_raw_m3:'12.3'}),example(1),example(2,{status:'confirmed',label_m3:'10.123'}),example(3,{status:'uncertain'})];
function zipFile(content){
  const name=Buffer.from('manifest.json'),data=Buffer.from(content);
  let crc=0xffffffff;for(const byte of data){crc^=byte;for(let i=0;i<8;i++)crc=(crc>>>1)^((crc&1)?0xedb88320:0);}crc=(crc^0xffffffff)>>>0;
  const local=Buffer.alloc(30);local.writeUInt32LE(0x04034b50,0);local.writeUInt16LE(20,4);local.writeUInt32LE(crc,14);local.writeUInt32LE(data.length,18);local.writeUInt32LE(data.length,22);local.writeUInt16LE(name.length,26);
  const central=Buffer.alloc(46);central.writeUInt32LE(0x02014b50,0);central.writeUInt16LE(20,4);central.writeUInt16LE(20,6);central.writeUInt32LE(crc,16);central.writeUInt32LE(data.length,20);central.writeUInt32LE(data.length,24);central.writeUInt16LE(name.length,28);
  const end=Buffer.alloc(22);end.writeUInt32LE(0x06054b50,0);end.writeUInt16LE(1,8);end.writeUInt16LE(1,10);end.writeUInt32LE(central.length+name.length,12);end.writeUInt32LE(local.length+name.length+data.length,16);
  return Buffer.concat([local,name,data,central,name,end]);
}
async function withPage({language='en',width=1200,ingress=false,seeded=false,deep='',clock=false,full=false,wrongImage=false,exif=false,swappedMetadata=false,previewMode='missing',previewDelay=0,listDelayAfterMutation=0,maskDemo=false,noWebCrypto=false,fallbackDemo=false,burstDemo=false,burstExportStatus=200},run){
  const prefix=ingress?'/api/hassio_ingress/synthetic-learning':'';
  const original=exif?exifRotated(jpeg):jpeg,originalDigest=createHash('sha256').update(original).digest('hex');
  const widthMeta=exif||swappedMetadata?96:640,heightMeta=exif||swappedMetadata?640:96;
  const rows=initialRows();if(maskDemo){Object.assign(rows[0],{suggested_raw_m3:null,suggested_display:'00123.4?5'});Object.assign(rows[1],{suggested_raw_m3:'12.3',suggested_display:'00123.4?5'});Object.assign(rows[2],{suggested_raw_m3:'20.123',suggested_display:'00123.4?5'});}
  if(fallbackDemo){
    Object.assign(rows[0],{suggested_raw_m3:null,suggested_display:'00123.4?5',previous_raw_m3:'123.415',previous_reading_at_ms:1798636798000});
    Object.assign(rows[1],{previous_raw_m3:'123.426',previous_reading_at_ms:1798636798000});
  }
  if(burstDemo){
    const group={observation_id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',burst_actual_count:3,burst_expected_count:4,attempt_status:'failed',attempt_reason:'capture_timeout',attempt_completed_at_ms:1798636800000};
    Object.assign(rows[0],group,{capture_sequence:'100',burst_index:0});
    Object.assign(rows[1],group,{capture_sequence:'101',burst_index:1,suggested_raw_m3:'12.4'});
    Object.assign(rows[3],group,{capture_sequence:'102',burst_index:2});
  }
  const states=new Map([[meter,{revision:0,enabled:false,examples:seeded?rows.map(e=>({...e,sha256:originalDigest,width:widthMeta,height:heightMeta})):[]}],[other,{revision:0,enabled:false,examples:[]}]]);
  const requests=[],mutations=[],errors=[],escaped=[],external=[];
  let badImage=wrongImage,invalidList=false,zipExports=0,burstExports=0;
  const snapshot=(id,include)=>{const s=states.get(id);const total=[...states.values()].reduce((sum,x)=>sum+x.examples.length*jpeg.length,0);return {meter_id:id,enabled:s.enabled,revision:s.revision,schedule_cron:s.schedule_cron??'*/30 4-21 * * *',schedule_timezone:s.schedule_timezone??'local',schedule_next_local:'2027-01-02T04:00+01:00',pending_count:s.examples.filter(e=>e.status==='pending').length,usage:{meter_count:s.examples.length,max_meter_count:200,total_image_bytes:total,max_total_image_bytes:67108864,full},...(include?{examples:s.examples}: {})};};
  const server=http.createServer(async(req,res)=>{
    const reply=(status,data)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(data));};
    const url=new URL(req.url,'http://127.0.0.1');
    if(!url.pathname.startsWith(prefix+'/')){escaped.push(url.pathname);return reply(404,{});}
    const route=url.pathname.slice(prefix.length);requests.push({method:req.method,route});
    res.setHeader('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
    if(route==='/api/v1/meters')return reply(200,{meters:records});
    const match=/^\/api\/v1\/meters\/([^/]+)(.*)$/.exec(route);
    if(match){const [,id,tail]=match,s=states.get(id);if(!s)return reply(404,{});
      if(!tail&&req.method==='GET')return reply(200,records.find(m=>m.id===id));
      if(tail==='/reading')return reply(200,{meter_id:id,last_accepted:null,latest_attempt:null,manual_baseline_m3:null,manual_baseline_confirmed:false,manual_event_id:null,resume_required:false});
      if(tail==='/history')return reply(200,{meter_id:id,readings:[],attempts:[]});
      if(tail==='/reading-series')return reply(200,{meter_id:id,points:[]});
      if(req.method==='GET'){
        if(tail==='/learning/status')return reply(200,snapshot(id,false));
        if(tail==='/learning'){if(listDelayAfterMutation&&mutations.length)await new Promise(resolve=>setTimeout(resolve,listDelayAfterMutation));return reply(200,invalidList?{...snapshot(id,true),meter_id:other}:snapshot(id,true));}
        if(tail==='/learning/export'){zipExports++;const bytes=zipFile(JSON.stringify({examples:s.examples.filter(e=>e.status==='confirmed').map(({id,revision})=>({id,revision}))}));res.writeHead(200,{'Content-Type':'application/zip','Content-Disposition':'attachment; filename="water-meter-learning.zip"'});return res.end(bytes);}
        if(tail==='/learning/export-bursts'){burstExports++;if(burstExportStatus!==200)return reply(burstExportStatus,{});const bytes=zipFile(JSON.stringify({examples:s.examples.filter(e=>Object.hasOwn(e,'burst_index')).map(({id,status,label_m3,burst_index})=>({id,status,label_m3,burst_index}))}));res.writeHead(200,{'Content-Type':'application/zip','Content-Disposition':'attachment; filename="water-meter-learning-bursts.zip"'});return res.end(bytes);}
        const preview=/^\/learning\/examples\/([^/]+)\/preview$/.exec(tail);
        if(preview&&s.examples.some(e=>e.id===preview[1])&&previewMode!=='missing'){
          if(previewDelay)await new Promise(resolve=>setTimeout(resolve,previewDelay));
          const bytes=previewMode==='oversize'?Buffer.alloc(1048577):cropped;
          res.writeHead(200,{'Content-Type':'image/jpeg',ETag:'"'+(previewMode==='wrongHash'?'f'.repeat(64):croppedDigest)+'"','X-WMR-Source-SHA256':previewMode==='wrongSource'?'a'.repeat(64):originalDigest,'X-WMR-Image-Width':previewMode==='wrongDimensions'?'321':'320','X-WMR-Image-Height':'80','Content-Length':bytes.length});return res.end(bytes);
        }
        const image=/^\/learning\/examples\/([^/]+)\/image$/.exec(tail);
        if(image&&s.examples.some(e=>e.id===image[1])){res.writeHead(200,{'Content-Type':'image/jpeg',ETag:'"'+(badImage?'f'.repeat(64):originalDigest)+'"','X-WMR-Image-Width':String(widthMeta),'X-WMR-Image-Height':String(heightMeta),'Content-Length':original.length});return res.end(original);}
        return reply(404,{});
      }
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));mutations.push({method:req.method,route,body,intent:req.headers['x-wmr-intent']});
      if(req.headers['x-wmr-intent']!=='same-origin')return reply(403,{});
      if(tail==='/learning'&&req.method==='PATCH'){if(body.expected_revision!==s.revision)return reply(409,{});if(body.schedule_cron?.includes('25'))return reply(422,{});s.enabled=body.enabled;if(body.schedule_cron){s.schedule_cron=body.schedule_cron;s.schedule_timezone=body.schedule_timezone;}s.revision++;return reply(200,snapshot(id,false));}
      const item=/^\/learning\/examples\/([^/]+)(\/label)?$/.exec(tail);
      if(item){const row=s.examples.find(e=>e.id===item[1]);if(!row||row.revision!==body.expected_revision)return reply(409,{});
        if(req.method==='PATCH'&&item[2]){Object.assign(row,{status:body.status,label_m3:body.label_m3,revision:row.revision+1});return reply(200,row);}
        if(req.method==='DELETE'&&body.confirm_delete===true){s.examples=s.examples.filter(e=>e.id!==row.id);res.writeHead(204);return res.end();}
      }
      if(tail==='/learning/delete-confirmed'&&req.method==='POST'&&body.confirm_delete===true){
        if(!body.examples.every(entry=>s.examples.some(e=>e.id===entry.id&&e.revision===entry.expected_revision&&e.status==='confirmed')))return reply(409,{});
        s.examples=s.examples.filter(e=>!body.examples.some(entry=>entry.id===e.id));return reply(200,snapshot(id,false));
      }
      if(tail==='/learning/delete-all'&&req.method==='POST'&&body.confirm_delete===true){
        if(body.examples.length!==s.examples.length||new Set(body.examples.map(e=>e.id)).size!==s.examples.length||
           !body.examples.every(entry=>s.examples.some(e=>e.id===entry.id&&e.revision===entry.expected_revision)))return reply(409,{});
        s.examples=[];return reply(200,snapshot(id,false));
      }
      return reply(404,{});
    }
    const asset=route==='/'?'index.html':route.slice(1);
    if(['index.html','app.js','styles.css','calibration-geometry.mjs','recognition-diagnostic.mjs','reading-history.mjs','reading-chart.mjs','ui-icons.mjs','learning.mjs'].includes(asset)){res.writeHead(200,{'Content-Type':asset.endsWith('.html')?'text/html':asset.endsWith('.css')?'text/css':'text/javascript'});return res.end(await fs.readFile(path.join(web,asset)));}
    reply(404,{});
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));let browser;
  try{
    browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE,headless:true});const page=await browser.newPage({viewport:{width,height:900},locale:language==='de'?'de-AT':'en-GB',acceptDownloads:true});page.setDefaultTimeout(7000);
    page.on('pageerror',error=>errors.push(String(error)));const origin='http://127.0.0.1:'+server.address().port;
    await page.route('**/*',route=>{const target=route.request().url();if(target.startsWith(origin+'/')||target.startsWith('data:')||target.startsWith('blob:'+origin+'/'))return route.continue();
      if(!(process.platform==='win32'&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==='1'&&new URL(target).hostname==='me.kis.v2.scr.kaspersky-labs.com'))external.push(target);return route.abort();});
    if(noWebCrypto)await page.addInitScript(()=>Object.defineProperty(globalThis.crypto,'subtle',{value:undefined}));
    if(clock)await page.clock.install({time:new Date('2040-01-02T03:04:05Z')});
    await page.goto(origin+prefix+'/'+deep);
    await run({page,states,requests,mutations,exports:()=>zipExports,burstExports:()=>burstExports,setInvalidList:v=>{invalidList=v;},setBadImage:v=>{badImage=v;}});
    assert.deepEqual(errors,[]);assert.deepEqual(escaped,[]);assert.deepEqual(external,[]);
    assert(mutations.every(m=>m.intent==='same-origin'));assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1,'horizontal overflow');
  }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
}
const badge=page=>page.locator('#tab-learning .learning-badge');
test('off by default, global Settings toggles only the selected meter and learning tab deep links',async()=>{
  for(const [language,width,ingress] of [['en',1200,false],['de',320,true]])await withPage({language,width,ingress,deep:'#/settings/learning'},async({page,states,mutations})=>{
    const de=language==='de',check=page.getByRole('checkbox',{name:(de?'Trainingsdaten erfassen: ':'Training data collection enabled: ')+'Main meter',exact:true});
    await check.waitFor();await page.waitForFunction(()=>!document.querySelector('.learning-toggle input').disabled);
    assert.equal(await check.isChecked(),false);await check.check();await page.getByText(de?'Gespeichert.':'Saved.',{exact:true}).waitFor();
    assert.equal(states.get(meter).enabled,true);assert.equal(states.get(other).enabled,false);assert.equal(mutations.length,1);assert.deepEqual(mutations[0].body,{expected_revision:0,enabled:true});
    await page.locator('.learning-setting-row').first().getByRole('button',{name:de?'Trainingsbilder ansehen':'View training images'}).click();
    await page.getByText(de?'Noch keine Trainingsbilder gespeichert. Neue Bilder erscheinen nach einem Messversuch.':'No training images yet. New images appear after measurement attempts.',{exact:true}).waitFor();
    assert(page.url().endsWith('#/meter/'+meter+'/learning'));assert.equal(await badge(page).textContent(),'0');
    await page.reload();await page.locator('#tab-learning[aria-selected="true"]').waitFor();await badge(page).getAttribute('data-known');
    assert.equal(mutations.length,1);
  });
});
test('editable cron and timezone, explicit save, next occurrence and invalid setting feedback',async()=>{
  await withPage({language:'de',width:320,ingress:true,deep:'#/settings/learning'},async({page,states,mutations})=>{
    const row=page.locator('.learning-setting-row').first(),cron=row.getByLabel('Cron-Zeitplan: Main meter',{exact:true}),zone=row.getByLabel('Zeitzone: Main meter',{exact:true});
    const save=row.getByRole('button',{name:'Zeitplan speichern'}),cancel=row.getByRole('button',{name:'Änderungen verwerfen'});
    await page.waitForFunction(()=>document.querySelector('.learning-schedule input')?.disabled===false);
    assert.equal(await cron.inputValue(),'*/30 4-21 * * *');assert.equal(await zone.inputValue(),'local');
    assert(await row.getByText('Nächster Cron-Termin: 2027-01-02 04:00+01:00',{exact:false}).isVisible());
    await cron.fill('0 25 * * *');await save.click();await row.getByText('Ungültiger Cron-Zeitplan oder Zeitzone. Prüfe Zahlenbereiche und Zeitzonenname.').waitFor();
    assert.equal(states.get(meter).revision,0);assert.equal(await cron.inputValue(),'0 25 * * *');
    await cancel.click();assert.equal(await cron.inputValue(),'*/30 4-21 * * *');
    await cron.fill('0 6-20 * * *');await zone.fill('Europe/Vienna');await save.click();await row.getByText('Gespeichert.',{exact:true}).waitFor();
    assert.deepEqual(mutations.at(-1).body,{expected_revision:0,enabled:false,schedule_cron:'0 6-20 * * *',schedule_timezone:'Europe/Vienna'});
    assert.equal(states.get(meter).schedule_cron,'0 6-20 * * *');assert.equal(states.get(other).schedule_cron,undefined);
    assert.equal(states.get(meter).enabled,false);assert.equal(await cron.inputValue(),'0 6-20 * * *');
  });
});
test('label actual original image, correct previous label, uncertainty, filters, legacy export unavailable and explicit delete',async()=>{
  await withPage({seeded:true,deep:'#/meter/'+meter+'/learning'},async({page,states,requests,mutations,exports})=>{
    await page.getByText('Training data collection disabled. Saved images remain available.',{exact:false}).waitFor();assert.equal(await badge(page).textContent(),'2');
    assert.equal(requests.filter(x=>x.route.endsWith('/image')).length,0);
    await page.locator('.learning-example-row').first().click();await page.locator('.learning-image img').waitFor();
    assert(await page.getByText('Optical suggestion (unconfirmed): 12.3 m³',{exact:true}).isVisible());
    await page.getByRole('button',{name:'Zoom in'}).click();assert.equal(await page.locator('.learning-image.zoomed').count(),1);await page.getByRole('button',{name:'Fit image'}).click();
    const input=page.getByLabel('Observed raw display (m³)');assert.equal(await input.inputValue(),'12.3');
    await input.fill('12.3456');await page.getByRole('button',{name:'Confirm value'}).click();assert(await page.getByText('Enter an exact nonnegative raw display matching the resolution.',{exact:true}).isVisible());assert.equal(mutations.length,0);
    await input.fill('12,345');await page.getByRole('button',{name:'Confirm value'}).click();await page.waitForFunction(()=>document.querySelector('.learning-badge').textContent==='1');
    assert.equal(states.get(meter).examples[0].label_m3,'12.345');assert.deepEqual(mutations[0].body,{expected_revision:0,status:'confirmed',label_m3:'12.345'});
    await page.locator('.learning-example-row').first().click();assert.equal(await page.getByText('Optical suggestion (unconfirmed):',{exact:false}).count(),0);
    assert.equal(await input.inputValue(),'');await page.getByRole('button',{name:'Mark uncertain'}).click();await page.waitForFunction(()=>document.querySelector('.learning-badge').textContent==='0');
    assert.equal(states.get(meter).examples[1].status,'uncertain');assert.equal(states.get(meter).examples[1].label_m3,null);
    await page.getByLabel('Filter training images').selectOption('confirmed');
    await page.locator('.learning-example-row').first().click();await page.getByRole('button',{name:'Save label'}).waitFor();
    await input.fill('12.346');await page.getByRole('button',{name:'Save label'}).click();await page.waitForFunction(()=>document.querySelector('.learning-example-list').textContent.includes('12.346'));
    assert.equal(states.get(meter).examples[0].label_m3,'12.346');
    const before=mutations.length,count=states.get(meter).examples.length;
    assert(await page.getByRole('button',{name:'Download captures (ZIP)',exact:true}).isDisabled());
    assert.equal(exports(),0);assert.equal(mutations.length,before);assert.equal(states.get(meter).examples.length,count);
    await page.getByLabel('Filter training images').selectOption('uncertain');await page.locator('.learning-example-row').first().click();await page.getByRole('button',{name:'Delete image',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'Cancel'}).click();assert.equal(mutations.length,before);
    await page.getByRole('button',{name:'Delete image',exact:true}).click();await page.getByRole('dialog').getByRole('button',{name:'Delete permanently'}).click();
    await page.waitForFunction(()=>document.querySelectorAll('.learning-example-row').length===1);assert.equal(states.get(meter).examples.length,count-1);
  });
});
test('all-photo cleanup confirms exact snapshot regardless of filter, conflicts delete nothing',async()=>{
  for(const [language,width,ingress] of [['de',320,true],['en',1200,false]])await withPage({seeded:true,full:true,deep:'#/meter/'+meter+'/learning',language,width,ingress},async({page,states,mutations})=>{
    const de=language==='de',rows=states.get(meter).examples;
    states.get(other).examples.push({...example(0),id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee'});
    await page.getByText(de?'Speichergrenze erreicht.':'Storage limit reached.',{exact:false}).waitFor();
    const filter=page.getByLabel(de?'Trainingsbilder filtern':'Filter training images');
    await filter.selectOption('confirmed');assert.equal(await page.locator('.learning-example-row').count(),1);
    const bulk=page.getByRole('button',{name:de?'Alle Fotos löschen':'Delete all photos',exact:true});
    const zip=page.getByRole('button',{name:de?'Aufnahmen herunterladen (ZIP)':'Download captures (ZIP)',exact:true});
    const snapshot=()=>rows.map(e=>({id:e.id,expected_revision:e.revision}));
    const original=snapshot();
    await bulk.click();const dialog=page.getByRole('dialog');
    assert(await dialog.getByText(de?'Alle 4 Trainingsfotos dieses Zählers werden endgültig gelöscht (1 bestätigt, 2 offen, 1 unsicher).':'All 4 training photos for this meter will be permanently deleted (1 confirmed, 2 pending, 1 uncertain).',{exact:false}).isVisible());
    assert(await dialog.getByText(de?'Alte Einzelbilder ohne Aufnahmegruppe sind nicht im ZIP enthalten und gehen verloren.':'Older individual photos without a group are not in the ZIP and will be lost.',{exact:false}).isVisible());
    await dialog.getByRole('button',{name:de?'Abbrechen':'Cancel'}).click();assert.equal(mutations.length,0);
    const confirm=()=>dialog.getByRole('button',{name:de?'Endgültig löschen':'Delete permanently'}).click();
    const conflict=()=>page.getByText(de?'Daten wurden geändert.':'Data has changed.',{exact:false}).waitFor();
    await bulk.click();rows.find(e=>e.id===ids[2]).revision++;
    await confirm();await conflict();
    assert.equal(rows.length,4);assert.deepEqual(mutations[0].body,{confirm_delete:true,examples:original});
    assert(mutations[0].route.endsWith('/learning/delete-all'));
    await bulk.click();const revised=snapshot();
    rows.push({...example(0),id:'ffffffff-ffff-4fff-8fff-ffffffffffff'});
    await confirm();await conflict();
    assert.equal(rows.length,5);assert.deepEqual(mutations[1].body,{confirm_delete:true,examples:revised});
    await bulk.click();const final=snapshot();
    await confirm();await page.waitForFunction(()=>document.querySelector('.learning-example-list').textContent.includes('No training images yet.')||document.querySelector('.learning-example-list').textContent.includes('Noch keine Trainingsbilder.'));
    assert.deepEqual(mutations[2].body,{confirm_delete:true,examples:final});
    assert.equal(states.get(meter).examples.length,0);assert.equal(states.get(other).examples.length,1);
    assert(await bulk.isDisabled());assert(await zip.isDisabled());assert.equal(await badge(page).textContent(),'0');
  });
});
test('all-photo cleanup remains available even without confirmed photos and in an empty filter',async()=>{
  await withPage({seeded:true,deep:'#/meter/'+meter+'/learning'},async({page,states,mutations})=>{
    states.get(meter).examples[2].status='uncertain';states.get(meter).examples[2].label_m3=null;
    await page.reload();
    const filter=page.getByLabel('Filter training images');await filter.selectOption('confirmed');
    await page.getByText('No images in this filter.',{exact:true}).waitFor();
    const zip=page.getByRole('button',{name:'Download captures (ZIP)',exact:true});
    assert(await zip.isDisabled());
    await page.getByRole('button',{name:'Delete all photos',exact:true}).click();
    const dialog=page.getByRole('dialog');assert(await dialog.getByText('All 4 training photos for this meter will be permanently deleted (0 confirmed, 2 pending, 2 uncertain).',{exact:false}).isVisible());
    await dialog.getByRole('button',{name:'Delete permanently'}).click();
    await page.waitForFunction(()=>document.querySelector('.learning-example-list').textContent.includes('No training images yet.'));
    assert.equal(mutations.length,1);assert.equal(states.get(meter).examples.length,0);
  });
});
test('polling preserves an in-progress label and blocks a changed revision; wrong meter metadata fails closed',async()=>{
  await withPage({seeded:true,clock:true,deep:'#/meter/'+meter+'/learning'},async({page,states,mutations,setInvalidList})=>{
    await page.locator('.learning-example-row').first().click();await page.locator('.learning-image img').waitFor();
    const input=page.getByLabel('Observed raw display (m³)');await input.fill('99.123');
    states.get(meter).examples.push({...example(0),id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee'});
    await page.clock.runFor(10000);await page.waitForFunction(()=>document.querySelector('.learning-badge').textContent==='3');
    assert.equal(await input.inputValue(),'99.123');
    states.get(meter).examples[0].revision++;
    await page.clock.runFor(10000);await page.getByText('The label changed. Reopen this image to review the stored state.',{exact:true}).waitFor();
    assert(await page.getByRole('button',{name:'Confirm value'}).isDisabled());assert.equal(await input.inputValue(),'99.123');assert.equal(mutations.length,0);
    await page.locator('.learning-example-row').first().click();await page.locator('.learning-image img').waitFor();
    assert.equal(await input.inputValue(),'12.3');
    setInvalidList(true);await page.getByRole('button',{name:'Refresh',exact:true}).click();
    await page.getByText('Training images could not be refreshed. Stored state not confirmed.',{exact:true}).waitFor();
    assert.equal(await badge(page).textContent(),'—');assert(await page.getByRole('button',{name:'Confirm value'}).isDisabled());assert.equal(mutations.length,0);
  });
});

test('pending badge updates on acquisition and meter switch, cancels old polling, invalid image cannot confirm',async()=>{
  await withPage({seeded:true,wrongImage:true,clock:true,deep:'#/meter/'+meter+'/overview'},async({page,states,requests,mutations})=>{
    await page.waitForFunction(()=>document.querySelector('.learning-badge')?.textContent==='2');
    states.get(meter).examples.push({...example(0),id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee'});
    await page.clock.runFor(10000);await page.waitForFunction(()=>document.querySelector('.learning-badge')?.textContent==='3');
    await page.locator('.desktop-nav .meter-nav').nth(1).click();await page.waitForFunction(()=>document.querySelector('.learning-badge')?.textContent==='0');
    const old=requests.filter(r=>r.route===('/api/v1/meters/'+meter+'/learning/status')).length;
    await page.clock.runFor(20000);assert.equal(requests.filter(r=>r.route===('/api/v1/meters/'+meter+'/learning/status')).length,old);
    await page.locator('.desktop-nav .meter-nav').first().click();await page.locator('#tab-learning').click();await page.locator('.learning-example-row').first().click();
    await page.getByText('Original image unavailable.',{exact:true}).waitFor();assert(await page.getByRole('button',{name:'Confirm value'}).isDisabled());assert.equal(mutations.length,0);
  });
});

test('EXIF-rotated rectangular JPEG matches authenticated upright dimensions; false swapped metadata cannot enable labeling',async()=>{
  for(const rotated of [true,false])await withPage({seeded:true,exif:rotated,swappedMetadata:!rotated,deep:'#/meter/'+meter+'/learning'},async({page,mutations})=>{
    await page.locator('.learning-example-row').first().click();
    const confirm=page.getByRole('button',{name:'Confirm value'});
    if(rotated){
      await page.waitForFunction(()=>!document.querySelector('.learning-value-entry .primary').disabled);
      assert.deepEqual(await page.locator('.learning-image img').evaluate(img=>[img.naturalWidth,img.naturalHeight]),[96,640]);
      assert.equal(await confirm.isDisabled(),false);
    }else{
      await page.getByText('Original image unavailable.',{exact:true}).waitFor();assert(await confirm.isDisabled());assert.equal(await page.locator('.learning-image img').count(),0);
    }
    assert.equal(mutations.length,0);
  });
});

test('verified crop is default in DE/mobile and EN/desktop, original toggle and partial draft remain explicit',async()=>{
  for(const [language,width,ingress,noWebCrypto] of [['en',1200,false,false],['de',320,true,true]])await withPage({language,width,ingress,seeded:true,maskDemo:true,previewMode:'good',noWebCrypto,clock:true,deep:'#/meter/'+meter+'/learning'},async({page,states,requests,mutations})=>{
    const de=language==='de',partial=de?'00123,4?5':'00123.4?5',input=page.getByLabel(de?'Abgelesener Rohstand (m³)':'Observed raw display (m³)');
    const confirm=page.getByRole('button',{name:de?'Wert bestätigen':'Confirm value',exact:true});
    const preview=page.getByRole('button',{name:de?'Ausschnitt':'Preview',exact:true}),original=page.getByRole('button',{name:'Original',exact:true});
    const zip=page.getByRole('button',{name:de?'Aufnahmen herunterladen (ZIP)':'Download captures (ZIP)',exact:true});
    await page.locator('.learning-example-row').first().click();await page.getByRole('img',{name:de?'Ausschnitt des gespeicherten Zählerbilds':'Cropped retained meter image'}).waitFor();
    assert.equal(await preview.getAttribute('aria-pressed'),'true');assert.equal(await original.getAttribute('aria-pressed'),'false');
    assert.equal(requests.filter(r=>r.route.endsWith('/image')).length,0);
    assert.deepEqual(await page.locator('.learning-image img').evaluate(img=>[img.naturalWidth,img.naturalHeight]),[320,80]);
    assert.equal(await input.inputValue(),partial);assert(await confirm.isDisabled());
    assert(await page.getByText(de?'Unbekannte Ziffern (?) am Bild ablesen und ersetzen. Alle Stellen beibehalten, auch Nullen.':'Read and replace unknown digits (?) from the image. Keep every position, including zeros.',{exact:true}).isVisible());
    assert.match(await zip.getAttribute('class'),/primary/);
    assert.equal(await zip.textContent(),de?'Aufnahmen herunterladen (ZIP)':'Download captures (ZIP)');
    await input.fill(de?'00123,45':'00123.45');assert(await confirm.isDisabled(),'removing the unknown position may not imply a trailing zero');
    assert(await page.locator('.learning-unknown').isVisible());assert.equal(mutations.length,0);
    const geometry=await page.evaluate(()=>{const input=document.querySelector('#learning-label-value').getBoundingClientRect(),button=document.querySelector('.learning-value-entry .primary').getBoundingClientRect(),image=document.querySelector('.learning-image').getBoundingClientRect();return {inputBottom:input.bottom,buttonBottom:button.bottom,imageTop:image.top};});
    assert(geometry.inputBottom<=geometry.imageTop&&geometry.buttonBottom<=geometry.imageTop&&geometry.imageTop-geometry.inputBottom<220,'label and action must sit immediately above preview');
    await input.fill(de?'00123,4?6':'00123.4?6');await original.click();await page.getByRole('img',{name:de?'Gespeichertes Originalbild des Zählers':'Retained original meter image'}).waitFor();
    assert.equal(await original.getAttribute('aria-pressed'),'true');assert.equal(await input.inputValue(),de?'00123,4?6':'00123.4?6');assert(await confirm.isDisabled());
    await preview.click();await page.getByRole('img',{name:de?'Ausschnitt des gespeicherten Zählerbilds':'Cropped retained meter image'}).waitFor();
    assert.equal(await page.locator('.learning-image img').count(),1);
    states.get(meter).examples.push({...example(0),id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee'});
    await page.clock.runFor(10000);await page.waitForFunction(()=>document.querySelector('.learning-badge').textContent==='3');
    assert.equal(await input.inputValue(),de?'00123,4?6':'00123.4?6');
    await input.fill(de?'00123,486':'00123.486');assert.equal(await confirm.isDisabled(),false);
    await confirm.click();await page.waitForFunction(()=>document.querySelector('.learning-badge').textContent==='2');
    assert.deepEqual(mutations[0].body,{expected_revision:0,status:'confirmed',label_m3:'123.486'});
    await page.locator('.learning-example-row').first().click();assert.equal(await input.inputValue(),de?'12,3':'12.3','exact raw suggestion takes priority over display mask');
    await page.waitForFunction(()=>!document.querySelector('.learning-value-entry .primary').disabled);
    await page.getByLabel(de?'Trainingsbilder filtern':'Filter training images').selectOption('confirmed');
    await page.locator('.learning-example-row').first().click();assert.equal(await input.inputValue(),de?'123,486':'123.486','human label takes priority');
    await page.waitForFunction(()=>!document.querySelector('.learning-value-entry .primary').disabled);
    await input.fill(de?'123,48':'123.48');assert.equal(await page.getByRole('button',{name:de?'Beschriftung speichern':'Save label',exact:true}).isDisabled(),false,'existing human label editing is not constrained by old partial mask');
  });
});
test('bad preview linkage, digest, dimension or byte cap falls back to original without labeling',async()=>{
  for(const previewMode of ['wrongSource','wrongHash','wrongDimensions','oversize','missing'])await withPage({seeded:true,previewMode,noWebCrypto:previewMode==='wrongHash',deep:'#/meter/'+meter+'/learning'},async({page,requests,mutations})=>{
    await page.locator('.learning-example-row').first().click();
    await page.getByRole('img',{name:'Retained original meter image'}).waitFor();
    assert(await page.getByText('Preview unavailable. Showing original.',{exact:true}).isVisible());
    assert.equal(await page.getByRole('button',{name:'Original',exact:true}).getAttribute('aria-pressed'),'true');
    assert.equal(await page.getByRole('button',{name:'Confirm value'}).isDisabled(),false);
    assert.equal(await page.getByRole('img',{name:'Cropped retained meter image'}).count(),0);
    assert.equal(requests.filter(r=>r.route.endsWith('/preview')).length,1);assert.equal(requests.filter(r=>r.route.endsWith('/image')).length,1);
    assert.equal(mutations.length,0);
  });
});
test('late preview cannot replace explicitly selected original or enable a different image',async()=>{
  await withPage({seeded:true,previewMode:'good',previewDelay:600,deep:'#/meter/'+meter+'/learning'},async({page,mutations})=>{
    await page.locator('.learning-example-row').first().click();await page.getByRole('button',{name:'Original',exact:true}).click();
    await page.getByRole('img',{name:'Retained original meter image'}).waitFor();
    await page.waitForTimeout(700);
    assert.equal(await page.getByRole('img',{name:'Cropped retained meter image'}).count(),0);
    assert.equal(await page.getByRole('button',{name:'Original',exact:true}).getAttribute('aria-pressed'),'true');
    assert.equal(await page.getByRole('button',{name:'Confirm value'}).isDisabled(),false);assert.equal(mutations.length,0);
  });
});

test('previous raw suggestion is explicit and confirmation opens next pending image without another mutation',async()=>{
  for(const language of ['en','de'])await withPage({language,seeded:true,fallbackDemo:true,deep:'#/meter/'+meter+'/learning'},async({page,states,mutations})=>{
    const de=language==='de';
    await page.locator('#tab-learning').waitFor();
    assert((await page.locator('#tab-learning').textContent()).includes(de?'Trainingsdaten':'Training data'));
    await page.locator('.learning-example-row').first().click();
    await page.locator('.learning-image img').waitFor();
    const input=page.getByLabel(de?'Abgelesener Rohstand (m³)':'Observed raw display (m³)');
    assert.equal(await input.inputValue(),de?'00123,415':'00123.415');
    assert(await page.getByText(de?'Fehlende Ziffern aus der letzten gültigen Messung ergänzt. Bitte am Bild prüfen.':'Missing digits filled from the previous accepted reading. Verify against the image.',{exact:true}).isVisible());
    assert.equal(mutations.length,0);
    await input.fill(de?'123,425':'123.425');
    await page.getByRole('button',{name:de?'Wert bestätigen':'Confirm value'}).click();
    await page.waitForFunction(()=>document.querySelector('#learning-label-value')?.value.replace(',','.')==='123.426');
    await page.locator('.learning-image img').waitFor();
    assert(await page.getByText(de?'Vorbefüllt aus letzter gültiger Messung. Kein OCR-Ergebnis. Bitte am Bild prüfen.':'Prefilled from the previous accepted reading. Not an OCR result. Verify against the image.',{exact:true}).isVisible());
    assert.equal(mutations.length,1);
    assert.equal(states.get(meter).examples[0].label_m3,'123.425');
    assert.equal(states.get(meter).examples[1].label_m3,null);
    await page.getByRole('button',{name:de?'Wert bestätigen':'Confirm value'}).click();
    await page.waitForFunction(()=>document.querySelector('.learning-badge')?.textContent==='0');
    await page.waitForFunction(()=>!document.querySelector('#learning-label-value'));
    assert.equal(mutations.length,2);
    assert.equal(states.get(meter).examples[1].label_m3,'123.426');
  });
});

test('grouped captures remain individually reviewable and have a single primary ZIP in DE and EN',async()=>{
  for(const [language,width,ingress] of [['de',320,true],['en',1200,false]])await withPage({language,width,ingress,seeded:true,burstDemo:true,deep:'#/meter/'+meter+'/learning'},async({page,states,requests,mutations,exports,burstExports})=>{
    const de=language==='de',rows=states.get(meter).examples;
    await page.locator('.learning-example-row').first().waitFor();
    const filter=page.getByLabel(de?'Trainingsbilder filtern':'Filter training images');
    await filter.selectOption('all');
    const groupRows=page.locator('.learning-example-row .learning-example-burst');
    assert.deepEqual(await groupRows.allTextContents(),de?['Aufnahme 1/3 · 3/4 aufgenommen (unvollständig)','Aufnahme 2/3 · 3/4 aufgenommen (unvollständig)','Aufnahme 3/3 · 3/4 aufgenommen (unvollständig)']:['Capture 1/3 · 3/4 captured (incomplete)','Capture 2/3 · 3/4 captured (incomplete)','Capture 3/3 · 3/4 captured (incomplete)']);
    const legacy=page.locator('.learning-example-row').nth(2);assert.equal(await legacy.locator('.learning-example-burst').count(),0);
    const completeZip=page.getByRole('button',{name:de?'Aufnahmen herunterladen (ZIP)':'Download captures (ZIP)',exact:true});
    assert.equal(await page.locator('.learning-controls button').count(),1);
    assert(await completeZip.isEnabled());assert.match(await completeZip.getAttribute('class'),/primary/);
    assert(await page.getByText(de?'Alte Einzelbilder ohne Aufnahmegruppe sind nicht enthalten.':'Older individual photos without a group are not included.',{exact:false}).isVisible());
    await page.locator('.learning-example-row').first().click();await page.locator('.learning-image img').waitFor();
    const input=page.getByLabel(de?'Abgelesener Rohstand (m³)':'Observed raw display (m³)');
    assert.equal(await input.inputValue(),de?'12,3':'12.3');
    assert((await page.locator('.learning-detail-burst').textContent()).includes(de?'Aufnahme 1/3':'Capture 1/3'));
    await input.fill(de?'13,5':'13.5');await page.getByRole('button',{name:de?'Wert bestätigen':'Confirm value'}).click();
    await page.waitForFunction(()=>document.querySelector('#learning-label-value')?.value.replace(',','.')==='12.4');
    assert.equal(rows[0].label_m3,'13.5');assert.equal(rows[1].label_m3,null);assert.equal(rows[3].label_m3,null);assert.equal(mutations.length,1);
    await filter.selectOption('uncertain');
    // The grouped archive is independent of filter and includes pending/uncertain rows.
    let download=page.waitForEvent('download');await completeZip.click();assert.equal((await download).suggestedFilename(),'water-meter-learning-bursts.zip');
    await page.getByText(de?'Aufnahmegruppen-ZIP-Download gestartet. Alle Trainingsbilder bleiben gespeichert.':'Capture groups ZIP download started. All training images remain stored.',{exact:true}).waitFor();
    assert.equal(burstExports(),1);assert.equal(exports(),0);
    assert.equal(exports(),0);assert.equal(burstExports(),1);assert.equal(mutations.length,1);assert.equal(states.get(meter).examples.length,4);
    assert(requests.some(r=>r.method==='GET'&&r.route.endsWith('/learning/export-bursts')));
  });
});

test('legacy-only training list does not offer a capture groups archive',async()=>{
  await withPage({seeded:true,deep:'#/meter/'+meter+'/learning'},async({page,requests,mutations})=>{
    await page.locator('.learning-example-row').first().waitFor();
    assert.equal(await page.locator('.learning-example-burst').count(),0);
    assert.equal(await page.getByRole('button',{name:'Export complete capture groups',exact:true}).count(),0);
    assert(await page.getByRole('button',{name:'Download captures (ZIP)',exact:true}).isDisabled());
    assert(!requests.some(r=>r.route.endsWith('/learning/export-bursts')));assert.equal(mutations.length,0);
  });
});

test('automatic review advance keeps the editor and reserved preview visible throughout delayed reload and image verification',async()=>{
  await withPage({seeded:true,previewMode:'good',previewDelay:600,listDelayAfterMutation:600,deep:'#/meter/'+meter+'/learning'},async({page,mutations})=>{
    await page.locator('.learning-example-row').first().click();await page.locator('.learning-image img').waitFor();
    const area=page.locator('.learning-examples-area'),image=page.locator('.learning-image');
    const before=await image.boundingBox();
    await page.getByRole('button',{name:'Confirm value',exact:true}).click();
    await page.getByText('Saved.',{exact:true}).waitFor();
    assert.match(await area.getAttribute('class'),/has-selection/,'editor must not collapse while the post-save list request is pending');
    assert.equal(await image.locator('img').count(),0,'previous image must not be presented as the next image');
    assert(await page.getByRole('button',{name:'Confirm value',exact:true}).isDisabled());
    assert.equal((await image.boundingBox()).height,before.height);
    await page.waitForFunction(()=>document.querySelector('#learning-label-value')?.value==='');
    assert(await page.getByRole('button',{name:'Confirm value',exact:true}).isDisabled(),'new image must be verified before confirmation');
    assert.equal((await image.boundingBox()).height,before.height);
    await image.locator('img').waitFor();
    assert.equal((await image.boundingBox()).height,before.height);assert.equal(mutations.length,1);
  });
});
test('verified partial optical candidates deliberately confirm one exact value and advance',async()=>{
  for(const [language,width] of [['de',320],['en',1200]])await withPage({seeded:true,language,width,fallbackDemo:true,previewMode:'good',previewDelay:600,deep:'#/meter/'+meter+'/learning'},async({page,mutations})=>{
    const de=language==='de';
    await page.locator('.learning-example-row').first().click();
    const group=page.locator('.learning-candidates'),choices=group.locator('button');
    assert.equal(await group.getAttribute('data-ready'),'false');
    assert.equal(await choices.count(),5);assert(await choices.first().isDisabled());
    await page.locator('.learning-image img').waitFor();
    assert.equal(await group.getAttribute('data-ready'),'true');assert(await choices.first().isEnabled());
    assert.equal(await page.locator('#learning-label-value').inputValue(),de?'00123,415':'00123.415');
    await page.getByRole('button',{name:de?'Wert 00123,425 bestätigen':'Confirm 00123.425',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('#learning-label-value')?.value.replace(',','.')==='123.426');
    assert.equal(mutations.length,1);
    assert.deepEqual(mutations[0].body,{expected_revision:0,status:'confirmed',label_m3:'123.425'});
    assert.equal(await group.count(),0);
  });
});
test('failed capture groups ZIP is explicit and leaves all rows untouched',async()=>{
  await withPage({seeded:true,burstDemo:true,burstExportStatus:503,deep:'#/meter/'+meter+'/learning'},async({page,mutations,burstExports,states})=>{
    await page.getByRole('button',{name:'Download captures (ZIP)',exact:true}).click();
    await page.getByText('Capture groups ZIP could not be downloaded. Nothing was deleted. (HTTP 503)',{exact:true}).waitFor();
    assert.equal(burstExports(),1);assert.equal(mutations.length,0);assert.equal(states.get(meter).examples.length,4);
  });
});

test('a partial optical candidate cannot confirm when both image representations fail verification',async()=>{
  await withPage({seeded:true,fallbackDemo:true,previewMode:'wrongHash',wrongImage:true,deep:'#/meter/'+meter+'/learning'},async({page,mutations})=>{
    await page.locator('.learning-example-row').first().click();
    await page.getByText('Original image unavailable.',{exact:true}).waitFor();
    assert.equal(await page.locator('.learning-candidates').getAttribute('data-ready'),'false');
    assert(await page.locator('.learning-candidates button').first().isDisabled());
    assert(await page.getByRole('button',{name:'Confirm value',exact:true}).isDisabled());
    assert.equal(mutations.length,0);
  });
});