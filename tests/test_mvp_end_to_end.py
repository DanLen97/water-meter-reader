"""Full synthetic application lifecycle: scheduler, SQLite and loopback MQTT.

All acquisition/qualification/clock injections live here, never in production
settings. The actual broker protocol fixture binds only an ephemeral loopback
socket. No real camera, private image or live Home Assistant is contacted.
"""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import io
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from reader.app import create_app
from reader.consensus import RegionEvidence
from reader.images import verify_jpeg
from reader.mqtt_runtime import MqttRuntime
from reader.mqtt_settings import MqttSettingsStore
from reader.mqtt_transport import PahoTransport
from reader.scheduler_runtime import AcquisitionRuntime, ClockSample, FrameEvidence
from test_calibration_api import OPERATION, reference, setup_body
from test_mqtt_transport import fixture, POLICY as LOOPBACK_POLICY


class AcceleratedFixtureClock:
    """One explicit, internally continuous synthetic UTC/monotonic domain."""
    def __init__(self):
        self.origin=time.monotonic()
        self.utc_origin=time.time_ns()//1_000_000+15_000
        self.scale=10

    def now(self):
        return (time.monotonic()-self.origin)*self.scale

    async def sleep(self,seconds):
        await asyncio.sleep(seconds/self.scale)

    def sample(self):
        current=self.now()
        return ClockSample(self.utc_origin+int(current*1000),current,True)


