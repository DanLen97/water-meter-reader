"""Synthetic public meter actions, transaction fences and paired diagnostics."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.mqtt_output import OutputJournal, MqttReconciler
from reader.reading_store import DiagnosticPair, ReadingStore, ReadingConflict
from reader.store import Store
from test_calibration_api import setup_body
from test_haos_ingress import HEADERS, MUTATION, HA_SUPERVISOR_IP
import test_reading_store as reading_fixture
import test_scheduler_app
from reader.mqtt_runtime import MqttRuntime
from contextlib import contextmanager


async def offline_worker(_self):
    # No transport in tests, even when testing logically enabled settings.
    return


@contextmanager
def busy_worker(_self):
    yield False


class MeterActionTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/"db.sqlite3"

    def client(self):
        return TestClient(create_app(self.db,start_scheduler=False),base_url="http://localhost")

    def setup_meter(self,c):
        source=c.post("/api/v1/sources",json={"name":"Synthetic","url":"http://192.168.10.2/image"}).json()
        response=c.post("/api/v1/meters/setup",json=setup_body(source_id=source["id"],source_revision=source["revision"]))
        self.assertEqual(response.status_code,201,response.text)
        return source,response.json()

    def test_acquisition_revision_and_no_baseline_changes(self):
        with self.client() as c:
            _,config=self.setup_meter(c);url="/api/v1/meters/"+config["id"]
            rev=config["revision"]
            before=c.get(url+"/reading").json()
            self.assertFalse(c.get(url).json()["acquisition_enabled"])
            self.assertEqual(c.patch(url+"/acquisition",json={"expected_revision":rev,"enabled":"true"}).status_code,422)
            enable=c.patch(url+"/acquisition",json={"expected_revision":rev,"enabled":True})
            self.assertEqual(enable.status_code,200,enable.text)
            self.assertTrue(enable.json()["operation"]["enabled"])
            self.assertTrue(c.get(url).json()["acquisition_enabled"])
            readings=ReadingStore(Store(self.db))
            self.assertIsNone(readings.request_anchor(config["id"],enable.json()["revision"]))
            with self.assertRaises(ReadingConflict):readings.request_anchor(config["id"],rev)
            with Store(self.db).connect() as db:
                db.execute("BEGIN EXCLUSIVE")
                started=time.monotonic()
                with self.assertRaisesRegex(ReadingConflict,"busy or unavailable"):
                    readings.request_anchor(config["id"],enable.json()["revision"])
                self.assertLess(time.monotonic()-started,1,"anchor must not wait on SQLite locks")
            self.assertEqual(c.post(url+"/reading/request-now",json={"expected_revision":enable.json()["revision"]}).status_code,503)
            self.assertEqual(c.patch(url+"/acquisition",json={"expected_revision":rev,"enabled":False}).status_code,409)
            pause=c.patch(url+"/acquisition",json={"expected_revision":enable.json()["revision"],"enabled":False})
            self.assertEqual(pause.status_code,200,pause.text)
            self.assertFalse(pause.json()["operation"]["enabled"])
            self.assertEqual(c.get(url+"/reading").json(),before)
            self.assertEqual(c.post(url+"/reading/request-now",json={"expected_revision":pause.json()["revision"]}).status_code,409)
            demo=c.get("/api/v1/meters").json()["meters"][0]
            draft=c.get("/api/v1/meters/"+demo["id"]+"/configuration").json()
            self.assertEqual(c.patch("/api/v1/meters/"+demo["id"]+"/acquisition",json={"expected_revision":draft["revision"],"enabled":True}).status_code,422)

    def test_confirmed_delete_cascades_exact_meter_and_rejects_stale_attempt(self):
        fixture=reading_fixture.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        fence=fixture.prepare();decision,done=fixture.evaluate(fence,[2_400_000]*3)
        self.assertTrue(fixture.commit(fence,decision,done,diagnostic=DiagnosticPair(reading_fixture.JPEG,reading_fixture.JPEG)))
        pending=fixture.prepare();decision2,done2=fixture.evaluate(pending,[2_500_000]*3)
        meter=reading_fixture.METER;url="/api/v1/meters/"+meter
        other="cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        fixture.store.create(other,"Other synthetic meter",0,reading_fixture.SOURCE)
        with patch.object(MqttRuntime,"run",offline_worker), TestClient(create_app(fixture.store.path,start_scheduler=False),base_url="http://localhost") as c:
            config=c.get(url+"/configuration").json();rev=config["revision"]
            self.assertEqual(c.request("DELETE",url,json={"expected_revision":rev,"confirm_delete":False}).status_code,422)
            self.assertEqual(c.request("DELETE",url,json={"expected_revision":rev+1,"confirm_delete":True}).status_code,409)
            self.assertEqual(c.request("DELETE",url,json={"expected_revision":rev,"confirm_delete":True},headers={"Origin":"https://evil.test"}).status_code,403)
            with patch.object(MqttRuntime,"idle_guard",busy_worker):
                self.assertEqual(c.request("DELETE",url,json={"expected_revision":rev,"confirm_delete":True}).status_code,409)
                self.assertEqual(c.get(url).status_code,200)
            response=c.request("DELETE",url,json={"expected_revision":rev,"confirm_delete":True})
            self.assertEqual(response.status_code,204,response.text);self.assertEqual(response.content,b"")
            for path in (url,url+"/configuration",url+"/reference",url+"/reading",url+"/history",url+f"/attempts/{fence.observation_id}/diagnostic/overlay"):
                self.assertEqual(c.get(path).status_code,404,path)
            self.assertEqual(c.get("/api/v1/sources/"+reading_fixture.SOURCE).status_code,200)
            self.assertEqual(c.get("/api/v1/meters/"+other).json()["source_id"],reading_fixture.SOURCE)
            self.assertEqual(c.request("DELETE",url,json={"expected_revision":rev,"confirm_delete":True}).status_code,404)
        self.assertFalse(fixture.commit(pending,decision2,done2))
        with fixture.store.connect() as db:
            for table,column in (("meter_configuration","meter_id"),("meter_references","meter_id"),("manual_baseline_events","meter_id"),("reading_state","meter_id"),("accepted_history","meter_id"),("last_accepted","meter_id"),("reading_attempts","meter_id"),("reading_resumes","meter_id")):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column}=?",(meter,)).fetchone()[0],0,table)
            self.assertEqual(db.execute("SELECT count(*) FROM reading_diagnostics WHERE observation_id=?",(fence.observation_id,)).fetchone()[0],0)

    def test_ha_enabled_or_owned_topics_block_delete_without_cleanup(self):
        with patch.object(MqttRuntime,"run",offline_worker), self.client() as c:
            _,config=self.setup_meter(c);meter=config["id"];url="/api/v1/meters/"+meter
            payload={"expected_revision":config["revision"],"confirm_delete":True}
            store=Store(self.db)
            with store.connect() as db:
                installation=db.execute("SELECT installation_id FROM mqtt_settings").fetchone()[0]
                db.execute("UPDATE mqtt_settings SET enabled=1,url='mqtt://192.168.10.2'")
            self.assertEqual(c.request("DELETE",url,json=payload).status_code,409)
            with store.connect() as db:
                db.execute("UPDATE mqtt_settings SET enabled=0")
            journal=OutputJournal(str(self.db));topics=MqttReconciler(installation,journal)
            topic=topics._topic(meter,"water",True)
            other=topics._topic("00000000-0000-4000-8000-000000000001","water",True)
            journal.reserve(installation,"synthetic-broker",topic)
            journal.reserve(installation,"synthetic-broker",other);journal.close()
            self.assertEqual(c.request("DELETE",url,json=payload).status_code,409)
            self.assertEqual(c.get(url).status_code,200)
            with store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM mqtt_owned WHERE topic=?",(topic,)).fetchone()[0],1)
                # Simulate previously acknowledged cleanup on the authorized
                # broker, without any real broker or cleanup transport.
                db.execute("DELETE FROM mqtt_owned WHERE topic=?",(topic,))
                db.execute("INSERT INTO mqtt_event_floor VALUES(?,?,?,?,?)",(installation,meter,1,1,"2025-01-01T00:00:00+00:00"))
            self.assertEqual(c.request("DELETE",url,json=payload).status_code,204)
            with store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM mqtt_owned WHERE topic=?",(other,)).fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM mqtt_event_floor WHERE meter=?",(meter,)).fetchone()[0],0)

    def test_latest_diagnostic_remains_paired_with_older_attempt(self):
        fixture=reading_fixture.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        fence=fixture.prepare();decision,done=fixture.evaluate(fence,[2_400_000]*3,reject=True)
        self.assertTrue(fixture.commit(fence,decision,done,diagnostic=DiagnosticPair(reading_fixture.JPEG,reading_fixture.JPEG)))
        newer=fixture.prepare();decision2,done2=fixture.evaluate(newer,[2_500_000]*3,reject=True)
        self.assertTrue(fixture.commit(newer,decision2,done2))
        with patch.object(MqttRuntime,"run",offline_worker), TestClient(create_app(fixture.store.path,start_scheduler=False),base_url="http://localhost") as c:
            url="/api/v1/meters/"+reading_fixture.METER
            reading=c.get(url+"/reading").json()
            self.assertEqual(reading["latest_attempt"]["observation_id"],newer.observation_id)
            self.assertFalse(reading["latest_attempt"]["has_diagnostic"])
            self.assertEqual(reading["latest_diagnostic"]["observation_id"],fence.observation_id)
            self.assertTrue(reading["latest_diagnostic"]["has_diagnostic"])
            self.assertEqual(c.get(url+f"/attempts/{fence.observation_id}/diagnostic/original").content,reading_fixture.JPEG.data)

    def test_ingress_delete_requires_authenticated_intent(self):
        with patch.dict("os.environ",{"WMR_DEPLOYMENT":"haos"},clear=False):
            app=create_app(self.db,start_scheduler=False)
        with patch.object(MqttRuntime,"run",offline_worker), TestClient(app,base_url="http://localhost",client=(HA_SUPERVISOR_IP,12345)) as c:
            meter=c.get("/api/v1/meters",headers=HEADERS).json()["meters"][0]
            url="/api/v1/meters/"+meter["id"]
            conf=c.get(url+"/configuration",headers=HEADERS).json()
            payload={"expected_revision":conf["revision"],"confirm_delete":True}
            self.assertEqual(c.request("DELETE",url,json=payload,headers=HEADERS).status_code,403)
            self.assertEqual(c.get(url,headers=HEADERS).status_code,200)
            self.assertEqual(c.request("DELETE",url,json=payload,headers=MUTATION).status_code,204)


class RequestNowTests(unittest.TestCase):
    def test_request_now_normal_scheduler_and_concurrent_delete(self):
        fixture=test_scheduler_app.SchedulerAppTests("test_explicit_enable_and_persisted_restart_start_and_drain_scheduler")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        with patch.object(MqttRuntime,"run",offline_worker), fixture.client() as c:
            _,config=fixture.configure(c);config=fixture.enable(c,config)
            meter=config["id"];url="/api/v1/meters/"+meter
            first=fixture.wait_reading(c,meter);self.assertEqual(fixture.calls,3)
            fixture.block_capture=True
            payload={"expected_revision":config["revision"]}
            deadline=time.monotonic()+3
            while True:
                requested=c.post(url+"/reading/request-now",json=payload)
                if requested.status_code!=409 or time.monotonic()>deadline:break
                time.sleep(.025)
            self.assertEqual(requested.status_code,202,requested.text)
            self.assertEqual(requested.json(),{"meter_id":meter,"status":"scheduled","anchor_observation_id":first["observation_id"]})
            self.assertTrue(fixture.entered.wait(5))
            self.assertEqual(c.post(url+"/reading/request-now",json=payload).status_code,409)
            self.assertEqual(c.get(url+"/reading").json()["last_accepted"],first)
            deleted=c.request("DELETE",url,json={**payload,"confirm_delete":True})
            self.assertEqual(deleted.status_code,204,deleted.text)
            self.assertTrue(fixture.cancelled.wait(3))
            fixture.release.set();time.sleep(.1)
            self.assertEqual(fixture.calls,4)
            self.assertEqual(c.get(url+"/reading").status_code,404)

    def test_request_now_unqualified_diagnostic_uses_new_pair_and_never_accepts(self):
        fixture=test_scheduler_app.SchedulerAppTests("test_default_unqualified_opt_in_collects_diagnostics_but_no_accepted_measurement")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        with TestClient(create_app(fixture.db,scheduled_capture=fixture.capture,scheduled_grid_wall_ns=None),base_url="http://localhost") as c:
            source=c.post("/api/v1/sources",json={"name":"Synthetic","url":"http://192.168.10.2/image"}).json()
            from test_calibration_api import OPERATION
            body=setup_body(source_id=source["id"],source_revision=source["revision"],operation={**OPERATION,"enabled":True,"retry_count":0})
            created=c.post("/api/v1/meters/setup",json=body);self.assertEqual(created.status_code,201,created.text)
            config=created.json();meter=config["id"];url="/api/v1/meters/"+meter
            def wait_new(previous=None):
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    reading=c.get(url+"/reading").json();attempt=reading["latest_attempt"]
                    if attempt and attempt["observation_id"]!=previous:
                        self.assertIsNone(reading["last_accepted"])
                        self.assertEqual(attempt["status"],"rejected")
                        self.assertEqual(reading["latest_diagnostic"],attempt)
                        return attempt["observation_id"]
                    time.sleep(.025)
                self.fail("No new synthetic diagnostic attempt")
            first=wait_new();self.assertEqual(fixture.calls,3)
            self.assertEqual(c.post(url+"/reading/request-now",json={"expected_revision":config["revision"]+1}).status_code,409)
            with patch.object(ReadingStore,"request_anchor",side_effect=ReadingConflict("Reading state busy or unavailable; retry request")) as unavailable:
                deadline=time.monotonic()+3
                while not unavailable.called and time.monotonic()<deadline:
                    response=c.post(url+"/reading/request-now",json={"expected_revision":config["revision"]})
                    self.assertEqual(response.status_code,409,response.text)
                    time.sleep(.025)
                self.assertTrue(unavailable.called)
                self.assertEqual(fixture.calls,3,"failed anchor cannot queue an attempt")
            deadline=time.monotonic()+3
            while True:
                requested=c.post(url+"/reading/request-now",json={"expected_revision":config["revision"]})
                if requested.status_code!=409 or time.monotonic()>deadline:break
                time.sleep(.025)
            self.assertEqual(requested.status_code,202,requested.text)
            # The first ordinary attempt committed before the click. A stale
            # browser snapshot could have omitted it, but the server anchor
            # must contain it, not report it as the requested result.
            self.assertEqual(requested.json(),{"meter_id":meter,"status":"scheduled","anchor_observation_id":first})
            wait_new(first);self.assertEqual(fixture.calls,6)
            self.assertEqual(c.get(url+"/history").json()["readings"],[])
            self.assertFalse(c.get("/api/v1/home-assistant").json()["enabled"])
