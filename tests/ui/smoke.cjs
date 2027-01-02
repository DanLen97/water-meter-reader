const { test } = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const {createHash}=require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");

const web = path.resolve(__dirname, "../../web");
const testJpeg=Buffer.from("/9j/4AAQSkZJRgABAQAAAQABAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAADAAQDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAB//EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AJ3AIYvf/9k=","base64");
const initial = {id:"11111111-1111-4111-8111-111111111111",name:"Hauptwasserzähler",mode:"demo",baseline_m3:"124.683",source_id:null,acquisition_enabled:false};
async function fixture(options={}) {
  const prefix=options.ingress||process.env.WMR_TEST_INGRESS==='1'?'/api/hassio_ingress/synthetic-test-mount':'';
  const requests=[],escaped=[];
  const meterRecords = new Map(options.empty?[]:[[initial.id,{...initial,...(options.acquisitionEnabled?{acquisition_enabled:true}:{})}]]);
  if(options.second)meterRecords.set("66666666-6666-4666-8666-666666666666",{id:"66666666-6666-4666-8666-666666666666",name:"Second meter",mode:"demo",baseline_m3:null,source_id:null});
  const references=new Map();let referenceReadbackError=null;
  const configurations=new Map();
  const configFor=id=>{
    if(!configurations.has(id)){
      const m=meterRecords.get(id);if(!m)return null;
      configurations.set(id,{id,name:m.name,source_id:m.source_id,source_revision:m.source_id?sourceRecords.get(m.source_id)?.revision??0:null,revision:0,geometry_revision:0,confirmed_geometry_revision:null,
        calibration_status:"unconfigured",reference:null,orientation:{quarter_turns:0,fine_millidegrees:0},digits:[],dials:[],
        operation:{interval_seconds:300,max_rate_m3_per_hour:null,frames_per_attempt:3,retry_count:2,ha_included:false,baseline_m3:m.baseline_m3,baseline_confirmed:false,enabled:!!m.acquisition_enabled,rollover_capacity_m3:null},
        resolution_ml:null});
    }
    return configurations.get(id);
  };
  const syncMeter=c=>meterRecords.set(c.id,{id:c.id,name:c.name,source_id:c.source_id,baseline_m3:c.operation.baseline_m3,mode:"demo",acquisition_enabled:c.operation.enabled});
  const referenceTag=bytes=>`"${createHash("sha256").update(bytes).digest("hex")}"`;
  const sourceRecords=new Map([["44444444-4444-4444-8444-444444444444",{id:"44444444-4444-4444-8444-444444444444",name:"Kitchen camera",url:"http://192.168.10.7/snapshot.jpg",has_credentials:false,revision:0}]]);
  if(options.extraSource)sourceRecords.set("77777777-7777-4777-8777-777777777777",{id:"77777777-7777-4777-8777-777777777777",name:"Second camera",url:"http://192.168.10.9/snapshot.jpg",has_credentials:false,revision:0});
  if(options.resumeReady){
    const c=configFor(initial.id);references.set(initial.id,testJpeg);
    Object.assign(c,{source_id:'44444444-4444-4444-8444-444444444444',source_revision:0,geometry_revision:1,confirmed_geometry_revision:1,calibration_status:'confirmed',reference:{digest:createHash('sha256').update(testJpeg).digest('hex'),width:4,height:3},digits:[{id:'one',exponent:0,rect:{x:0,y:0,width:500000,height:1000000}}],resolution_ml:'1000000'});
    Object.assign(c.operation,{baseline_m3:'0',baseline_confirmed:true,max_rate_m3_per_hour:'2'});syncMeter(c);
  }
  const calls = [],proposalCalls=[],diagnosticCalls=[],resumeCalls=[],haCalls=[],manualCalls=[];let manualReading=null;let liveSchedule=options.schedule;let haSettings={revision:0,enabled:false,url:null,has_credentials:false,cleanup_pending:0,status:"disabled",...(options.haSettings||{})},haConflict=false;let resumePending=!!options.resumeData;let phaseResult="transition";let proposalMode=options.proposals?"provisional":"manual",proposalDelay=0,proposalError=0,proposalMismatch=false; let captureError=null,captureDelay=false,failPatch=false,uncertainPatch=false,failCreate=false,failList=!!options.failList,mismatchDetail=!!options.mismatchDetail;
  const chartData=new Map();
  const server = http.createServer(async (req,res)=>{
    const reply = (status,value)=>{res.writeHead(status,{"Content-Type":"application/json"});res.end(JSON.stringify(value));};
    const url = new URL(req.url,"http://127.0.0.1");
    if(prefix&&!url.pathname.startsWith(prefix+'/')){
      escaped.push(url.pathname);return reply(404,{error:'outside_ingress'});
    }
    if(prefix)url.pathname=url.pathname.slice(prefix.length);
    requests.push({method:req.method,path:url.pathname,query:url.search,intent:req.headers['x-wmr-intent']});
    if(['POST','PATCH','PUT','DELETE'].includes(req.method)&&req.headers['x-wmr-intent']!=='same-origin')return reply(403,{error:'missing_intent'});
    res.setHeader("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
    if(options.portable&&req.method==='GET'&&url.pathname===`/api/v1/meters/${initial.id}/portable`)return reply(200,options.portable);
    if(options.portable&&req.method==='POST'&&['/api/v1/meters/import/preview','/api/v1/meters/import'].includes(url.pathname)){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const raw=Buffer.concat(chunks).toString('utf8');let body;
      try{body=JSON.parse(raw);}catch{return reply(422,{detail:'invalid JSON'});}
      calls.push({method:req.method,body,raw,path:url.pathname});
      if(url.pathname.endsWith('/preview')){
        if(body?.schema!==1||!body.camera||!body.operation||!body.reference_jpeg_base64||!Array.isArray(body.digits)||!Array.isArray(body.dials))return reply(422,{detail:'invalid portable'});
        return reply(200,{review_token:'a'.repeat(64),name:body.name,camera:body.camera,image:{width:4,height:3},digits:body.digits.length,dials:body.dials.length,baseline_m3:body.operation.baseline_m3,conflicts:{meter_name:1,camera_name:1,camera_url:1}});
      }
      if(body.confirm_new!==true||body.acknowledge_conflicts!==true||body.confirm_calibration!==true||body.confirm_baseline!==true)return reply(409,{detail:'explicit confirmation required'});
      if(options.portableHold)await options.portableHold();if(options.portableCommitError)return reply(500,{detail:"uncertain fixture"});
      if(options.portableRefuse&&options.portableRefuse())return reply(409,{detail:"conflicts changed"});
      const id='22222222-2222-4222-8222-222222222222',sourceId='55555555-5555-4555-8555-555555555555';
      const bytes=Buffer.from(body.reference_jpeg_base64,'base64'),digest=createHash('sha256').update(bytes).digest('hex');
      sourceRecords.set(sourceId,{id:sourceId,name:body.camera.name,url:body.camera.url,has_credentials:!!body.credentials,revision:0});
      references.set(id,bytes);
      const c={id,name:body.name,source_id:sourceId,source_revision:0,revision:1,geometry_revision:1,confirmed_geometry_revision:1,calibration_status:"confirmed",
        reference:{digest,width:4,height:3},orientation:body.orientation,digits:body.digits.map((r,i)=>({...r,id:"created-digit-"+i})),
        dials:body.dials.map((r,i)=>({...r,id:"created-dial-"+i})),operation:{...body.operation,baseline_confirmed:true,ha_included:false,enabled:false},resolution_ml:"100000"};
      configurations.set(id,c);syncMeter(c);return reply(201,c);
    }
    if(url.pathname==='/api/v1/recognition-engine'&&req.method==='GET'&&options.modelStatus){
      const available=phaseResult!=='unavailable';
      return reply(200,{phase:{available,model_id:available?'own-window-rollover-v2':null,diagnostic_only:true},stock:{available:true,diagnostic_only:true}});
    }
    if(url.pathname==='/api/v1/home-assistant'){
      if(req.method==='GET')return reply(200,{...haSettings});
      if(req.method==='PATCH'){
        const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));haCalls.push(body);
        if(haConflict){haConflict=false;haSettings={...haSettings,revision:haSettings.revision+1,url:'mqtt://192.168.10.77',enabled:false,status:'disabled'};return reply(409,{detail:'stale'});}
        if(body.expected_revision!==haSettings.revision)return reply(409,{detail:'stale'});
        haSettings={...haSettings,revision:haSettings.revision+1,enabled:body.enabled??haSettings.enabled,url:'url' in body?body.url:haSettings.url,has_credentials:'username' in body?body.username!==null:haSettings.has_credentials,status:body.enabled?'pending':haSettings.cleanup_pending?'cleanup_pending':'disabled'};
        return reply(200,{...haSettings});
      }
    }
    if (url.pathname === "/api/v1/sources" && req.method === "GET")return reply(200,{sources:[...sourceRecords.values()]});
    if (url.pathname === "/api/v1/sources" && req.method === "POST"){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      const record={id:"55555555-5555-4555-8555-555555555555",name:body.name,url:body.url,has_credentials:typeof body.username==="string",revision:0};sourceRecords.set(record.id,record);return reply(201,record);
    }
    if (url.pathname.endsWith("/capture")&&url.pathname.startsWith("/api/v1/sources/")&&req.method==="POST"){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      if(captureDelay){const wait=captureDelay;captureDelay=false;await new Promise(resolve=>setTimeout(resolve,wait));}
      if(captureError){const code=captureError;captureError=null;return reply(code==="camera_timeout"?504:502,{detail:"redacted",code});}
      res.writeHead(200,{"Content-Type":"image/jpeg","Content-Length":testJpeg.length});return res.end(testJpeg);
    }
    if (url.pathname.startsWith("/api/v1/sources/") && req.method === "PATCH"){
      const id=url.pathname.split('/').at(-1),previous=sourceRecords.get(id);if(!previous)return reply(404,{detail:"not found"});
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      const record={...previous,...(body.name!==undefined?{name:body.name}:{}),...(body.url!==undefined?{url:body.url}:{}),...("username" in body?{has_credentials:typeof body.username==="string"}:{}),revision:previous.revision+1};sourceRecords.set(id,record);return reply(200,record);
    }
    if (url.pathname.startsWith("/api/v1/sources/") && req.method === "GET"){const r=sourceRecords.get(url.pathname.split('/').at(-1));return r?reply(200,r):reply(404,{detail:"not found"});}
    if(req.method==="POST"&&(url.pathname==="/api/v1/proposals"||/^\/api\/v1\/meters\/[^/]+\/proposals$/.test(url.pathname))){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));
      const id=url.pathname==="/api/v1/proposals"?null:url.pathname.split("/")[4],config=id?configFor(id):null;
      const bytes=id?references.get(id):Buffer.from(body.reference_jpeg_base64,"base64"),digest=createHash("sha256").update(bytes).digest("hex");
      proposalCalls.push({path:url.pathname,body});
      if(config&&(body.expected_revision!==config.revision||body.reference_digest!==digest))return reply(409,{code:"configuration_conflict"});
      const mode=proposalMode,mismatch=proposalMismatch;proposalMismatch=false;if(proposalDelay){const wait=proposalDelay;proposalDelay=0;await new Promise(resolve=>setTimeout(resolve,wait));}
      if(proposalError){const status=proposalError;proposalError=0;return reply(status,{code:"proposal_busy"});}
      const regions=mode==="manual"?[]:[
        {kind:"digit",rect:{x:100000,y:150000,width:400000,height:400000},center:null,structure_score:8000,confirmed:false},
        {kind:"dial",rect:{x:550000,y:100000,width:450000,height:800000},center:{x:775000,y:500000},structure_score:7000,confirmed:false}
      ];
      return reply(200,{reference:{raw_digest:digest,upright_digest:digest,orientation:mismatch?{quarter_turns:(body.orientation.quarter_turns+1)%4,fine_millidegrees:body.orientation.fine_millidegrees}:body.orientation,revision:config?.revision??null,geometry_revision:config?.geometry_revision??null},
        regions,status:mode,reasons:mode==="manual"?["too_small"]:["layout_not_verified"]});
    }
    if(req.method==='POST'&&/^\/api\/v1\/meters\/[^/]+\/reading\/request-now$/.test(url.pathname)){
      const id=url.pathname.split('/')[4],config=configFor(id);const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));manualCalls.push(body);
      if(!config?.operation.enabled||body.expected_revision!==config.revision)return reply(409,{detail:'configuration_conflict'});
      const anchor=(manualReading||options.readingData)?.attempt?.observation_id??null;manualReading=options.manualReading??null;return reply(202,{meter_id:id,status:'scheduled',anchor_observation_id:anchor});
    }
    if(req.method==='GET'&&/^\/api\/v1\/meters\/[^/]+\/reading-series$/.test(url.pathname)){
      const id=url.pathname.split('/')[4];if(!meterRecords.has(id))return reply(404,{detail:'missing meter'});
      const value=chartData.has(id)?chartData.get(id):{meter_id:id,points:[]};if(options.chartDelay?.id===id)await new Promise(resolve=>setTimeout(resolve,options.chartDelay.ms));
      return reply(value===null?503:200,value);
    }
    if(req.method==='GET'&&/^\/api\/v1\/meters\/[^/]+\/(reading|history)$/.test(url.pathname)){
      const id=url.pathname.split('/')[4],record=meterRecords.get(id);if(!record)return reply(404,{detail:'missing meter'});
      const data=(manualReading||options.readingData)&&id===initial.id?(manualReading||options.readingData):options.resumeData&&id==='22222222-2222-4222-8222-222222222222'?options.resumeData:null;
      if(data&&options.readingDelay)await new Promise(resolve=>setTimeout(resolve,options.readingDelay));
      if(url.pathname.endsWith('/history'))return reply(200,{meter_id:id,readings:data?.accepted?[data.accepted]:[],attempts:options.historyAttempts??(data?.attempt?[data.attempt]:[])});
      return reply(200,{meter_id:id,last_accepted:data?.accepted??null,latest_attempt:data?.attempt??null,manual_baseline_m3:record.baseline_m3,manual_baseline_confirmed:!!(options.resumeData&&data===options.resumeData),manual_event_id:options.resumeData&&data===options.resumeData?12:null,resume_required:!!(resumePending&&data===options.resumeData),...(liveSchedule?{schedule:liveSchedule}:{})});
    }
    if(req.method==='GET'&&/^\/api\/v1\/meters\/[^/]+\/attempts\/[^/]+\/diagnostic\/(original|overlay)$/.test(url.pathname)){
      const [, , , ,id,,oid]=url.pathname.split('/');if(id!==initial.id||oid!==options.readingData?.attempt.observation_id)return reply(404,{detail:'missing diagnostic'});
      res.writeHead(200,{'Content-Type':'image/jpeg','Content-Length':testJpeg.length});return res.end(testJpeg);
    }
    if(url.pathname==="/api/v1/meters/setup"&&req.method==="POST"){
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));
      calls.push({method:req.method,body});
      if(failCreate){failCreate=false;return reply(422,{detail:"simulated rejection"});}
      if(body.source_revision!==(body.source_id?sourceRecords.get(body.source_id)?.revision:null))return reply(409,{code:"configuration_conflict",detail:"source changed"});
      const id="22222222-2222-4222-8222-222222222222",bytes=Buffer.from(body.reference_jpeg_base64,"base64"),digest=createHash("sha256").update(bytes).digest("hex");
      references.set(id,bytes);
      const c={id,name:body.name,source_id:body.source_id,source_revision:body.source_revision,revision:1,geometry_revision:1,confirmed_geometry_revision:1,calibration_status:"confirmed",
        reference:{digest,width:4,height:3},orientation:body.orientation,digits:body.digits,dials:body.dials,
        operation:{...body.operation,baseline_confirmed:body.confirm_baseline},resolution_ml:"1000000"};
      configurations.set(id,c);syncMeter(c);return reply(201,c);
    }
    if(/^\/api\/v1\/meters\/[^/]+\/configuration\/resume$/.test(url.pathname)&&req.method==='POST'){
      const id=url.pathname.split('/')[4],config=configFor(id);const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));resumeCalls.push(body);
      if(!resumePending||body.expected_revision!==config.revision||body.reference_digest!==config.reference.digest||body.manual_event_id!==12||body.previous_observation_id!==options.resumeData.accepted.observation_id||body.confirm_replacement!==true)return reply(409,{detail:'stale'});
      resumePending=false;return reply(200,{meter_id:id,last_accepted:options.resumeData.accepted,latest_attempt:null,manual_baseline_m3:config.operation.baseline_m3,manual_baseline_confirmed:true,manual_event_id:12,resume_required:false});
    }
    if(/^\/api\/v1\/meters\/[^/]+\/configuration\/test-recognition$/.test(url.pathname)&&req.method==='POST'){
      const config=configFor(url.pathname.split('/')[4]);const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));diagnosticCalls.push(body);
      if(!config?.reference||config.revision!==body.expected_revision||config.reference.digest!==body.reference_digest)return reply(409,{detail:'stale'});
      const phase=phaseResult==='unavailable'?{status:'unreadable',reason:'phase_engine_unavailable',raw_phase_tenth:null,phase_tenth:null,adjacent:null,group_mass:null,missing_mass:null}:phaseResult==='low'?{status:'uncertain',reason:'low_phase_mass',raw_phase_tenth:40,phase_tenth:null,adjacent:null,group_mass:.82,missing_mass:.17}:{status:'transition_candidate',reason:'observed_adjacent_transition',raw_phase_tenth:95,phase_tenth:95,adjacent:[9,0],group_mass:.95,missing_mass:.02};
      const evidence={...phase,candidate:null,experimental_candidate:phaseResult==="low"?4:null,experimental_adjacent:null,experimental_phase_tenth:phaseResult==="low"?40:null,masses:null};
      return reply(200,{...(options.modelStatus?{diagnostic_only:true,model_id:body.engine==='phase'&&phaseResult!=='unavailable'?'own-window-rollover-v2':null}:{}),engine:body.engine,meter_id:config.id,revision:config.revision,reference_digest:config.reference.digest,regions:config.digits.map(r=>({id:r.id,kind:'digit',status:body.engine==='phase'&&phaseResult==='unavailable'?'unreadable':'uncertain',candidate:null,crop_jpeg_base64:testJpeg.toString('base64'),...(body.engine==='phase'?{reason:phase.reason,raw_candidate:null,polarity:null,confidence:phase.group_mass,phase:evidence}:{reason:'image_quality',raw_candidate:9,confidence:.91,polarity:'dark_on_light',phase:null})}))});
    }
    if(/^\/api\/v1\/meters\/[^/]+\/configuration(?:\/confirm)?$/.test(url.pathname)){
      const id=url.pathname.split("/")[4],previous=configFor(id);
      if(!previous)return reply(404,{detail:"not found"});
      if(req.method==="GET")return reply(200,previous);
      const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      if(failPatch){failPatch=false;return reply(422,{detail:"simulated rejection"});}
      if(options.configPatchDelay)await new Promise(resolve=>setTimeout(resolve,options.configPatchDelay));
      if(body.expected_revision!==previous.revision)return reply(409,{detail:"stale revision"});
      const c=structuredClone(previous);c.revision++;
      if(req.method==="POST"){c.confirmed_geometry_revision=c.geometry_revision;c.calibration_status="confirmed";}
      else{
        const invalidate=()=>{c.geometry_revision++;c.confirmed_geometry_revision=null;c.calibration_status=c.reference&&c.digits.length?"needs_confirmation":"unconfigured";};
        if(body.step==="source"){if("source_id" in body&&body.source_revision!==(body.source_id?sourceRecords.get(body.source_id)?.revision:null))return reply(409,{code:"configuration_conflict",detail:"source changed"});c.name=body.name??c.name;if("source_id" in body){c.source_id=body.source_id;c.source_revision=body.source_revision;invalidate();}}
        if(body.step==="reference"){
          if(body.reference_jpeg_base64){const bytes=Buffer.from(body.reference_jpeg_base64,"base64");references.set(id,bytes);
            c.reference={digest:createHash("sha256").update(bytes).digest("hex"),width:4,height:3};c.digits=[];c.dials=[];c.operation.baseline_confirmed=false;c.operation.baseline_confirmation_error="baseline_geometry_incomplete";}
          c.orientation=body.orientation;invalidate();
        }
        if(body.step==="digits"||body.step==="dials"){c[body.step]=body[body.step];invalidate();}
        if(body.step==="operation"){const same=c.operation.baseline_m3===body.operation.baseline_m3;c.operation={...body.operation,baseline_confirmed:body.confirm_baseline||(same&&c.operation.baseline_confirmed)};}
      }
      configurations.set(id,c);syncMeter(c);
      if(uncertainPatch){uncertainPatch=false;return reply(503,{detail:"simulated uncertain result"});}
      return reply(200,c);
    }
    if(url.pathname.startsWith("/api/v1/meters/")&&url.pathname.endsWith("/reference")){
      const id=url.pathname.split('/')[4];
      if(req.method==="GET"){const data=references.get(id);if(referenceReadbackError&&data){const status=referenceReadbackError;referenceReadbackError=null;return reply(status,{detail:"simulated readback failure"});}if(!data)return reply(404,{detail:"no reference"});res.writeHead(200,{"Content-Type":"image/jpeg","X-WMR-Image-Width":"4","X-WMR-Image-Height":"3","ETag":referenceTag(data)});return res.end(data);}
      if(req.method==="POST"){const chunks=[];for await(const chunk of req)chunks.push(chunk);const data=Buffer.concat(chunks);calls.push({method:req.method,contentType:req.headers['content-type'],uploadHeader:req.headers['x-wmr-upload'],bytes:data.length});if(!data.equals(testJpeg))return reply(422,{code:"image_invalid",detail:"invalid"});references.set(id,data);res.writeHead(204,{"ETag":referenceTag(data)});return res.end();}
    }
    if(/^\/api\/v1\/meters\/[^/]+\/acquisition$/.test(url.pathname)&&req.method==='PATCH'){
      const id=url.pathname.split('/')[4],c=configFor(id);const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));calls.push({method:req.method,body});if(!c||body.expected_revision!==c.revision)return reply(409,{detail:'stale'});
      c.operation.enabled=body.enabled;c.revision++;syncMeter(c);return reply(200,c);
    }
    if(/^\/api\/v1\/meters\/[^/]+$/.test(url.pathname)&&req.method==='DELETE'){
      const id=url.pathname.split('/')[4],c=configFor(id);const chunks=[];for await(const chunk of req)chunks.push(chunk);const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));calls.push({method:req.method,body});if(!c||haSettings.enabled||haSettings.cleanup_pending||body.expected_revision!==c.revision||body.confirm_delete!==true)return reply(409,{detail:'configuration_conflict'});
      meterRecords.delete(id);configurations.delete(id);res.writeHead(204);return res.end();
    }
    if (url.pathname === "/api/v1/meters" && req.method === "GET") {if(failList){failList=false;return reply(503,{detail:"temporary failure"});}return reply(200,{meters:[...meterRecords.values()]});}
    if (url.pathname === "/api/v1/meters" && req.method === "POST") {
      const chunks=[];for await(const chunk of req)chunks.push(chunk);
      const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      if(failCreate){failCreate=false;return reply(422,{detail:"simulated rejection"});}
      const record={id:"22222222-2222-4222-8222-222222222222",mode:"demo",source_id:null,...body};meterRecords.set(record.id,record);return reply(201,record);
    }
    if (url.pathname.startsWith("/api/v1/meters/") && req.method === "PATCH") {
      const id=decodeURIComponent(url.pathname.slice("/api/v1/meters/".length));
      const chunks=[]; for await(const chunk of req)chunks.push(chunk);
      const body=JSON.parse(Buffer.concat(chunks).toString("utf8"));calls.push({method:req.method,body});
      if(failPatch){failPatch=false;return reply(422,{detail:"simulated rejection"});}
      const previous=meterRecords.get(id);if(!previous)return reply(404,{detail:"not found"});
      const updated={...previous,...body};meterRecords.set(id,updated);if(uncertainPatch){uncertainPatch=false;return reply(503,{detail:"simulated uncertain result"});}return reply(200,updated);
    }
    if(req.method==="GET"&&/^\/api\/v1\/meters\/[^/]+\/learning\/status$/.test(url.pathname)){const id=url.pathname.split("/")[4];return meterRecords.has(id)?reply(200,{meter_id:id,enabled:false,revision:0,pending_count:0,usage:{meter_count:0,max_meter_count:200,total_image_bytes:0,max_total_image_bytes:67108864,full:false}}):reply(404,{error:"not_found"});}
    if (url.pathname.startsWith("/api/v1/meters/") && req.method === "GET") {
      const id=decodeURIComponent(url.pathname.slice("/api/v1/meters/".length));
      if(options.detailDelay?.id===id)await new Promise(resolve=>setTimeout(resolve,options.detailDelay.ms));
      const meter=meterRecords.get(id);
      if(mismatchDetail&&meter){mismatchDetail=false;return reply(200,{...meter,id:"33333333-3333-4333-8333-333333333333"});}
      return meter?reply(200,meter):reply(404,{error:"not_found"});
    }
    const assets={"/":"index.html","/index.html":"index.html","/app.js":"app.js","/calibration-geometry.mjs":"calibration-geometry.mjs","/recognition-diagnostic.mjs":"recognition-diagnostic.mjs","/reading-history.mjs":"reading-history.mjs","/reading-chart.mjs":"reading-chart.mjs","/ui-icons.mjs":"ui-icons.mjs","/learning.mjs":"learning.mjs","/styles.css":"styles.css"};
    const asset=assets[url.pathname];
    if(asset){try {const data=await fs.readFile(path.join(web,asset));res.writeHead(200,{"Content-Type":/\.m?js$/.test(asset)?"text/javascript":asset.endsWith(".css")?"text/css":"text/html"});return res.end(data);}catch{return reply(404,{error:"asset_not_found"});}}
    reply(404,{error:"not_found"});
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  return {server,origin:"http://127.0.0.1:"+server.address().port,prefix,requests,escaped,meterRecords,calls,proposalCalls,diagnosticCalls,resumeCalls,haCalls,manualCalls,setSchedule:value=>{liveSchedule=value;},setChartData:(id,value)=>{chartData.set(id,value);},setHaConflict:()=>{haConflict=true;},setPhaseResult:mode=>{phaseResult=mode;},changeMeterName:name=>{const c=configFor(initial.id);c.name=name;c.revision++;syncMeter(c);},setProposalMode:mode=>{proposalMode=mode},setProposalDelay:ms=>{proposalDelay=ms},setProposalError:status=>{proposalError=status},setProposalMismatch:()=>{proposalMismatch=true},changeSource:()=>{const source=sourceRecords.get("44444444-4444-4444-8444-444444444444");source.revision++;source.url="http://192.168.10.77/snapshot.jpg";},setCaptureError:code=>{captureError=code},setCaptureDelay:(ms=300)=>{captureDelay=ms},setReferenceReadbackError:status=>{referenceReadbackError=status},setFailPatch:()=>{failPatch=true},setUncertainPatch:()=>{uncertainPatch=true},setFailCreate:()=>{failCreate=true},close:()=>new Promise(resolve=>server.close(resolve))};
}
async function withPage(width,language,run,fixtureOptions={}){
  const f=await fixture(fixtureOptions);
  const options={headless:true};
  if(process.env.PLAYWRIGHT_EXECUTABLE)options.executablePath=process.env.PLAYWRIGHT_EXECUTABLE;
  const browser=await chromium.launch(options);
  try{
    const page=await browser.newPage({viewport:{width,height:900},locale:language,colorScheme:fixtureOptions.colorScheme??"light",timezoneId:fixtureOptions.timezoneId,hasTouch:fixtureOptions.hasTouch??false});
    if(fixtureOptions.clock)await page.clock.install();
    page.setDefaultTimeout(5000); const errors=[],external=[];
    page.on("pageerror",error=>errors.push(String(error)));
    await page.route("**/*",route=>{if(route.request().url().startsWith(f.origin+"/"))return route.continue();/* Windows antivirus may inject this URL into an HTTP document. Abort it too; only omit the known host from application-initiated URL assertions. */ if(!(process.platform==="win32"&&process.env.PLAYWRIGHT_ALLOW_WINDOWS_AV_INJECTION==="1"&&new URL(route.request().url()).hostname==="me.kis.v2.scr.kaspersky-labs.com"))external.push(route.request().url());return route.abort();});
    await page.goto(f.origin+f.prefix+"/"+(fixtureOptions.indexPath?"index.html":"")+(fixtureOptions.hash??""));
    await run({page,...f});
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    assert.deepEqual(f.escaped,[],"requests must not escape the ingress mount");
    assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width+1,"unexpected horizontal overflow");
  }finally{await browser.close();await f.close();}
}
test("shows the installed SemVer at the bottom of desktop and mobile navigation",async()=>{
  const source=await fs.readFile(path.join(web,"app.js"),"utf8");
  const version=source.match(/^const APP_VERSION = '([^']+)';$/m)[1];
  assert.match(version,/^\d+\.\d+\.\d+$/);
  for(const [width,locale,label] of [[1200,"de-DE","Anwendungsversion "],[320,"en-US","Application version "]]){
    await withPage(width,locale,async({page})=>{
      const rail=page.locator(".rail"),badge=rail.locator(".rail-version");
      await badge.waitFor({state:"visible"});
      assert.equal(await badge.textContent(),"v"+version);
      assert.equal(await badge.getAttribute("aria-label"),label+version);
      if(width>620){const a=await rail.boundingBox(),b=await badge.boundingBox(); assert(a.y+a.height-b.y-b.height<40,"version must sit at bottom of sidebar");}
      assert.equal(await badge.count(),1);
    });
  }
});