class SyntheticMeter:
    """Five independently captured synthetic bursts; gated by the test only."""
    # The second burst is an unresolved region, not a new measurement.
    values={1:2_400_000,2:2_000_000,3:2_500_000,4:2_600_000,5:2_700_000}

    def __init__(self):
        self.calls=0
        self.allowed=0
        self.lock=threading.Lock()

    def permit(self,burst):
        with self.lock:
            self.allowed=burst

    async def capture(self,_source):
        # The configured source is never used for a network request.
        while True:
            with self.lock:
                burst=self.calls//3+1
                if burst<=self.allowed:
                    index=self.calls%3
                    self.calls+=1
                    break
            await asyncio.sleep(.01)
        image=Image.new("RGB",(240,180),"white")
        ImageDraw.Draw(image).rectangle((4,4,50,50),fill=(burst*40,index*70,180))
        data=io.BytesIO()
        image.save(data,"JPEG",quality=96)
        return verify_jpeg(data.getvalue())

    def recognize(self,_reference,observation,_configuration):
        # Read an intentionally synthetic marker in actual supplied JPEG.
        # This is injected test evidence, not a stock/model accuracy claim.
        with Image.open(io.BytesIO(observation.data),formats=["JPEG"]) as image:
            burst=round(image.getpixel((20,20))[0]/40)
        raw=self.values[burst]
        return FrameEvidence((
            RegionEvidence("digit-one",raw//1_000_000*1_000_000,990_000,"resolved"),
            RegionEvidence("dial-tenth",raw%1_000_000,990_000,"unknown" if burst==2 else "resolved")),
            990_000,True,overlay=observation if burst==2 else None)


class MvpEndToEndTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.database=Path(tmp.name)/"reader.sqlite3"
        self.clock=AcceleratedFixtureClock()
        self.meter=SyntheticMeter()
        self.meter_id=None
        self.network_attempts=[]

    def wait(self,predicate,label,timeout=12):
        deadline=time.monotonic()+timeout
        last=None
        while time.monotonic()<deadline:
            last=predicate()
            if last:
                return last
            time.sleep(.025)
        self.fail(f"Timed out waiting for {label}")

    @staticmethod
    def water_messages(server,topic):
        return [payload for key,payload in list(server.messages) if key==topic]

    @staticmethod
    def stamp(event):
        return (datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=event["observed_at_ms"])).isoformat()

    def _client(self):
        return TestClient(create_app(self.database,scheduled_capture=self.meter.capture,
                    scheduled_recognize=self.meter.recognize,scheduled_sample=self.clock.sample,scheduled_grid_wall_ns=None),
                    base_url="http://localhost")

    def _reading(self,client):
        response=client.get(f"/api/v1/meters/{self.meter_id}/reading")
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def _event(self,client,total):
        data=self._reading(client)
        event=data["last_accepted"]
        return event if event is not None and event["total_m3"]==total else None

    def test_application_lifecycle_accept_reject_offline_recovery_latest_only_and_restart(self):
        with fixture() as server, ExitStack() as stack:
            endpoint=f"mqtt://127.0.0.1:{server.server_address[1]}"
            original_connect=PahoTransport.connect
            def connect_only_fixture(transport):
                address=(transport.endpoint.host,transport.endpoint.port)
                self.network_attempts.append(address)
                self.assertEqual(address,("127.0.0.1",server.server_address[1]))
                return original_connect(transport)
            # Factories only in this test: real worker, runtime and transport
            # implementations are unchanged, not stock qualification or env flags.
            stack.enter_context(patch("reader.app.AcquisitionRuntime",
                side_effect=lambda *a,**kw:AcquisitionRuntime(*a,clock=self.clock,**kw)))
            stack.enter_context(patch("reader.app.MqttSettingsStore",
                side_effect=lambda path:MqttSettingsStore(path,policy=LOOPBACK_POLICY)))
            stack.enter_context(patch("reader.app.MqttRuntime",side_effect=lambda settings:MqttRuntime(
                settings,qualified=lambda config:config["id"]==self.meter_id,interval=.1,
                refresh_interval=300,timeout=.3,budget=2)))
            stack.enter_context(patch.object(PahoTransport,"connect",connect_only_fixture))
            camera=stack.enter_context(patch("reader.app.fetch_jpeg",side_effect=AssertionError("No real camera")))
            with self._client() as client:
                source=client.post("/api/v1/sources",json={"name":"Synthetic camera",
                    "url":"http://192.168.10.2/image"}).json()
                operation={**OPERATION,"max_rate_m3_per_hour":"360","interval_seconds":30,
                           "retry_count":0,"ha_included":True,"enabled":False}
                created=client.post("/api/v1/meters/setup",json=setup_body(reference(240,180),
                          source_id=source["id"],source_revision=source["revision"],operation=operation))
                self.assertEqual(created.status_code,201,created.text)
                config=created.json(); self.meter_id=config["id"]
                mqtt=client.patch("/api/v1/home-assistant",json={"expected_revision":0,"url":endpoint,"enabled":True})
                self.assertEqual(mqtt.status_code,200,mqtt.text)
                self.wait(lambda:client.get("/api/v1/home-assistant").json()["status"]=="blocked",
                          "manual-only output to remain blocked")
                self.assertEqual(server.connections,0)
                self.assertEqual(server.messages,[])
                self.assertEqual(self.meter.calls,0)
                self.assertIsNone(self._reading(client)["last_accepted"])
                installation=MqttSettingsStore(self.database,policy=LOOPBACK_POLICY).private_snapshot().installation_id
                root=f"water_meter_reader/{installation}/{self.meter_id}"
                water=root+"/water";status=root+"/status"
                self.meter.permit(1)
                enabled=client.patch(f"/api/v1/meters/{self.meter_id}/configuration",json={
                    "expected_revision":config["revision"],"step":"operation","confirm_baseline":False,
                    "operation":{**operation,"enabled":True}})
                self.assertEqual(enabled.status_code,200,enabled.text)
                first=self.wait(lambda:self._event(client,"2.4"),"first durable accepted event")
                self.wait(lambda:server.retained.get(water)=="2.400000"
                    and server.retained.get(status)=="accepted"
                    and server.retained.get(root+"/last_valid")==self.stamp(first),"first retained measurement")
                self.assertEqual(self.water_messages(server,water),["2.400000"])
                discovery=[json.loads(payload) for topic,payload in server.retained.items()
                           if topic.startswith("homeassistant/") and topic.endswith("/config")]
                water_discovery=next(item for item in discovery if item.get("device_class")=="water")
                self.assertEqual(water_discovery["state_class"],"total_increasing")
                self.assertEqual(water_discovery["unit_of_measurement"],"m³")
                self.assertEqual(water_discovery["state_topic"],water)

                self.meter.permit(2)
                self.wait(lambda:self._reading(client)["latest_attempt"]["status"]=="rejected",
                          "autonomous rejected burst")
                self.wait(lambda:server.retained.get(status)=="rejected","rejection status")
                rejected=self._reading(client)
                self.assertEqual(rejected["last_accepted"],first)
                self.assertEqual(self.water_messages(server,water),["2.400000"])
                self.assertEqual(server.retained[water],"2.400000")
                self.assertEqual(server.retained[root+"/last_valid"],self.stamp(first))
                self.assertTrue(rejected["latest_attempt"]["has_diagnostic"])
                attempt=rejected["latest_attempt"]["observation_id"]
                for kind in ("original","overlay"):
                    image=client.get(f"/api/v1/meters/{self.meter_id}/attempts/{attempt}/diagnostic/{kind}")
                    self.assertEqual(image.status_code,200)
                    self.assertEqual(image.headers["content-type"],"image/jpeg")

                # A disconnected broker does not block the persisted acquisition
                # scheduler. Two valid readings accumulate while no CONNACK.
                server.mode="no_connack"
                self.meter.permit(3)
                second=self.wait(lambda:self._event(client,"2.5"),"first offline accepted event")
                self.meter.permit(4)
                latest=self.wait(lambda:self._event(client,"2.6"),"second offline accepted event")
                self.assertGreater(second["observed_at_ms"],first["observed_at_ms"])
                self.assertGreater(latest["observed_at_ms"],second["observed_at_ms"])
                self.assertEqual(self.water_messages(server,water),["2.400000"])
                self.assertEqual(server.retained[water],"2.400000")
                server.mode="normal"
                self.wait(lambda:server.retained.get(water)=="2.600000"
                    and server.retained.get(status)=="accepted"
                    and server.retained.get(root+"/last_valid")==self.stamp(latest),"broker recovery latest only")
                self.assertEqual(self.water_messages(server,water),["2.400000","2.600000"])
                history=client.get(f"/api/v1/meters/{self.meter_id}/history").json()
                self.assertEqual([x["total_m3"] for x in history["readings"]],["2.6","2.5","2.4"])
                self.assertEqual([x["status"] for x in history["attempts"]],
                                 ["accepted","accepted","rejected","accepted"])
                self.assertEqual(self._reading(client)["manual_baseline_m3"],"2.3")
                self.assertEqual(self.meter.calls,12)

            # Simulate lost retained state. Fresh application worker restores
            # only the latest durable event; scheduler's next capture is
            # deliberately gated until this assertion has been verified.
            server.retained.clear()
            before=len(server.messages)
            with self._client() as client:
                self.assertEqual(self._reading(client)["last_accepted"],latest)
                self.wait(lambda:server.retained.get(water)=="2.600000"
                    and server.retained.get(status)=="accepted"
                    and server.retained.get(root+"/last_valid")==self.stamp(latest),"restart latest-only retained state")
                self.assertEqual([payload for topic,payload in server.messages[before:] if topic==water],
                                 ["2.600000"])
                self.assertEqual(self.meter.calls,12)
                self.meter.permit(5)
                new=self.wait(lambda:self._event(client,"2.7"),"restart cumulative progression")
                self.wait(lambda:server.retained.get(water)=="2.700000"
                    and server.retained.get(root+"/last_valid")==self.stamp(new),"new post-restart measurement")
                self.assertGreater(new["observed_at_ms"],latest["observed_at_ms"])
                self.assertEqual(self.water_messages(server,water),["2.400000","2.600000","2.600000","2.700000"])
                self.assertEqual(self.meter.calls,15)
                history=client.get(f"/api/v1/meters/{self.meter_id}/history").json()
                self.assertEqual([x["total_m3"] for x in history["readings"]],["2.7","2.6","2.5","2.4"])
                self.assertEqual(len({x["observation_id"] for x in history["readings"]}),4)
            self.assertEqual(server.errors,[])
            self.assertTrue(self.network_attempts)
            self.assertTrue(all(address==("127.0.0.1",server.server_address[1]) for address in self.network_attempts))
            camera.assert_not_called()


if __name__=="__main__":
    unittest.main()
