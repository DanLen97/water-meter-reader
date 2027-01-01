"""Synthetic primary R3 proof, durable transaction and MQTT revalidation."""
import copy
import hashlib
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from PIL import Image,ImageDraw
from reader.consensus import Status,Reason
from reader.images import verify_jpeg
from reader.mqtt_runtime import publication_snapshot
from reader.mqtt_settings import MqttSettingsStore
from reader.operational_identity import (approved_r3_identity,R3_PRIMARY_DIGIT_SHA,R3_PRIMARY_QUALITY_SHA,
      V2_OPERATIONAL_POLICY)
from reader.reading_store import DiagnosticPair,ReadingStore,r3_event_valid,_context
from reader.r3_primary import make_burst,pair_decision,policy_for,canonical
from reader.scheduler_runtime import ClockSample
from reader.store import Store
from reader.v3_shadow_r3 import R3Spec,geometry_fingerprint
from test_operational_provenance import JPEG,DIGITS,METER,SOURCE
from test_calibration_api import OPERATION,BASE_ORIENTATION

SESSION="12345678-1000-4000-8000-000000000001:0"

def image(seq):
    im=Image.new("RGB",(384,96),"white");ImageDraw.Draw(im).rectangle((20,20,30,30),fill=(seq*53%255,seq*83%255,seq*113%255))
    out=io.BytesIO();im.save(out,"JPEG",quality=95);return verify_jpeg(out.getvalue())