test("loads persisted demo meter and shows exact baseline without inventing a reading",async()=>{
  await withPage(1200,"de-DE",async({page})=>{
    await page.getByRole("heading",{name:"Hauptwasserzähler",exact:true}).waitFor();
    await page.getByText("Noch keine bestätigte Messung",{exact:true}).waitFor();
    assert.equal(await page.getByText("124,683 m³",{exact:true}).count(),0);
    await page.getByRole("tab",{name:"Verlauf",exact:true}).click();
    await page.getByText("Keine Messungen vorhanden.",{exact:true}).waitFor();
  });
});


test("edits source name and demo baseline independently, preserves exact value and keeps a failed draft",async()=>{
  await withPage(320,"de-DE",async({page,calls,setFailPatch})=>{
    await page.getByRole("tab",{name:"Konfiguration"}).click();
    await page.getByRole("button",{name:"1 Bildquelle",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});await page.getByLabel("Zählername").fill("Test Wasser");
    await page.getByRole("button",{name:"Zuordnung speichern",exact:true}).click();
    await page.getByText("Kamerazuordnung gespeichert.",{exact:true}).waitFor();
    assert.deepEqual(calls[0].body,{expected_revision:0,step:"source",name:"Test Wasser"});
    await page.getByRole("button",{name:"5 Betrieb",exact:true}).click();
    await page.locator('#baseline-editor-summary').click();
    const baseline=page.getByLabel("Manueller Ausgangswert (m³)");
    await baseline.fill("9223372036854,775808");
    const saveButton=page.getByRole("button",{name:"Speichern",exact:true});
    await saveButton.scrollIntoViewIfNeeded();const originalPosition=await saveButton.boundingBox();
    await saveButton.click();
    await page.getByText("Gib einen gültigen nichtnegativen Dezimalwert mit höchstens sechs Nachkommastellen ein.",{exact:true}).waitFor();
    assert.equal(calls.length,1);
    assert.deepEqual(await saveButton.boundingBox(),originalPosition,"validation must not move form controls");
    await baseline.fill("9223372036854,775807");
    setFailPatch();await saveButton.click();
    await page.getByText("Ungültige Kalibrierung. Prüfe Bereiche, Reihenfolge und Werte.",{exact:true}).waitFor();
    assert.equal(await baseline.inputValue(),"9223372036854,775807");
    await saveButton.click();await page.getByText("Änderungen gespeichert.",{exact:true}).waitFor();
    assert.deepEqual(calls[1].body,calls[2].body);
    assert.equal(calls[2].body.operation.baseline_m3,"9223372036854.775807");
    assert.equal(calls[2].body.confirm_baseline,false);
    assert.equal(await page.getByRole("button",{name:"5 Betrieb",exact:true}).getAttribute("aria-current"),"step");
    await page.reload();await page.getByRole("heading",{name:"Test Wasser",exact:true}).waitFor();
    assert.equal(await page.getByRole("button",{name:"5 Betrieb",exact:true}).getAttribute("aria-current"),"step");
    await page.getByRole("tab",{name:"Übersicht"}).click();
    await page.getByText("Noch keine bestätigte Messung",{exact:true}).waitFor();
    assert.equal(await page.getByText("9223372036854,775807 m³",{exact:true}).count(),0);
    await page.getByRole("tab",{name:"Konfiguration"}).click();
    assert.equal(await page.getByLabel("Manueller Ausgangswert (m³)",{exact:true}).inputValue(),"9223372036854,775807");
  });
});

test("new demo meter is created only after all required wizard steps, with no HTML injection",async()=>{
  await withPage(320,"en-US",async({page,calls,setFailCreate})=>{
    const malicious="<img src=x onerror=alert(1)>";
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByText("Enter a meter name of 1–100 characters.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByLabel("Meter name").fill(malicious);
    await page.getByRole("button",{name:"Cancel",exact:true}).click();
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel("Meter name").fill(malicious);
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Back",exact:true}).click();
    assert.equal(await page.getByLabel("Meter name").inputValue(),malicious);
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel("Manual baseline (m³)").fill("0.000001");
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    assert.equal(calls.length,0);
    setFailCreate();await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByText("Creation failed. Your setup is retained.",{exact:true}).waitFor();
    assert.equal(await page.getByLabel("Manual baseline (m³)").inputValue(),"0.000001");
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByRole("heading",{name:malicious,exact:true}).waitFor();
    assert.equal(await page.locator("img").count(),0);
    assert.deepEqual(calls[0].body,calls[1].body);
    assert.equal(calls[1].body.name,malicious);
    await page.reload();await page.getByLabel("Select water meter").selectOption("22222222-2222-4222-8222-222222222222");
    await page.getByRole("heading",{name:malicious,exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(await page.getByText("0.000001 m³",{exact:true}).count(),0);
    await page.getByRole("tab",{name:"Configuration"}).click();
    assert.equal(await page.getByLabel("Manual baseline (m³)",{exact:true}).inputValue(),"0.000001");
  });
});
async function completeWizardGeometry(page){
  await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
  await page.getByRole("img",{name:"Reference image"}).waitFor();
  await page.getByRole("button",{name:"Continue",exact:true}).click();
  await page.getByRole("button",{name:"Add digit",exact:true}).click();
  await page.getByLabel("Decimal exponent").fill("-6");
  await page.getByRole("button",{name:"Continue",exact:true}).click();
  await page.getByRole("button",{name:"Continue",exact:true}).click();
}

test("recovers list and mismatched detail responses, with accessible preferences and no integration calls",async()=>{
  await withPage(400,"fr-FR",async({page,calls})=>{
    await page.getByRole("heading",{name:"Unable to load meters"}).waitFor();
    await page.getByRole("button",{name:"Retry",exact:true}).click();
    await page.getByRole("heading",{name:"Unable to load meters"}).waitFor();
    await page.getByRole("button",{name:"Retry",exact:true}).click();
    await page.getByRole("heading",{name:"Hauptwasserzähler",exact:true}).waitFor();
    await page.getByLabel("Language").selectOption("de");
    await page.getByRole("tab",{name:"Übersicht"}).waitFor();
    await page.getByRole("button",{name:"Design wechseln"}).click();
    assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
    await page.reload();
    await page.getByRole("tab",{name:"Übersicht"}).waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
    await page.getByRole("button",{name:"Home Assistant Integration"}).click();
    await page.getByText("Deaktiviert",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByLabel("Wasserzähler auswählen").selectOption(initial.id);
    await page.getByRole("heading",{name:"Hauptwasserzähler",exact:true}).waitFor();
  },{failList:true,mismatchDetail:true});
});


test("empty installation requires a reference and explicit baseline before adding a meter, never invents a reading",async()=>{
  await withPage(1200,"en-US",async({page,calls})=>{
    await page.getByRole("heading",{name:"No meters",exact:true}).waitFor();
    await page.getByRole("button",{name:"Create meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});await page.getByLabel("Meter name").fill("Calibrated");
    await page.getByRole("button",{name:"Continue",exact:true}).click();await page.getByLabel("Upload JPEG reference").waitFor();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByText("Choose a valid reference image.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await completeWizardGeometry(page);
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByText("Review all regions and explicitly confirm geometry.",{exact:true}).waitFor();
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByText("Enter an exact baseline and explicitly confirm it.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByLabel("Manual baseline (m³)").fill("0");
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByRole("heading",{name:"Calibrated",exact:true}).waitFor();
    assert.equal(calls.length,1);assert.equal(calls[0].body.operation.baseline_m3,"0");
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Overview"}).focus();await page.keyboard.press("ArrowRight");
    assert.equal(await page.getByRole("tab",{name:"Configuration"}).getAttribute("aria-selected"),"true");
    assert.equal(await page.getByLabel("Manual baseline (m³)").inputValue(),"0");
    await page.getByRole("tab",{name:"History"}).click();
    await page.getByText("No readings available.",{exact:true}).waitFor();
  },{empty:true});
});

test("uncertain save requires reloading and checking the stored state before another save",async()=>{
  await withPage(320,"en-US",async({page,calls,setUncertainPatch})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    // Wait for both the configuration and camera list before editing the rendered input.
    await page.locator("#camera-source:not([disabled])").waitFor();
    await page.getByLabel("Meter name").fill("Possibly saved");
    assert.equal(await page.getByLabel("Meter name").inputValue(),"Possibly saved");
    setUncertainPatch();await page.getByRole("button",{name:"Save assignment",exact:true}).click();
    await page.getByText("Save could not be confirmed. Check the stored configuration before retrying.",{exact:true}).waitFor();
    assert.equal(await page.getByRole("button",{name:"Save assignment",exact:true}).isDisabled(),true);
    await page.getByRole("tab",{name:"Overview"}).click();await page.getByRole("tab",{name:"Configuration"}).click();
    assert.equal(await page.getByRole("button",{name:"Save assignment",exact:true}).isDisabled(),true);
    assert.deepEqual(calls,[{method:"PATCH",body:{expected_revision:0,step:"source",name:"Possibly saved"}}]);
    await page.getByRole("button",{name:"Reload and review"}).click();
    await page.getByRole("heading",{name:"Possibly saved",exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});assert.equal(await page.getByRole("button",{name:"Save assignment",exact:true}).isDisabled(),false);
  });
});

test("camera sources are shared records, credentials are write-only, and meter assignment is explicit",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    const picker=page.getByLabel("Camera source",{exact:true});
    await picker.selectOption("44444444-4444-4444-8444-444444444444");
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"Save assignment"}).click();
    await page.getByText("Camera assignment saved.",{exact:true}).waitFor();
    assert.deepEqual(calls[0],{method:"PATCH",body:{expected_revision:0,step:"source",source_id:"44444444-4444-4444-8444-444444444444",source_revision:0}});
    await page.getByRole("button",{name:"New camera source"}).click();
    await page.getByLabel("Camera name").fill("Garden camera");
    await page.getByLabel("Snapshot URL").fill("http://192.168.10.8/snapshot.jpg");
    await page.getByLabel("Credentials",{exact:true}).selectOption("replace");
    await page.getByLabel("Camera username").fill("demo-user");
    await page.getByLabel("Camera password").fill("demo-password");
    await page.getByRole("button",{name:"Save camera source"}).click();
    await page.getByRole("button",{name:"Save camera source"}).waitFor({state:"hidden"});
    await page.getByText("Camera source saved.",{exact:true}).waitFor();
    assert.deepEqual(calls[1].body,{name:"Garden camera",url:"http://192.168.10.8/snapshot.jpg",username:"demo-user",password:"demo-password"});
    assert.equal(await page.locator("input[type=password]").count(),0);
    await picker.selectOption("55555555-5555-4555-8555-555555555555");
    assert.equal(calls.length,2);
    await page.getByRole("button",{name:"Edit camera source"}).click();
    assert.equal(await page.getByLabel("Credentials",{exact:true}).inputValue(),"keep");
    assert.equal(await page.locator("input[type=password]").count(),0);
    await page.getByLabel("Camera name").fill("Garden renamed");
    await page.getByRole("button",{name:"Save camera source"}).click();
    await page.getByRole("button",{name:"Save camera source"}).waitFor({state:"hidden"});
    await page.getByText("Camera source saved.",{exact:true}).waitFor();
    assert.deepEqual(calls[2].body,{name:"Garden renamed"});await page.getByRole("button",{name:"Review selected camera",exact:true}).click();
    await page.getByRole("button",{name:"Save assignment"}).click();
    await page.getByText("Camera assignment saved.",{exact:true}).waitFor();
    assert.deepEqual(calls[3].body,{expected_revision:1,step:"source",source_id:"55555555-5555-4555-8555-555555555555",source_revision:1});
    await page.reload();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    assert.equal(await picker.inputValue(),"55555555-5555-4555-8555-555555555555");
  });
});


test("explicit camera test shows a locally returned JPEG and actionable failure without a fabricated reading",async()=>{
  await withPage(1200,"en-US",async({page,calls,setCaptureError})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByLabel("Camera source",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"Test camera",exact:true}).click();
    const image=page.getByRole("img",{name:"Camera test image"});
    await image.waitFor();
    assert.equal(await image.evaluate(img=>img.naturalWidth),4);
    assert.equal(await image.evaluate(img=>img.naturalHeight),3);
    assert.match(await image.getAttribute("src"),/^data:image\/jpeg;base64,/);
    assert.deepEqual(calls[0],{method:"POST",body:{}});
    setCaptureError("camera_auth");
    await page.getByRole("button",{name:"Test camera",exact:true}).click();
    await page.getByText("Camera authentication failed. Check the stored credentials.",{exact:true}).waitFor();
    assert.equal(await image.count(),0);
    setCaptureError("camera_timeout");
    await page.getByRole("button",{name:"Test camera",exact:true}).click();
    await page.getByText("The camera did not respond in time. Check the connection and try again.",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Overview"}).click();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(calls.length,3);
  });
});


test("demo reference upload is explicit, isolated and reloadable as local JPEG",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByText("No reference image stored.",{exact:true}).waitFor();
    const file=page.getByLabel("Upload JPEG reference");
    await file.setInputFiles({name:"not-jpeg.png",mimeType:"image/png",buffer:Buffer.from("not jpeg")});
    await page.getByText("Select a JPEG image.",{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await file.setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"Store reference",exact:true}).click();
    const image=page.getByRole("img",{name:"Reference image"});
    await image.waitFor();
    assert.equal(await image.getAttribute("viewBox"),"0 0 4 3");
    await page.getByText("Reference image stored.",{exact:true}).waitFor();assert.deepEqual(calls[0],{method:"PATCH",body:{expected_revision:0,step:"reference",orientation:{quarter_turns:0,fine_millidegrees:0},reference_jpeg_base64:testJpeg.toString("base64")}});
    await page.reload();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await image.waitFor();
    assert.equal(await image.getAttribute("viewBox"),"0 0 4 3");
    await page.getByRole("tab",{name:"Overview"}).click();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    assert.equal(calls.length,1);
  });
});


test("camera URLs reject unsafe forms and changing a credentialed authority requires an explicit choice",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByRole("button",{name:"New camera source"}).click();
    await page.getByLabel("Camera name").fill("Private camera");
    for(const url of ["https://example.com/image.jpg","http://127.0.0.1/snapshot","http://user:secret@192.168.10.8/snapshot","http://192.168.10.8/image?token=secret","ftp://192.168.10.8/image"]){
      await page.getByLabel("Snapshot URL").fill(url);
      await page.getByRole("button",{name:"Save camera source"}).click();
      await page.getByText("Use a local HTTP(S) snapshot URL without credentials, query or fragment.",{exact:true}).waitFor();
      assert.equal(calls.length,0);
    }
    await page.getByLabel("Snapshot URL").fill("http://192.168.10.8:80");
    await page.getByLabel("Credentials",{exact:true}).selectOption("replace");
    await page.getByLabel("Camera username").fill("camera-user");
    await page.getByLabel("Camera password").fill("camera-secret");
    await page.getByRole("button",{name:"Save camera source"}).click();
    await page.getByRole("button",{name:"Save camera source"}).waitFor({state:"hidden"});
    assert.equal(calls[0].body.url,"http://192.168.10.8/");
    await page.getByLabel("Camera source",{exact:true}).selectOption("55555555-5555-4555-8555-555555555555");
    await page.getByRole("button",{name:"Edit camera source"}).click();
    await page.getByLabel("Snapshot URL").fill("http://192.168.10.9/");
    await page.getByRole("button",{name:"Save camera source"}).click();
    await page.getByText("Changing the camera address requires replacing or removing the stored credentials.",{exact:true}).waitFor();
    assert.equal(calls.length,1);
    await page.getByLabel("Credentials",{exact:true}).selectOption("clear");
    await page.getByRole("button",{name:"Save camera source"}).click();
    await page.getByRole("button",{name:"Save camera source"}).waitFor({state:"hidden"});
    assert.deepEqual(calls[1].body,{url:"http://192.168.10.9/",username:null,password:null});
  });
});


