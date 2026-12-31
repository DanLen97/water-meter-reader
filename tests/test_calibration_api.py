import base64
import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from reader.app import create_app

BASE_ORIENTATION={"quarter_turns":0,"fine_millidegrees":0}
DIGITS=[{"id":"digit-one","rect":{"x":100000,"y":200000,"width":200000,"height":100000},"exponent":0}]
DIALS=[{"id":"dial-tenth","rect":{"x":400000,"y":600000,"width":200000,"height":200000},"exponent":-1,
        "center":{"x":500000,"y":700000},"zero":{"x":500000,"y":600000},"direction":"cw"}]
OPERATION={"interval_seconds":300,"max_rate_m3_per_hour":"1.25","frames_per_attempt":3,
           "retry_count":2,"ha_included":True,"baseline_m3":"2.3"}


def reference(width=801,height=499,orientation=None):
    picture=Image.new("RGB",(width,height),(20,110,220))
    data=io.BytesIO()
    if orientation is not None:
        exif=Image.Exif()
        exif[274]=orientation
        picture.save(data,"JPEG",exif=exif)
    else:
        picture.save(data,"JPEG")
    return data.getvalue()


def setup_body(image=None,**changes):
    return {"name":"Calibrated demo","source_id":None,"source_revision":None,
            "reference_jpeg_base64":base64.b64encode(image if image is not None else reference()).decode(),
            "orientation":BASE_ORIENTATION,"digits":DIGITS,"dials":DIALS,"operation":OPERATION,
            "confirm_calibration":True,"confirm_baseline":True,**changes}


class CalibrationApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database=Path(self.temp.name)/"reader.sqlite3"

    def client(self):
        return TestClient(create_app(self.database),base_url="http://localhost")

    def test_existing_demo_has_independent_unconfirmed_configuration(self):
        with self.client() as client:
            meter=client.get("/api/v1/meters").json()["meters"][0]
            response=client.get(f"/api/v1/meters/{meter['id']}/configuration")
            self.assertEqual(response.status_code,200)
            result=response.json()
            self.assertEqual(result["id"],meter["id"])
            self.assertEqual(result["name"],meter["name"])
            self.assertIsNone(result["source_id"])
            self.assertIsNone(result["source_revision"])
            self.assertEqual(result["revision"],0)
            self.assertEqual(result["geometry_revision"],0)
            self.assertIsNone(result["confirmed_geometry_revision"])
            self.assertEqual(result["calibration_status"],"unconfigured")
            self.assertIsNone(result["reference"])
            self.assertEqual(result["orientation"],BASE_ORIENTATION)
            self.assertEqual(result["digits"],[])
            self.assertEqual(result["dials"],[])
            self.assertEqual(result["operation"],{**OPERATION,"max_rate_m3_per_hour":None,"frames_per_attempt":2,"retry_count":1,
                                                 "ha_included":False,"baseline_m3":"12.345678",
                                                 "enabled":False,"rollover_capacity_m3":None,
                                                 "baseline_confirmed":False,"baseline_confirmation_error":"baseline_geometry_incomplete"})
            self.assertIsNone(result["resolution_ml"])

    def test_new_defaults_do_not_reset_existing_persisted_operation_values(self):
        from reader.store import Store
        from reader.configuration import load_state,save_state
        with self.client() as c:
            demo=c.get("/api/v1/meters").json()["meters"][0]
            path="/api/v1/meters/"+demo["id"]+"/configuration"
            self.assertEqual((c.get(path).json()["operation"]["frames_per_attempt"],c.get(path).json()["operation"]["retry_count"]),(2,1))
        # Simulate previously stored explicit settings in the old schema.
        with Store(self.database).connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state=load_state(db,demo["id"])
            state["operation"].update(frames_per_attempt=3,retry_count=2)
            save_state(db,demo["id"],state)
            db.execute("PRAGMA user_version=6")
        with self.client() as c:
            existing=c.get(path).json()["operation"]
            self.assertEqual((existing["frames_per_attempt"],existing["retry_count"]),(3,2))
            created=c.post("/api/v1/meters",json={"name":"New synthetic","baseline_m3":None})
            self.assertEqual(created.status_code,201,created.text)
            fresh=c.get("/api/v1/meters/"+created.json()["id"]+"/configuration").json()["operation"]
            self.assertEqual((fresh["frames_per_attempt"],fresh["retry_count"]),(2,1))
            self.assertFalse(fresh["enabled"]);self.assertFalse(fresh["ha_included"])

    def test_setup_is_atomic_complete_and_reference_bytes_persist_after_restart(self):
        image=reference(499,801,6)  # decodes upright 801x499
        digest=hashlib.sha256(image).hexdigest()
        with self.client() as client:
            for body in (
                setup_body(image,confirm_calibration=False),
                setup_body(image,confirm_baseline=False),
                setup_body(image,digits=[]),
                setup_body(image,dials=[{**DIALS[0],"exponent":-2}]),
                setup_body(image,operation={**OPERATION,"baseline_m3":None}),
                setup_body(image,operation={**OPERATION,"baseline_m3":"12.3"}),
                setup_body(image,operation={**OPERATION,"baseline_m3":"2.35"}),
                setup_body(image,source_id="90000000-0000-4000-8000-000000000001"),
                setup_body(image,reference_jpeg_base64="not-base64"),
            ):
                response=client.post("/api/v1/meters/setup",json=body)
                self.assertEqual(response.status_code,422,response.text)
                self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]),1)
            response=client.post("/api/v1/meters/setup",json=setup_body(image))
            self.assertEqual(response.status_code,201,response.text)
            config=response.json()
            self.assertEqual(config["calibration_status"],"confirmed")
            self.assertEqual(config["confirmed_geometry_revision"],config["geometry_revision"])
            self.assertEqual(config["reference"],{"digest":digest,"width":801,"height":499})
            self.assertEqual(config["digits"],DIGITS)
            self.assertEqual(config["dials"],DIALS)
            self.assertEqual(config["resolution_ml"],"100000")
            self.assertTrue(config["operation"]["baseline_confirmed"])
            self.assertEqual(config["operation"]["baseline_m3"],"2.3")
            meter_path=f"/api/v1/meters/{config['id']}"
            self.assertEqual(client.get(meter_path).json()["mode"],"demo")
            self.assertEqual(client.get(meter_path+"/reference").content,image)
        with self.client() as client:
            self.assertEqual(client.get(meter_path+"/configuration").json(),config)
            result=client.get(meter_path+"/reference")
            self.assertEqual(result.content,image)
            self.assertEqual(result.headers["etag"],f'"{digest}"')

    def test_existing_steps_revision_conflicts_rotation_and_explicit_reconfirmation(self):
        image=reference()
        digest=hashlib.sha256(image).hexdigest()
        with self.client() as client:
            meter=client.get("/api/v1/meters").json()["meters"][0]
            path=f"/api/v1/meters/{meter['id']}/configuration"
            state=client.get(path).json()
            def save(step,**fields):
                nonlocal state
                response=client.patch(path,json={"expected_revision":state["revision"],"step":step,**fields})
                self.assertEqual(response.status_code,200,response.text)
                state=response.json()
                return state
            save("reference",orientation=BASE_ORIENTATION,reference_jpeg_base64=base64.b64encode(image).decode())
            self.assertEqual(state["reference"]["digest"],digest)
            self.assertEqual(state["calibration_status"],"unconfigured")
            before=state
            rejected=client.patch(path,json={"expected_revision":state["revision"],"step":"digits",
                                             "digits":[{**DIGITS[0],"rect":{"x":0,"y":0,"width":1,"height":1}}]})
            self.assertEqual(rejected.status_code,422)
            self.assertEqual(client.get(path).json(),before)
            save("digits",digits=DIGITS)
            self.assertEqual(state["calibration_status"],"needs_confirmation")
            save("dials",dials=DIALS)
            self.assertEqual(state["resolution_ml"],"100000")
            geometry_revision=state["geometry_revision"]
            save("operation",operation=OPERATION,confirm_baseline=True)
            self.assertTrue(state["operation"]["baseline_confirmed"])
            self.assertIsNone(state["confirmed_geometry_revision"])
            self.assertEqual(state["geometry_revision"],geometry_revision)
            stale=client.patch(path,json={"expected_revision":state["revision"]-1,"step":"source","name":"stale"})
            self.assertEqual((stale.status_code,stale.json()["code"]),(409,"configuration_conflict"))
            wrong=client.post(path+"/confirm",json={"expected_revision":state["revision"],"reference_digest":"0"*64})
            self.assertEqual((wrong.status_code,wrong.json()["code"]),(409,"configuration_conflict"))
            response=client.post(path+"/confirm",json={"expected_revision":state["revision"],"reference_digest":digest})
            self.assertEqual(response.status_code,200,response.text)
            state=response.json()
            self.assertEqual(state["calibration_status"],"confirmed")
            confirmed=state["geometry_revision"]
            save("operation",operation={**OPERATION,"interval_seconds":600},confirm_baseline=False)
            self.assertEqual(state["confirmed_geometry_revision"],confirmed)
            self.assertTrue(state["operation"]["baseline_confirmed"])
            save("reference",orientation={"quarter_turns":0,"fine_millidegrees":17000})
            self.assertEqual(state["calibration_status"],"needs_confirmation")
            self.assertIsNone(state["confirmed_geometry_revision"])
            self.assertEqual(state["digits"][0]["rect"],{"x":196029,"y":167367,"width":183980,"height":132806})
            save("reference",orientation={"quarter_turns":1,"fine_millidegrees":0})
            self.assertEqual(state["digits"][0]["rect"],{"x":700000,"y":100000,"width":100000,"height":200000})
            save("reference",orientation=BASE_ORIENTATION)
            self.assertEqual(state["digits"],DIGITS)
            self.assertEqual(state["dials"],DIALS)
            self.assertEqual(state["reference"]["digest"],digest)
            self.assertEqual(client.get(path.removesuffix("/configuration")+"/reference").content,image)
            self.assertEqual(state["calibration_status"],"needs_confirmation")
        with self.client() as client:
            self.assertEqual(client.get(path).json(),state)
            replacement=reference(64,48)
            response=client.patch(path,json={"expected_revision":state["revision"],"step":"reference",
                                            "orientation":BASE_ORIENTATION,"reference_jpeg_base64":base64.b64encode(replacement).decode()})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()["digits"],[])
            self.assertEqual(response.json()["dials"],[])
            self.assertEqual(response.json()["calibration_status"],"unconfigured")
            self.assertFalse(response.json()["operation"]["baseline_confirmed"])
            self.assertEqual(response.json()["operation"]["baseline_confirmation_error"],"baseline_geometry_incomplete")
            state=response.json()
            state=client.patch(path,json={"expected_revision":state["revision"],"step":"digits","digits":DIGITS}).json()
            state=client.patch(path,json={"expected_revision":state["revision"],"step":"dials","dials":DIALS}).json()
            self.assertFalse(state["operation"]["baseline_confirmed"])
            self.assertIsNone(state["operation"]["baseline_confirmation_error"])
            state=client.patch(path,json={"expected_revision":state["revision"],"step":"operation",
                                        "operation":OPERATION,"confirm_baseline":True}).json()
            self.assertTrue(state["operation"]["baseline_confirmed"])

    def test_legacy_mutations_cannot_bypass_calibration_confirmation_or_revision(self):
        image=reference()
        with self.client() as client:
            source=client.post("/api/v1/sources",json={"name":"Synthetic camera","url":"http://192.168.10.5/frame"}).json()
            state=client.post("/api/v1/meters/setup",json=setup_body(image,source_id=source["id"],source_revision=source["revision"])).json()
            path=f"/api/v1/meters/{state['id']}"
            config_path=path+"/configuration"
            self.assertEqual(state["calibration_status"],"confirmed")
            rev=state["revision"]
            self.assertEqual(client.patch(path,json={"name":"Renamed demo"}).status_code,200)
            state=client.get(config_path).json()
            self.assertEqual(state["revision"],rev+1)
            self.assertEqual(state["calibration_status"],"confirmed")
            self.assertEqual(client.patch(path,json={"baseline_m3":"13.0"}).status_code,200)
            state=client.get(config_path).json()
            self.assertFalse(state["operation"]["baseline_confirmed"])
            self.assertEqual(state["operation"]["baseline_m3"],"13")
            self.assertEqual(state["calibration_status"],"confirmed")
            source_path=f"/api/v1/sources/{source['id']}"
            self.assertEqual(client.patch(source_path,json={"url":"http://192.168.10.5/different"}).status_code,200)
            state=client.get(config_path).json()
            self.assertEqual(state["calibration_status"],"needs_confirmation")
            self.assertIsNone(state["confirmed_geometry_revision"])
            self.assertEqual(client.post(config_path+"/confirm",json={"expected_revision":state["revision"],
                                "reference_digest":state["reference"]["digest"]}).status_code,200)
            self.assertEqual(client.patch(path,json={"source_id":None}).status_code,200)
            state=client.get(config_path).json()
            self.assertEqual(state["calibration_status"],"needs_confirmation")
            self.assertEqual(client.post(config_path+"/confirm",json={"expected_revision":state["revision"],
                                "reference_digest":state["reference"]["digest"]}).status_code,200)
            replacement=reference(64,48)
            self.assertEqual(client.post(path+"/reference",content=replacement,
                headers={"Content-Type":"image/jpeg","X-WMR-Upload":"1"}).status_code,204)
            changed=client.get(config_path).json()
            self.assertEqual(changed["calibration_status"],"unconfigured")
            self.assertEqual(changed["digits"],[])
            self.assertEqual(changed["dials"],[])
            self.assertEqual(changed["reference"]["digest"],hashlib.sha256(replacement).hexdigest())

    def test_incompatible_geometry_preserves_raw_manual_value_but_invalidates_baseline_confirmation(self):
        image=reference()
        tens={**DIGITS[0],"id":"digit-ten","exponent":1,
              "rect":{"x":10000,"y":50000,"width":200000,"height":120000}}
        with self.client() as client:
            response=client.post("/api/v1/meters/setup",json=setup_body(image,digits=[tens,*DIGITS],
                                 operation={**OPERATION,"baseline_m3":"12.3"}))
            self.assertEqual(response.status_code,201,response.text)
            state=response.json()
            path=f"/api/v1/meters/{state['id']}/configuration"
            response=client.patch(path,json={"expected_revision":state["revision"],"step":"digits","digits":DIGITS})
            self.assertEqual(response.status_code,200,response.text)
            state=response.json()
            self.assertEqual(state["operation"]["baseline_m3"],"12.3")
            self.assertFalse(state["operation"]["baseline_confirmed"])
            self.assertEqual(state["operation"]["baseline_confirmation_error"],"baseline_range")
            failed=client.patch(path,json={"expected_revision":state["revision"],"step":"operation",
                                        "operation":{**OPERATION,"baseline_m3":"2.35"},"confirm_baseline":True})
            self.assertEqual(failed.status_code,422)
            self.assertEqual(client.get(path).json(),state)
            response=client.patch(path,json={"expected_revision":state["revision"],"step":"digits","digits":[tens,*DIGITS]})
            state=response.json()
            self.assertFalse(state["operation"]["baseline_confirmed"])
            self.assertIsNone(state["operation"]["baseline_confirmation_error"])
            response=client.patch(path,json={"expected_revision":state["revision"],"step":"operation",
                                             "operation":{**OPERATION,"baseline_m3":"12.3"},"confirm_baseline":True})
            self.assertEqual(response.status_code,200)
            state=response.json()
            self.assertTrue(state["operation"]["baseline_confirmed"])
            response=client.patch(path,json={"expected_revision":state["revision"],"step":"dials","dials":[]})
            state=response.json()
            self.assertEqual(state["operation"]["baseline_m3"],"12.3")
            self.assertFalse(state["operation"]["baseline_confirmed"])
            self.assertEqual(state["operation"]["baseline_confirmation_error"],"baseline_resolution")
        with self.client() as client:
            self.assertEqual(client.get(path).json(),state)

    def test_incomplete_demo_operation_save_does_not_confirm_baseline_or_geometry(self):
        with self.client() as client:
            meter=client.get("/api/v1/meters").json()["meters"][0]
            path=f"/api/v1/meters/{meter['id']}/configuration"
            state=client.get(path).json()
            body={"expected_revision":state["revision"],"step":"operation","operation":OPERATION,
                  "confirm_baseline":True}
            self.assertEqual(client.patch(path,json=body).status_code,422)
            self.assertEqual(client.get(path).json(),state)
            body["confirm_baseline"]=False
            response=client.patch(path,json=body)
            self.assertEqual(response.status_code,200)
            result=response.json()
            self.assertEqual(result["operation"]["baseline_m3"],"2.3")
            self.assertFalse(result["operation"]["baseline_confirmed"])
            self.assertEqual(result["calibration_status"],"unconfigured")
            self.assertIsNone(result["confirmed_geometry_revision"])
            body={**body,"expected_revision":result["revision"],"confirm_calibration":True}
            self.assertEqual(client.patch(path,json=body).status_code,422)

    def test_setup_body_and_decoded_reference_are_independently_bounded_and_guarded(self):
        from reader.images import MAX_BASE64_JPEG_CHARS
        from reader.app import MAX_CALIBRATION_JSON_BYTES
        with self.client() as client:
            url="/api/v1/meters/setup"
            self.assertEqual(client.post(url,json=setup_body(),headers={"Origin":"http://evil.example"}).status_code,403)
            self.assertEqual(client.post(url,data={"name":"wrong"}).status_code,415)
            error=client.post(url,json=setup_body(reference_jpeg_base64="A"*(MAX_BASE64_JPEG_CHARS+4)))
            self.assertEqual((error.status_code,error.json()["code"]),(413,"image_size"))
            error=client.post(url,content=iter([b"x"*MAX_CALIBRATION_JSON_BYTES,b"x"]),
                              headers={"Content-Type":"application/json"})
            self.assertEqual(error.status_code,413)
            duplicate=client.post(url,content=b'{"name":"first","name":"second"}',headers={"Content-Type":"application/json"})
            self.assertEqual(duplicate.status_code,422)
            self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]),1)
            self.assertEqual(client.post(url,json=setup_body()).status_code,201)

    def test_v2_camera_database_migration_preserves_camera_reference_and_unconfirmed_baseline(self):
        import sqlite3
        image=reference(64,48)
        digest=hashlib.sha256(image).hexdigest()
        meter_id="90000000-0000-4000-8000-000000000001"
        source_id="90000000-0000-4000-8000-000000000002"
        db=sqlite3.connect(self.database)
        try:
            db.executescript("""
                CREATE TABLE meters (id TEXT PRIMARY KEY NOT NULL,name TEXT NOT NULL,baseline_ml INTEGER,
                                     source_id TEXT REFERENCES sources(id));
                CREATE TABLE sources (id TEXT PRIMARY KEY NOT NULL,name TEXT NOT NULL,url TEXT NOT NULL,
                                      username TEXT,password TEXT);
                CREATE TABLE meter_references (meter_id TEXT PRIMARY KEY REFERENCES meters(id),image BLOB NOT NULL,
                                               digest TEXT NOT NULL,width INTEGER NOT NULL,height INTEGER NOT NULL);
                PRAGMA user_version=2;
            """)
            db.execute("INSERT INTO sources VALUES (?,?,?,?,?)",(source_id,"Synthetic private camera",
                       "http://192.168.10.5/frame","fixture-user","fixture-password"))
            db.execute("INSERT INTO meters VALUES (?,?,?,?)",(meter_id,"Previous meter",1234567,source_id))
            db.execute("INSERT INTO meter_references VALUES (?,?,?,?,?)",(meter_id,image,digest,64,48))
            db.commit()
        finally:
            db.close()
        with self.client() as client:
            path=f"/api/v1/meters/{meter_id}"
            config=client.get(path+"/configuration").json()
            self.assertEqual(config["reference"],{"digest":digest,"width":64,"height":48})
            self.assertEqual(config["source_id"],source_id)
            self.assertEqual(config["source_revision"],0)
            self.assertEqual(client.get("/api/v1/sources").json()["sources"][0]["revision"],0)
            self.assertEqual(config["operation"]["baseline_m3"],"1.234567")
            self.assertFalse(config["operation"]["baseline_confirmed"])
            self.assertEqual(config["calibration_status"],"unconfigured")
            self.assertEqual(client.get(path+"/reference").content,image)
            self.assertNotIn("fixture-password",client.get("/api/v1/sources").text)
        with self.client() as client:
            self.assertEqual(client.get(path+"/configuration").json(),config)

    def test_selected_source_revision_is_checked_atomically_at_setup_and_source_step(self):
        image=reference()
        with self.client() as client:
            source=client.post("/api/v1/sources",json={"name":"Synthetic camera","url":"http://192.168.10.5/frame"}).json()
            self.assertEqual(source["revision"],0)
            source_path=f"/api/v1/sources/{source['id']}"
            selected=setup_body(image,source_id=source["id"],source_revision=source["revision"])
            renamed=client.patch(source_path,json={"name":"Renamed source"}).json()
            self.assertEqual(renamed["revision"],1)
            self.assertEqual(client.patch(source_path,json={"name":"Renamed source"}).json()["revision"],1)
            rejected=client.post("/api/v1/meters/setup",json=selected)
            self.assertEqual((rejected.status_code,rejected.json()["code"]),(409,"configuration_conflict"))
            self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]),1)
            response=client.post("/api/v1/meters/setup",json={**selected,"source_revision":renamed["revision"]})
            self.assertEqual(response.status_code,201,response.text)
            config=response.json()
            self.assertEqual(config["source_revision"],1)
            path=f"/api/v1/meters/{config['id']}/configuration"
            self.assertTrue(config["operation"]["baseline_confirmed"])
            self.assertEqual(config["calibration_status"],"confirmed")
            newer=client.patch(source_path,json={"name":"Renamed again"}).json()
            state=client.get(path).json()
            self.assertEqual(state["source_revision"],newer["revision"])
            self.assertEqual(state["calibration_status"],"confirmed")
            self.assertTrue(state["operation"]["baseline_confirmed"])
            stale=client.patch(path,json={"expected_revision":state["revision"],"step":"source",
                                         "source_id":source["id"],"source_revision":1})
            self.assertEqual((stale.status_code,stale.json()["code"]),(409,"configuration_conflict"))
            self.assertEqual(client.get(path).json(),state)
            changed=client.patch(source_path,json={"username":"new-user","password":"new-password"}).json()
            self.assertEqual(changed["revision"],3)
            state=client.get(path).json()
            self.assertEqual(state["source_revision"],3)
            self.assertEqual(state["calibration_status"],"needs_confirmation")
            self.assertFalse(state["operation"]["baseline_confirmed"])
            self.assertEqual(state["operation"]["baseline_m3"],"2.3")
            self.assertEqual(state["operation"]["baseline_confirmation_error"],"baseline_source_changed")
            self.assertNotIn("new-password",client.get(source_path).text)
            another=client.post("/api/v1/sources",json={"name":"Another","url":"http://192.168.10.6/frame"}).json()
            response=client.patch(path,json={"expected_revision":state["revision"],"step":"source",
                                           "source_id":another["id"],"source_revision":another["revision"]})
            self.assertEqual(response.status_code,200)
            state=response.json()
            self.assertEqual(state["source_id"],another["id"])
            self.assertEqual(state["source_revision"],0)
            self.assertFalse(state["operation"]["baseline_confirmed"])
        with self.client() as client:
            self.assertEqual(client.get(path).json(),state)

    def test_large_json_metadata_structures_rejected_before_full_parse(self):
        import json
        with self.client() as client:
            url="/api/v1/meters/setup"
            malicious=(
                b'{"junk":['+b','.join([b'0']*10000)+b']}',
                b'{"junk":'+b'['*300+b'0'+b']'*300+b'}',
                json.dumps({"junk":"A"*200000}).encode(),
                json.dumps({"junk":{"reference_jpeg_base64":"A"*200000}}).encode(),
                b'{"reference_jpeg_base64":"AAAA","junk":'+b' '*70000+b'0}',
                b'{"junk":'+b'1'*1000+b'}',
            )
            for body in malicious:
                with self.subTest(length=len(body)):
                    response=client.post(url,content=body,headers={"Content-Type":"application/json"})
                    self.assertEqual(response.status_code,413,response.text)
                    self.assertIn("Configuration JSON",response.json()["detail"])
            self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]),1)
            self.assertEqual(client.get("/healthz").status_code,200)
            self.assertEqual(client.post(url,json=setup_body()).status_code,201)

    def test_slow_configuration_parser_is_bounded_and_does_not_block_health(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock
        from unittest.mock import patch
        from reader.security import parse_calibration_json
        ready,release=Event(),Event()
        count=0
        guard=Lock()

        def held_parser(data):
            nonlocal count
            with guard:
                count+=1
                if count==2:
                    ready.set()
            release.wait(4)
            return parse_calibration_json(data)

        with patch("reader.app.parse_calibration_json",side_effect=held_parser):
            with self.client() as client, ThreadPoolExecutor(max_workers=3) as executor:
                path="/api/v1/meters/setup"
                first=executor.submit(client.post,path,json=setup_body(name="One"))
                second=executor.submit(client.post,path,json=setup_body(name="Two"))
                try:
                    self.assertTrue(ready.wait(2))
                    health=executor.submit(client.get,"/healthz").result(timeout=1)
                    self.assertEqual(health.status_code,200)
                    # Small malformed PATCH needs a parser but not an image slot.
                    meter=client.get("/api/v1/meters").json()["meters"][0]
                    busy=client.patch(f"/api/v1/meters/{meter['id']}/configuration",
                                      json={"expected_revision":0,"step":"source","name":"Busy"})
                    self.assertEqual(busy.status_code,429)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=3).status_code,201)
                self.assertEqual(second.result(timeout=3).status_code,201)
                self.assertEqual(client.get("/healthz").status_code,200)

    def test_parser_timeout_does_not_release_capacity_until_workers_actually_finish(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock
        from unittest.mock import patch
        import time
        from reader.security import parse_calibration_json
        ready,release,finished=Event(),Event(),Event()
        count=completed=0
        guard=Lock()

        def held_parser(data):
            nonlocal count,completed
            with guard:
                count+=1
                if count==2:
                    ready.set()
            try:
                release.wait(4)
                return parse_calibration_json(data)
            finally:
                with guard:
                    completed+=1
                    if completed==2:
                        finished.set()

        app=create_app(self.database,calibration_parse_timeout_seconds=.2)
        with patch("reader.app.parse_calibration_json",side_effect=held_parser):
            with TestClient(app,base_url="http://localhost") as client, ThreadPoolExecutor(max_workers=2) as executor:
                path="/api/v1/meters/setup"
                first=executor.submit(client.post,path,json=setup_body(name="One"))
                second=executor.submit(client.post,path,json=setup_body(name="Two"))
                try:
                    self.assertTrue(ready.wait(1))
                    self.assertEqual(first.result(timeout=2).status_code,408)
                    self.assertEqual(second.result(timeout=2).status_code,408)
                    self.assertEqual(client.get("/healthz").status_code,200)
                    self.assertEqual(client.post(path,json=setup_body()).status_code,429)
                    self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]),1)
                finally:
                    release.set()
                    self.assertTrue(finished.wait(2))
                deadline=time.monotonic()+1
                while True:
                    response=client.post(path,json=setup_body())
                    if response.status_code!=429 or time.monotonic()>deadline:
                        break
                    time.sleep(.02)
                self.assertEqual(response.status_code,201,response.text)

    def test_source_url_aba_change_stales_wizard_even_if_original_url_returns(self):
        with self.client() as client:
            source=client.post("/api/v1/sources",json={"name":"Synthetic camera","url":"http://192.168.10.5/frame"}).json()
            path=f"/api/v1/sources/{source['id']}"
            draft=setup_body(source_id=source["id"],source_revision=source["revision"])
            self.assertEqual(client.patch(path,json={"url":"http://192.168.10.5/other"}).json()["revision"],1)
            restored=client.patch(path,json={"url":source["url"]}).json()
            self.assertEqual(restored["revision"],2)
            self.assertEqual(restored["url"],source["url"])
            stale=client.post("/api/v1/meters/setup",json=draft)
            self.assertEqual((stale.status_code,stale.json()["code"]),(409,"configuration_conflict"))
            self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]),1)
            self.assertEqual(client.post("/api/v1/meters/setup",json={**draft,"source_revision":2}).status_code,201)

    def test_prerelease_v3_incomplete_historical_confirmation_migrates_fail_closed(self):
        import json
        import sqlite3
        with self.client() as client:
            state=client.post("/api/v1/meters/setup",json=setup_body()).json()
            meter_id=state["id"]
        # Construct an exact synthetic earlier-v3 draft that had retained
        # its historical confirmation after removing all configured regions.
        db=sqlite3.connect(self.database)
        try:
            row=db.execute("SELECT document FROM meter_configuration WHERE meter_id=?",(meter_id,)).fetchone()
            saved=json.loads(row[0])
            saved.update(digits=[],dials=[],anchors={})
            saved.pop("baseline_invalidation_reason",None)
            db.execute("UPDATE meter_configuration SET document=? WHERE meter_id=?",(json.dumps(saved),meter_id))
            db.execute("ALTER TABLE sources DROP COLUMN revision")
            db.execute("PRAGMA user_version=3")
            db.commit()
        finally:
            db.close()
        with self.client() as client:
            path=f"/api/v1/meters/{meter_id}/configuration"
            migrated=client.get(path).json()
            self.assertEqual(migrated["operation"]["baseline_m3"],"2.3")
            self.assertFalse(migrated["operation"]["baseline_confirmed"])
            self.assertIsNone(migrated["confirmed_geometry_revision"])
            migrated=client.patch(path,json={"expected_revision":migrated["revision"],"step":"digits","digits":DIGITS}).json()
            migrated=client.patch(path,json={"expected_revision":migrated["revision"],"step":"dials","dials":DIALS}).json()
            self.assertFalse(migrated["operation"]["baseline_confirmed"])