class R3PrimaryTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
        self.cfg=self.store.create_setup(METER,"Synthetic",SOURCE,0,JPEG,BASE_ORIENTATION,DIGITS,[],
             {**OPERATION,"baseline_m3":"1.234","max_rate_m3_per_hour":"360","enabled":True,
              "frames_per_attempt":2,"ha_included":True,"rollover_capacity_m3":None})
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",
                       ("2025-01-01T00:00:00+00:00",METER))
        self.cfg=self.store.get_configuration(METER)
        self.spec=R3Spec("a"*64,JPEG.digest,geometry_fingerprint(self.cfg),R3_PRIMARY_DIGIT_SHA,R3_PRIMARY_QUALITY_SHA)
        self.identity=approved_r3_identity(self.spec)
        self.readings=ReadingStore(self.store,operational_identity=self.identity,r3_spec=self.spec)
        self.settings=MqttSettingsStore(self.store.path);self.settings.initialize()
        self.settings.patch(self.settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})

    def prepared(self,offset,raw="00001235",alter=None):
        f=self.readings.prepare(METER,self.cfg["revision"],2,clock_session=SESSION)
        base=f.snapshot.confirmed.observed_at_ms+offset
        obs=[];evidence=[]
        for i in range(2):
            seq=f.first_sequence+i; t=base+1500*i
            pic=image(seq);sample=ClockSample(t,(offset+1500*i)/1000,True)
            obs.append(SimpleNamespace(sequence=seq,sample=sample,image=pic))
            evidence.append({"sequence":seq,"capture_digest":pic.digest,"reason":"complete",
               "wheels":[{"exponent":4-j,"candidate":int(n),"raw_class":int(n),"score_ppm":700000 if j in (5,6) else 850000,
                           "quality_known_ppm":970000,"reason":"visible_digit"} for j,n in enumerate(raw)]})
        if alter:alter(evidence)
        start=ClockSample(base-1000,(offset-1000)/1000,True);end=ClockSample(base+2000,(offset+2000)/1000,True)
        b=make_burst(f,self.identity,self.spec.geometry_fingerprint,start,end,obs,evidence)
        return f,b,end,DiagnosticPair(obs[-1].image,obs[-1].image)

    def commit(self,f,b,end,diag,prev=None,proof=True,force=None):
        decision,used=pair_decision(b,prev,f.layout,policy_for(f.layout,360000000,2),self.identity)
        self.assertIsNotNone(decision)
        if force is not None:decision=force
        kw={}
        if decision.status==Status.ACCEPTED:
            kw={"accepted_digests":tuple(x["optical"]["capture_digest"] for x in b["frames"]),
                "clock_session":SESSION,"clock_monotonic_ms":b["frames"][-1]["monotonic_ms"]}
        provenance=self.identity if decision.status in (Status.ACCEPTED,Status.CORROBORATION_REQUIRED) else None
        doc={"current":b,"previous":prev if used else None} if provenance and proof else None
        result=self.readings.record(f,decision,completed_at_ms=end.utc_ms,lease_check=lambda:True,
             diagnostic=diag,provenance=provenance,r3_proof=doc,**kw)
        return result,decision

    def snapshot(self):
        return publication_snapshot(self.settings,lambda _:True,operational_identity=self.identity)[1]

    def test_two_bursts_persist_and_only_then_publish(self):
        f,b,t,d=self.prepared(100000)
        ok,decision=self.commit(f,b,t,d)
        self.assertTrue(ok);self.assertEqual(decision.status,Status.CORROBORATION_REQUIRED)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertFalse(any(m.publication_allowed for m in self.snapshot().meters))
        f2,b2,t2,d2=self.prepared(223000)
        ok,decision=self.commit(f2,b2,t2,d2,b)
        self.assertTrue(ok);self.assertEqual(decision.status,Status.ACCEPTED)
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.total_ml,1235000)
        self.assertEqual(event.provenance,self.identity.serialized)
        self.assertTrue(any(m.publication_allowed for m in self.snapshot().meters))
        # The proof is durable and corruption cannot publish even under a qualified adapter.
        with self.store.connect() as db:
            db.execute("UPDATE reading_r3_primary SET proof_sha256=? WHERE observation_id=?",("b"*64,event.observation_id))
        self.assertFalse(any(m.publication_allowed for m in self.snapshot().meters))

    def test_missing_proof_cannot_commit(self):
        f,b,t,d=self.prepared(100000)
        ok,_=self.commit(f,b,t,d,proof=False)
        self.assertFalse(ok);self.assertIsNone(self.readings.last_accepted(METER))
        self.assertTrue(self.commit(f,b,t,d)[0])
        f2,b2,t2,d2=self.prepared(223000)
        self.assertFalse(self.commit(f2,b2,t2,d2,b,proof=False)[0])

    def test_wrong_score_quality_and_conflict_rejected(self):
        def low(e):
            e[0]["reason"]="incomplete";e[0]["wheels"][5].update(candidate=None,score_ppm=699999,reason="below_threshold")
        f,b,t,d=self.prepared(100000,alter=low)
        ok,decision=self.commit(f,b,t,d);self.assertTrue(ok);self.assertEqual(decision.reason,Reason.REGION_UNRESOLVED)
        def poor(e):
            e[0]["reason"]="incomplete";e[0]["wheels"][0].update(candidate=None,quality_known_ppm=969999,reason="quality_rejected")
        f,b,t,d=self.prepared(223000,alter=poor)
        self.assertEqual(self.commit(f,b,t,d)[1].status,Status.REJECTED)
        f,b,t,d=self.prepared(350000);self.assertTrue(self.commit(f,b,t,d)[0])
        f2,b2,t2,d2=self.prepared(473000,raw="00001236")
        ok,decision=self.commit(f2,b2,t2,d2,b)
        self.assertTrue(ok);self.assertEqual(decision.reason,Reason.BURST_DISAGREEMENT)
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_replay_and_prior_forgery(self):
        f,b,t,d=self.prepared(100000);self.assertTrue(self.commit(f,b,t,d)[0])
        f2,b2,t2,d2=self.prepared(223000)
        copy_b=copy.deepcopy(b);copy_b["frames"][0]["optical"]["wheels"][0]["score_ppm"]=860000
        self.assertTrue(pair_decision(b2,copy_b,f2.layout,policy_for(f2.layout,360000000,2),self.identity)[1])
        self.assertFalse(self.commit(f2,b2,t2,d2,copy_b)[0])
        replay=copy.deepcopy(b2)
        replay["frames"][0]["optical"]["capture_digest"]=b["frames"][0]["optical"]["capture_digest"]
        decision,used=pair_decision(replay,b,f2.layout,policy_for(f2.layout,360000000,2),self.identity)
        self.assertFalse(used);self.assertEqual(decision.reason,Reason.REPLAY)

    def test_primary_mode_requires_explicit_compatible_profile(self):
        from unittest.mock import patch
        from reader.r3_primary import configured_primary
        for settings in ({},{"WMR_R3_PRIMARY":"1"},{"WMR_R3_PRIMARY":"1","WMR_V3_SHADOW_MODEL":"r3",
                "WMR_V3_SHADOW_THRESHOLD_PPM":"900000","WMR_V3_SHADOW_PROFILE":"target-6-7-70"}):
            with patch.dict("os.environ",settings,clear=True),patch("reader.r3_primary.load_spec") as load:
                self.assertIsNone(configured_primary());load.assert_not_called()

    def test_wrong_artifacts_not_approved(self):
        wrong=R3Spec("a"*64,JPEG.digest,self.spec.geometry_fingerprint,"b"*64,R3_PRIMARY_QUALITY_SHA)
        self.assertIsNone(approved_r3_identity(wrong))
        with self.assertRaises(ValueError):ReadingStore(self.store,operational_identity=self.identity,r3_spec=wrong)

