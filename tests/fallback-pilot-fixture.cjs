// Synthetic local pilot history fixture; no real meter images or readings.
function pilotShadow(meter,observation,previous,status='qualified'){
 const reference='d'.repeat(64),calibration='e'.repeat(64),acquisition='f'.repeat(64),manifest='c'.repeat(64);
 const digits=[0,0,0,0,1,2,3,4],r3Scores=[950000,950000,950000,950000,950000,950000,600000,600000];
 const quality=Array(8).fill(990000),v2Scores=[990000,990000,990000,990000,990000,730000,990000,990000];
 const thresholds=[850000,850000,850000,850000,850000,700000,700000,850000];
 const ids=['qualified','optical_only'].includes(status)?[previous,observation]:[observation];
 const count=ids.length*2;
 const times=ids.length===2?[1798636618000,1798636619000,1798636799000,1798636800000]:[1798636799000,1798636800000];
 const captures=times.map((utc_ms,i)=>{const sequence=String(i+1);
   return {capture_id:ids[Math.floor(i/2)]+':'+sequence,sequence,digest:String(i+1).repeat(64),utc_ms,
     monotonic_ms:utc_ms-1798636500000,clock_verified:true,classes:digits,r3_scores_ppm:r3Scores,r3_quality_ppm:quality,
     v2_classes:i%2===0?[0,0,0,0,1,3,3,4]:digits,v2_scores_ppm:v2Scores,center_indices:[0,10,20,30,40,50,60,70]};
 });
 const frames=captures.slice(-2).map(c=>({sequence:Number(c.sequence),capture_digest:c.digest,reason:'incomplete',wheels:digits.map((raw_class,i)=>({
   exponent:4-i,raw_class,candidate:r3Scores[i]>=thresholds[i]?raw_class:null,score_ppm:r3Scores[i],quality_known_ppm:quality[i],reason:r3Scores[i]>=thresholds[i]?'visible_digit':'below_threshold'}))}));
 const v={schema:'wmr-v3-target-r3-shadow-v1',model_id:'own-target-wheel-v3-r3-experimental',recipe_id:'reduce-target-raw-chroma-mean-t1.5-quality-cnn-v1',
   model_sha256:'a'.repeat(64),quality_model_sha256:'b'.repeat(64),manifest_sha256:manifest,quality_threshold_ppm:970000,threshold_ppm:850000,
   threshold_profile:'target-6-7-70',wheel_thresholds_ppm:thresholds,meter_id:meter,observation_id:observation,
   reference_digest:reference,calibration_revision:calibration,acquisition_revision:acquisition,geometry_revision:3,frames};
 const policy='local-v2-r3-two-burst-pilot-v1';
 const p={policy,status,reason:status==='qualified'?'two_bursts':status==='optical_only'?'prior_clock_unqualified':'first_burst',local_only:true,raw_ml:'1234000',captures,observation_ids:ids,
   burst_contexts:Array(count/2).fill({clock_qualified:true}),provenance:{policy,reference_digest:reference,calibration_revision:calibration,
   acquisition_revision:acquisition,geometry_revision:3,profile:'target-6-7-70',threshold_ppm:850000,
   clock_session:'00000000-0000-4000-8000-000000000001:0',anchor_clock_session:status==='optical_only'?'00000000-0000-4000-8000-000000000002:0':'00000000-0000-4000-8000-000000000001:0',
   anchor_clock_qualified:status!=='optical_only',anchor:{monotonic_ms:status==='optical_only'?null:10000},
   v2:{policy_id:'own-window-rollover-v2-static-burst-v1'},r3:{manifest_sha256:manifest,model_sha256:v.model_sha256,quality_model_sha256:v.quality_model_sha256}}};
 v.fallback_pilot=status==='rejected'?{policy,status,reason:'model_conflict',local_only:true}:p;
 return v;
}
module.exports={pilotShadow};
