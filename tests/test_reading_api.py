"""Public history and explicit acquisition/rollover/resume contracts."""
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.reading_store import DiagnosticPair, ReadingStore
from reader.store import Store
from test_calibration_api import OPERATION,setup_body,reference
import test_reading_store

class ReadingApiTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/"test.sqlite3"

    def test_v6_migration_disabled_by_default_and_no_accepted_measurement(self):
        with TestClient(create_app(self.db,start_scheduler=False),base_url="http://localhost") as client:
            meter=client.get("/api/v1/meters").json()["meters"][0]
            path="/api/v1/meters/"+meter["id"]
            self.assertEqual(client.get(path+"/reading").json(),{
                "meter_id":meter["id"],"last_accepted":None,"latest_attempt":None,"latest_diagnostic":None,"manual_baseline_m3":"12.345678",
                "manual_baseline_confirmed":False,"manual_event_id":None,"resume_required":False,
                "schedule":{"state":"paused","next_attempt_at_ms":None,"next_attempt_in_ms":None}})
            self.assertEqual(client.get(path+"/history").json(),{"meter_id":meter["id"],"readings":[],"attempts":[]})
            conf=client.get(path+"/configuration").json()
            self.assertIs(conf["operation"]["enabled"],False)
            self.assertIsNone(conf["operation"]["rollover_capacity_m3"])
            self.assertEqual(client.get(path+"/history?limit=101").status_code,422)
            self.assertEqual(client.get(path+"/history?limit=1&limit=2").status_code,422)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],22)
            # Simulate the real v4 layout with new tables absent.
            for table in ("reading_diagnostics","reading_attempts","accepted_history","last_accepted",
                          "reading_resumes","reading_state"):
                db.execute("DROP TABLE "+table)
            import json
            for key,document in db.execute("SELECT meter_id,document FROM meter_configuration").fetchall():
                state=json.loads(document)
                del state["operation"]["enabled"]
                del state["operation"]["rollover_capacity_m3"]
                db.execute("UPDATE meter_configuration SET document=? WHERE meter_id=?",(json.dumps(state),key))
            db.execute("PRAGMA user_version=4")
        with TestClient(create_app(self.db,start_scheduler=False),base_url="http://localhost") as client:
            self.assertEqual(client.get(path+"/reading").json()["last_accepted"],None)

    def test_v5_to_v6_keeps_existing_diagnostic_and_accepted_history_without_hint(self):
        fixture=test_reading_store.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        fence=fixture.prepare();decision,done=fixture.evaluate(fence,[2_400_000]*3)
        from test_reading_store import JPEG,METER
        self.assertTrue(fixture.commit(fence,decision,done,diagnostic=DiagnosticPair(JPEG,JPEG)))
        before=fixture.readings.overview(METER);history=fixture.readings.history_snapshot(METER)
        config=fixture.store.get_configuration(METER)
        with fixture.store.connect() as db:
            db.execute("ALTER TABLE reading_diagnostics DROP COLUMN optical_hint_ml")
            db.execute("PRAGMA user_version=5")
        with TestClient(create_app(fixture.store.path,start_scheduler=False),base_url="http://localhost") as client:
            path="/api/v1/meters/"+METER
            self.assertEqual(client.get(path+"/reading").json(),{**before,"schedule":{"state":"unavailable","next_attempt_at_ms":None,"next_attempt_in_ms":None}})
            self.assertEqual(client.get(path+"/history").json(),history)
            self.assertIsNone(before["latest_attempt"]["optical_hint_m3"])
            self.assertEqual(client.get(path+"/configuration").json(),config)
            diagnostic=path+f"/attempts/{fence.observation_id}/diagnostic/original"
            self.assertEqual(client.get(diagnostic).content,JPEG.data)
            self.assertEqual(client.get(diagnostic.replace("original","overlay")).content,JPEG.data)
        with fixture.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],22)
            self.assertIsNone(db.execute("SELECT optical_hint_ml FROM reading_diagnostics").fetchone()[0])


    def test_v14_stage_metadata_migration_preserves_history_and_api(self):
        fixture=test_reading_store.ReadingStoreTests("test_invalid_optional_duration_abstains_without_changing_acceptance")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        fence=fixture.prepare();decision,done=fixture.evaluate(fence,[2_400_000]*3)
        from test_reading_store import JPEG,METER
        self.assertTrue(fixture.commit(fence,decision,done,duration_ms=900,diagnostic=DiagnosticPair(JPEG,JPEG)))
        old=fixture.readings.history_snapshot(METER)
        self.assertNotIn("stage_timings_ms",old["attempts"][0])
        with fixture.store.connect() as db:
            for field in ("camera_duration_ms","preparation_duration_ms","recognition_duration_ms"):
                db.execute("ALTER TABLE reading_attempts DROP COLUMN "+field)
            db.execute("DROP TABLE reading_bootstrap_evidence")
            db.execute("PRAGMA user_version=14")
        with TestClient(create_app(fixture.store.path,start_scheduler=False),base_url="http://localhost") as client:
            path="/api/v1/meters/"+METER
            self.assertEqual(client.get(path+"/history").json(),old)
            self.assertEqual(client.get(path+f"/attempts/{fence.observation_id}/diagnostic/original").content,JPEG.data)
            second=fixture.prepare();decision,done=fixture.evaluate(second,[2_400_000]*3,reject=True)
            self.assertTrue(fixture.commit(second,decision,done,duration_ms=1000,
                                          stage_timings_ms={"camera":100,"preparation":250}))
            new=client.get(path+"/history").json()
            self.assertEqual(new["attempts"][0]["stage_timings_ms"],{"camera":100,"preparation":250,"unmeasured":650})
            self.assertEqual(new["attempts"][1],old["attempts"][0])
            self.assertEqual(client.get(path+"/reading").json()["latest_attempt"],new["attempts"][0])
            self.assertEqual(new["readings"],old["readings"])
        with fixture.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],22)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reading_bootstrap_evidence").fetchone()[0],0)
            self.assertEqual(tuple(db.execute("SELECT camera_duration_ms,preparation_duration_ms,recognition_duration_ms FROM reading_attempts WHERE observation_id=?",(fence.observation_id,)).fetchone()),(None,None,None))

    def test_enable_and_rollover_require_explicit_valid_persisted_configuration(self):
        with TestClient(create_app(self.db,start_scheduler=False),base_url="http://localhost") as client:
            source=client.post("/api/v1/sources",json={"name":"Synthetic","url":"http://192.168.10.2/image"}).json()
            setup=setup_body(source_id=source["id"],source_revision=source["revision"])
            response=client.post("/api/v1/meters/setup",json=setup)
            self.assertEqual(response.status_code,201,response.text)
            conf=response.json()
            path="/api/v1/meters/"+conf["id"]+"/configuration"
            self.assertFalse(conf["operation"]["enabled"])
            def patch(op,confirm=False):
                return client.patch(path,json={"expected_revision":conf["revision"],"step":"operation",
                                               "operation":op,"confirm_baseline":confirm})
            self.assertEqual(patch({**OPERATION,"enabled":True,"rollover_capacity_m3":"9"}).status_code,422)
            self.assertEqual(patch({**OPERATION,"enabled":"true"}).status_code,422)
            response=patch({**OPERATION,"enabled":True,"rollover_capacity_m3":"10"})
            self.assertEqual(response.status_code,200,response.text)
            conf=response.json()
            self.assertTrue(conf["operation"]["enabled"])
            self.assertEqual(conf["operation"]["rollover_capacity_m3"],"10")
            response=patch({**OPERATION,"interval_seconds":600})
            self.assertEqual(response.status_code,200,response.text)
            conf=response.json()
            self.assertTrue(conf["operation"]["enabled"])
            self.assertEqual(conf["operation"]["rollover_capacity_m3"],"10")
            changed=client.patch(path,json={"expected_revision":conf["revision"],"step":"dials","dials":[]}).json()
            self.assertFalse(changed["operation"]["enabled"])
            self.assertIsNone(changed["operation"]["rollover_capacity_m3"])
            denied=client.patch(path,json={"expected_revision":changed["revision"],"step":"operation",
                                           "operation":{**OPERATION,"enabled":True},"confirm_baseline":False})
            self.assertEqual(denied.status_code,422)
            missing=client.post("/api/v1/meters/setup",json=setup_body(operation={**OPERATION,"enabled":True}))
            self.assertEqual(missing.status_code,422)

    def test_same_value_explicit_refresh_requires_review_and_source_change_disarms(self):
        fixture=test_reading_store.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fence=fixture.prepare()
        d,done=fixture.evaluate(fence,[2_400_000]*3)
        self.assertTrue(fixture.commit(fence,d,done))
        from test_reading_store import METER,SOURCE
        path="/api/v1/meters/"+METER
        with TestClient(create_app(fixture.store.path,start_scheduler=False),base_url="http://localhost") as client:
            conf=client.get(path+"/configuration").json()
            old=client.get(path+"/reading").json()
            ordinary=client.patch(path+"/configuration",json={"expected_revision":conf["revision"],"step":"operation",
                            "operation":{**OPERATION,"max_rate_m3_per_hour":"360"},"confirm_baseline":True})
            self.assertEqual(ordinary.status_code,200,ordinary.text)
            self.assertEqual(client.get(path+"/reading").json()["manual_event_id"],old["manual_event_id"])
            conf=ordinary.json()
            changed=client.patch(path+"/configuration",json={"expected_revision":conf["revision"],"step":"operation",
                            "operation":{**OPERATION,"max_rate_m3_per_hour":"360","enabled":False},
                            "confirm_baseline":True,"refresh_baseline":True})
            self.assertEqual(changed.status_code,200,changed.text)
            conf=changed.json()
            current=client.get(path+"/reading").json()
            self.assertTrue(current["resume_required"])
            self.assertNotEqual(current["manual_event_id"],old["manual_event_id"])
            self.assertEqual(current["last_accepted"],old["last_accepted"])
            self.assertEqual(client.patch(path+"/configuration",json={"expected_revision":conf["revision"],"step":"operation",
                            "operation":{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True},
                            "confirm_baseline":False}).status_code,409)
            resume={"expected_revision":conf["revision"],"reference_digest":conf["reference"]["digest"],
                    "manual_event_id":current["manual_event_id"],"previous_observation_id":old["last_accepted"]["observation_id"],
                    "confirm_replacement":True}
            self.assertEqual(client.post(path+"/configuration/resume",json=resume).status_code,200)
            enabled=client.patch(path+"/configuration",json={"expected_revision":conf["revision"],"step":"operation",
                            "operation":{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True},
                            "confirm_baseline":False})
            self.assertEqual(enabled.status_code,200,enabled.text)
            self.assertTrue(enabled.json()["operation"]["enabled"])
            self.assertEqual(client.patch("/api/v1/sources/"+SOURCE,json={"url":"http://192.168.10.3/image"}).status_code,200)
            self.assertFalse(client.get(path+"/configuration").json()["operation"]["enabled"])
            self.assertEqual(client.get(path+"/reading").json()["last_accepted"],old["last_accepted"])

    def test_history_images_and_manual_resume_only_explicit_same_meter(self):
        # Reuse independently controlled fixture store and synthetic consensus.
        fixture=test_reading_store.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fence=fixture.prepare()
        d,done=fixture.evaluate(fence,[2_400_000]*3)
        from test_reading_store import JPEG,METER
        self.assertTrue(fixture.commit(fence,d,done,diagnostic=DiagnosticPair(JPEG,JPEG)))
        path="/api/v1/meters/"+METER
        with TestClient(create_app(fixture.store.path,start_scheduler=False),base_url="http://localhost") as client:
            overview=client.get(path+"/reading").json()
            self.assertEqual(overview["last_accepted"]["raw_m3"],"2.4")
            self.assertEqual(overview["last_accepted"]["total_m3"],"2.4")
            self.assertEqual(overview["manual_baseline_m3"],"2.3")
            self.assertEqual(overview["latest_attempt"]["status"],"accepted")
            event=overview["last_accepted"]["observation_id"]
            self.assertEqual(client.get(path+"/history?limit=1").json()["readings"],[overview["last_accepted"]])
            diagnostic=path+"/attempts/"+event+"/diagnostic/original"
            image=client.get(diagnostic)
            self.assertEqual(image.status_code,200)
            self.assertEqual(image.content,JPEG.data)
            self.assertEqual(image.headers["cross-origin-resource-policy"],"same-origin")
            self.assertEqual(image.headers["cache-control"],"no-store")
            self.assertEqual(client.get(diagnostic.replace("original","unknown")).status_code,404)
            other=client.get("/api/v1/meters").json()["meters"][0]["id"]
            self.assertEqual(client.get(diagnostic.replace(METER,other)).status_code,404)
            config=client.get(path+"/configuration").json()
            changed=client.patch(path+"/configuration",json={"expected_revision":config["revision"],"step":"operation",
                       "operation":{**OPERATION,"max_rate_m3_per_hour":"360","baseline_m3":"0.1","enabled":False},
                       "confirm_baseline":True})
            self.assertEqual(changed.status_code,200,changed.text)
            config=changed.json()
            overview=client.get(path+"/reading").json()
            self.assertTrue(overview["resume_required"])
            body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],
                  "manual_event_id":overview["manual_event_id"],"previous_observation_id":event,"confirm_replacement":True}
            resume=path+"/configuration/resume"
            self.assertEqual(client.post(resume,json={**body,"confirm_replacement":False}).status_code,422)
            self.assertEqual(client.post(resume,json={**body,"manual_event_id":0}).status_code,409)
            response=client.post(resume,json=body)
            self.assertEqual(response.status_code,200,response.text)
            self.assertFalse(response.json()["resume_required"])
            self.assertEqual(response.json()["last_accepted"],overview["last_accepted"])
            self.assertEqual(client.post(resume,json=body).status_code,409)

if __name__=="__main__":
    unittest.main()