test("an in-flight camera test on one meter never blocks or paints another meter",async()=>{
  await withPage(1200,"en-US",async({page,calls,setCaptureDelay})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByLabel("Camera source",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    setCaptureDelay();
    await page.getByRole("button",{name:"Test camera",exact:true}).click();
    await page.getByText("Loading snapshot…",{exact:true}).waitFor();
    await page.locator(".meter-nav").filter({hasText:"Second meter"}).click();
    await page.getByRole("heading",{name:"Second meter",exact:true}).waitFor();
    await page.getByText("No confirmed reading yet",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.waitForTimeout(500);
    assert.equal(await page.getByRole("img",{name:"Camera test image"}).count(),0);
    assert.equal(await page.getByRole("heading",{name:"Second meter",exact:true}).count(),1);
    assert.equal(calls.length,1);
  },{second:true});
});

test("accepted reference save without matching readable bytes never displays verified success",async()=>{
  await withPage(320,"en-US",async({page,calls,setReferenceReadbackError})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByText("No reference image stored.",{exact:true}).waitFor();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    setReferenceReadbackError(404);
    await page.getByRole("button",{name:"Store reference",exact:true}).click();
    await page.getByText("Reference could not be verified. Reload it.",{exact:true}).first().waitFor();
    assert.equal(await page.getByText("Reference image stored.",{exact:true}).count(),0);
    assert.equal(await page.getByRole("img",{name:"Reference image"}).count(),0);
    assert.equal(calls.length,1);
    await page.getByRole("button",{name:"Reload and review"}).click();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByRole("img",{name:"Reference image"}).waitFor();
    assert.equal(calls.length,1);
  });
});

test("German camera diagnostics remain localized and do not invent a reading",async()=>{
  await withPage(320,"de-DE",async({page,calls,setCaptureError})=>{
    await page.getByRole("tab",{name:"Konfiguration"}).click();
    await page.getByRole("button",{name:"1 Bildquelle",exact:true}).click();
    await page.getByLabel("Kameraquelle",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    setCaptureError("camera_auth");
    await page.getByRole("button",{name:"Kamera testen",exact:true}).click();
    await page.getByText("Kamera-Anmeldung fehlgeschlagen. Prüfe die gespeicherten Anmeldedaten.",{exact:true}).waitFor();
    await page.getByRole("tab",{name:"Übersicht"}).click();
    await page.getByText("Noch keine bestätigte Messung",{exact:true}).waitFor();
    assert.equal(calls.length,1);
  });
});

test("guided calibration requires a reviewed reference, exact regions and explicit baseline before setup",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).waitFor();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel("Meter name").fill("Synthetic calibrated meter");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByLabel("Rotate 90 degrees clockwise").click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Add digit",exact:true}).click();
    await page.getByLabel("Decimal exponent").fill("-6");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Manual baseline (m³)").fill("0.000001");
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    assert.equal(calls.length,0);
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByRole("heading",{name:"Synthetic calibrated meter",exact:true}).waitFor();
    assert.equal(calls.length,1);
    assert.equal(calls[0].body.orientation.quarter_turns,1);
    assert.equal(calls[0].body.reference_jpeg_base64,testJpeg.toString("base64"));
    assert.equal(calls[0].body.confirm_calibration,true);
    assert.equal(calls[0].body.confirm_baseline,true);
    assert.equal(calls[0].body.digits.length,1);
    assert.equal(calls[0].body.operation.baseline_m3,"0.000001");
    assert.equal(calls[0].body.operation.frames_per_attempt,2);
    assert.equal(calls[0].body.operation.retry_count,1);
  });
});

test("pointer-dragged roller stays a local draft until explicit independent save",async()=>{
  await withPage(1200,"en-US",async({page,calls})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByRole("button",{name:"Store reference",exact:true}).click();
    await page.getByText("Reference image stored.",{exact:true}).waitFor();
    await page.getByRole("button",{name:"3 Roller digits",exact:true}).click();
    await page.getByRole("button",{name:"Add digit",exact:true}).click();
    await page.getByLabel("Decimal exponent").fill("-6");
    const box=page.locator("svg .roi-box");const before=await box.boundingBox();
    const oldX=Number(await page.getByLabel("X (%)",{exact:true}).inputValue());
    await page.mouse.move(before.x+before.width/2,before.y+before.height/2);
    await page.mouse.down();await page.mouse.move(before.x+before.width/2+30,before.y+before.height/2+10,{steps:5});await page.mouse.up();
    const newX=Number(await page.getByLabel("X (%)",{exact:true}).inputValue());
    assert(newX>oldX,"drag must move the selected roller");
    assert.equal(calls.length,1,"drag must not save");
    await page.getByRole("button",{name:"Save",exact:true}).click();
    await page.getByText("Changes saved.",{exact:true}).waitFor();
    assert.equal(calls.length,2);
    assert.equal(calls[1].body.step,"digits");
    assert.equal(calls[1].body.digits[0].rect.x,Math.round(newX*10000));
    assert.equal(await page.getByRole("button",{name:"3 Roller digits",exact:true}).getAttribute("aria-current"),"step");
    await page.getByRole("button",{name:"5 Operation",exact:true}).click();
    await page.getByRole("button",{name:"Confirm geometry",exact:true}).click();
    await page.getByText("Geometry confirmed.",{exact:true}).first().waitFor();
    assert.equal(calls.length,3);
  });
});

test("wizard rejects a changed selected camera revision, retains drafts and requires explicit source review before a new setup",async()=>{
  await withPage(320,"en-US",async({page,calls,changeSource,meterRecords})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Revision guarded meter");
    await page.getByLabel("Camera source",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel("Manual baseline (m³)").fill("0.000001");
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    changeSource();
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByText("The selected camera changed. Review it again before continuing.",{exact:true}).first().waitFor();
    assert.equal(calls.length,1);assert.equal(calls[0].body.source_revision,0);
    assert.equal(meterRecords.size,1);
    assert.equal(await page.getByLabel("Meter name").inputValue(),"Revision guarded meter");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.getByRole("button",{name:"1 Image source",exact:true}).getAttribute("aria-current"),"step");
    await page.getByRole("button",{name:"Review selected camera",exact:true}).click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("img",{name:"Reference image"}).waitFor();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.getByLabel("Decimal exponent").inputValue(),"-6");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.getByLabel("Manual baseline (m³)").inputValue(),"0.000001");
    assert.equal(await page.getByLabel("Confirm geometry",{exact:true}).isChecked(),false);
    assert.equal(await page.getByLabel("Confirm baseline",{exact:true}).isChecked(),false);
    assert.equal(calls.length,1);
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByRole("heading",{name:"Revision guarded meter",exact:true}).waitFor();
    assert.equal(calls.length,2);assert.equal(calls[1].body.source_revision,1);
    assert.equal(calls[1].body.reference_jpeg_base64,calls[0].body.reference_jpeg_base64);
  });
});
test("dirty regions prevent reference changes and both drafts can be explicitly discarded without reload",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByRole("button",{name:"Store reference",exact:true}).click();
    await page.getByText("Reference image stored.",{exact:true}).waitFor();
    await page.getByRole("button",{name:"3 Roller digits",exact:true}).click();
    await page.getByRole("button",{name:"Add digit",exact:true}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByText("Save or discard unsaved digit or dial regions first.",{exact:true}).waitFor();
    assert.equal(await page.getByLabel("Rotate 90 degrees clockwise").isDisabled(),true);
    assert.equal(await page.getByLabel("Upload JPEG reference").isDisabled(),true);
    assert.equal(calls.length,1);
    await page.getByRole("button",{name:"3 Roller digits",exact:true}).click();
    assert.equal(await page.getByRole("button",{name:"Digit 1",exact:true}).count(),1);
    await page.getByRole("button",{name:"Discard changes",exact:true}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByLabel("Rotate 90 degrees clockwise").click();
    assert.equal(await page.getByRole("img",{name:"Reference image"}).getAttribute("viewBox"),"0 0 3 4");
    await page.getByRole("button",{name:"Discard reference changes",exact:true}).click();
    assert.equal(await page.getByRole("img",{name:"Reference image"}).getAttribute("viewBox"),"0 0 4 3");
    await page.getByLabel("Fine angle (°)").fill("46");
    await page.getByLabel("Fine angle (°)").fill("0");
    assert.equal(await page.getByLabel("Fine angle (°)").getAttribute("aria-invalid"),"false");
    assert.equal(await page.getByRole("button",{name:"Save rotation",exact:true}).isDisabled(),true);
    assert.equal(calls.length,1);
  });
});

test("reselecting byte-identical wizard reference preserves rotated geometry and original bytes",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Unchanged image");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByLabel("Rotate 90 degrees clockwise").click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Add digit",exact:true}).click();
    const before=await page.getByLabel("Width (%)",{exact:true}).inputValue();
    await page.getByRole("button",{name:"Back",exact:true}).click();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"same.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByRole("img",{name:"Reference image"}).waitFor();
    assert.equal(await page.getByRole("img",{name:"Reference image"}).getAttribute("viewBox"),"0 0 3 4");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.getByLabel("Width (%)",{exact:true}).inputValue(),before);
    assert.equal(calls.length,0);
  });
});

test("replacing a reference keeps the historical manual value but visibly invalidates its current confirmation",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Calibration boundary");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel("Manual baseline (m³)").fill("0.000001");
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByRole("heading",{name:"Calibration boundary",exact:true}).waitFor();
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByText("Stored baseline confirmed.",{exact:true}).waitFor();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    const jpeg=await page.evaluate(()=>{const c=document.createElement("canvas");c.width=4;c.height=3;const ctx=c.getContext("2d");ctx.fillStyle="#854270";ctx.fillRect(0,0,4,3);return c.toDataURL("image/jpeg").split(",")[1];});
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"replacement.jpg",mimeType:"image/jpeg",buffer:Buffer.from(jpeg,"base64")});
    await page.getByRole("button",{name:"Store reference",exact:true}).click();
    await page.getByText("Reference image stored.",{exact:true}).waitFor();
    await page.getByRole("button",{name:"5 Operation",exact:true}).click();
    assert.equal(await page.getByLabel("Manual baseline (m³)").inputValue(),"0.000001");
    await page.getByText("Manual baseline stored, not confirmed for the current calibration.",{exact:true}).waitFor();
    await page.locator('#baseline-editor-summary').click();
    assert.equal(await page.locator('#review-baseline').isDisabled(),true);
    assert.equal(await page.getByText("Stored baseline confirmed.",{exact:true}).count(),0);
    assert.equal(calls.length,2);
  });
});


test("remote meter rename is never overwritten by a stale camera assignment draft",async()=>{
  await withPage(320,"en-US",async({page,calls,changeMeterName,meterRecords})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByLabel("Camera source",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    changeMeterName("Externally renamed");
    await page.getByRole("button",{name:"Save assignment",exact:true}).click();
    await page.getByRole("button",{name:"Review selected camera",exact:true}).click();
    await page.getByRole("heading",{name:"Externally renamed",exact:true}).waitFor();assert.equal(await page.getByLabel("Meter name").inputValue(),"Externally renamed");
    await page.getByRole("button",{name:"Save assignment",exact:true}).click();
    await page.getByText("Camera assignment saved.",{exact:true}).waitFor();
    assert.equal(calls.length,2);
    for(const call of calls)assert.equal("name" in call.body,false);
    assert.equal(meterRecords.get(initial.id).name,"Externally renamed");
  });
});

test("same-field remote rename requires explicit choice instead of silent rebase",async()=>{
  await withPage(320,"en-US",async({page,calls,changeMeterName,meterRecords})=>{
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"1 Image source",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("My unsaved rename");
    changeMeterName("Externally renamed");
    await page.getByRole("button",{name:"Save assignment",exact:true}).click();
    await page.getByRole("button",{name:"Review selected camera",exact:true}).click();
    await page.getByText("The same field was changed elsewhere. Choose which value to keep.",{exact:true}).waitFor();
    assert.equal(await page.getByRole("button",{name:"Save assignment",exact:true}).isDisabled(),true);
    await page.getByRole("button",{name:"Use stored values",exact:true}).click();
    assert.equal(await page.getByLabel("Meter name").inputValue(),"Externally renamed");
    assert.equal(calls.length,1);assert.equal(meterRecords.get(initial.id).name,"Externally renamed");
  });
});

test("late reference capture from camera A is revoked after choosing camera B in the wizard",async()=>{
  await withPage(320,"en-US",async({page,calls,setCaptureDelay})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Second camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Capture provenance");
    await page.getByLabel("Camera source",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    setCaptureDelay(1000);
    await page.getByRole("button",{name:"Capture reference image",exact:true}).click();
    await page.getByText("Loading image…",{exact:true}).waitFor();
    await page.getByRole("button",{name:"Back",exact:true}).click();
    await page.getByLabel("Camera source",{exact:true}).selectOption("77777777-7777-4777-8777-777777777777");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.waitForTimeout(1200);
    assert.equal(await page.getByRole("img",{name:"Reference image"}).count(),0);
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByText("Choose a valid reference image.",{exact:true}).waitFor();
    assert.equal(calls.length,1);
  },{extraSource:true});
});
test("using a camera test frame is explicit and a later name-only source revision revokes the camera-derived reference",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Test frame provenance");
    await page.getByLabel("Camera source",{exact:true}).selectOption("44444444-4444-4444-8444-444444444444");
    await page.getByRole("button",{name:"Test camera",exact:true}).click();
    await page.getByRole("img",{name:"Camera test image"}).waitFor();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Use camera test image",exact:true}).click();
    await page.getByRole("img",{name:"Reference image"}).waitFor();
    await page.getByRole("button",{name:"Back",exact:true}).click();
    await page.getByRole("button",{name:"Edit camera source",exact:true}).click();
    await page.getByLabel("Camera name").fill("Renamed camera");
    await page.getByRole("button",{name:"Save camera source",exact:true}).click();
    await page.getByText("Camera source saved.",{exact:true}).waitFor();
    await page.getByRole("button",{name:"Review selected camera",exact:true}).click();
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.getByRole("img",{name:"Reference image"}).count(),0);
    assert.equal(await page.getByRole("button",{name:"Use camera test image",exact:true}).count(),0);
    assert.equal(calls.length,2);
  });
});

test("oversized raw JPEG SOF is rejected before browser decode or configuration write",async()=>{
  await withPage(320,"en-US",async({page,calls})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Header bounds");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.evaluate(()=>{window.decodeCalls=0;const original=Image.prototype.decode;Image.prototype.decode=function(){window.decodeCalls++;return original.call(this);};});
    const bytes=Buffer.from([255,216,255,192,0,11,8,19,136,19,136,1,1,17,0,255,218,0,8,1,1,0,0,63,0,255,217]);
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"oversized.jpg",mimeType:"image/jpeg",buffer:bytes});
    await page.getByText("The image dimensions are too large. Maximum: 4096 per side and 4 megapixels.",{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>window.decodeCalls),0);
    assert.equal(calls.length,0);
  });
});

test("first local image automatically proposes tentative regions, adopting one changes only its draft and requires explicit significance",async()=>{
  await withPage(320,"en-US",async({page,calls,proposalCalls})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Synthetic proposals");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByText("2 tentative suggestions. Review every region.",{exact:true}).waitFor();
    assert.equal(proposalCalls.length,1);assert.equal(proposalCalls[0].path,"/api/v1/proposals");
    assert.equal(proposalCalls[0].body.reference_jpeg_base64,testJpeg.toString("base64"));
    assert.deepEqual(proposalCalls[0].body.orientation,{quarter_turns:0,fine_millidegrees:0});
    assert.equal(calls.length,0);
    assert.equal(await page.locator("svg [data-proposal-kind]").count(),2);
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    assert.equal(await page.locator("svg .roi-box").count(),0);
    await page.getByRole("button",{name:"Add digit suggestion 1",exact:true}).click();
    assert.equal(await page.locator("svg .roi-box").count(),1);
    assert.equal(await page.getByLabel("Decimal exponent").inputValue(),"");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByText("Invalid calibration. Check regions, order and values.",{exact:true}).waitFor();
    await page.getByLabel("Decimal exponent").fill("0");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await page.getByRole("button",{name:"Add dial suggestion 1",exact:true}).click();
    assert.equal(await page.getByLabel("Direction").inputValue(),"");
    assert.equal(await page.getByLabel("Decimal exponent").inputValue(),"");
    assert.equal(calls.length,0);
  },{proposals:true});
});
test("late proposal from an old orientation is discarded and explicit retry uses the current orientation",async()=>{
  await withPage(320,"en-US",async({page,calls,proposalCalls,setProposalDelay})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Rotated proposal fixture");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    setProposalDelay(800);
    await page.getByLabel("Upload JPEG reference").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByText("Analyzing image locally…",{exact:true}).waitFor();
    await page.getByLabel("Rotate 90 degrees clockwise").click();
    assert.equal(await page.getByRole("img",{name:"Reference image"}).getAttribute("viewBox"),"0 0 3 4");
    await page.waitForTimeout(1000);
    assert.equal(proposalCalls.length,1);assert.equal(await page.locator("svg [data-proposal-kind]").count(),0);
    await page.getByRole("button",{name:"Suggest regions",exact:true}).click();
    await page.getByText("2 tentative suggestions. Review every region.",{exact:true}).waitFor();
    assert.equal(proposalCalls.length,2);
    assert.deepEqual(proposalCalls[1].body.orientation,{quarter_turns:1,fine_millidegrees:0});
    assert.equal(await page.locator("svg [data-proposal-kind]").count(),2);
    assert.equal(calls.length,0);
  },{proposals:true});
});

test("stored reference suggestions use revision and digest, never replace confirmed geometry or persist on adoption",async()=>{
  await withPage(1200,"en-US",async({page,calls,proposalCalls,setProposalMode})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Confirmed proposal fixture");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel("Manual baseline (m³)").fill("0.000001");
    await page.getByLabel("Maximum rate (m³/h)",{exact:true}).fill("2");
    await page.getByLabel("Confirm geometry",{exact:true}).check();
    await page.getByLabel("Confirm baseline",{exact:true}).check();
    await page.getByRole("button",{name:"Add meter",exact:true}).click();
    await page.getByRole("heading",{name:"Confirmed proposal fixture",exact:true}).waitFor();
    const original=calls[0].body.digits[0];
    setProposalMode("provisional");
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"2 Reference",exact:true}).click();
    await page.getByRole("button",{name:"Suggest regions",exact:true}).click();
    await page.getByText("2 tentative suggestions. Review every region.",{exact:true}).waitFor();
    assert.equal(proposalCalls.at(-1).path,"/api/v1/meters/22222222-2222-4222-8222-222222222222/proposals");
    assert.deepEqual(proposalCalls.at(-1).body,{expected_revision:1,reference_digest:createHash("sha256").update(testJpeg).digest("hex"),orientation:{quarter_turns:0,fine_millidegrees:0}});
    await page.getByRole("button",{name:"3 Roller digits",exact:true}).click();
    await page.locator("svg .roi-box").first().waitFor();
    assert.equal(await page.locator("svg .roi-box").count(),1);
    assert.equal(await page.locator("svg .roi-box").getAttribute("data-region-id"),original.id);
    await page.getByRole("button",{name:"Add digit suggestion 1",exact:true}).click();
    assert.equal(await page.locator("svg .roi-box").count(),2);
    assert.equal(await page.getByLabel("Decimal exponent").inputValue(),"");
    await page.getByRole("button",{name:"Remove region",exact:true}).click();
    assert.equal(await page.locator("svg .roi-box").count(),1);
    assert.equal(await page.locator("svg .roi-box").getAttribute("data-region-id"),original.id);
    assert.equal(calls.length,1);
    await page.reload();await page.getByLabel("Select water meter").count().then(async n=>{if(n&&await page.getByLabel("Select water meter").isVisible())await page.getByLabel("Select water meter").selectOption("22222222-2222-4222-8222-222222222222");else await page.locator(".meter-nav").filter({hasText:"Confirmed proposal fixture"}).click();});
    await page.getByRole("tab",{name:"Configuration"}).click();
    await page.getByRole("button",{name:"3 Roller digits",exact:true}).click();
    await page.locator("svg .roi-box").first().waitFor();
    assert.equal(await page.locator("svg .roi-box").count(),1);
    assert.equal(calls.length,1);
  });
});

