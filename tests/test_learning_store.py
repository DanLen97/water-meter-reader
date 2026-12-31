"""Synthetic local learning storage; no camera/weights/training/private data."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.learning_store import LearningStore
from reader.reading_store import DiagnosticPair, ReadingStore, Retention
from reader.consensus import Status
from reader.images import verify_jpeg
from test_reading_store import METER, JPEG
import test_reading_store


class LearningStoreTests(unittest.TestCase):
    def setUp(self):
        fixture=test_reading_store.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.fixture=fixture;self.store=fixture.store
        self.learning=LearningStore(self.store)
        self.path=f"/api/v1/meters/{METER}/learning"

    def record(self,raw=2400000,reject=True,jpeg=JPEG):
        fence=self.fixture.prepare()
        config=self.store.get_configuration(METER)
        decision,done=self.fixture.evaluate(fence,[raw]*3,reject=reject)
        self.assertTrue(self.fixture.commit(fence,decision,done,diagnostic=DiagnosticPair(jpeg,jpeg)))
        return fence,config,decision,done

    def append(self,record,token,jpeg=JPEG):
        fence,config,decision,done=record
        return self.learning.collect(fence,config,token,jpeg,sequence=fence.last_sequence,
              captured_at_ms=done-500,clock_verified=True,completed_at_ms=done,deadline=time.monotonic()+2)

    def test_opt_in_retention_dedup_and_aba(self):
        self.assertIsNone(self.learning.opt_in(METER))
        off=self.record();self.assertFalse(self.append(off,None))
        state=self.learning.configure(METER,0,True);token=state["revision"]
        self.assertEqual(self.learning.opt_in(METER),token)
        first=self.record();self.assertTrue(self.append(first,token))
        self.assertFalse(self.append(first,token))
        self.assertFalse(self.append(self.record(),token))  # same original digest
        result=self.learning.snapshot(METER);self.assertEqual(result["pending_count"],1)
        example=result["examples"][0];self.assertEqual(example["status"],"pending")
        self.assertIsNone(example["label_m3"]);self.assertIsNone(example["suggested_raw_m3"])
        self.assertEqual(self.learning.image(METER,example["id"]),JPEG)
        ReadingStore(self.store,Retention(diagnostic_count=0)).apply_retention()
        self.assertEqual(self.learning.image(METER,example["id"]),JPEG)
        self.learning.configure(METER,token,False)
        next_token=self.learning.configure(METER,token+1,True)["revision"]
        self.assertNotEqual(token,next_token)
        self.assertFalse(self.append(first,token))

    def test_caps_and_stale_geometry_do_not_change_mandatory_history(self):
        token=self.learning.configure(METER,0,True)["revision"]
        record=self.record(reject=True)
        with patch("reader.learning_store.MAX_TOTAL_BYTES",len(JPEG.data)-1):
            self.assertFalse(self.append(record,token))
        self.assertEqual(self.learning.snapshot(METER)["examples"],[])
        self.assertTrue(self.fixture.readings.attempts(METER))
        cfg=self.store.get_configuration(METER)
        self.store.update(METER,{"name":"new synthetic name"})
        self.assertFalse(self.append(record,token))

    def test_v11_migration_preserves_existing_history_and_never_backfills(self):
        record=self.record(reject=False)
        old=self.fixture.readings.overview(METER)
        with self.store.connect() as db:
            db.execute("DROP TABLE learning_examples");db.execute("DROP TABLE learning_settings")
            db.execute("PRAGMA user_version=11")
        self.store.initialize()
        self.assertEqual(self.fixture.readings.overview(METER),old)
        self.assertFalse(self.learning.snapshot(METER)["enabled"])
        self.assertEqual(self.learning.snapshot(METER)["examples"],[])
        with self.store.connect() as db:self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],12)

    def test_bulk_cleanup_exact_confirmed_snapshot_and_setting_cas(self):
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(),token))
        first=self.learning.snapshot(METER)["examples"][0]
        self.learning.label(METER,first["id"],0,"confirmed","2.4")
        item={"id":first["id"],"expected_revision":1}
        from reader.learning_store import LearningConflict
        with self.assertRaises(LearningConflict):self.learning.configure(METER,0,False)
        with self.assertRaises(LearningConflict):
            self.learning.delete_confirmed(METER,[item,{"id":str(uuid4()),"expected_revision":0}])
        self.assertEqual(self.learning.snapshot(METER)["usage"]["meter_count"],1)
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.post(self.path+"/delete-confirmed",json={"confirm_delete":True,"examples":[item]})
            self.assertEqual(response.status_code,200);self.assertEqual(response.json()["usage"]["meter_count"],0)
            self.assertEqual(client.get(self.path+"/status").json()["pending_count"],0)

    def test_meter_delete_cascades_separate_examples_and_setting(self):
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(),token))
        # No running MQTT worker in this fixture; exercise the real FK
        # deletion transaction under its documented already-idle precondition.
        from reader.mqtt_settings import MqttSettingsStore
        MqttSettingsStore(self.store.path).initialize()
        config=self.store.get_configuration(METER)
        self.assertTrue(self.store.delete_meter(METER,config["revision"]))
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            self.assertEqual(client.get(self.path).status_code,404)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_settings").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_examples").fetchone()[0],0)

    def test_ingress_boundary_and_mutation_intent(self):
        from reader.security import HA_SUPERVISOR_IP
        from test_haos_ingress import HEADERS,MUTATION
        with patch.dict("os.environ",{"WMR_DEPLOYMENT":"haos"},clear=False):
            app=create_app(self.store.path,start_scheduler=False)
        with TestClient(app,base_url="http://localhost",client=(HA_SUPERVISOR_IP,12345)) as c:
            response=c.get(self.path+"/status",headers=HEADERS)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertFalse(response.json()["enabled"])
            data={"expected_revision":0,"enabled":True}
            self.assertEqual(c.patch(self.path,json=data,headers=HEADERS).status_code,403)
            self.assertEqual(c.get(self.path,headers={**HEADERS,"sec-fetch-site":"cross-site"}).status_code,403)
            self.assertEqual(c.patch(self.path,json=data,headers=MUTATION).status_code,200)
        with TestClient(app,base_url="http://localhost",client=("192.168.10.5",12345)) as c:
            self.assertEqual(c.get(self.path+"/status",headers=HEADERS).status_code,403)

    def test_full_meter_and_global_budget_no_eviction(self):
        token=self.learning.configure(METER,0,True)["revision"]
        first=self.record();self.assertTrue(self.append(first,token))
        before=self.learning.snapshot(METER)
        from test_calibration_api import reference
        other=verify_jpeg(reference(240,181))
        # Stored optional image need not match current reference dimensions,
        # since registration can reject; original identity remains exact.
        second=self.record(jpeg=other)
        with patch("reader.learning_store.MAX_METER_COUNT",1):
            self.assertTrue(self.learning.snapshot(METER)["usage"]["full"])
            self.assertFalse(self.append(second,token,jpeg=other))
        with patch("reader.learning_store.MAX_TOTAL_BYTES",len(JPEG.data)+len(other.data)-1):
            self.assertFalse(self.append(second,token,jpeg=other))
        self.assertEqual(self.learning.snapshot(METER),before)

    def test_public_label_scope_cas_delete_no_measurement_edits(self):
        token=self.learning.configure(METER,0,True)["revision"]
        record=self.record();self.assertTrue(self.append(record,token))
        example=self.learning.snapshot(METER)["examples"][0];eid=example["id"]
        before=self.fixture.readings.overview(METER)
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(self.path);self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(response.json()["pending_count"],1)
            self.assertEqual(client.get(self.path+"/status").json()["pending_count"],1)
            base=self.path+"/examples/"+eid
            self.assertEqual(client.get(base+"/image").content,JPEG.data)
            # Configured display has 0.1 m3 resolution.
            bad=client.patch(base+"/label",json={"expected_revision":0,"status":"confirmed","label_m3":"2.45"})
            self.assertEqual(bad.status_code,422)
            ok=client.patch(base+"/label",json={"expected_revision":0,"status":"confirmed","label_m3":"2.4"})
            self.assertEqual(ok.status_code,200,ok.text);self.assertEqual(ok.json()["label_m3"],"2.4")
            self.assertEqual(ok.json()["revision"],1)
            self.assertEqual(client.patch(base+"/label",json={"expected_revision":0,"status":"uncertain","label_m3":None}).status_code,409)
            other=client.get("/api/v1/meters").json()["meters"][0]["id"]
            self.assertNotEqual(other,METER)
            self.assertEqual(client.get(base.replace(METER,other)+"/image").status_code,404)
            self.assertEqual(client.request("DELETE",base,json={"expected_revision":1,"confirm_delete":False}).status_code,422)
            self.assertEqual(client.request("DELETE",base,json={"expected_revision":1,"confirm_delete":True}).status_code,204)
            self.assertEqual(client.get(base+"/image").status_code,404)
        self.assertEqual(self.fixture.readings.overview(METER),before)
