"""Application lifespan with synthetic transport only; never contacts a camera."""
import asyncio
import io
from pathlib import Path
import tempfile
import threading
import time
import unittest
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.consensus import RegionEvidence
from reader.images import verify_jpeg
from reader.scheduler_runtime import ClockSample, FrameEvidence
from test_calibration_api import setup_body, OPERATION

class SchedulerAppTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/"db.sqlite3";self.calls=0
        self.entered=threading.Event();self.cancelled=threading.Event();self.release=threading.Event()
        self.block_capture=False;self.block_recognize=False

    async def capture(self,source):
        # Controlled fake transport; the configured literal never gets contacted.
        self.calls+=1
        if self.block_capture:
            self.entered.set()
            try:
                while not self.release.is_set(): await asyncio.sleep(.01)
            except asyncio.CancelledError:
                self.cancelled.set();raise
        im=Image.new("RGB",(240,180),"white")
        ImageDraw.Draw(im).rectangle((10,20,40,50),fill=(0,0,(self.calls*31)%255))
        buf=io.BytesIO();im.save(buf,"JPEG",quality=95)
        return verify_jpeg(buf.getvalue())

    def recognize(self,reference,observation,config):
        if self.block_recognize:
            self.entered.set()
            if not self.release.wait(8):raise RuntimeError("synthetic fixture timeout")
        return FrameEvidence((RegionEvidence("digit-one",2_000_000,990_000,"resolved"),
                              RegionEvidence("dial-tenth",300_000,990_000,"resolved")),990_000,True)

    def client(self,grid_wall_ns=None):
        # This explicitly trusted clock/evidence exists only inside this test.
        return TestClient(create_app(self.db,scheduled_capture=self.capture,scheduled_recognize=self.recognize,
                           scheduled_sample=lambda:ClockSample(time.time_ns()//1_000_000+10000,time.monotonic(),True),scheduled_grid_wall_ns=grid_wall_ns),
                           base_url="http://localhost")

    def configure(self,client):
        source=client.post("/api/v1/sources",json={"name":"Synthetic source","url":"http://192.168.10.2/image"}).json()
        body=setup_body(source_id=source["id"],source_revision=source["revision"],operation={**OPERATION,"max_rate_m3_per_hour":"360","enabled":False})
        created=client.post("/api/v1/meters/setup",json=body)
        self.assertEqual(created.status_code,201,created.text);return source,created.json()

    def enable(self,client,config):
        response=client.patch(f"/api/v1/meters/{config['id']}/configuration",json={"expected_revision":config["revision"],"step":"operation",
                 "operation":{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True},"confirm_baseline":False})
        self.assertEqual(response.status_code,200,response.text);return response.json()

    def wait_reading(self,client,meter_id,previous=None,timeout=10):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            data=client.get(f"/api/v1/meters/{meter_id}/reading").json();event=data["last_accepted"]
            if event is not None and event["observation_id"]!=previous:return event
            time.sleep(.025)
        self.fail("No new accepted synthetic reading")

    def test_reading_schedule_reflects_pause_running_and_actual_completion_due(self):
        self.block_capture=True
        with self.client() as c:
            _,config=self.configure(c);meter=config["id"];url="/api/v1/meters/"+meter
            def reading():return c.get(url+"/reading").json()
            paused={"state":"paused","next_attempt_at_ms":None,"next_attempt_in_ms":None}
            self.assertEqual(reading()["schedule"],paused)
            config=self.enable(c,config)
            try:
                self.assertTrue(self.entered.wait(5))
                self.assertEqual(reading()["schedule"],{"state":"running","next_attempt_at_ms":None,"next_attempt_in_ms":None})
                self.assertIsNone(reading()["last_accepted"])
            finally:self.release.set()
            event=self.wait_reading(c,meter)
            deadline=time.monotonic()+3
            while True:
                before=time.time_ns()//1_000_000;result=reading();after=time.time_ns()//1_000_000
                schedule=result["schedule"]
                if schedule["state"]=="scheduled" or time.monotonic()>deadline:break
                time.sleep(.025)
            self.assertEqual(schedule["state"],"scheduled")
            remaining=schedule["next_attempt_in_ms"]
            self.assertGreater(remaining,0);self.assertLessEqual(remaining,config["operation"]["interval_seconds"]*1000+1)
            self.assertLessEqual(before+remaining,schedule["next_attempt_at_ms"])
            self.assertLessEqual(schedule["next_attempt_at_ms"],after+remaining)
            self.assertEqual(result["last_accepted"],event)
            response=c.patch(url+"/acquisition",json={"expected_revision":config["revision"],"enabled":False})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(reading()["schedule"],paused)
            self.assertEqual(reading()["last_accepted"],event)

    def test_clock_grid_schedule_api_and_capture_use_distinct_time_domains(self):
        ns=1_000_000_000;interval=OPERATION["interval_seconds"]*ns
        # Independent fake scheduling wall clock anchored to the real monotonic
        # clock. No system time changes and no fake measurement provenance.
        boundary=(time.time_ns()//interval+1)*interval
        base=[time.monotonic_ns(),boundary-2*ns]
        def wall_ns():return base[1]+time.monotonic_ns()-base[0]
        with self.client(grid_wall_ns=wall_ns) as c:
            _,config=self.configure(c);meter=config["id"];url="/api/v1/meters/"+meter
            base[:]=[time.monotonic_ns(),boundary-2*ns]
            config=self.enable(c,config)
            before=c.get(url+"/reading").json()
            self.assertEqual(before["schedule"]["state"],"scheduled")
            self.assertEqual(before["schedule"]["next_attempt_at_ms"],boundary//1_000_000)
            self.assertIsNone(before["last_accepted"]);self.assertEqual(self.calls,0)
            event=self.wait_reading(c,meter)
            deadline=time.monotonic()+3
            while True:
                result=c.get(url+"/reading").json()
                if result["schedule"]["state"]=="scheduled" or time.monotonic()>deadline:break
                time.sleep(.025)
            self.assertEqual(result["schedule"]["state"],"scheduled")
            self.assertEqual(result["schedule"]["next_attempt_at_ms"],(boundary+interval)//1_000_000)
            self.assertEqual(result["last_accepted"],event)
            self.assertEqual(self.calls,3)
            # Accepted observation is the actual separately sampled timestamp,
            # not the scheduled wall boundary or its display projection.
            self.assertGreaterEqual(event["observed_at_ms"],time.time_ns()//1_000_000)

    def test_explicit_enable_and_persisted_restart_start_and_drain_scheduler(self):
        with self.client() as client:
            _,config=self.configure(client)
            time.sleep(.1);self.assertEqual(self.calls,0)
            self.assertIsNone(client.get(f"/api/v1/meters/{config['id']}/reading").json()["last_accepted"])
            self.enable(client,config)
            event=self.wait_reading(client,config["id"])
            self.assertEqual(event["total_m3"],"2.3");self.assertEqual(self.calls,3)
        # New app/lifespan uses persisted enabled config and durable baseline.
        with self.client() as client:
            newer=self.wait_reading(client,config["id"],event["observation_id"])
            self.assertEqual(newer["total_m3"],"2.3");self.assertEqual(self.calls,6)

    def test_source_mutation_cancels_running_generation_and_disarms_acquisition(self):
        self.block_capture=True
        with self.client() as client:
            source,config=self.configure(client);self.enable(client,config)
            self.assertTrue(self.entered.wait(5))
            updated=client.patch(f"/api/v1/sources/{source['id']}",json={"url":"http://192.168.10.3/image"})
            self.assertEqual(updated.status_code,200,updated.text)
            self.assertTrue(self.cancelled.wait(3))
            self.release.set();time.sleep(.1)
            self.assertEqual(self.calls,1)
            self.assertFalse(client.get(f"/api/v1/meters/{config['id']}/configuration").json()["operation"]["enabled"])
            self.assertIsNone(client.get(f"/api/v1/meters/{config['id']}/reading").json()["last_accepted"])

    def test_scheduled_vision_holds_same_slot_as_manual_diagnostic(self):
        self.block_recognize=True
        with self.client() as client:
            _,config=self.configure(client);config=self.enable(client,config)
            try:
                self.assertTrue(self.entered.wait(6))
                result=client.post(f"/api/v1/meters/{config['id']}/configuration/test-recognition",
                                   json={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"]})
                self.assertEqual(result.status_code,429,result.text)
            finally:self.release.set()
            self.wait_reading(client,config["id"])

    def test_default_unqualified_opt_in_collects_diagnostics_but_no_accepted_measurement(self):
        class ManualStock:
            calls=0
            def recognize(self,image):
                self.calls+=1
                raise AssertionError("Automatic stock OCR must not run")
        class ManualPhase:
            calls=0
            def infer(self,cell,context):
                self.calls+=1
                raise AssertionError("Automatic model inference must not run")
        stock,phase=ManualStock(),ManualPhase()
        with TestClient(create_app(self.db,scheduled_capture=self.capture,digit_engine=stock,
                                   phase_engine=phase,scheduled_grid_wall_ns=None),base_url="http://localhost") as client:
            _,config=self.configure(client);self.enable(client,config)
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                overview=client.get(f"/api/v1/meters/{config['id']}/reading").json()
                if overview["latest_attempt"] is not None:break
                time.sleep(.025)
            else:self.fail("No synthetic diagnostic attempt")
            self.assertIsNone(overview["last_accepted"])
            self.assertEqual((stock.calls,phase.calls),(0,0))
            attempt=overview["latest_attempt"]
            self.assertEqual(attempt["status"],"rejected")
            self.assertTrue(attempt["has_diagnostic"])
            for kind in ("original","overlay"):
                image=client.get(f"/api/v1/meters/{config['id']}/attempts/{attempt['observation_id']}/diagnostic/{kind}")
                self.assertEqual(image.status_code,200)
                self.assertEqual(image.headers["content-type"],"image/jpeg")
