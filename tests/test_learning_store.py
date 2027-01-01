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
        # This suite exercises the independent optional storage seam, not cron.
        sampling=patch('reader.learning_store.LearningStore._available_slot',new=staticmethod(lambda cron,zone,watermark,start,**kwargs:max(start,0 if watermark is None else watermark+1)))
        sampling.start();self.addCleanup(sampling.stop)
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

    def test_optional_transaction_gate_expires_and_releases(self):
        import threading
        entered=threading.Event()
        release=threading.Event()
        def hold():
            with self.store.optional_write(time.monotonic()+2,lambda:True) as db:
                if db is not None:
                    entered.set()
                    release.wait(1)
        worker=threading.Thread(target=hold)
        worker.start()
        try:
            self.assertTrue(entered.wait(.5))
            with self.store.optional_write(time.monotonic()+.05,lambda:True) as db:
                self.assertIsNone(db)
        finally:
            release.set();worker.join(2)
        self.assertFalse(worker.is_alive())
        with self.store.optional_write(time.monotonic()+.2,lambda:True) as db:
            self.assertIsNotNone(db)

    def test_optional_transaction_never_waits_for_mandatory_sqlite_writer(self):
        import sqlite3
        with self.store.connect() as mandatory:
            mandatory.execute("BEGIN IMMEDIATE")
            begin=time.monotonic()
            with self.assertRaises(sqlite3.OperationalError):
                with self.store.optional_write(time.monotonic()+1,lambda:True):
                    self.fail("optional writer started while mandatory writer held lock")
            self.assertLess(time.monotonic()-begin,.25)
        with self.store.optional_write(time.monotonic()+.2,lambda:True) as db:
            self.assertIsNotNone(db)


    def test_previous_raw_is_capture_scoped_and_not_optical_or_label(self):
        token=self.learning.configure(METER,0,True)["revision"]
        self.record(raw=2400000,reject=False)
        captured=self.record(raw=2500000,reject=True)
        self.assertTrue(self.append(captured,token))
        self.record(raw=2600000,reject=False)
        example=self.learning.snapshot(METER)["examples"][0]
        self.assertIsNone(example["suggested_raw_m3"])
        self.assertIsNone(example["label_m3"])
        self.assertEqual(example["previous_raw_m3"],"2.4")
        self.assertLess(example["previous_reading_at_ms"],example["attempt_completed_at_ms"])

    def test_no_prior_accepted_reading_leaves_fallback_empty(self):
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(),token))
        example=self.learning.snapshot(METER)["examples"][0]
        self.assertIsNone(example["previous_raw_m3"])
        self.assertIsNone(example["previous_reading_at_ms"])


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

    def test_scoped_preview_uses_captured_geometry_and_preserves_original(self):
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(),token))
        example=self.learning.snapshot(METER)["examples"][0];eid=example["id"]
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            base=self.path+"/examples/"+eid
            preview=client.get(base+"/preview")
            self.assertEqual(preview.status_code,200)
            self.assertEqual(preview.headers["cache-control"],"no-store")
            self.assertEqual(preview.headers["x-wmr-source-sha256"],JPEG.digest)
            image=verify_jpeg(preview.content);self.assertEqual(preview.headers["etag"],f'"{image.digest}"')
            self.assertEqual(int(preview.headers["x-wmr-image-width"]),image.width)
            self.assertEqual(int(preview.headers["x-wmr-image-height"]),image.height)
            self.assertTrue(image.width<JPEG.width or image.height<JPEG.height)
            self.assertEqual(client.get(base+"/image").content,JPEG.data)
            # Later calibration revision (or rename) does not reconstruct the
            # old preview against new mutable settings.
            cfg=self.store.get_configuration(METER)
            self.store.patch_configuration(METER,cfg["revision"],"reference",{"orientation":{"quarter_turns":1,"fine_millidegrees":0}})
            self.assertEqual(client.get(base+"/preview").content,preview.content)
            other=client.get("/api/v1/meters").json()["meters"][0]["id"]
            self.assertEqual(client.get(base.replace(METER,other)+"/preview").status_code,404)

    def test_preview_ha_ingress_protected_scope_and_source_header(self):
        from reader.security import HA_SUPERVISOR_IP
        from test_haos_ingress import HEADERS
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(),token))
        example=self.learning.snapshot(METER)["examples"][0]
        path=self.path+"/examples/"+example["id"]+"/preview"
        with patch.dict("os.environ",{"WMR_DEPLOYMENT":"haos"},clear=False):
            app=create_app(self.store.path,start_scheduler=False)
        with TestClient(app,base_url="http://localhost",client=(HA_SUPERVISOR_IP,12345)) as c:
            response=c.get(path,headers=HEADERS)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["x-wmr-source-sha256"],JPEG.digest)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(c.get(path,headers={**HEADERS,"sec-fetch-site":"cross-site"}).status_code,403)
        with TestClient(app,base_url="http://localhost",client=("192.168.10.5",12345)) as c:
            self.assertEqual(c.get(path,headers=HEADERS).status_code,403)

    def test_preview_shape_mismatch_falls_back_to_exact_original(self):
        from test_calibration_api import reference
        other=verify_jpeg(reference(240,181))
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(jpeg=other),token,jpeg=other))
        example=self.learning.snapshot(METER)["examples"][0]
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            base=self.path+"/examples/"+example["id"]
            self.assertEqual(client.get(base+"/preview").status_code,404)
            raw=client.get(base+"/image");self.assertEqual(raw.status_code,200)
            self.assertEqual(raw.content,other.data)

    def test_preview_exif_then_exact_rotation_union_bounds_and_shape_fallback(self):
        import io
        from PIL import Image,ImageDraw
        from reader.learning_store import geometry_snapshot,parse_geometry,render_learning_preview
        from reader.vision import oriented_image
        raw=Image.new("RGB",(1600,1200),(220,30,30))
        draw=ImageDraw.Draw(raw);draw.rectangle((0,600,1599,1199),fill=(20,180,60))
        draw.rectangle((750,550,850,650),fill=(30,30,220))
        exif=raw.getexif();exif[274]=6
        out=io.BytesIO();raw.save(out,"JPEG",quality=95,exif=exif)
        original=verify_jpeg(out.getvalue());self.assertEqual((original.width,original.height),(1200,1600))
        orientation={"quarter_turns":1,"fine_millidegrees":-13000}
        config={"reference":{"digest":original.digest,"width":1200,"height":1600},
                "orientation":orientation,"calibration_status":"confirmed","geometry_revision":1,
                "confirmed_geometry_revision":1,"resolution_ml":"100000",
                "digits":[{"id":"d","exponent":0,"rect":{"x":200000,"y":400000,"width":280000,"height":200000}}],
                "dials":[{"id":"a","exponent":-1,"rect":{"x":520000,"y":400000,"width":280000,"height":200000},
                           "center":{"x":660000,"y":500000},"zero":{"x":660000,"y":420000},"direction":"cw"}]}
        document=parse_geometry(geometry_snapshot(config))
        preview=render_learning_preview(original,document);self.assertIsNotNone(preview)
        self.assertLessEqual(preview.width,1200);self.assertLessEqual(preview.height,720)
        self.assertLessEqual(len(preview.data),1024*1024)
        self.assertNotEqual(preview.digest,original.digest)
        self.assertEqual(verify_jpeg(original.data),original)
        # Compare actual crop center to canonical full captured orientation;
        # EXIF and affine rotation place the blue center in both.
        upright=oriented_image(original,orientation)
        with Image.open(io.BytesIO(preview.data)) as decoded:
            target=decoded.getpixel((decoded.width//2,decoded.height//2))
            expected=upright.getpixel((upright.width//2,upright.height//2))
            self.assertLess(sum(abs(a-b) for a,b in zip(target,expected)),75)
        self.assertIsNone(render_learning_preview(JPEG,document))

    def test_malformed_all_unknown_mask_is_unavailable_not_zeros(self):
        from reader.learning_store import _display_mask
        token=self.learning.configure(METER,0,True)["revision"]
        self.assertTrue(self.append(self.record(),token))
        example=self.learning.snapshot(METER)["examples"][0]
        with self.store.connect() as db:
            db.execute("UPDATE learning_examples SET suggested_display=? WHERE id=?",("?????.???",example["id"]))
        self.assertIsNone(self.learning.snapshot(METER)["examples"][0]["suggested_display"])
        # Positional scaling could add zeros outside the captured places,
        # but with no actually recognized digit it must produce no mask.
        self.assertIsNone(_display_mask(tuple((str(i),12-i) for i in range(8)),[None]*8))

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
        with self.store.connect() as db:self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],22)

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

    def test_bulk_delete_all_exact_snapshot_across_statuses_and_meter_scope(self):
        from test_calibration_api import reference
        token=self.learning.configure(METER,0,True)["revision"]
        captures=[JPEG,verify_jpeg(reference(240,181)),verify_jpeg(reference(240,182)),
                  verify_jpeg(reference(240,183))]
        for image in captures[:3]:
            self.assertTrue(self.append(self.record(jpeg=image),token,jpeg=image))
        initial=self.learning.snapshot(METER)["examples"]
        self.learning.label(METER,initial[0]["id"],0,"confirmed","2.4")
        self.learning.label(METER,initial[1]["id"],0,"uncertain",None)
        def selection():
            return [{"id":e["id"],"expected_revision":e["revision"]} for e in self.learning.snapshot(METER)["examples"]]

        # A separate synthetic meter also retains an example.
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            other=next(e["id"] for e in client.get("/api/v1/meters").json()["meters"] if e["id"]!=METER)
            self.learning.configure(other,0,True)
            foreign=str(uuid4())
            with self.store.connect() as db:
                row=dict(db.execute("SELECT * FROM learning_examples WHERE id=?",(initial[2]["id"],)).fetchone())
                row.update(id=foreign,meter_id=other)
                db.execute("INSERT INTO learning_examples("+",".join(row)+") VALUES ("+",".join("?" for _ in row)+")",tuple(row.values()))
            other_before=self.learning.snapshot(other)["examples"]
            other_settings=self.learning.snapshot(other,False)
            config=self.store.get_configuration(METER)
            path=self.path+"/delete-all"
            expected=selection()
            self.assertEqual({e["status"] for e in self.learning.snapshot(METER)["examples"]},{"confirmed","uncertain","pending"})
            for body in ({"confirm_delete":False,"examples":expected},{"confirm_delete":True,"examples":[]},
                         {"confirm_delete":True,"examples":expected+[expected[0]]},
                         {"confirm_delete":True,"examples":[{"id":initial[0]["id"],"expected_revision":True}]}):
                self.assertEqual(client.post(path,json=body).status_code,422)
            self.assertEqual(client.post(path,json={"confirm_delete":True,"examples":expected[1:]}).status_code,409)
            self.assertEqual(client.post(path,json={"confirm_delete":True,"examples":[*expected[1:],{"id":foreign,"expected_revision":0}]}).status_code,409)
            self.assertEqual(selection(),expected)

            # A label change after the confirmed snapshot must invalidate every deletion.
            self.learning.label(METER,initial[2]["id"],0,"uncertain",None)
            self.assertEqual(client.post(path,json={"confirm_delete":True,"examples":expected}).status_code,409)
            self.assertEqual(len(selection()),3)
            expected=selection()
            # A capture after the confirmed snapshot is equally stale.
            self.assertTrue(self.append(self.record(jpeg=captures[3]),token,jpeg=captures[3]))
            self.assertEqual(client.post(path,json={"confirm_delete":True,"examples":expected}).status_code,409)
            expected=selection()
            self.assertEqual(len(expected),4)
            before=self.fixture.readings.history_snapshot(METER)
            overview=self.fixture.readings.overview(METER)
            result=client.post(path,json={"confirm_delete":True,"examples":list(reversed(expected))})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()["usage"]["meter_count"],0)
            self.assertEqual(result.json()["pending_count"],0)
            self.assertTrue(result.json()["enabled"])
            self.assertEqual(result.json()["revision"],token)
            self.assertEqual(client.get(self.path).json()["examples"],[])
            self.assertEqual(client.post(path,json={"confirm_delete":True,"examples":expected}).status_code,409)
            self.assertEqual(self.learning.snapshot(other)["examples"],other_before)
            self.assertEqual(self.learning.snapshot(other,False)["revision"],other_settings["revision"])
            self.assertEqual(self.learning.image(other,foreign),captures[0])
            self.assertEqual(self.store.get_configuration(METER),config)
            self.assertEqual(self.fixture.readings.history_snapshot(METER),before)
            self.assertEqual(self.fixture.readings.overview(METER),overview)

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
            body={"confirm_delete":True,"examples":[]}
            self.assertEqual(c.post(self.path+"/delete-all",json=body,headers=HEADERS).status_code,403)
            self.assertEqual(c.post(self.path+"/delete-all",json=body,headers=MUTATION).status_code,422)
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