test("manual fallback remains usable after empty and busy proposal responses without shifting status controls",async()=>{
  await withPage(320,"de-DE",async({page,calls,setProposalError})=>{
    await page.getByRole("button",{name:"Neuer Zähler",exact:true}).click();
    await page.getByRole("button",{name:"Erweiterte Einrichtung",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Zählername").fill("Manuell");
    await page.getByRole("button",{name:"Weiter",exact:true}).click();
    await page.getByLabel("JPEG-Referenz hochladen").setInputFiles({name:"synthetic.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByText("Keine verlässlichen Vorschläge. Bereiche manuell hinzufügen.",{exact:true}).waitFor();
    const next=page.getByRole("button",{name:"Weiter",exact:true});
    await next.scrollIntoViewIfNeeded();
    const documentBox=()=>next.evaluate(el=>{const r=el.getBoundingClientRect();return {x:r.x+window.scrollX,y:r.y+window.scrollY+(el.closest('#meter-panel,.wizard')?.scrollTop??0),width:r.width,height:r.height};});
    const before=await documentBox();
    setProposalError(429);await page.getByRole("button",{name:"Vorschläge",exact:true}).click();
    await page.getByText("Bildanalyse ausgelastet. Erneut versuchen oder manuell markieren.",{exact:true}).waitFor();
    await next.scrollIntoViewIfNeeded();
    assert.deepEqual(await documentBox(),before);
    await next.click();
    await page.getByRole("button",{name:"Ziffer hinzufügen",exact:true}).click();
    assert.equal(await page.locator("svg .roi-box").count(),1);
    assert.equal(calls.length,0);
  });
});



test("late proposals for replaced raw image and malformed orientation metadata cannot paint the current draft",async()=>{
  await withPage(320,"en-US",async({page,calls,proposalCalls,setProposalMode,setProposalDelay,setProposalMismatch})=>{
    await page.getByRole("button",{name:"New meter",exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.getByRole("option",{name:"Kitchen camera",exact:true}).waitFor({state:"attached"});
    await page.getByLabel("Meter name").fill("Replaced proposal fixture");
    await page.getByRole("button",{name:"Continue",exact:true}).click();
    setProposalDelay(850);
    const file=page.getByLabel("Upload JPEG reference");
    await file.setInputFiles({name:"old.jpg",mimeType:"image/jpeg",buffer:testJpeg});
    await page.getByText("Analyzing image locally…",{exact:true}).waitFor();
    await page.waitForTimeout(100);
    const raw=await page.evaluate(()=>{const c=document.createElement("canvas");c.width=4;c.height=3;const ctx=c.getContext("2d");ctx.fillStyle="#854270";ctx.fillRect(0,0,4,3);return c.toDataURL("image/jpeg").split(",")[1];});
    setProposalMode("manual");
    await file.setInputFiles({name:"new.jpg",mimeType:"image/jpeg",buffer:Buffer.from(raw,"base64")});
    await page.getByText("No reliable suggestions. Add regions manually.",{exact:true}).waitFor();
    await page.waitForTimeout(900);
    assert.equal(proposalCalls.length,2);
    assert.equal(proposalCalls[1].body.reference_jpeg_base64,raw);
    assert.equal(await page.locator("svg [data-proposal-kind]").count(),0);
    setProposalMode("provisional");setProposalMismatch();
    await page.getByRole("button",{name:"Suggest regions",exact:true}).click();
    await page.getByText("Unable to generate suggestions. Add regions manually.",{exact:true}).waitFor();
    assert.equal(await page.locator("svg [data-proposal-kind]").count(),0);
    assert.equal(calls.length,0);
  },{proposals:true});
});

test('configuration operation step explicitly tests saved recognition without accepting reading or changing settings',async()=>{
  await withPage(320,'en-US',async({page,calls,diagnosticCalls,setPhaseResult})=>{
    await page.getByRole('heading',{name:'Hauptwasserzähler',exact:true}).waitFor();
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('button',{name:'Test recognition',exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Test recognition',exact:true}).isEnabled(),false);
    assert.deepEqual(diagnosticCalls,[]);
    await page.getByRole('button',{name:'New meter',exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel('Meter name',{exact:true}).fill('Diagnostic test meter');
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel('Maximum rate (m³/h)',{exact:true}).fill('2');
    await page.getByLabel('Manual baseline (m³)').fill('0');
    await page.getByLabel('Confirm geometry',{exact:true}).check();
    await page.getByLabel('Confirm baseline',{exact:true}).check();
    await page.getByRole('button',{name:'Add meter',exact:true}).click();
    await page.getByRole('heading',{name:'Diagnostic test meter',exact:true}).waitFor();
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('button',{name:'5 Operation',exact:true}).click();
    assert.deepEqual(diagnosticCalls,[]);
    const priorCalls=calls.length;
    await page.getByText('Local phase model available',{exact:true}).waitFor();
    await page.getByText('Model: own-window-rollover-v2',{exact:true}).waitFor();
    await page.getByText('This saved-reference test is diagnostic only. It accepts no reading and publishes nothing to Home Assistant.',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.getByText('Result model: own-window-rollover-v2',{exact:true}).waitFor();
    await page.locator('.recognition-details > summary').click();
    await page.getByText('Raw wheel phase (not a digit): 9.5',{exact:true}).waitFor();
    assert.equal(diagnosticCalls[0].engine,'phase');
    await page.getByText('Adjacent digits: 9 → 0 (unresolved)',{exact:true}).waitFor();
    await page.getByText('No definite candidate',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('Recognition engine').inputValue(),'phase');
    setPhaseResult('low');
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.locator('.recognition-details > summary').click();
    await page.getByText('Experimental hint (not confirmed): 4',{exact:true}).waitFor();
    await page.getByText('Phase score too low',{exact:true}).waitFor();
    await page.getByText('No definite candidate',{exact:true}).waitFor();
    assert.equal(diagnosticCalls[1].engine,'phase');
    await page.getByLabel('Recognition engine').selectOption('stock');
    assert.equal(await page.getByText('Raw wheel phase (not a digit): 9.5',{exact:true}).count(),0);
    await page.getByRole('button',{name:'Test recognition',exact:true}).click();
    await page.locator('.recognition-details > summary').click();
    await page.getByText('Raw OCR (not a candidate): 9',{exact:true}).waitFor();
    assert.equal(diagnosticCalls[2].engine,'stock');
    await page.getByText('Insufficient image quality',{exact:true}).waitFor();
    await page.getByRole('img',{name:'Diagnostic crop',exact:true}).evaluate(img=>img.decode());
    assert.equal(diagnosticCalls.length,3);
    assert.equal(calls.length,priorCalls);
    setPhaseResult('unavailable');
    await page.getByLabel('Language').selectOption('de');
    assert.equal(await page.getByLabel('Erkennungsmodell').inputValue(),'phase');
    await page.getByText('Lokales Phasenmodell nicht verfügbar',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Erkennung testen',exact:true}).isEnabled(),false);
    assert.equal(diagnosticCalls.length,3);
    await page.getByLabel('Erkennungsmodell').selectOption('stock');
    await page.getByRole('button',{name:'Erkennung testen',exact:true}).click();
    await page.locator('.recognition-details > summary').click();
    await page.getByText('OCR-Rohwert (kein Kandidat): 9',{exact:true}).waitFor();
    assert.equal(diagnosticCalls.length,4);
    assert.equal(diagnosticCalls[3].engine,'stock');
    assert.equal(calls.length,priorCalls);
    await page.getByLabel('Sprache').selectOption('en');
    await page.getByRole('tab',{name:'Overview',exact:true}).click();
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    await page.getByRole('tab',{name:'History',exact:true}).click();
    await page.getByText('No readings available.',{exact:true}).waitFor();
    assert.equal(diagnosticCalls.length,4);
  },{modelStatus:true});
});
test('reading overview separates exact raw and cumulative accepted data from rejected candidate; history and images stay meter scoped',async()=>{
  const accepted={observation_id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',raw_m3:'0.000035',total_m3:'1000.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
  const attempt={observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',status:'rejected',reason:'max_flow_exceeded',candidate_raw_m3:'500',optical_hint_m3:null,quality_ppm:842100,consecutive_failures:2,completed_at_ms:1798636805000,has_diagnostic:true};
  await withPage(320,'en-US',async({page,calls})=>{
    await page.getByText('0.000035 m³',{exact:true}).waitFor();
    await page.getByText('Maximum flow exceeded',{exact:true}).waitFor();
    await page.getByText('Last confirmed reading unchanged',{exact:true}).waitFor();
    assert.equal(await page.getByText('Raw meter display: 0.000035 m³',{exact:true}).count(),0);
    assert.equal(await page.getByText('Candidate (not a confirmed reading): 500 m³',{exact:true}).count(),0);
    assert.equal(await page.locator('.last-attempt').count(),0);
    assert.match(await page.getByText(/Reading time:/).innerText(),/Reading time: /);
    await page.getByRole('tab',{name:'History',exact:true}).click();
    await page.getByText('0.000035 m³',{exact:true}).waitFor();
    assert.equal(await page.getByText(/Optical hint \(not confirmed\)/).count(),0);
    await page.locator('.history-row').filter({hasText:'500 m³'}).locator('summary').click();
    await page.getByText('Candidate (not a confirmed reading): 500 m³',{exact:true}).waitFor();
    await page.getByText('Reason: Maximum flow exceeded',{exact:true}).waitFor();
    await page.getByText('Consecutive failures: 2',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Show diagnostic images'}).click();
    for(const label of ['Original image','Recognition overlay']){
      const image=page.getByRole('img',{name:label});
      await image.scrollIntoViewIfNeeded();
      await page.waitForFunction(alt=>Array.from(document.images).some(img=>img.alt===alt&&img.complete&&img.naturalWidth>0),label);
      assert.deepEqual(await image.evaluate(async img=>{await img.decode();return [img.naturalWidth,img.naturalHeight];}),[4,3]);
    }
    await page.getByLabel('Select water meter').selectOption('66666666-6666-4666-8666-666666666666');
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    assert.equal(await page.getByText('0.000035 m³',{exact:true}).count(),0);
    await page.getByRole('tab',{name:'History',exact:true}).click();
    await page.getByText('No readings available.',{exact:true}).waitFor();
    assert.equal(await page.getByRole('img',{name:'Original image'}).count(),0);
    assert.equal(calls.length,0);
  },{second:true,readingData:{accepted,attempt}});
});

test('manual resume confirms continuity independently, rollover is explicitly configured, and enabling is a separate save',async()=>{
  const accepted={observation_id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',raw_m3:'0.000035',total_m3:'1000.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
  await withPage(320,'en-US',async({page,calls,resumeCalls})=>{
    await page.getByRole('button',{name:'New meter',exact:true}).click();
    await page.getByRole("button",{name:"Advanced setup",exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByRole('option',{name:'Kitchen camera',exact:true}).waitFor({state:'attached'});
    await page.getByLabel('Camera source',{exact:true}).selectOption('44444444-4444-4444-8444-444444444444');
    await page.getByText('http://192.168.10.7/snapshot.jpg',{exact:true}).waitFor();
    await page.getByLabel('Meter name',{exact:true}).fill('Reviewed meter');
    assert.equal(await page.getByLabel('Meter name',{exact:true}).inputValue(),'Reviewed meter');
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel('Maximum rate (m³/h)',{exact:true}).fill('2');
    await page.getByLabel('Manual baseline (m³)').fill('0');
    await page.getByLabel('Confirm geometry',{exact:true}).check();
    await page.getByLabel('Confirm baseline',{exact:true}).check();
    await page.getByRole('button',{name:'Add meter',exact:true}).click();
    await page.getByRole('heading',{name:'Reviewed meter',exact:true}).waitFor();
    assert.equal(calls[0].body.operation.enabled,false);
    assert.equal(calls[0].body.operation.rollover_capacity_m3,null);
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('heading',{name:'Manual replacement or resume',exact:true}).waitFor();
    await page.getByText('Last confirmed meter reading: 0.000035 m³',{exact:true}).waitFor();
    await page.getByText('New manual raw display: 0 m³',{exact:true}).waitFor();
    const confirm=page.getByRole('button',{name:'Confirm resume',exact:true});
    assert.equal(await confirm.isEnabled(),false);assert.equal(resumeCalls.length,0);
    await page.getByLabel('I confirm manual resume without adding consumption.').check();
    await confirm.click();
    await page.getByText('Resume confirmed. Enable and save scheduled measurements separately if desired.',{exact:true}).waitFor();
    assert.equal(resumeCalls.length,1);assert.equal(resumeCalls[0].manual_event_id,12);assert.equal(resumeCalls[0].previous_observation_id,accepted.observation_id);
    assert.equal(calls.length,1);
    assert.equal(await page.getByLabel('Enable scheduled measurements').isChecked(),false);
    await page.getByText('Readings are accepted only with confirmed geometry, a supported model, sufficient clock continuity and all checks passed. Uncertain attempts remain diagnostic.',{exact:true}).waitFor();
    await page.getByLabel('Rollover capacity (m³, empty = off)',{exact:true}).fill('0.00001');
    await page.getByLabel('Enable scheduled measurements').check();
    await page.getByRole('button',{name:'Save',exact:true}).click();
    await page.getByText('Changes saved.',{exact:true}).waitFor();
    assert.equal(calls[1].body.operation.enabled,true);assert.equal(calls[1].body.operation.rollover_capacity_m3,'0.00001');
    await page.getByRole('tab',{name:'Overview',exact:true}).click();
    await page.getByText('0.000035 m³',{exact:true}).waitFor();
  },{resumeData:{accepted,attempt:null}});
});

test('late reading snapshot from a previous meter cannot replace the selected meter overview',async()=>{
  const accepted={observation_id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',raw_m3:'0.000035',total_m3:'1000.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
  await withPage(320,'de-DE',async({page,calls,requests})=>{
    await page.getByRole('heading',{name:'Hauptwasserzähler',exact:true}).waitFor();
    const oldPath='/11111111-1111-4111-8111-111111111111/reading';
    // The old meter's actual read must be outstanding before changing views.
    const deadline=Date.now()+3000;
    while(!requests.some(r=>r.path.endsWith(oldPath))&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,10));
    assert(requests.some(r=>r.path.endsWith(oldPath)),'old meter read must have reached synthetic server');
    const aborted=page.waitForEvent('requestfailed',{predicate:r=>r.url().endsWith(oldPath)});
    await page.getByLabel('Wasserzähler auswählen').selectOption('66666666-6666-4666-8666-666666666666');
    assert.match((await aborted).failure()?.errorText??'',/ERR_ABORTED/,'disposed read must be cancelled');
    await page.getByText('Noch keine bestätigte Messung',{exact:true}).waitFor();
    assert.equal(await page.getByText('0,000035 m³',{exact:true}).count(),0);
    await page.getByRole('tab',{name:'Verlauf',exact:true}).click();
    await page.getByText('Keine Messungen vorhanden.',{exact:true}).waitFor();
    assert.equal(calls.length,0);
  },{second:true,readingData:{accepted,attempt:null},readingDelay:1500});
  // The same lifetime guard applies to a direct tab change on one meter.
  await withPage(1200,'en-US',async({page,calls,requests})=>{
    const oldPath='/11111111-1111-4111-8111-111111111111/reading',deadline=Date.now()+3000;
    while(!requests.some(r=>r.path.endsWith(oldPath))&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,10));
    assert(requests.some(r=>r.path.endsWith(oldPath)),'overview read must have reached synthetic server');
    const aborted=page.waitForEvent('requestfailed',{predicate:r=>r.url().endsWith(oldPath)});
    await page.getByRole('tab',{name:'History',exact:true}).click();
    assert.match((await aborted).failure()?.errorText??'',/ERR_ABORTED/);
    await page.locator('.history-row').waitFor();assert.equal(await page.locator('.readout').count(),0);
    assert.equal(await page.getByRole('tab',{name:'History',exact:true}).getAttribute('aria-selected'),'true');assert.equal(calls.length,0);
  },{ingress:true,readingData:{accepted,attempt:null},readingDelay:1500});
});

test('global MQTT settings are off by default, validate private broker and require explicit opt-in with write-only credentials',async()=>{
  await withPage(320,'en-US',async({page,calls,haCalls})=>{
    await page.getByRole('button',{name:'Home Assistant Integration'}).click();
    const enable=page.getByLabel('Enable Home Assistant MQTT');
    await enable.waitFor();assert.equal(await enable.isChecked(),false);assert.equal(haCalls.length,0);
    await page.getByText('Only the approved V2 measurement policy for eight confirmed rollers without dials can publish readings after all checks pass. Enabling saves authorization only; it does not guarantee Home Assistant entities or new output.',{exact:true}).waitFor();
    await page.getByLabel('MQTT broker URL').fill('mqtt://8.8.8.8');
    await page.getByRole('button',{name:'Save MQTT settings'}).click();
    await page.getByText('Enter a private MQTT broker IP address without credentials or path.',{exact:true}).waitFor();
    assert.equal(haCalls.length,0);
    await page.getByLabel('MQTT broker URL').fill('mqtt://192.168.5.20:1883');
    await page.getByLabel('Credentials').selectOption('replace');
    await page.getByLabel('MQTT username').fill('synthetic-user');
    await page.getByLabel('MQTT password').fill('synthetic-secret');
    await enable.check();await page.getByRole('button',{name:'Save MQTT settings'}).click();
    await page.getByText('MQTT settings saved.',{exact:true}).waitFor();
    assert.deepEqual(haCalls[0],{expected_revision:0,enabled:true,url:'mqtt://192.168.5.20',username:'synthetic-user',password:'synthetic-secret'});
    assert.equal(await page.getByLabel('MQTT password').count(),0);
    await page.getByText('Waiting for successful delivery',{exact:true}).waitFor();
    assert.equal(await page.getByText('synthetic-secret',{exact:true}).count(),0);
    await page.getByLabel('MQTT broker URL').fill('mqtts://192.168.5.21');
    assert.equal(await enable.isChecked(),false);
    await page.getByRole('button',{name:'Save MQTT settings'}).click();
    await page.getByText('Changing the broker requires replacing or clearing stored credentials.',{exact:true}).waitFor();
    assert.equal(haCalls.length,1);
    await page.getByLabel('Credentials').selectOption('clear');
    const cleared=page.waitForResponse(r=>r.url().endsWith('/api/v1/home-assistant')&&r.request().method()==='PATCH');
    await page.getByRole('button',{name:'Save MQTT settings'}).click();
    await cleared;await page.getByText('Disabled',{exact:true}).waitFor();
    assert.deepEqual(haCalls[1],{expected_revision:1,enabled:false,url:'mqtts://192.168.5.21',username:null,password:null});
    assert.equal(calls.length,0);
  });
});

test('MQTT stale settings conflict requires explicit reload and never silently reuses credentials',async()=>{
  await withPage(400,'de-DE',async({page,haCalls,setHaConflict})=>{
    await page.getByRole('button',{name:'Home Assistant Integration'}).click();
    await page.getByText('Nur die freigegebene V2-Messrichtlinie für acht bestätigte Walzen ohne Zeiger kann nach bestandenen Prüfungen Messwerte veröffentlichen. Aktivieren speichert nur die Freigabe; es garantiert keine Home-Assistant-Entitäten oder neue Ausgabe.',{exact:true}).waitFor();
    await page.getByLabel('MQTT-Broker-URL').fill('mqtt://192.168.5.10');
    setHaConflict();await page.getByRole('button',{name:'MQTT-Einstellungen speichern'}).click();
    await page.getByText('MQTT-Einstellungen wurden geändert. Lade den gespeicherten Stand neu und prüfe ihn.',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'MQTT-Einstellungen speichern'}).isEnabled(),false);
    assert.equal(haCalls.length,1);
    await page.getByRole('button',{name:'Gespeicherte Einstellungen neu laden'}).click();
    await page.waitForFunction(()=>document.querySelector('#ha-url')?.value==='mqtt://192.168.10.77');
    assert.equal(await page.getByLabel('MQTT-Broker-URL').inputValue(),'mqtt://192.168.10.77');
    assert.equal(await page.getByLabel('Home Assistant MQTT aktivieren').isChecked(),false);
    assert.equal(haCalls.length,1);
  });
});

test('MQTT acknowledged status is not a live-connectivity claim, draft secrets are discarded on navigation, and disable preserves credentials for cleanup',async()=>{
  await withPage(320,'en-US',async({page,calls,haCalls})=>{
    await page.getByRole('button',{name:'Home Assistant Integration'}).click();
    await page.getByText('Last delivery acknowledged',{exact:true}).waitFor();
    await page.getByText('Status reflects the last known delivery, not a continuous connection.',{exact:true}).waitFor();
    await page.getByText('Pending cleanup items: 5',{exact:true}).waitFor();
    await page.getByLabel('Credentials').selectOption('replace');
    await page.getByLabel('MQTT username').fill('unsaved-user');
    await page.getByLabel('MQTT password').fill('unsaved-password');
    assert.equal(await page.getByLabel('Enable Home Assistant MQTT').isChecked(),false);
    await page.getByLabel('Select water meter').selectOption(initial.id);
    await page.getByRole('heading',{name:'Hauptwasserzähler',exact:true}).waitFor();
    await page.getByRole('button',{name:'Home Assistant Integration'}).click();
    await page.getByText('Last delivery acknowledged',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('MQTT password').count(),0);
    assert.equal(await page.getByLabel('Credentials').inputValue(),'keep');
    assert.equal(await page.getByLabel('Enable Home Assistant MQTT').isChecked(),true);
    assert.equal(await page.evaluate(()=>JSON.stringify(localStorage).includes('unsaved-password')),false);
    assert.equal(haCalls.length,0);
    await page.getByLabel('Enable Home Assistant MQTT').uncheck();
    await page.getByRole('button',{name:'Save MQTT settings'}).click();
    await page.getByText('Cleanup pending',{exact:true}).waitFor();
    assert.deepEqual(haCalls[0],{expected_revision:4,enabled:false,url:'mqtts://[fd00::1]'});
    assert.equal(calls.length,0);
    await page.getByLabel('Select water meter').selectOption(initial.id);
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    assert.equal(await page.getByLabel('Include in Home Assistant').isChecked(),false);
  },{haSettings:{revision:4,enabled:true,url:'mqtts://[fd00::1]',has_credentials:true,cleanup_pending:5,status:'ready'}});
});


test('ingress index document keeps assets, reading requests, diagnostic images and mutations under its authenticated mount',async()=>{
  const accepted={observation_id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',raw_m3:'0.000035',total_m3:'1000.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
  const attempt={observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',status:'rejected',reason:'max_flow_exceeded',candidate_raw_m3:'500',quality_ppm:842100,consecutive_failures:2,completed_at_ms:1798636805000,has_diagnostic:true};
  await withPage(320,'en-US',async({page,calls,requests,prefix})=>{
    assert.equal(new URL(page.url()).pathname,prefix+'/index.html');
    await page.getByText('0.000035 m³',{exact:true}).waitFor();
    await page.getByRole('tab',{name:'History',exact:true}).click();
    await page.locator('.history-row').filter({hasText:'500 m³'}).locator('summary').click();
    await page.getByText('Candidate (not a confirmed reading): 500 m³',{exact:true}).waitFor();
    await page.getByText('Reason: Maximum flow exceeded',{exact:true}).waitFor();
    await page.getByText('Consecutive failures: 2',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Show diagnostic images'}).click();
    for(const label of ['Original image','Recognition overlay']){
      const image=page.getByRole('img',{name:label});
      await image.scrollIntoViewIfNeeded();
      assert.deepEqual(await image.evaluate(async img=>{await img.decode();return [img.naturalWidth,img.naturalHeight];}),[4,3]);
      const src=new URL(await image.getAttribute('src'));
      assert.equal(src.origin,new URL(page.url()).origin);
      assert(src.pathname.startsWith(prefix+'/api/v1/meters/'));
    }
    // Hold the asynchronous source list until the user is in the middle of
    // typing. A full workspace rerender must not detach the focused editor
    // and swallow the remainder of the user's name.
    let releaseSources;
    const sourceGate=new Promise(resolve=>releaseSources=resolve);
    const sourceListUrl=new URL(page.url()).origin+prefix+'/api/v1/sources';
    await page.route(sourceListUrl,async route=>{
      await sourceGate;await route.fallback();
    });
    try {
      const requested=page.waitForRequest(r=>r.url()===sourceListUrl);
      await page.getByRole('tab',{name:'Configuration',exact:true}).click();
      await page.getByRole('button',{name:'1 Image source',exact:true}).click();
      await requested;
      const name=page.getByLabel('Meter name',{exact:true});
      await name.fill('Ingress meter');
      await name.evaluate(input=>input.setSelectionRange(7,7));
      assert.deepEqual(await name.evaluate(input=>[document.activeElement===input,input.selectionStart,input.selectionEnd]),[true,7,7]);
      releaseSources();
      await page.locator('#camera-source:not([disabled])').waitFor();
      assert.deepEqual(await name.evaluate(input=>[document.activeElement===input,input.selectionStart,input.selectionEnd,input.value]),[true,7,7,'Ingress meter']);
      await page.keyboard.type(' water');
      assert.equal(await name.inputValue(),'Ingress water meter');
      await page.getByRole('button',{name:'Save assignment',exact:true}).click();
      await page.getByText('Camera assignment saved.',{exact:true}).waitFor();
      await page.getByRole('heading',{name:'Ingress water meter',exact:true}).waitFor();
    } finally {releaseSources();}
    assert.deepEqual(calls,[{method:'PATCH',body:{expected_revision:0,step:'source',name:'Ingress water meter'}}]);
    assert(requests.some(r=>r.path==='/styles.css'));
    assert(requests.some(r=>r.path==='/app.js'));
    assert(requests.some(r=>r.path==='/reading-history.mjs'));
    assert(requests.some(r=>r.path.endsWith('/history')&&r.query==='?limit=100'));
    assert(requests.some(r=>r.method==='PATCH'&&r.intent==='same-origin'));
  },{ingress:true,indexPath:true,readingData:{accepted,attempt}});
});


test('late camera source list preserves the current meter draft, never the meter navigated away from',async()=>{
  await withPage(320,'en-US',async({page,calls,meterRecords,prefix})=>{
    const second='66666666-6666-4666-8666-666666666666';
    let releaseSources;
    const sourceGate=new Promise(resolve=>releaseSources=resolve);
    const sourceListUrl=new URL(page.url()).origin+prefix+'/api/v1/sources';
    await page.route(sourceListUrl,async route=>{
      await sourceGate;await route.fallback();
    });
    try {
      const requested=page.waitForRequest(r=>r.url()===sourceListUrl);
      await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
      await page.getByRole('tab',{name:'Configuration',exact:true}).click();
      await page.getByRole('button',{name:'1 Image source',exact:true}).click();
      await requested;
      await page.getByLabel('Meter name',{exact:true}).fill('Unsaved first meter draft');
      await page.getByLabel('Select water meter').selectOption(second);
      await page.getByRole('heading',{name:'Second meter',exact:true}).waitFor();
      await page.getByRole('tab',{name:'Configuration',exact:true}).click();
      await page.getByRole('button',{name:'1 Image source',exact:true}).click();
      const name=page.getByLabel('Meter name',{exact:true});
      await name.fill('Second meter');
      await name.evaluate(input=>input.setSelectionRange(7,12,'backward'));
      releaseSources();
      await page.locator('#camera-source:not([disabled])').waitFor();
      assert.deepEqual(await name.evaluate(input=>[document.activeElement===input,input.selectionStart,input.selectionEnd,input.selectionDirection,input.value]),[true,7,12,'backward','Second meter']);
      await page.keyboard.type('renamed');
      assert.equal(await name.inputValue(),'Second renamed');
      assert.equal(calls.length,0);
      await page.getByRole('button',{name:'Save assignment',exact:true}).click();
      await page.getByText('Camera assignment saved.',{exact:true}).waitFor();
      assert.deepEqual(calls,[{method:'PATCH',body:{expected_revision:0,step:'source',name:'Second renamed'}}]);
      assert.equal(meterRecords.get(initial.id).name,initial.name);
      assert.equal(meterRecords.get(second).name,'Second renamed');
    } finally {releaseSources();}
  },{ingress:true,second:true});
});

test('source list completion does not steal focus from an active meter action dialog',async()=>{
  await withPage(320,'en-US',async({page,calls,prefix})=>{
    let releaseSources;
    const sourceGate=new Promise(resolve=>releaseSources=resolve);
    const sourceListUrl=new URL(page.url()).origin+prefix+'/api/v1/sources';
    await page.route(sourceListUrl,async route=>{
      await sourceGate;await route.fallback();
    });
    try {
      const requested=page.waitForRequest(r=>r.url()===sourceListUrl);
      await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
      await page.getByRole('tab',{name:'Configuration',exact:true}).click();
      await page.getByRole('button',{name:'1 Image source',exact:true}).click();
      await requested;
      await page.getByLabel('Meter name',{exact:true}).focus();
      await page.locator('.mobile-nav').getByRole('button',{name:'Meter actions: '+initial.name,exact:true}).click();
      await page.getByRole('button',{name:'Rename',exact:true}).click();
      const dialog=page.getByRole('dialog');
      const name=dialog.getByLabel('Meter name',{exact:true});
      await name.fill('Dialog draft');
      releaseSources();
      await page.locator('#camera-source:not([disabled])').waitFor();
      assert.equal(await dialog.isVisible(),true);
      assert.equal(await name.inputValue(),'Dialog draft');
      assert.equal(await page.evaluate(()=>document.activeElement.closest('dialog[open]')!==null),true);
      assert.equal(calls.length,0);
      await dialog.getByRole('button',{name:'Cancel',exact:true}).click();
      assert.equal(await page.getByLabel('Meter name',{exact:true}).inputValue(),initial.name);
      assert.equal(calls.length,0);
    } finally {releaseSources();}
  },{ingress:true});
});


test('source refresh retains same camera editor caret without replaying transient credentials',async()=>{
  await withPage(320,'en-US',async({page,calls,changeMeterName,prefix})=>{
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('button',{name:'1 Image source',exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    let releaseSources;
    const sourceGate=new Promise(resolve=>releaseSources=resolve);
    const sourceListUrl=new URL(page.url()).origin+prefix+'/api/v1/sources';
    await page.route(sourceListUrl,async route=>{
      await sourceGate;await route.fallback();
    });
    try {
      const requested=page.waitForRequest(r=>r.url()===sourceListUrl);
      await page.getByLabel('Meter name',{exact:true}).fill('Stale meter draft');
      changeMeterName('Remote revision');
      await page.getByRole('button',{name:'Save assignment',exact:true}).click();
      await requested;
      await page.getByRole('button',{name:'New camera source',exact:true}).click();
      await page.getByLabel('Camera name',{exact:true}).fill('New camera');
      await page.getByLabel('Credentials',{exact:true}).selectOption('replace');
      await page.getByLabel('Camera username',{exact:true}).fill('synthetic-user');
      await page.getByLabel('Camera password',{exact:true}).fill('synthetic-password');
      const url=page.getByLabel('Snapshot URL',{exact:true});
      await url.fill('http://192.168.10.8/snapshot.jpg');
      await url.evaluate(input=>input.setSelectionRange(18,19,'forward'));
      const before=await url.evaluate(input=>[document.activeElement===input,input.selectionStart,input.selectionEnd,input.selectionDirection,input.value]);
      releaseSources();
      await page.getByText('Loading camera sources…',{exact:true}).waitFor({state:'hidden'});
      assert.deepEqual(await url.evaluate(input=>[document.activeElement===input,input.selectionStart,input.selectionEnd,input.selectionDirection,input.value]),before);
      await page.keyboard.type('9');
      assert.equal(await url.inputValue(),'http://192.168.10.9/snapshot.jpg');
      assert.equal(await page.getByLabel('Camera name',{exact:true}).inputValue(),'New camera');
      assert.equal(await page.getByLabel('Camera username',{exact:true}).inputValue(),'');
      assert.equal(await page.getByLabel('Camera password',{exact:true}).inputValue(),'');
      assert.equal(await page.evaluate(()=>JSON.stringify(localStorage).includes('synthetic-password')),false);
      assert.equal(calls.length,1); // only the explicit failed stale assignment
      await page.getByRole('button',{name:'Cancel',exact:true}).click();
      assert.equal(calls.length,1);
    } finally {releaseSources();}
  },{ingress:true});
});


test('failed source list keeps the text draft but does not restore focus into an invalid assignment',async()=>{
  await withPage(320,'en-US',async({page,calls,prefix})=>{
    let releaseSources;
    const sourceGate=new Promise(resolve=>releaseSources=resolve);
    const sourceListUrl=new URL(page.url()).origin+prefix+'/api/v1/sources';
    await page.route(sourceListUrl,async route=>{
      await sourceGate;await route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'synthetic failure'})});
    });
    try {
      const requested=page.waitForRequest(r=>r.url()===sourceListUrl);
      await page.getByRole('tab',{name:'Configuration',exact:true}).click();
      await page.getByRole('button',{name:'1 Image source',exact:true}).click();
      await requested;
      const name=page.getByLabel('Meter name',{exact:true});
      await name.fill('Unsaved draft');
      releaseSources();
      await page.getByText('Unable to load camera sources.',{exact:true}).waitFor();
      assert.equal(await name.inputValue(),'Unsaved draft');
      assert.equal(await name.evaluate(input=>document.activeElement===input),false);
      assert.equal(await page.getByRole('button',{name:'Save assignment',exact:true}).isDisabled(),true);
      assert.equal(calls.length,0);
    } finally {releaseSources();}
  },{ingress:true});
});


test('expanded history alone shows compact stage timings, partial remainder and historical duration in both languages',async()=>{
  const acceptedId='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
  const rejectedId='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
  const legacyId='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
  const accepted={observation_id:acceptedId,raw_m3:'0.000035',total_m3:'1000.000035',observed_at_ms:1798636800000,calibration_revision:'a'.repeat(64),acquisition_revision:'b'.repeat(64)};
  const common={candidate_raw_m3:null,quality_ppm:null,consecutive_failures:0,has_diagnostic:false};
  const successful={...common,observation_id:acceptedId,status:'accepted',reason:'coherent_complete_burst',completed_at_ms:1798636801000,duration_ms:3000,
    stage_timings_ms:{camera:300,preparation:500,recognition:1000,unmeasured:1200}};
  const rejected={...common,observation_id:rejectedId,status:'failed',reason:'capture_timeout',completed_at_ms:1798636803000,duration_ms:500,
    consecutive_failures:1,stage_timings_ms:{camera:400,unmeasured:100}};
  const legacy={...common,observation_id:legacyId,status:'rejected',reason:'unresolved_region',completed_at_ms:1798636799000,duration_ms:1200,stage_timings_ms:null};
  for(const [language,width,ingress] of [['de-DE',320,true],['en-US',1200,false]]){
    const de=language.startsWith('de');
    await withPage(width,language,async({page,calls})=>{
      const stage=de?'Laufzeiten:':'Stage times:';
      await page.getByText(de?'0,000035 m³':'0.000035 m³',{exact:true}).waitFor();
      assert.equal(await page.getByText(stage,{exact:false}).count(),0);
      await page.getByRole('tab',{name:de?'Verlauf':'History',exact:true}).click();
      const row=id=>page.locator('.history-row[data-observation-id="'+id+'"]');
      const detail=row(acceptedId).getByText(de?'Laufzeiten: Kamera 300 ms · Vorbereitung/Ausrichtung 500 ms · Erkennung 1000 ms · Übriges / ungemessen 1200 ms':'Stage times: Camera 300 ms · Preparation/alignment 500 ms · Recognition 1000 ms · Other / unmeasured 1200 ms',{exact:true});
      await detail.waitFor({state:'attached'});
      assert.equal(await detail.isVisible(),false);
      for(const id of [acceptedId,rejectedId,legacyId])assert.equal(await row(id).locator('summary').getByText(stage,{exact:false}).count(),0);
      await row(acceptedId).locator('summary').click();
      await detail.waitFor();
      await row(acceptedId).getByText((de?'Dauer: ':'Duration: ')+'3000 ms',{exact:true}).waitFor();
      await row(acceptedId).getByText(de?'Datenbankspeicherung und spätere Diagnosen sind nicht in der Gesamtdauer enthalten.':'Database recording and later diagnostics are excluded from the total.',{exact:false}).waitFor();
      await row(rejectedId).locator('summary').click();
      await row(rejectedId).getByText(de?'Laufzeiten: Kamera 400 ms · Übriges / ungemessen 100 ms':'Stage times: Camera 400 ms · Other / unmeasured 100 ms',{exact:true}).waitFor();
      assert.equal(await row(rejectedId).getByText(de?'Erkennung ':'Recognition ',{exact:false}).count(),0);
      await row(legacyId).locator('summary').click();
      await row(legacyId).getByText((de?'Dauer: ':'Duration: ')+'1200 ms',{exact:true}).waitFor();
      assert.equal(await row(legacyId).getByText(stage,{exact:false}).count(),0);
      assert.equal(calls.length,0);
    },{ingress,readingData:{accepted,attempt:rejected},historyAttempts:[successful,rejected,legacy]});
  }
});

test('guided setup combines image and rotation, maps digit places automatically and validates manual reading',async()=>{
  await withPage(700,'en-US',async({page,calls})=>{
    await page.getByRole('button',{name:'New meter',exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel('Meter name',{exact:true}).fill('Guided water meter');
    await page.getByLabel('Upload JPEG reference').setInputFiles({name:'synthetic.jpg',mimeType:'image/jpeg',buffer:testJpeg});
    await page.locator('.reference-workspace svg').waitFor();
    assert.equal(await page.locator('.stepper button').count(),4);
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByLabel('Digits before decimal').selectOption('1');
    await page.getByLabel('Digits after decimal').selectOption('1');
    await page.getByRole('button',{name:'Add digit',exact:true}).click();
    await page.getByRole('button',{name:'Add digit',exact:true}).click();
    assert.equal(await page.getByLabel('Decimal exponent').count(),0);
    await page.getByText('2 of 2 digits marked',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByRole('button',{name:'Skip pointers',exact:true}).click();
    await page.getByLabel('Manual baseline (m³)').fill('10');
    await page.getByText('Allowed range: 0 to 9.9 m³',{exact:false}).waitFor();
    await page.getByText('The baseline is outside the configured display range.',{exact:false}).waitFor();
    await page.getByRole('button',{name:'Reviewed & create',exact:true}).click();
    assert.equal(calls.length,0);
    await page.getByLabel('Manual baseline (m³)').fill('1.23');
    await page.getByText('The baseline does not match the configured resolution.',{exact:false}).waitFor();
    await page.getByLabel('Manual baseline (m³)').fill('1.2');
    await page.getByLabel('Maximum rate (m³/h)',{exact:true}).fill('2');
    assert.equal(calls.length,0);
    await page.getByRole('button',{name:'Reviewed & create',exact:true}).click();
    await page.getByRole('heading',{name:'Guided water meter',exact:true}).waitFor();
    assert.deepEqual(calls[0].body.digits.map(x=>x.exponent),[0,-1]);
    assert.equal(calls[0].body.operation.baseline_m3,'1.2');
    assert.equal(calls[0].body.operation.enabled,false);
    assert.equal(calls[0].body.operation.ha_included,false);
  });
});

test('guided rotation uses non-persistent guides and one/five-degree adjustments in both languages',async()=>{
  await withPage(700,'de-DE',async({page,calls})=>{
    await page.getByRole('button',{name:'Neuer Zähler',exact:true}).click();
    await page.getByLabel('Zählername',{exact:true}).fill('Wasser');
    await page.getByLabel('JPEG-Referenz hochladen').setInputFiles({name:'synthetic.jpg',mimeType:'image/jpeg',buffer:testJpeg});
    await page.locator('.reference-workspace svg').waitFor();
    assert.equal(await page.locator('.alignment-guides line').count(),14);
    await page.getByRole('button',{name:'1 Grad im Uhrzeigersinn',exact:true}).click();
    assert.equal(await page.locator('#fine-angle').inputValue(),'1');
    await page.getByRole('button',{name:'5 Grad gegen den Uhrzeigersinn',exact:true}).click();
    assert.equal(await page.locator('#fine-angle').inputValue(),'-4');
    await page.getByLabel('Ausrichtungshilfen anzeigen',{exact:true}).uncheck();
    assert.equal(await page.locator('.alignment-guides line').count(),0);
    await page.getByLabel('Sprache',{exact:true}).selectOption('en');
    await page.getByRole('button',{name:'Rotate 5 degrees clockwise',exact:true}).click();
    assert.equal(await page.locator('#fine-angle').inputValue(),'1');
    await page.getByLabel('Show alignment guides',{exact:true}).check();
    assert.equal(await page.locator('.alignment-guides line').count(),14);
    assert.deepEqual(calls,[]);
    assert.equal(await page.getByText('No camera (demo)',{exact:true}).count(),0);
  });
});

test('guided manual drag and optional pointer keep geometry review explicit with automatic place and no write until confirmation',async()=>{
  await withPage(700,'en-US',async({page,calls})=>{
    await page.getByRole('button',{name:'New meter',exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel('Meter name',{exact:true}).fill('Manual guided pointer');
    await page.getByLabel('Upload JPEG reference').setInputFiles({name:'synthetic.jpg',mimeType:'image/jpeg',buffer:testJpeg});
    await page.locator('.reference-workspace svg').waitFor();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByLabel('Digits before decimal').selectOption('1');
    await page.getByLabel('Digits after decimal').selectOption('0');
    await page.getByText('No reliable suggestions. Add regions manually.',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Mark manually',exact:true}).click();
    const drag=async(x,y,x2,y2)=>{
      const canvas=page.locator('.calibration-canvas');await canvas.scrollIntoViewIfNeeded();
      const box=await canvas.boundingBox();
      await page.mouse.move(box.x+box.width*x,box.y+box.height*y);
      await page.mouse.down();await page.mouse.move(box.x+box.width*x2,box.y+box.height*y2,{steps:5});await page.mouse.up();
    };
    await drag(.08,.02,.39,.39);
    await page.getByText('1 of 1 digits marked',{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByRole('button',{name:'Mark manually',exact:true}).click();
    await drag(.51,.08,.92,.94);
    await page.getByLabel('Direction',{exact:true}).selectOption('cw');
    await page.getByText('Value per division: 100 L',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByText('Check the center, zero position and direction of every pointer.',{exact:true}).waitFor();
    await page.getByLabel('Center, zero position and direction checked',{exact:true}).check();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByLabel('Manual baseline (m³)').fill('1.2');
    await page.getByLabel('Maximum rate (m³/h)',{exact:true}).fill('2');
    assert.equal(calls.length,0);
    await page.getByRole('button',{name:'Reviewed & create',exact:true}).click();
    await page.getByRole('heading',{name:'Manual guided pointer',exact:true}).waitFor();
    assert.equal(calls.length,1);
    assert.deepEqual(calls[0].body.digits.map(x=>x.exponent),[0]);
    assert.deepEqual(calls[0].body.dials.map(x=>x.exponent),[-1]);
    assert.equal(calls[0].body.dials[0].direction,'cw');
  });
});

test('guided rotation after digit mapping reorders physical positions and requires explicit review before save',async()=>{
  await withPage(700,'en-US',async({page,calls})=>{
    await page.getByRole('button',{name:'New meter',exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel('Meter name',{exact:true}).fill('Rotated guided meter');
    await page.getByLabel('Upload JPEG reference').setInputFiles({name:'synthetic.jpg',mimeType:'image/jpeg',buffer:testJpeg});
    await page.locator('.reference-workspace svg').waitFor();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByLabel('Digits before decimal').selectOption('2');
    await page.getByLabel('Digits after decimal').selectOption('0');
    await page.getByRole('button',{name:'Add digit',exact:true}).click();
    await page.getByRole('button',{name:'Add digit',exact:true}).click();
    assert.equal(await page.locator('#place-wholePlaces option[value="13"]').count(),0);
    await page.getByText('Fine-tune position',{exact:true}).click();
    const x=page.getByLabel('X (%)',{exact:true});
    await x.fill('0');
    assert.equal(await x.evaluate(el=>document.activeElement===el),true);
    await page.getByText('Value per place: 10 m³',{exact:true}).waitFor();
    assert.match(await page.locator('.region-list [aria-pressed="true"]').innerText(),/^Digit 1/);
    await x.fill('40');
    assert.equal(await x.evaluate(el=>document.activeElement===el),true);
    await page.getByText('Value per place: 1 m³',{exact:true}).waitFor();
    assert.match(await page.locator('.region-list [aria-pressed="true"]').innerText(),/^Digit 2/);
    const original=await page.locator('svg .roi-box').evaluateAll(nodes=>nodes.map(n=>n.getAttribute('data-region-id')));
    await page.getByRole('button',{name:'Back',exact:true}).click();
    await page.getByRole('button',{name:'Rotate 90 degrees clockwise',exact:true}).click();
    await page.getByRole('button',{name:'Rotate 90 degrees clockwise',exact:true}).click();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByText('Rotation changed. Check the digit order from left to right.',{exact:true}).waitFor();
    assert.deepEqual(await page.locator('svg .roi-box').evaluateAll(nodes=>nodes.map(n=>n.getAttribute('data-region-id'))),original.slice().reverse());
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByText('Review the digit order after rotating the image.',{exact:true}).waitFor();
    assert.equal(calls.length,0);
    await page.getByLabel('I checked the digit order after rotation',{exact:true}).check();
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await page.getByRole('button',{name:'Skip pointers',exact:true}).click();
    await page.getByLabel('Manual baseline (m³)').fill('12');
    await page.getByLabel('Maximum rate (m³/h)',{exact:true}).fill('2');
    assert.equal(calls.length,0);
    await page.getByRole('button',{name:'Reviewed & create',exact:true}).click();
    await page.getByRole('heading',{name:'Rotated guided meter',exact:true}).waitFor();
    assert.deepEqual(calls[0].body.digits.map(x=>x.id),original.slice().reverse());
    assert.deepEqual(calls[0].body.digits.map(x=>x.exponent),[1,0]);
    assert(calls[0].body.digits[0].rect.x<calls[0].body.digits[1].rect.x);
  });
});

test('latest rejected image in overview and optical hint in history never promote a reading',async()=>{
  const attempt={observation_id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',status:'rejected',reason:'clock_unverified',candidate_raw_m3:null,optical_hint_m3:'12.345678',quality_ppm:null,consecutive_failures:1,completed_at_ms:1798636805000,has_diagnostic:true};
  await withPage(320,'de-DE',async({page,calls})=>{
    await page.getByText('Noch keine bestätigte Messung',{exact:true}).waitFor();
    await page.getByText('Zeitbasis nicht für bestätigte Messungen qualifiziert',{exact:true}).waitFor();
    assert.equal(await page.getByText('Optischer Vorschlag (nicht bestätigt): 12,345678 m³',{exact:true}).count(),0);
    assert.equal(await page.locator('.last-attempt').count(),0);
    assert.equal(await page.locator('.readout').filter({hasText:'12,345678 m³'}).count(),0);
    for(const label of ['Originalbild','Erkennungs-Markierungen']){
      await page.getByRole('button',{name:label==='Originalbild'?'Original':'Erkennung',exact:true}).click();
      const image=page.getByRole('img',{name:label,exact:true});
      await image.scrollIntoViewIfNeeded();
      assert.deepEqual(await image.evaluate(async img=>{await img.decode();return [img.naturalWidth,img.naturalHeight];}),[4,3]);
      assert((await image.getAttribute('src')).endsWith('/diagnostic/'+(label==='Originalbild'?'original':'overlay')));
    }
    await page.getByRole('tab',{name:'Verlauf',exact:true}).click();
    await page.getByText('Keine Messungen vorhanden.',{exact:true}).waitFor();
    await page.locator('.history-row').filter({hasText:'12,345678 m³'}).locator('summary').click();
    await page.getByText('Optischer Vorschlag (nicht bestätigt): 12,345678 m³',{exact:true}).waitFor();
    await page.getByText('Grund: Zeitbasis nicht für bestätigte Messungen qualifiziert',{exact:true}).waitFor();
    await page.getByText('Die Zeitprüfung schützt die Messungen. Prüfe die Zeitsynchronisation des Hosts; diese Meldung allein beweist keine falsche Uhrzeit.',{exact:true}).waitFor();
    await page.getByLabel('Sprache',{exact:true}).selectOption('en');
    await page.getByText('No readings available.',{exact:true}).waitFor();
    await page.locator('.history-row').filter({hasText:'12.345678 m³'}).locator('summary').click();
    await page.getByText('Optical hint (not confirmed): 12.345678 m³',{exact:true}).waitFor();
    assert.equal(calls.length,0);
  },{readingData:{accepted:null,attempt}});
});


test('approved brand and meter management use explicit revision-bound operations',async()=>{
  await withPage(1200,'de-DE',async({page,calls,setFailPatch})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    assert.equal(await page.title(),'Wasserzähler-Ausleser');
    assert.equal(await page.locator('.brand svg').count(),1);
    assert.equal(await page.locator('link[rel=icon]').count(),1);
    const menu=()=>page.locator('.desktop-nav').getByRole('button',{name:'Zähleraktionen: '+initial.name,exact:true});
    await menu().click();await page.getByRole('button',{name:'Umbenennen',exact:true}).click();
    await page.getByRole('dialog').getByLabel('Zählername',{exact:true}).fill('Umbenannter Zähler');
    await page.getByRole('dialog').getByRole('button',{name:'Abbrechen',exact:true}).click();assert.equal(calls.length,0);
    await menu().click();await page.getByRole('button',{name:'Umbenennen',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByLabel('Zählername',{exact:true}).fill('Umbenannter Zähler');
    await dialog.getByRole('button',{name:'Umbenennen',exact:true}).click();await page.getByRole('heading',{name:'Umbenannter Zähler',exact:true}).waitFor();
    assert.deepEqual(calls[0].body,{expected_revision:0,step:'source',name:'Umbenannter Zähler'});
    const actions=()=>page.locator('.desktop-nav').getByRole('button',{name:'Zähleraktionen: Umbenannter Zähler',exact:true});
    await actions().click();await page.getByRole('button',{name:'Fortsetzen',exact:true}).click();await dialog.getByRole('button',{name:'Fortsetzen',exact:true}).click();
    await page.getByText('Geplant aktiv',{exact:true}).first().waitFor();assert.deepEqual(calls[1].body,{expected_revision:1,enabled:true});
    await actions().click();await page.getByRole('button',{name:'Pausieren',exact:true}).click();await dialog.getByRole('button',{name:'Pausieren',exact:true}).click();
    await page.getByText('Pausiert',{exact:true}).first().waitFor();assert.deepEqual(calls[2].body,{expected_revision:2,enabled:false});
    await actions().click();await page.getByRole('button',{name:'Löschen',exact:true}).click();await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();assert.equal(calls.length,3);
    await actions().click();await page.getByRole('button',{name:'Löschen',exact:true}).click();await dialog.getByRole('button',{name:'Endgültig löschen',exact:true}).click();
    await page.getByRole('heading',{name:'Keine Zähler',exact:true}).waitFor();assert.deepEqual(calls[3].body,{expected_revision:3,confirm_delete:true});
    await page.getByLabel('Sprache',{exact:true}).selectOption('en');assert.equal(await page.title(),'Water Meter Reader');
  },{resumeReady:true});
});


test('approved marine theme, mark and favicon are legible at small dimensions in both modes',async()=>{
  await withPage(320,'en-US',async({page})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    const logo=page.locator('.brand-mark');assert.equal(await logo.getAttribute('aria-hidden'),'true');
    for(const mode of ['light','dark']){
      await page.emulateMedia({colorScheme:mode});
      assert.equal(await page.locator('html').getAttribute('data-theme'),mode);
      const shape=await logo.evaluate(svg=>({width:svg.getBoundingClientRect().width,name:svg.getAttribute('data-icon'),strokes:[...svg.children].map(path=>getComputedStyle(path).stroke),fills:[...svg.children].map(path=>getComputedStyle(path).fill)}));
      assert.equal(shape.width,24);assert.equal(shape.name,'meter');assert(shape.strokes.length>0&&shape.strokes.every(x=>x===(mode==='dark'?'rgb(128, 180, 244)':'rgb(36, 86, 154)')));assert(shape.fills.every(x=>x==='none'),'monochrome outline logo');
      const decoded=await page.locator('link[rel=icon]').evaluate(async link=>{const img=new Image();img.src=link.href;await img.decode();const canvas=document.createElement('canvas');canvas.width=16;canvas.height=16;const ctx=canvas.getContext('2d');ctx.drawImage(img,0,0,16,16);return {pixels:Array.from(ctx.getImageData(0,0,16,16).data).filter((value,i)=>i%4===3&&value>0).length,data:canvas.toDataURL('image/png')};});
      assert(decoded.pixels>25&&decoded.pixels<245,'16px icon must render a visible, non-solid mark');
      if(process.env.WMR_REDESIGN_SCREENSHOTS){await page.screenshot({path:`${process.env.WMR_REDESIGN_SCREENSHOTS}/workspace-${mode}-mobile.png`});await logo.screenshot({path:`${process.env.WMR_REDESIGN_SCREENSHOTS}/logo-${mode}-24.png`});await fs.writeFile(`${process.env.WMR_REDESIGN_SCREENSHOTS}/favicon-${mode}-16.png`,Buffer.from(decoded.data.split(',')[1],'base64'));}
      if(mode==='light')await page.getByRole('button',{name:'Toggle theme',exact:true}).click();
    }
  },{ingress:true});
});


test('meter menu never overwrites stale configuration or bypasses Home Assistant deletion guard',async()=>{
  await withPage(320,'en-US',async({page,calls,changeMeterName,haCalls})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    const action=()=>page.locator('.mobile-nav').getByRole('button',{name:'Meter actions: '+initial.name,exact:true});
    await action().click();await page.getByRole('button',{name:'Rename',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.getByLabel('Meter name',{exact:true}).fill('Stale rename');
    changeMeterName('Remote rename');await dialog.getByRole('button',{name:'Rename',exact:true}).click();
    await dialog.getByText('Change unavailable:',{exact:false}).waitFor();assert.equal(calls.length,1);assert.deepEqual(calls[0].body,{expected_revision:0,step:'source',name:'Stale rename'});
    await dialog.getByRole('button',{name:'Reload meter list'}).click();await page.getByRole('heading',{name:'Remote rename',exact:true}).waitFor();
    const remote=()=>page.locator('.mobile-nav').getByRole('button',{name:'Meter actions: Remote rename',exact:true});
    await remote().click();await page.getByRole('button',{name:'Resume',exact:true}).click();await dialog.getByRole('button',{name:'Resume',exact:true}).click();
    await page.locator('.detail-head').getByText('Scheduled active',{exact:true}).waitFor();
    await remote().click();await page.getByRole('button',{name:'Delete',exact:true}).click();
    await dialog.getByText('Global Home Assistant output must be disabled and its cleanup for this meter finished. Scheduled measurement attempts for this meter stop upon deletion.',{exact:true}).waitFor();
    await dialog.getByRole('button',{name:'Delete permanently',exact:true}).click();
    await dialog.getByText('Deletion unavailable:',{exact:false}).waitFor();assert.equal(calls.length,3);assert.equal(haCalls.length,0);assert.deepEqual(calls[2].body,{expected_revision:2,confirm_delete:true});
    await dialog.getByRole('button',{name:'Cancel',exact:true}).click();await page.getByRole('heading',{name:'Remote rename',exact:true}).waitFor();
  },{resumeReady:true,haSettings:{enabled:true,url:'mqtt://192.168.10.77',status:'pending'}});
});


test('manual update uses the guarded acquisition endpoint from the actual overview and ingress mount',async()=>{
  const attempt={observation_id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',status:'rejected',reason:'clock_unverified',candidate_raw_m3:null,optical_hint_m3:null,quality_ppm:null,consecutive_failures:1,completed_at_ms:1798636805000,has_diagnostic:false};
  await withPage(1200,'de-DE',async({page,calls,manualCalls,requests,changeMeterName})=>{
    await page.getByText('Noch keine bestätigte Messung',{exact:true}).waitFor();
    const update=page.getByRole('button',{name:'Jetzt Messwert aktualisieren',exact:true});assert.equal(await update.isEnabled(),true);assert.equal(manualCalls.length,0);
    // Another configuration revision after overview load must be fetched on the explicit click.
    changeMeterName('Renamed while open');
    await update.click();await page.getByText('Angefordert. Ein neu gespeicherter Versuch ist sichtbar; die Zuordnung zur Anforderung ist nicht bestätigt.',{exact:true}).waitFor();
    assert.match(await page.locator('.attempt-status').innerText(),/Diagnose, nicht bestätigt/);
    assert.deepEqual(manualCalls,[{expected_revision:1}]);assert.equal(calls.length,0);
    const post=requests.find(r=>r.path.endsWith('/reading/request-now'));assert.equal(post?.method,'POST');assert.equal(post.intent,'same-origin');
    assert.equal(await page.locator('.readout').filter({hasText:'Noch keine bestätigte Messung'}).count(),1);
    const box=await update.boundingBox(),readout=await page.locator('.readout').boundingBox();assert(box&&readout&&box.x>=readout.x&&Math.abs(box.y-readout.y)<40,'manual action should be beside the readout at desktop width');
  },{ingress:true,acquisitionEnabled:true,manualReading:{accepted:null,attempt}});
});


test('manual update has a readable beside-readout layout with wider translated fonts and stacks without clipping on narrow screens',async()=>{
  for(const [width,language] of [[1200,'de-DE'],[320,'de-DE'],[1200,'en-US'],[1440,'de-DE']])await withPage(width,language,async({page,calls,manualCalls})=>{
    const action=page.locator('.reading-update'),readout=page.locator('.readout');await action.waitFor();
    assert(await action.locator('.reading-reload-icon').isVisible());
    if(width>=1200){
      const lines=()=>action.evaluate(el=>{const text=[...el.childNodes].find(n=>n.nodeType===Node.TEXT_NODE);const range=document.createRange();range.selectNodeContents(text);return range.getClientRects().length;});
      assert.equal(await lines(),1,'desktop normal-font update label should use one line when there is room');
      // An enlarged translated label must also remain one line at a wider
      // desktop size; when room is limited, the stress check below requires
      // usable readout width and no clipping instead of forcing no wrapping.
      if(width===1440){await action.evaluate(el=>{el.style.fontSize='15px';});assert.equal(await lines(),1,'enlarged translated label fits a wider desktop');}
    }
    // Stress wider font metrics independent of the platform font fallback.
    await action.evaluate(el=>{el.style.fontSize='18px';});assert.equal(await action.evaluate(el=>getComputedStyle(el).fontSize),'18px');
    const {row,button,value,clipped}=await page.locator('.readout-actions').evaluate(el=>{
      const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width};};
      const button=el.querySelector('.reading-update');return {row:rect(el),button:rect(button),value:rect(el.querySelector('.readout')),clipped:el.scrollWidth>el.clientWidth+1||button.scrollWidth>button.clientWidth+1};
    });
    assert(!clipped,'translated update label must never clip or overflow');
    assert(button.right<=row.right+1&&value.right<=row.right+1);
    if(width>=1200){
      assert(value.width>=120,'button must not squeeze the empty readout into a narrow text column');
      assert(button.x>=value.right&&Math.abs(button.y-value.y)<40,'manual action should stay beside the desktop readout');
    }else assert(button.y>=value.bottom-1,'narrow viewport may stack the update action beneath the readout');
    await action.focus();assert.equal(await action.evaluate(el=>el===document.activeElement),true);
    assert.equal(await action.isEnabled(),true);assert.equal(calls.length+manualCalls.length,0);
  },{ingress:true,acquisitionEnabled:true});
});

test('reference proposals appear above the full preview in guided setup and independent editing at desktop and mobile widths',async()=>{
  for(const width of [1200,320])await withPage(width,'en-US',async({page,calls})=>{
    const assertAbove=async()=>{
      const area=page.locator('.reference-workspace');await area.waitFor();
      const positions=await area.evaluate(el=>{const box=x=>{const r=x.getBoundingClientRect();return {top:r.top,bottom:r.bottom,width:r.width};};return {area:box(el),proposal:box(el.querySelector('.proposal-panel')),preview:box(el.querySelector('[data-calibration-preview]'))};});
      assert(positions.proposal.bottom<=positions.preview.top,'proposal options must precede the image visually');
      assert(positions.proposal.width>=positions.area.width-4,'proposal section must span reference workspace');
    };
    await page.getByRole('button',{name:'New meter',exact:true}).click();await page.getByLabel('Upload JPEG reference').setInputFiles({name:'synthetic.jpg',mimeType:'image/jpeg',buffer:testJpeg});await page.locator('.reference-workspace svg').waitFor();await assertAbove();
    await page.getByRole('button',{name:'Cancel',exact:true}).click();await page.getByRole('tab',{name:'Configuration',exact:true}).click();await page.getByRole('button',{name:'2 Reference',exact:true}).click();await page.getByLabel('Upload JPEG reference').waitFor();await assertAbove();assert.equal(calls.length,0);
  });
});

test('existing baseline is separately disclosed, explicitly reviewed and only stored on Save',async()=>{
  await withPage(700,'en-US',async({page,calls})=>{
    await page.getByRole('button',{name:'New meter',exact:true}).click();
    await page.getByRole('button',{name:'Advanced setup',exact:true}).click();
    await page.locator('#camera-source:not([disabled])').waitFor();
    await page.getByLabel('Meter name',{exact:true}).fill('Baseline review fixture');
    await page.getByRole('button',{name:'Continue',exact:true}).click();
    await completeWizardGeometry(page);
    await page.getByLabel('Manual baseline (m³)').fill('0.000001');
    await page.getByLabel('Maximum rate (m³/h)',{exact:true}).fill('2');
    await page.getByLabel('Confirm geometry',{exact:true}).check();
    await page.getByLabel('Confirm baseline',{exact:true}).check();
    await page.getByRole('button',{name:'Add meter',exact:true}).click();
    await page.getByRole('heading',{name:'Baseline review fixture',exact:true}).waitFor();
    assert.equal(calls.length,1);
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    const disclosure=page.locator('#baseline-editor-summary');
    const baseline=page.getByLabel('Manual baseline (m³)',{exact:true});
    const review=page.locator('#review-baseline');
    const fresh=page.locator('#refresh-baseline');
    await disclosure.waitFor();
    assert.equal(await baseline.isVisible(),false);
    assert.equal(await page.getByRole('checkbox',{name:'Confirm baseline',exact:true}).count(),0);
    await disclosure.click();
    assert.equal(await baseline.isVisible(),true);
    await baseline.fill('0.000002');await review.click();
    assert.equal(await review.getAttribute('aria-pressed'),'true');
    assert.equal(calls.length,1,'editing and review must not write');
    await baseline.fill('0.000003');
    assert.equal(await review.getAttribute('aria-pressed'),'false');
    assert.equal(await fresh.getAttribute('aria-pressed'),'false');
    await page.getByText('Unsaved draft, not confirmed.',{exact:true}).waitFor();
    const save=async(n)=>{
      const response=page.waitForResponse(r=>r.request().method()==='PATCH'&&new URL(r.url()).pathname.endsWith('/configuration'));
      await page.getByRole('button',{name:'Save',exact:true}).click();await response;
      await page.locator('#review-baseline:not([disabled])').waitFor({state:'attached'});
      assert.equal(calls.length,n);
    };
    await save(2);
    assert.equal(calls[1].body.operation.baseline_m3,'0.000003');
    assert.equal(calls[1].body.confirm_baseline,false);
    assert.equal(Object.hasOwn(calls[1].body,'refresh_baseline'),false);
    if(!await baseline.isVisible())await disclosure.click();
    await review.click();
    assert.equal(calls.length,2);
    await save(3);
    assert.equal(calls[2].body.confirm_baseline,true);
    assert.equal(Object.hasOwn(calls[2].body,'refresh_baseline'),false);
    if(!await baseline.isVisible())await disclosure.click();
    await baseline.fill('0.000004');await fresh.click();
    assert.equal(await fresh.getAttribute('aria-pressed'),'true');
    assert.equal(await review.getAttribute('aria-pressed'),'false');
    assert.equal(calls.length,3,'fresh reset must not write before Save');
    await save(4);
    assert.equal(calls[3].body.operation.baseline_m3,'0.000004');
    assert.equal(calls[3].body.confirm_baseline,true);
    assert.equal(calls[3].body.refresh_baseline,true);
    assert.equal(calls[3].body.operation.enabled,false);
  },{empty:true});
});


test('baseline validation preserves explanatory copy and control geometry on narrow German and English views',async()=>{
  for(const [locale,config,save,error] of [
    ['de-DE','Konfiguration','Speichern','Gib einen gültigen nichtnegativen Dezimalwert mit höchstens sechs Nachkommastellen ein.'],
    ['en-US','Configuration','Save','Enter a valid nonnegative decimal with at most six fractional digits.']
  ])for(const font of [null,'Arial, sans-serif'])await withPage(320,locale,async({page,calls})=>{
    // Stress alternate platform text metrics as well as the actual UI font.
    if(font)await page.evaluate(value=>{document.body.style.fontFamily=value;},font);
    await page.getByRole('tab',{name:config,exact:true}).click();
    await page.locator('#baseline-editor-summary').click();
    const baseline=page.locator('#op-baseline_m3'),freshHelp=page.locator('#baseline-reset-status'),reviewStatus=page.locator('#baseline-review-status');
    // Use fixed document coordinates to avoid conflating viewport scrolling
    // with an actual movement of controls; the original viewport assertion
    // is preserved in the existing regression above.
    const control=page.getByRole('button',{name:save,exact:true});
    const box=el=>el.evaluate(n=>{const r=n.getBoundingClientRect();return {x:r.x+window.scrollX,y:r.y+window.scrollY+(n.closest('#meter-panel,.wizard')?.scrollTop??0),width:r.width,height:r.height};});
    const initialHelp=await freshHelp.innerText();
    const initialReview=await box(reviewStatus);
    const cleanPosition=await box(control);
    await baseline.fill('9223372036854.775808');
    const draftHelp=await freshHelp.innerText();
    const draftReview=await box(reviewStatus);
    assert.deepEqual(await box(control),cleanPosition,"draft feedback must not move form controls");
    await control.scrollIntoViewIfNeeded();const originalPosition=await control.boundingBox();
    await control.click();await page.getByText(error,{exact:true}).waitFor();
    assert.equal(calls.length,0);
    assert.equal(await freshHelp.innerText(),draftHelp,'validation must not swap the explanation for a differently wrapping string');
    assert.equal(draftHelp,initialHelp,'fresh reset help must remain stable when editing the baseline');
    assert.equal(draftReview.height,initialReview.height,'inline review feedback has reserved height');
    assert.deepEqual(await control.boundingBox(),originalPosition,'validation must not move form controls');
  });
});


test('active tab is the only content scroller with stationary tabs and reachable ends on desktop and mobile',async()=>{
  const attempts=Array.from({length:20},(_,i)=>({observation_id:`dddddddd-dddd-4ddd-8ddd-${String(i).padStart(12,'0')}`,status:'failed',reason:'camera_timeout',candidate_raw_m3:null,optical_hint_m3:null,quality_ppm:null,consecutive_failures:i+1,completed_at_ms:1798636805000+i*1000,has_diagnostic:false}));
  for(const ingress of [false,true])for(const width of [1200,320])await withPage(width,'en-US',async({page,calls})=>{
    await page.setViewportSize({width,height:540});
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    const panel=page.getByRole('tabpanel'),tabs=page.getByRole('tablist',{name:'Meter view'});
    async function scrollWithinTab(end){
      const tabBefore=await tabs.boundingBox();
      const headerBefore=await page.locator('.top').boundingBox();
      const layout=await panel.evaluate(el=>({client:el.clientHeight,total:el.scrollHeight,width:el.clientWidth,scrollWidth:el.scrollWidth}));
      assert(layout.client>0&&layout.total>layout.client,'active tab must be constrained and scrollable');
      assert(layout.scrollWidth<=layout.width+1,'active tab must not clip horizontally');
      assert.equal(await panel.getAttribute('tabindex'),'0');
      await panel.focus();await page.keyboard.press('PageDown');
      await page.waitForFunction(()=>document.querySelector('#meter-panel').scrollTop>0);
      await panel.evaluate(el=>el.scrollTop=el.scrollHeight);
      assert(await panel.evaluate(el=>el.scrollTop)>0);
      assert.equal(await page.evaluate(()=>window.scrollY),0,'document must not scroll');
      assert.equal(await page.locator('.detail').evaluate(el=>el.scrollTop),0,'outer meter shell must not scroll');
      assert.deepEqual(await tabs.boundingBox(),tabBefore,'tabs stay visible and stationary');
      assert.deepEqual(await page.locator('.top').boundingBox(),headerBefore,'application header stays stationary');
      const inner=await panel.boundingBox(),last=await end.boundingBox();
      assert(last&&inner&&last.y>=inner.y-1&&last.y+last.height<=inner.y+inner.height+1,'last control/row is reachable');
    }
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('button',{name:'Save',exact:true}).waitFor();
    await scrollWithinTab(page.getByRole('button',{name:'Save',exact:true}));
    const stepper=await page.getByRole('navigation',{name:'Configuration steps'}).boundingBox(),panelBox=await panel.boundingBox();
    assert(stepper&&panelBox&&stepper.y>=panelBox.y-1&&stepper.y<=panelBox.y+2,'configuration step navigation stays at the panel top');
    await page.getByRole('tab',{name:'History',exact:true}).click();
    await page.locator('.history-row').last().waitFor();
    assert.equal(await panel.evaluate(el=>el.scrollTop),0,'switching tabs starts at top');
    await scrollWithinTab(page.locator('.history-row > summary').last());
    await page.getByRole('tab',{name:'Overview',exact:true}).click();
    await page.getByText('No confirmed reading yet',{exact:true}).waitFor();
    assert.equal(await panel.evaluate(el=>el.scrollTop),0);
    assert.equal(calls.length,0);
  },{ingress,historyAttempts:attempts});
});


test('overview has one explicit update action and displays only server-reported next diagnostic timing',async()=>{
  const schedule={state:'scheduled',next_attempt_at_ms:1798636805000,next_attempt_in_ms:125000};
  await withPage(320,'de-DE',async({page,calls,manualCalls,requests})=>{
    await page.getByText('Noch keine bestätigte Messung',{exact:true}).waitFor();
    const panel=page.getByRole('tabpanel');
    await panel.getByRole('heading',{name:'Nächste Messung'}).waitFor();
    await panel.locator('.schedule-state').getByText('Geplant',{exact:true}).waitFor();
    const expected=await page.evaluate(ms=>{const value=new Date(ms),today=new Date();return new Intl.DateTimeFormat('de-AT',value.toDateString()===today.toDateString()?{timeStyle:'short'}:{dateStyle:'medium',timeStyle:'short'}).format(value)},schedule.next_attempt_at_ms);
    assert.equal(await panel.locator('.schedule-time').innerText(),expected);
    assert.doesNotMatch(await panel.locator('.schedule-status').innerText(),/2 Min|Server-Uhrzeit/);
    assert.equal(await panel.getByRole('button',{name:'Messstatus aktualisieren',exact:true}).count(),0);
    assert.equal(await panel.getByRole('button',{name:'Jetzt Messwert aktualisieren',exact:true}).count(),1);
    assert.equal(calls.length+manualCalls.length,0);
    assert(requests.every(r=>r.path!== '/api/v1/meters/'+initial.id+'/reading/request-now'));
  },{ingress:true,acquisitionEnabled:true,schedule});
});


test('live scheduler transitions reconcile meter header, navigation and guarded update in the same overview',async()=>{
  const paused={state:'paused',next_attempt_at_ms:null,next_attempt_in_ms:null};
  const scheduled={state:'scheduled',next_attempt_at_ms:null,next_attempt_in_ms:45000};
  await withPage(1200,'en-US',async({page,calls,manualCalls,setSchedule})=>{
    const manual=page.getByRole('button',{name:'Update reading now'}),status=page.locator('.schedule-status'),head=page.locator('.detail-head'),rail=page.locator('.desktop-nav .meter-nav[aria-current="true"]');
    await status.getByText('Paused',{exact:true}).waitFor();await head.getByText('Paused',{exact:true}).waitFor();assert(await manual.isDisabled());
    setSchedule(scheduled);await page.clock.runFor(30000);
    await status.getByText('Scheduled',{exact:true}).waitFor();await head.getByText('Scheduled active',{exact:true}).waitFor();await rail.getByText('Scheduled active',{exact:true}).waitFor();await page.locator('.reading-now button:not([disabled])').waitFor();
    setSchedule({state:'running',next_attempt_at_ms:null,next_attempt_in_ms:null});await page.clock.runFor(30000);
    await status.getByText('Running',{exact:true}).waitFor();assert(await manual.isDisabled());assert.match(await manual.getAttribute('title'),/already running/);
    setSchedule(paused);await page.clock.runFor(30000);
    await status.getByText('Paused',{exact:true}).waitFor();await head.getByText('Paused',{exact:true}).waitFor();await rail.getByText('Paused',{exact:true}).waitFor();assert(await manual.isDisabled());
    assert.equal(calls.length+manualCalls.length,0);assert.equal(await page.getByRole('button',{name:'Refresh reading status'}).count(),0);
  },{ingress:true,schedule:paused,clock:true});
});


test('workspace URL restores views and supports browser history on standalone and HA ingress',async()=>{
  const second="66666666-6666-4666-8666-666666666666";
  const first=initial.id,base=id=>`#/meter/${id}/`;
  for(const [width,ingress,indexPath] of [[1200,false,false],[320,true,true]]){
    await withPage(width,'en-US',async({page,requests,meterRecords,prefix})=>{
      const heading=name=>page.getByRole('heading',{name,exact:true}).waitFor();
      const hash=()=>new URL(page.url()).hash;
      const waitHash=value=>page.waitForFunction(value=>location.hash===value,value);
      const step=async(label,slug,id=second)=>{
        const node=page.getByRole('button',{name:label,exact:true});await node.waitFor();
        await page.waitForFunction(label=>[...document.querySelectorAll('.stepper button')].some(b=>b.textContent===label&&b.getAttribute('aria-current')==='step'),label);
        assert.equal(hash(),base(id)+'config/'+slug);
      };
      await heading('Second meter');await step('2 Reference','reference');
      for(const [label,slug] of [['1 Image source','source'],['3 Roller digits','digits'],['4 Analog dials','dials'],['5 Operation','operation']]){
        await page.getByRole('button',{name:label,exact:true}).click();await step(label,slug);
        await page.reload();await heading('Second meter');await step(label,slug);
      }
      await page.goBack();await step('4 Analog dials','dials');
      await page.goForward();await step('5 Operation','operation');
      await page.getByRole('tab',{name:'History',exact:true}).click();await waitHash(base(second)+'history');
      await page.reload();await heading('Second meter');assert.equal(await page.getByRole('tab',{name:'History',exact:true}).getAttribute('aria-selected'),'true');
      if(width<600)await page.getByLabel('Select water meter',{exact:true}).selectOption(first);
      else await page.locator('.meter-nav').filter({hasText:initial.name}).click();
      await heading(initial.name);assert.equal(hash(),base(first)+'overview');
      await page.goBack();await heading('Second meter');assert.equal(hash(),base(second)+'history');
      await page.goForward();await heading(initial.name);
      await page.getByRole('button',{name:'Home Assistant Integration',exact:true}).click();await heading('Home Assistant Integration');
      assert.equal(hash(),'#/settings/home-assistant');await page.reload();await heading('Home Assistant Integration');
      await page.goBack();await heading(initial.name);await page.goForward();await heading('Home Assistant Integration');
      assert.equal(new URL(page.url()).pathname,prefix+'/'+(indexPath?'index.html':''));
      // Wizard state is never serialized or resumed after reload, only its entry point.
      await page.getByRole('button',{name:'New meter',exact:true}).click();await heading('Set up water meter');
      await page.getByLabel('Meter name',{exact:true}).fill('Unsaved secret draft');assert.equal(hash(),'#/new');
      await page.reload();await heading('Set up water meter');assert.equal(await page.getByLabel('Meter name',{exact:true}).inputValue(),'');
      await page.goBack();await heading('Home Assistant Integration');await page.goForward();await heading('Set up water meter');
      assert.equal(await page.getByLabel('Meter name',{exact:true}).inputValue(),'');
      // A present, then deleted identity and unrecognized fragments are inert.
      meterRecords.delete(second);
      for(const invalid of [base(second)+'history',base(first)+'config/unknown', '#/meter/malicious/overview','#/settings/home-assistant?password=secret','#/meter/'+first+'/overview/extra']){
        await page.goto(page.url().split('#')[0]+invalid);await heading(initial.name);await waitHash(base(first)+'overview');
        assert.equal(await page.getByRole('tab',{name:'Overview',exact:true}).getAttribute('aria-selected'),'true');
      }
      assert.equal(requests.filter(r=>!['GET','HEAD'].includes(r.method)).length,0,'navigation and reload never write');
      assert(!requests.some(r=>r.path.includes('malicious')||r.path.includes('password')));
    },{second:true,ingress,indexPath,hash:base(second)+'config/reference'});
  }
});


test('workspace URL ignores obsolete detail responses and falls back when a listed meter disappears',async()=>{
  const second="66666666-6666-4666-8666-666666666666",base=id=>`#/meter/${id}/`;
  await withPage(320,'en-US',async({page,requests,meterRecords})=>{
    const heading=()=>page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    const navigate=hash=>page.evaluate(hash=>{location.hash=hash;},hash);
    const pending=()=>page.waitForFunction(()=>document.querySelector('.initial-loading')!==null);
    await heading();await navigate(base(second)+'config/digits');await pending();
    await navigate(base(initial.id)+'history');await heading();
    await page.waitForTimeout(500); // delayed obsolete detail must not repaint the newer route
    assert.equal(new URL(page.url()).hash,base(initial.id)+'history');
    assert.equal(await page.getByRole('tab',{name:'History',exact:true}).getAttribute('aria-selected'),'true');
    assert.equal(await page.getByRole('heading',{name:'Second meter',exact:true}).count(),0);
    // Collection still includes the removed meter; detail now returns 404.
    meterRecords.delete(second);await navigate(base(second)+'overview');await pending();await heading();
    assert.equal(new URL(page.url()).hash,base(initial.id)+'overview');
    assert.equal(await page.getByRole('option',{name:'Second meter',exact:true}).count(),0);
    assert.equal(requests.filter(r=>!['GET','HEAD'].includes(r.method)).length,0);
  },{second:true,detailDelay:{id:second,ms:350}});
  await withPage(320,'en-US',async({page,requests})=>{
    await page.getByRole('heading',{name:'No meters',exact:true}).waitFor();
    assert.equal(new URL(page.url()).hash,'#/meters');
    await page.getByRole('button',{name:'Home Assistant Integration',exact:true}).click();
    await page.getByRole('heading',{name:'Home Assistant Integration',exact:true}).waitFor();
    await page.goBack();await page.getByRole('heading',{name:'No meters',exact:true}).waitFor();
    assert.equal(new URL(page.url()).hash,'#/meters');
    assert.equal(requests.filter(r=>!['GET','HEAD'].includes(r.method)).length,0);
  },{empty:true,hash:base(second)+'history'});
});


test('workspace browser Back cannot redirect an explicit in-flight configuration save',async()=>{
  await withPage(320,'en-US',async({page,calls})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('button',{name:'1 Image source',exact:true}).click();
    await page.getByLabel('Meter name',{exact:true}).fill('Explicit saved name');
    const request=page.waitForRequest(r=>r.method()==='PATCH'&&r.url().endsWith('/configuration'));
    await page.getByRole('button',{name:'Save assignment',exact:true}).click();await request;
    await page.goBack();
    await page.getByRole('heading',{name:'Explicit saved name',exact:true}).waitFor();
    assert.equal(new URL(page.url()).hash,`#/meter/${initial.id}/config/source`);
    assert.equal(await page.getByRole('button',{name:'1 Image source',exact:true}).getAttribute('aria-current'),'step');
    assert.deepEqual(calls,[{method:'PATCH',body:{expected_revision:0,step:'source',name:'Explicit saved name'}}]);
  },{configPatchDelay:600});
});


test('workspace settings route remains accessible after a failed meter list and returning retries the list',async()=>{
  await withPage(320,'en-US',async({page,requests})=>{
    await page.getByRole('heading',{name:'Home Assistant Integration',exact:true}).waitFor();
    assert.equal(new URL(page.url()).hash,'#/settings/home-assistant');
    await page.evaluate(id=>{location.hash=`#/meter/${id}/history`;},initial.id);
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    assert.equal(await page.getByRole('tab',{name:'History',exact:true}).getAttribute('aria-selected'),'true');
    assert.equal(requests.filter(r=>r.path==='/api/v1/meters'&&r.method==='GET').length,2);
    assert.equal(requests.filter(r=>!['GET','HEAD'].includes(r.method)).length,0);
  },{failList:true,hash:'#/settings/home-assistant'});
});


test('History diagnostic graph uses exact retained totals, local ranges, actual point details and state-preserving refresh',async()=>{
  const h=3600000;
  for(const [width,language,ingress,dark] of [[1200,'en-US',false,false],[320,'de-DE',true,true]])await withPage(width,language,async({page,calls,requests,setChartData})=>{
    const de=language==='de-DE',id=initial.id,now=await page.evaluate(()=>Date.now());
    const values=[[-8*24*h,'288.8'],[-6*24*h,'288.81'],[-23*h,'288.82'],[-5*h,'288.83'],[-5*h+300000,'288.831'],[-h,'288.85'],[-h+300000,'288.851'],[-h+600000,'288.853']];
    const points=values.map(([dt,raw_m3])=>({observed_at_ms:now+dt,raw_m3,break_before:false}));
    setChartData(id,{meter_id:id,points});
    await page.getByText(de?'Noch keine bestätigte Messung':'No confirmed reading yet',{exact:true}).waitFor();
    assert.equal(await page.locator('.reading-chart').count(),0);assert.equal(requests.filter(r=>r.path.endsWith('/reading-series')).length,0);
    assert.equal(await page.locator('html').getAttribute('data-theme'),dark?'dark':'light');
    await page.getByRole('tab',{name:de?'Verlauf':'History',exact:true}).click();
    const chart=page.locator('.reading-chart'),plot=chart.locator('svg'),detail=chart.locator('.reading-chart-announcement'),coverage=chart.locator('.reading-chart-coverage');
    const total=(v)=>de?v.replace('.',',')+' m³':v+' m³';
    await detail.getByText(new RegExp(total('288.853').replace(/[.*+?^${}()|[\]\\]/g,'\\$&'))).waitFor({state:'attached'});
    assert.equal(await chart.getByRole('button',{name:'24 h',exact:true}).getAttribute('aria-pressed'),'true');
    assert.match(await coverage.innerText(),/6 .*8/);assert(await chart.locator('.reading-chart-line').isVisible());
    await page.waitForFunction(()=>document.querySelector('.reading-chart-svg').viewBox.baseVal.width===Math.max(240,Math.round(document.querySelector('.reading-chart-svg').getBoundingClientRect().width)));
    assert.equal((await chart.locator('.reading-chart-line').getAttribute('d')).match(/M/g).length,2,'long actual gap must break the line');
    assert.equal(await chart.locator('.reading-chart-line').evaluate(el=>getComputedStyle(el).stroke),dark?'rgb(128, 180, 244)':'rgb(36, 86, 154)');
    const legend=chart.getByRole('group',{name:de?'Legende':'Legend'});assert(await legend.getByText(de?'Bestätigte Messungen':'Confirmed readings',{exact:true}).isVisible());assert(await legend.getByText(de?'Lücke ohne bestätigte Messung':'Gap without confirmed readings',{exact:true}).isVisible());
    assert(await chart.locator('.reading-chart-measured-band').isVisible());assert(await chart.locator('.reading-chart-gap-band').isVisible());
    assert.equal(await chart.locator('.reading-chart-measured-band').evaluate(el=>getComputedStyle(el).fill),dark?'rgb(133, 215, 164)':'rgb(31, 105, 66)');
    assert.equal(await chart.locator('.reading-chart-gap-fill').evaluate(el=>getComputedStyle(el).fill),dark?'rgb(255, 173, 178)':'rgb(163, 45, 57)');
    assert.equal(await chart.locator('.reading-chart-gap-hatch').count(),1);
    assert(await chart.evaluate(el=>Boolean(el.compareDocumentPosition(document.querySelector('.history-content select'))&Node.DOCUMENT_POSITION_FOLLOWING)));
    await chart.getByRole('button',{name:'6 h',exact:true}).click();assert.match(await coverage.innerText(),/5 .*8/);
    await plot.focus();await page.keyboard.press('Home');assert.match(await detail.innerText(),new RegExp(total('288.83').replace('.','\\.')));
    const firstBox=await chart.locator('.reading-chart-selected').boundingBox();await page.keyboard.press('End');assert.match(await detail.innerText(),new RegExp(total('288.853').replace('.','\\.')));
    await page.mouse.move(firstBox.x+firstBox.width/2,firstBox.y+firstBox.height/2);assert.match(await detail.innerText(),new RegExp(total('288.83').replace('.','\\.')));
    await chart.getByRole('button',{name:de?'Alle':'All',exact:true}).click();assert.match(await coverage.innerText(),/^8 /);await plot.focus();await page.keyboard.press('Home');assert.match(await detail.innerText(),new RegExp(total('288.8').replace('.','\\.')));
    await chart.getByRole('button',{name:de?'7 Tage':'7 d',exact:true}).click();assert.match(await coverage.innerText(),/7 .*8/);
    const newest={observed_at_ms:now-1000,raw_m3:'288.854',break_before:false};setChartData(id,{meter_id:id,points:[...points,newest]});
    const refresh=page.getByRole('button',{name:de?'Angezeigte Daten aktualisieren':'Refresh displayed data',exact:true});await page.locator('.meter-data-refresh:not([disabled])').waitFor();await refresh.click();
    await detail.getByText(new RegExp(total('288.854').replace('.','\\.'))).waitFor({state:'attached'});assert.equal(await chart.getByRole('button',{name:de?'7 Tage':'7 d',exact:true}).getAttribute('aria-pressed'),'true');
    const later={observed_at_ms:now+20000,raw_m3:'288.855',break_before:false};setChartData(id,{meter_id:id,points:[...points,newest,later]});await page.clock.runFor(30000);await detail.getByText(new RegExp(total('288.855').replace('.','\\.'))).waitFor({state:'attached'});
    // A malformed foreign response can neither replace this graph nor mark
    // the independent History readback stale. Previous graph is labeled stale.
    setChartData(id,{meter_id:'66666666-6666-4666-8666-666666666666',points:[{observed_at_ms:now,raw_m3:'9999',break_before:false}]});await refresh.click();
    await chart.locator('.reading-chart-status').getByText(de?'Graph konnte nicht aktualisiert werden. Zuletzt geladene Messungen.':'Graph refresh failed. Showing previously fetched readings.',{exact:true}).waitFor();
    assert.match(await detail.innerText(),new RegExp(total('288.855').replace('.','\\.')));assert.doesNotMatch(await chart.innerText(),/9999/);await page.locator('.meter-data-refresh:not([disabled])').waitFor();
    assert.equal(await page.locator('.meter-data-refresh').getAttribute('data-refresh-state'),'ready');assert.equal(calls.length,0);
  },{ingress,clock:true,colorScheme:dark?'dark':'light'});
});

test('History graph aborts detached meter request, shows honest unavailable and no-data or single-point states, and never fetches in Overview',async()=>{
  const first=initial.id,second='66666666-6666-4666-8666-666666666666',rangePath=id=>'/api/v1/meters/'+id+'/reading-series';
  await withPage(320,'en-US',async({page,calls,requests,setChartData})=>{
    const now=await page.evaluate(()=>Date.now());setChartData(first,{meter_id:first,points:[{observed_at_ms:now-1000,raw_m3:'12345.6',break_before:false}]});setChartData(second,{meter_id:second,points:[{observed_at_ms:now,raw_m3:'invalid',break_before:false}]});
    const oldRequest=page.waitForRequest(r=>r.url().endsWith(rangePath(first)));await page.getByRole('tab',{name:'History',exact:true}).click();await oldRequest;
    const aborted=page.waitForEvent('requestfailed',{predicate:r=>r.url().endsWith(rangePath(first))});await page.getByLabel('Select water meter',{exact:true}).selectOption(second);
    assert.match((await aborted).failure()?.errorText??'',/ERR_ABORTED/);await page.getByText('No confirmed reading yet',{exact:true}).waitFor();assert.equal(await page.locator('.reading-chart').count(),0);
    await page.getByRole('tab',{name:'History',exact:true}).click();const chart=page.locator('.reading-chart');await chart.getByText('Reading trend unavailable.',{exact:true}).waitFor();
    assert.equal(await chart.locator('.reading-chart-selected').count(),0);assert.doesNotMatch(await chart.innerText(),/12345|invalid/);
    const older={observed_at_ms:now-2*86400000,raw_m3:'3.1',break_before:false};setChartData(second,{meter_id:second,points:[older]});
    await page.getByRole('button',{name:'Refresh displayed data',exact:true}).click();await chart.getByText('No readings in this range',{exact:true}).waitFor();assert.equal(await chart.locator('.reading-chart-selected').count(),0);
    await chart.getByRole('button',{name:'All',exact:true}).click();await chart.getByText('Only one reading in this range.',{exact:true}).waitFor();assert.match(await chart.locator('.reading-chart-announcement').innerText(),/3\.1 m³/);assert.equal(await chart.locator('.reading-chart-line').count(),0);assert.equal(await chart.locator('.reading-chart-measured-band,.reading-chart-gap-band').count(),0);
    await page.getByRole('tab',{name:'Overview',exact:true}).click();await page.getByText('No confirmed reading yet',{exact:true}).waitFor();const before=requests.filter(r=>r.path.endsWith('/reading-series')).length;await page.clock.runFor(30000);assert.equal(requests.filter(r=>r.path.endsWith('/reading-series')).length,before);assert.equal(await page.locator('.reading-chart').count(),0);assert.equal(calls.length,0);
  },{second:true,ingress:true,clock:true,chartDelay:{id:first,ms:1500}});
});


test('History chart regular local ticks remain legible responsively and distinguish repeated DST times',async()=>{
  let desktopCount;
  for(const [width,ingress] of [[1440,false],[320,true]])await withPage(width,'de-DE',async({page,calls,setChartData})=>{
    const id=initial.id,to=Date.parse('2026-02-18T18:05:00+01:00'),from=Date.parse('2026-02-18T15:25:00+01:00');
    await page.clock.setFixedTime(new Date(to+600000));
    setChartData(id,{meter_id:id,points:[{observed_at_ms:from,raw_m3:'288.85',break_before:false},{observed_at_ms:from+300000,raw_m3:'288.851',break_before:false},{observed_at_ms:to-300000,raw_m3:'288.852',break_before:false},{observed_at_ms:to,raw_m3:'288.853',break_before:false}]});
    await page.getByRole('tab',{name:'Verlauf',exact:true}).click();const chart=page.locator('.reading-chart'),ticks=chart.locator('.reading-chart-time-tick');
    await chart.locator('.reading-chart-announcement').getByText(/288,853/).waitFor({state:'attached'});await page.waitForFunction(()=>document.querySelector('.reading-chart-svg').viewBox.baseVal.width===Math.max(240,Math.round(document.querySelector('.reading-chart-svg').getBoundingClientRect().width)));
    const localTicks=await ticks.allTextContents();
    if(width===1440){desktopCount=localTicks.length;assert(localTicks.includes('15:30')&&localTicks.includes('18:00'));assert(desktopCount>=6);}else{assert(localTicks.length<desktopCount);assert(localTicks.length>=1);}
    let lastRight=-1;for(const tick of await ticks.evaluateAll(nodes=>nodes.map(el=>({time:Number(el.dataset.timeMs),x:el.getBoundingClientRect().x,right:el.getBoundingClientRect().right})))){assert(tick.time>=from&&tick.time<=to);assert(tick.x>=0&&tick.right<=width);assert(tick.x>=lastRight,'tick labels must not overlap');lastRight=tick.right;}
    assert(await chart.locator('.reading-chart-gap-band').count()===1);
    // October transition in Europe/Vienna: 02:00 happens twice. Both ticks
    // must use actual elapsed time with distinct local UTC offsets.
    if(width===1440){
      const a=Date.parse('2026-10-25T01:45:00+02:00'),b=Date.parse('2026-10-25T03:15:00+01:00');
      await page.clock.setFixedTime(new Date(b+600000));setChartData(id,{meter_id:id,points:[{observed_at_ms:a,raw_m3:'288.85',break_before:false},{observed_at_ms:b,raw_m3:'288.86',break_before:false}]});
      await page.getByRole('button',{name:'Angezeigte Daten aktualisieren',exact:true}).click();await chart.locator('.reading-chart-announcement').getByText(/288,86/).waitFor({state:'attached'});
      const labels=await ticks.allTextContents();assert(labels.some(l=>l.includes('02:00')&&l.includes('+2')));assert(labels.some(l=>l.includes('02:00')&&l.includes('+1')));assert.equal(new Set(labels).size,labels.length);await chart.locator('svg').focus();await page.keyboard.press('Home');assert.match(await chart.locator('.reading-chart-announcement').innerText(),/GMT\+2/);await page.keyboard.press('End');assert.match(await chart.locator('.reading-chart-announcement').innerText(),/GMT\+1/);
    }
    assert.equal(calls.length,0);
  },{ingress,clock:true,timezoneId:'Europe/Vienna'});
});


test('History chart tooltip anchors exact retained point on hover, keyboard and touch without layout shifts',async()=>{
  for(const [width,language,ingress,touch] of [[1200,'en-US',false,false],[320,'de-DE',true,true]])await withPage(width,language,async({page,calls,setChartData})=>{
    const de=language==='de-DE',id=initial.id,a=Date.parse('2026-10-25T02:05:07.123+02:00'),b=Date.parse('2026-10-25T02:05:07.456+01:00');
    await page.clock.setFixedTime(new Date(b+600000));setChartData(id,{meter_id:id,points:[{observed_at_ms:a,raw_m3:'288.853001',break_before:false},{observed_at_ms:b,raw_m3:'288.853002',break_before:false}]});
    await page.getByRole('tab',{name:de?'Verlauf':'History',exact:true}).click();
    const chart=page.locator('.reading-chart'),plot=chart.locator('svg'),tooltip=chart.locator('.reading-chart-tooltip'),marker=chart.locator('.reading-chart-selected');
    await marker.waitFor();await page.waitForFunction(()=>document.querySelector('.reading-chart-svg').viewBox.baseVal.width===Math.max(240,Math.round(document.querySelector('.reading-chart-svg').getBoundingClientRect().width)));
    assert.equal(await tooltip.count(),1);assert.equal(await tooltip.isVisible(),false);assert.equal(await chart.locator('.reading-chart-detail').count(),0);
    const before=await chart.boundingBox(),latest=await marker.boundingBox();
    if(touch)await page.touchscreen.tap(latest.x+latest.width/2,latest.y+latest.height/2);else await page.mouse.move(latest.x+latest.width/2,latest.y+latest.height/2);
    await tooltip.waitFor();assert.match(await tooltip.innerText(),/25.*(?:Oct|Okt|10).*2026/);assert.match(await tooltip.innerText(),/02:05:07[.,]456/);assert.match(await tooltip.innerText(),/GMT\+1/);assert.match(await tooltip.innerText(),de?/288,853002/:/288\.853002/);
    const announcement=chart.locator('.reading-chart-announcement');assert.match(await announcement.textContent(),/GMT\+1/);assert.equal(await plot.getAttribute('aria-describedby'),await announcement.getAttribute('id'));assert.equal(await tooltip.evaluate(el=>getComputedStyle(el).pointerEvents),'none');
    const tip=await tooltip.boundingBox();assert(tip.x>=0&&tip.x+tip.width<=width&&tip.y>=0&&tip.y+tip.height<=900,'tooltip stays within viewport');
    assert.deepEqual(await chart.boundingBox(),before,'tooltip must not shift history layout');
    if(touch){await page.touchscreen.tap(1,1);assert.equal(await tooltip.isVisible(),false);}else{await page.keyboard.press('Escape');assert.equal(await tooltip.isVisible(),false,'Escape dismisses hover even without chart focus');}
    await plot.focus();await page.keyboard.press('Home');assert.match(await tooltip.innerText(),/02:05:07[.,]123/);assert.match(await tooltip.innerText(),/GMT\+2/);assert.match(await tooltip.innerText(),de?/288,853001/:/288\.853001/);
    const first=await marker.boundingBox(),firstTip=await tooltip.boundingBox();assert(firstTip.x>=0&&firstTip.x+firstTip.width<=width&&firstTip.y>=0&&firstTip.y+firstTip.height<=900,'first-point tooltip stays within viewport');await page.keyboard.press('Escape');assert.equal(await tooltip.isVisible(),false);
    if(!touch){await page.mouse.move((first.x+latest.x)/2,(first.y+latest.y)/2);assert.equal(await tooltip.isVisible(),false,'hovering an empty gap must not invent a point');await page.mouse.move(first.x+first.width/2,first.y+first.height/2);await tooltip.waitFor();assert.match(await tooltip.innerText(),/GMT\+2/);await page.mouse.move(1,1);assert.equal(await tooltip.isVisible(),false);await page.mouse.move(first.x+first.width/2,first.y+first.height/2);await tooltip.waitFor();await page.setViewportSize({width:width-20,height:900});await tooltip.waitFor({state:'hidden'});await page.setViewportSize({width,height:900});assert.equal(await tooltip.isVisible(),false);}
    await page.waitForFunction(()=>document.querySelector('.reading-chart-svg').viewBox.baseVal.width===Math.max(240,Math.round(document.querySelector('.reading-chart-svg').getBoundingClientRect().width)));assert.deepEqual(await chart.boundingBox(),before);await plot.focus();await page.keyboard.press('Home');await tooltip.waitFor();await chart.getByRole('button',{name:'6 h',exact:true}).click();assert.equal(await tooltip.isVisible(),false,'range change clears tooltip');assert.equal(calls.length,0);
  },{ingress,clock:true,timezoneId:'Europe/Vienna',hasTouch:touch});
});

const portableSeed={schema:1,name:'Imported synthetic',camera:{name:'Synthetic camera',url:'http://192.168.10.8/snapshot.jpg',requires_credentials:true},
  reference_jpeg_base64:testJpeg.toString('base64'),orientation:{quarter_turns:1,fine_millidegrees:0},
  digits:[{rect:{x:0,y:0,width:500000,height:1000000},exponent:0}],
  dials:[{rect:{x:500000,y:0,width:500000,height:1000000},exponent:-1,center:{x:750000,y:500000},zero:{x:750000,y:0},direction:'cw'}],
  operation:{baseline_m3:'2.3',interval_seconds:300,frames_per_attempt:3,retry_count:2,max_rate_m3_per_hour:'1',rollover_capacity_m3:'10'}};
const portableLabels={
  de:{menu:'Zähleraktionen: ',export:'Konfiguration exportieren',area:'Portable Konfiguration',close:'Schließen',newMeter:'Neuer Zähler',import:'Konfiguration importieren',paste:'Konfiguration einfügen',preview:'Vorschau prüfen',use:'Im Assistenten übernehmen',next:'Weiter',commit:'Neuen Zähler importieren',create:'Zähler hinzufügen',user:'Kamera Benutzername',pass:'Kamera Passwort',cancel:'Abbrechen'},
  en:{menu:'Meter actions: ',export:'Export configuration',area:'Portable configuration',close:'Close',newMeter:'New meter',import:'Import configuration',paste:'Paste configuration',preview:'Validate preview',use:'Use in setup',next:'Continue',commit:'Import new meter',create:'Add meter',user:'Camera username',pass:'Camera password',cancel:'Cancel'}
};
async function beginImported(page,labels,document=portableSeed,{fromFile=false}={}){
  await page.getByRole('button',{name:labels.import,exact:true}).click();
  const dialog=page.getByRole('dialog');
  if(fromFile)await dialog.getByLabel("Configuration file").setInputFiles({name:"synthetic.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(document))});
  else await dialog.getByLabel(labels.paste).fill(JSON.stringify(document));
  assert(await dialog.getByRole('button',{name:labels.use}).isDisabled());
  await dialog.getByRole('button',{name:labels.preview}).click();await dialog.getByText(document.name,{exact:true}).waitFor();
  await dialog.getByRole('button',{name:labels.use}).click();await dialog.waitFor({state:'detached'});
}
async function advanceImported(page,labels){
  for(let i=0;i<4;i++)await page.getByRole('button',{name:labels.next,exact:true}).click();
  await page.locator('#confirm-geometry').check();await page.locator('#confirm-baseline').check();
}
test('portable export and editable import through ordinary wizard stay local in DE and mobile EN ingress',async()=>{
  for(const [width,locale,labels] of [[1200,'de-DE',portableLabels.de],[340,'en-US',portableLabels.en]]){
    await withPage(width,locale,async({page,calls,requests,meterRecords})=>{
      await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
      const nav=page.locator(width<620?'.mobile-nav':'.desktop-nav');
      assert.equal(await nav.getByRole('button',{name:labels.import,exact:true}).count(),0);
      await nav.getByRole('button',{name:labels.menu+initial.name,exact:true}).click();await page.getByRole('button',{name:labels.export,exact:true}).click();
      const dialog=page.getByRole('dialog');await dialog.getByLabel(labels.area).waitFor();await page.waitForFunction(()=>document.querySelector('.portable-dialog textarea')?.value?.startsWith('{'));
      assert.deepEqual(JSON.parse(await dialog.getByLabel(labels.area).inputValue()),portableSeed);
      const download=page.waitForEvent("download");await dialog.getByRole("button",{name:locale==="de-DE"?"Datei speichern":"Download file"}).click();assert.equal((await download).suggestedFilename(),"meter-configuration.json");
      await dialog.getByRole('button',{name:labels.close}).click();
      await nav.getByRole('button',{name:labels.newMeter,exact:true}).click();
      await beginImported(page,labels,portableSeed,{fromFile:locale==="en-US"});
      assert.equal(calls.length,1);assert(!("credentials" in calls[0].body));assert.equal(meterRecords.size,1);
      assert.equal(await page.locator('#meter-name').inputValue(),portableSeed.name);
      assert.equal(await page.locator('#import-camera-name').inputValue(),portableSeed.camera.name);
      assert.equal(await page.locator('#import-camera-url').inputValue(),portableSeed.camera.url);
      assert.equal(await page.locator('#import-camera-auth').inputValue(),'required');
      await page.locator('#meter-name').fill('Edited imported meter');
      await page.locator('#import-camera-name').fill('Edited source');
      await page.locator('#import-camera-url').fill('http://192.168.10.8/changed.jpg');
      await page.getByRole('button',{name:labels.next,exact:true}).click();
      assert(await page.getByRole('button',{name:locale==="de-DE"?"Kamerabild als Referenz laden":"Capture reference image"}).isDisabled());
      assert.equal(await page.locator('#fine-angle').inputValue(),"0");
      assert(await page.locator('.calibration-canvas').count());
      await page.getByRole('button',{name:labels.next,exact:true}).click();
      assert.equal(await page.locator('#region-exponent').inputValue(),'0');
      assert.equal(await page.locator('#region-width').inputValue(),'50');
      await page.locator('#region-width').fill('45');
      await page.getByRole('button',{name:labels.next,exact:true}).click();
      assert.equal(await page.locator('#region-exponent').inputValue(),'-1');
      assert.equal(await page.locator('#dial-direction').inputValue(),'cw');
      await page.locator('#dial-direction').selectOption('ccw');
      await page.getByRole('button',{name:labels.next,exact:true}).click();
      assert.equal(await page.locator('#op-interval_seconds').inputValue(),'300');
      assert.equal(await page.locator('#op-baseline_m3').inputValue(),locale==="de-DE"?'2,3':'2.3');
      assert.equal(await page.locator('#op-rollover_capacity_m3').inputValue(),'10');
      await page.locator('#op-baseline_m3').fill(locale==="de-DE"?'2,4':'2.4');
      await page.locator('#op-interval_seconds').fill('600');
      assert(!await page.locator('#confirm-geometry').isChecked());assert(!await page.locator('#confirm-baseline').isChecked());
      assert(await page.locator('#include-ha').isDisabled());assert(!await page.locator('#include-ha').isChecked());
      await page.getByRole('button',{name:labels.create,exact:true}).click();assert.equal(calls.length,1);
      await page.locator('#confirm-geometry').check();await page.getByRole('button',{name:labels.create,exact:true}).click();assert.equal(calls.length,1);
      await page.locator('#confirm-baseline').check();await page.getByRole('button',{name:labels.create,exact:true}).click();
      await dialog.getByText('Edited imported meter',{exact:true}).waitFor();assert.equal(calls.length,2);
      assert.deepEqual(calls[1].body,{...portableSeed,name:'Edited imported meter',camera:{...portableSeed.camera,name:'Edited source',url:'http://192.168.10.8/changed.jpg'},
        digits:[{...portableSeed.digits[0],rect:{...portableSeed.digits[0].rect,width:450000}}],dials:[{...portableSeed.dials[0],direction:'ccw'}],
        operation:{...portableSeed.operation,baseline_m3:'2.4',interval_seconds:600}});
      assert(await dialog.getByRole('button',{name:labels.commit}).isDisabled());assert.equal(meterRecords.size,1);
      assert(!requests.some(r=>r.path.includes('/capture')||r.path==='/api/v1/sources'&&r.method==='POST'||r.path==='/api/v1/meters/setup'&&r.method==='POST'));
      await dialog.locator('input[type=checkbox]').check();await dialog.getByRole('button',{name:labels.commit}).click();assert.equal(calls.length,2);
      await dialog.getByLabel(labels.user).fill('test-user');await dialog.getByLabel(labels.pass).fill('test-password');
      await dialog.getByRole('button',{name:labels.commit}).click();await page.getByRole('heading',{name:'Edited imported meter',exact:true}).waitFor();
      assert.equal(calls.length,3);assert.equal(calls[2].body.confirm_new,true);assert.equal(calls[2].body.confirm_calibration,true);assert.equal(calls[2].body.confirm_baseline,true);
      assert.equal(calls[2].body.acknowledge_conflicts,true);assert.equal(calls[2].body.credentials.password,'test-password');
      assert(!await page.locator('.portable-dialog').count());assert(page.url().includes('/overview'));assert.equal(meterRecords.size,2);
    },{portable:portableSeed,ingress:true});
  }
});
test('invalid input and cancelling imported wizard do not create a meter or source',async()=>{
  const labels=portableLabels.en;
  await withPage(340,'en-US',async({page,calls,requests,meterRecords})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    await page.locator('.mobile-nav').getByRole('button',{name:labels.newMeter,exact:true}).click();
    await page.getByRole('button',{name:labels.import,exact:true}).click();const dialog=page.getByRole('dialog');
    await dialog.getByLabel(labels.paste).fill('{broken');await dialog.getByRole('button',{name:labels.preview}).click();
    await dialog.getByText('Configuration invalid or unavailable.',{exact:true}).waitFor();
    assert(await dialog.getByRole('button',{name:labels.use}).isDisabled());
    await dialog.getByRole('button',{name:labels.close}).click();
    await beginImported(page,labels);
    await page.getByRole('button',{name:labels.next,exact:true}).click();
    await page.getByRole('button',{name:labels.cancel,exact:true}).click();await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    assert.equal(meterRecords.size,1);assert(!calls.some(c=>c.path?.endsWith('/import')));
    assert(!requests.some(r=>r.path.includes('/capture')||r.path==='/api/v1/sources'&&r.method==='POST'));
  },{portable:portableSeed,ingress:true});
});
test('final import conflict preserves editable draft and new preview is required',async()=>{
  const labels=portableLabels.en;let refuse=true;
  await withPage(1200,'en-US',async({page,calls,meterRecords})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();await page.locator('.desktop-nav').getByRole('button',{name:labels.newMeter,exact:true}).click();
    await beginImported(page,labels,{...portableSeed,camera:{...portableSeed.camera,requires_credentials:false}});
    await advanceImported(page,labels);await page.getByRole('button',{name:labels.create,exact:true}).click();
    const dialog=page.getByRole('dialog');
    await dialog.getByText('Validated. Nothing has been saved.').waitFor();
    assert(!await dialog.getByLabel(labels.user).isVisible());await dialog.locator('input[type=checkbox]').check();await dialog.getByRole('button',{name:labels.commit}).click();
    await dialog.getByText(/Import refused/).waitFor();assert.equal(meterRecords.size,1);assert(await dialog.getByRole('button',{name:labels.commit}).isDisabled());
    await dialog.getByRole('button',{name:labels.close}).click();refuse=false;
    assert.equal(await page.locator('#op-baseline_m3').inputValue(),'2.3');
    await page.getByRole('button',{name:labels.create,exact:true}).click();await dialog.getByText('Validated. Nothing has been saved.').waitFor();
    assert(await dialog.getByRole('button',{name:labels.commit}).isDisabled());await dialog.locator('input[type=checkbox]').check();
    await dialog.getByRole('button',{name:labels.commit}).click();await page.getByRole('heading',{name:portableSeed.name,exact:true}).waitFor();
    assert.equal(calls.filter(c=>c.path==='/api/v1/meters/import/preview').length,3);assert.equal(calls.at(-1).body.credentials,null);
  },{portable:portableSeed,portableRefuse:()=>refuse});
});
test('portable confirmation retains busy fence and uncertain Escape reloads meter list',async()=>{
  const labels=portableLabels.en,portable={...portableSeed,name:'Held import'};
  let release,entered;const gate=new Promise(resolve=>release=resolve),started=new Promise(resolve=>entered=resolve);
  try{await withPage(340,'en-US',async({page,calls,requests})=>{
    await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();await page.locator('.mobile-nav').getByRole('button',{name:labels.newMeter,exact:true}).click();
    await beginImported(page,labels,portable);await advanceImported(page,labels);await page.getByRole('button',{name:labels.create,exact:true}).click();
    const dialog=page.getByRole('dialog'),submit=dialog.getByRole('button',{name:labels.commit}),ack=dialog.locator('input[type=checkbox]'),user=dialog.getByLabel(labels.user),pass=dialog.getByLabel(labels.pass);
    await dialog.getByText('Held import',{exact:true}).waitFor();
    await user.fill('fixture-user');await pass.fill('fixture-password');await ack.check();await submit.click();await started;
    try{assert(await ack.isDisabled());assert(await user.isDisabled());assert(await pass.isDisabled());assert(await submit.isDisabled());
      await ack.evaluate(el=>{el.checked=false;el.dispatchEvent(new Event('change',{bubbles:true}));el.checked=true;el.dispatchEvent(new Event('change',{bubbles:true}));});
      assert(await submit.isDisabled());await submit.evaluate(el=>el.click());await page.keyboard.press('Escape');assert(await dialog.isVisible());assert.equal(calls.filter(c=>c.path.endsWith('/import')).length,1);
    }finally{release();}
    await dialog.getByText(/Import status uncertain/).waitFor();const before=requests.filter(r=>r.path=='/api/v1/meters'&&r.method=='GET').length;
    assert(await submit.isDisabled());await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});await page.getByRole('heading',{name:initial.name,exact:true}).waitFor();
    assert(requests.filter(r=>r.path==='/api/v1/meters'&&r.method==='GET').length>before);assert.equal(calls.filter(c=>c.path.endsWith('/import')).length,1);
  },{portable,portableHold:()=>{entered();return gate;},portableCommitError:true,ingress:true});}finally{release();}
});

// The supplied icon set is local, accessible, and independent of app state.
test('shared Water Meter icons retain navigation text, currentColor and accessible hidden semantics',async()=>{
  for(const width of [1440,320])await withPage(width,'en-US',async({page,calls,manualCalls})=>{
    const toolbar=page.getByRole('tablist',{name:'Meter view'});
    await toolbar.waitFor();
    const icons=await toolbar.locator('svg[data-icon]').evaluateAll(nodes=>nodes.map(n=>[n.getAttribute('data-icon'),n.getAttribute('aria-hidden'),n.getAttribute('stroke')]));
    assert.deepEqual(icons.map(x=>x[0]),['overview','configuration','history','learning']);
    assert(icons.every(x=>x[1]==='true'&&x[2]==='currentColor'));
    await page.getByRole('tab',{name:'Overview',exact:true}).waitFor();
    assert(await page.locator('.reading-update svg[data-icon="measure"]').isVisible());
    await page.getByRole('tab',{name:'Configuration',exact:true}).click();
    await page.getByRole('button',{name:'1 Image source',exact:true}).waitFor();
    assert.equal(await page.locator('.stepper svg[data-icon]').count(),0,'configuration steps remain text-only');
    assert.equal(await page.locator('.meter-nav svg[data-icon], .rail-footer svg[data-icon], .mobile-settings svg[data-icon]').count(),0,'side navigation remains text-only');
    await page.getByRole('tab',{name:'History',exact:true}).click();
    await page.getByRole('tab',{name:'Overview',exact:true}).click();
    assert.equal(calls.length+manualCalls.length,0);
  },{ingress:true,acquisitionEnabled:true});
});