class R3SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_scheduler_confirms_second_burst_and_retains_r3_without_v2(self):
        import asyncio
        from reader.host_clock import HostClockSampler
        from reader.r3_primary import R3PrimaryVision
        from reader.scheduler_runtime import AcquisitionRuntime
        from test_v2_operational_runtime import DIGITS,synthetic
        from test_v2_optical_gate import OP
        from test_scheduler_runtime import VirtualUtcClock
        with TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/"db.sqlite3");store.initialize()
            store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
            images=[synthetic(i) for i in range(5)]
            cfg=store.create_setup(METER,"Synthetic",SOURCE,0,images[0],
                 {"quarter_turns":0,"fine_millidegrees":0},DIGITS,[],
                 {**OP,"baseline_m3":"0","frames_per_attempt":2,"retry_count":0,
                  "interval_seconds":300,"ha_included":True,"enabled":True})
            cfg=store.get_configuration(METER)
            spec=R3Spec("a"*64,cfg["reference"]["digest"],geometry_fingerprint(cfg),
                        R3_PRIMARY_DIGIT_SHA,R3_PRIMARY_QUALITY_SHA)
            identity=approved_r3_identity(spec)
            readings=ReadingStore(store,operational_identity=identity,r3_spec=spec)
            settings=MqttSettingsStore(store.path);settings.initialize()
            settings.patch(settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})
            clock=VirtualUtcClock()
            sampler=HostClockSampler(assume_synchronized=True,
                    wall_ns=lambda:(clock.utc0+round((clock.monotonic-100)*1000))*1_000_000,
                    monotonic_ns=lambda:round(clock.monotonic*1_000_000_000))
            sampler();clock.advance(1);sampler();clock.advance(1)
            self.assertTrue(sampler().verified)
            class FakeR3:
                available=True
                def infer(self,pixels,deadline):
                    assert len(pixels)==8*96*48*3
                    return [dict(candidate=0 if i<7 else 1,raw_class=0 if i<7 else 1,
                        score_ppm=950000 if i not in (5,6) else 750000,quality_known_ppm=990000,
                        reason="visible_digit") for i in range(8)]
                def close(self):self.available=False
            worker=FakeR3();calls=[]
            async def capture(source):
                calls.append(source["id"]);return images[len(calls)]
            runtime=AcquisitionRuntime(store,readings,capture=capture,recognize=R3PrimaryVision(spec,identity,worker),
                         clock=clock,sample=sampler,grid_wall_ns=None)
            try:
                await runtime.refresh()
                self.assertEqual(runtime.scheduler.dispatch_due(),1)
                await runtime.scheduler.wait_idle()
                first=readings.history_snapshot(METER,10)["attempts"][0]
                self.assertEqual(first["status"],"provisional",first)
                self.assertIsNone(readings.last_accepted(METER))
                self.assertFalse(any(m.publication_allowed for m in publication_snapshot(settings,lambda _:True,operational_identity=identity)[1].meters))
                self.assertEqual(readings.v3_shadow(METER,first["observation_id"])["frames"][0]["reason"],"complete")
                clock.advance(124);self.assertEqual(runtime.scheduler.dispatch_due(),0)
                clock.advance(2);self.assertEqual(runtime.scheduler.dispatch_due(),1)
                await runtime.scheduler.wait_idle()
                second=readings.history_snapshot(METER,10)["attempts"][0]
                self.assertEqual(second["status"],"accepted",second)
                self.assertEqual(readings.last_accepted(METER).total_ml,1000)
                self.assertEqual(len(calls),4)
                self.assertTrue(any(m.publication_allowed for m in publication_snapshot(settings,lambda _:True,operational_identity=identity)[1].meters))
            finally:
                runtime.stop_learning();runtime.stop_v3_shadow();runtime.stop_digit_evidence()
                await runtime.scheduler.close()
                await asyncio.to_thread(runtime._learning_idle.wait,5)
