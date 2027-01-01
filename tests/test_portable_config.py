"""Portable meter configuration public seam; generated JPEG and fake private URL only."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.store import Store
from test_calibration_api import setup_body


class PortableConfigTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"db.sqlite3"
    def client(self):
        return TestClient(create_app(self.db,start_scheduler=False),base_url="http://localhost",raise_server_exceptions=False)
    def fixture(self,client,auth=True):
        source={"name":"Synthetic camera","url":"http://192.168.10.2/snapshot.jpg"}
        if auth:source.update(username="synthetic-user",password="synthetic-password")
        response=client.post("/api/v1/sources",json=source);self.assertEqual(response.status_code,201,response.text)
        row=response.json()
        response=client.post("/api/v1/meters/setup",json=setup_body(source_id=row["id"],source_revision=row["revision"]))
        self.assertEqual(response.status_code,201,response.text);config=response.json()
        response=client.get(f"/api/v1/meters/{config['id']}/portable")
        self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.headers["cache-control"],"no-store")
        return config,response.json()
    def counts(self,client):
        return (len(client.get("/api/v1/meters").json()["meters"]),len(client.get("/api/v1/sources").json()["sources"]))
    def preview(self,client,document):
        response=client.post("/api/v1/meters/import/preview",json=document)
        self.assertEqual(response.status_code,200,response.text);return response.json()
    def commit(self,client,document,preview,*,ack=True,credentials=None):
        return client.post("/api/v1/meters/import",json={**document,"review_token":preview["review_token"],
                           "confirm_new":True,"acknowledge_conflicts":ack,"credentials":credentials})
    def test_roundtrip_creates_distinct_paused_unconfirmed_records_and_reentry(self):
        with self.client() as c,patch("reader.app.fetch_jpeg",side_effect=AssertionError("no camera I/O")):
            old,document=self.fixture(c);text=json.dumps(document)
            for private in (old["id"],old["source_id"],"digit-one","dial-tenth","synthetic-user","synthetic-password","baseline_confirmed","ha_included","revision"):
                self.assertNotIn(private,text)
            self.assertTrue(document["camera"]["requires_credentials"])
            counts=self.counts(c);preview=self.preview(c,document)
            self.assertEqual(self.counts(c),counts)
            self.assertEqual(preview["conflicts"],{"meter_name":1,"camera_name":1,"camera_url":1})
            creds={"username":"local-user","password":"local-secret"}
            self.assertEqual(self.commit(c,document,preview,ack=False,credentials=creds).status_code,409)
            self.assertEqual(self.commit(c,document,preview).status_code,422)
            self.assertEqual(self.counts(c),counts)
            result=self.commit(c,document,preview,credentials=creds);self.assertEqual(result.status_code,201,result.text)
            new=result.json();self.assertNotEqual(new["id"],old["id"]);self.assertNotEqual(new["source_id"],old["source_id"])
            self.assertNotEqual(new["digits"][0]["id"],old["digits"][0]["id"])
            self.assertEqual(new["reference"],old["reference"])
            self.assertEqual(new["calibration_status"],"needs_confirmation")
            self.assertFalse(new["operation"]["baseline_confirmed"]);self.assertFalse(new["operation"]["enabled"]);self.assertFalse(new["operation"]["ha_included"])
            self.assertEqual(new["operation"]["baseline_m3"],old["operation"]["baseline_m3"])
            self.assertEqual(c.get(f"/api/v1/meters/{old['id']}/configuration").json(),old)
            self.assertEqual(c.get(f"/api/v1/meters/{new['id']}/portable").json(),document)
            self.assertNotIn("local-secret",result.text)
            self.assertEqual(self.counts(c),(counts[0]+1,counts[1]+1))
            op={k:v for k,v in new["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
            op["enabled"]=True
            refused=c.patch(f"/api/v1/meters/{new['id']}/configuration",json={"expected_revision":new["revision"],
                "step":"operation","operation":op,"confirm_baseline":False})
            self.assertEqual(refused.status_code,422,refused.text)
            # Replaying the same preview fails because conflict counts changed.
            self.assertEqual(self.commit(c,document,preview,credentials=creds).status_code,409)
    def test_bad_schema_url_base64_duplicate_and_cross_origin_rejected_without_writes(self):
        with self.client() as c:
            _,document=self.fixture(c,auth=False);counts=self.counts(c)
            invalid=[{**document,"schema":True},{**document,"extra":1},{**document,"reference_jpeg_base64":"bad"},
                     {**document,"camera":{**document["camera"],"url":"http://198.51.100.1/image"}},
                     {**document,"camera":{**document["camera"],"url":"http://user:pass@192.168.0.5/image"}},
                     {**document,"camera":{**document["camera"],"username":"secret"}},
                     {**document,"operation":{**document["operation"],"enabled":True}},
                     {**document,"digits":[{**document["digits"][0],"id":"from-elsewhere"}]}]
            for item in invalid:
                with self.subTest(item=list(item)):
                    r=c.post("/api/v1/meters/import/preview",json=item);self.assertIn(r.status_code,(400,413,422),r.text)
            raw=json.dumps(document)[:-1]+',"name":"duplicate"}'
            self.assertEqual(c.post("/api/v1/meters/import/preview",content=raw,headers={"Content-Type":"application/json"}).status_code,422)
            self.assertEqual(c.post("/api/v1/meters/import/preview",json=document,headers={"Origin":"http://external.invalid"}).status_code,403)
            self.assertEqual(self.counts(c),counts)
    def test_preview_fences_changes_and_atomic_rollback(self):
        with self.client() as c:
            _,document=self.fixture(c,auth=False);preview=self.preview(c,document);counts=self.counts(c)
            self.assertEqual(self.commit(c,document,preview,credentials={"username":"unexpected","password":"unexpected"}).status_code,422)
            changed={**document,"name":"Other name"}
            self.assertEqual(self.commit(c,changed,preview).status_code,409)
            with patch.object(Store,"_write_reference",side_effect=RuntimeError("fixture rollback")):
                self.assertEqual(self.commit(c,document,preview).status_code,500)
            self.assertEqual(self.counts(c),counts)
            self.assertEqual(self.commit(c,document,preview).status_code,201)


    def test_wizard_reviews_edited_document_then_creates_confirmed_paused_copy_atomically(self):
        with self.client() as c,patch("reader.app.fetch_jpeg",side_effect=AssertionError("no camera I/O")):
            old,document=self.fixture(c);counts=self.counts(c)
            original_preview=self.preview(c,document)
            edited={**document,"name":"Edited meter",
                    "camera":{**document["camera"],"name":"Edited source","url":"http://192.168.10.3/new.jpg"},
                    "operation":{**document["operation"],"baseline_m3":"2.4","interval_seconds":600}}
            preview=self.preview(c,edited)
            self.assertEqual(preview["conflicts"],{"meter_name":0,"camera_name":0,"camera_url":0})
            self.assertEqual(self.counts(c),counts)
            creds={"username":"local-user","password":"local-secret"}
            def commit(pv=preview,**changes):
                return c.post("/api/v1/meters/import",json={**edited,"review_token":pv["review_token"],
                    "confirm_new":True,"acknowledge_conflicts":False,"credentials":creds,
                    "confirm_calibration":True,"confirm_baseline":True,**changes})
            for wrong in ({"confirm_calibration":False},{"confirm_baseline":False},{"confirm_calibration":1},{"credentials":None}):
                self.assertEqual(commit(**wrong).status_code,422)
            partial={**edited,"review_token":preview["review_token"],"confirm_new":True,
                     "acknowledge_conflicts":True,"credentials":creds,"confirm_calibration":True}
            self.assertEqual(c.post("/api/v1/meters/import",json=partial).status_code,422)
            self.assertEqual(commit(original_preview).status_code,409)
            self.assertEqual(self.counts(c),counts)
            with patch.object(Store,"_write_reference",side_effect=RuntimeError("fixture rollback")):
                self.assertEqual(commit().status_code,500)
            self.assertEqual(self.counts(c),counts)
            result=commit();self.assertEqual(result.status_code,201,result.text)
            new=result.json();self.assertNotEqual(new["id"],old["id"]);self.assertNotEqual(new["source_id"],old["source_id"])
            self.assertEqual(new["calibration_status"],"confirmed")
            self.assertEqual(new["confirmed_geometry_revision"],new["geometry_revision"])
            self.assertTrue(new["operation"]["baseline_confirmed"])
            self.assertEqual(new["operation"]["baseline_m3"],"2.4")
            self.assertFalse(new["operation"]["enabled"]);self.assertFalse(new["operation"]["ha_included"])
            self.assertEqual(new["operation"]["interval_seconds"],600)
            self.assertIsNone(c.get(f"/api/v1/meters/{new['id']}/reading").json()["last_accepted"])
            self.assertEqual(c.get(f"/api/v1/meters/{new['id']}/portable").json(),edited)
            source=c.get(f"/api/v1/sources/{new['source_id']}").json()
            self.assertEqual((source["name"],source["url"],source["has_credentials"]),("Edited source","http://192.168.10.3/new.jpg",True))
            self.assertNotIn("local-secret",result.text+json.dumps(source))
            self.assertEqual(self.counts(c),(counts[0]+1,counts[1]+1))
            self.assertEqual(commit().status_code,409)
            retry=self.preview(c,edited)
            self.assertEqual(retry["conflicts"],{"meter_name":1,"camera_name":1,"camera_url":1})
            self.assertEqual(commit(retry).status_code,409)
            self.assertEqual(self.counts(c),(counts[0]+1,counts[1]+1))
            self.assertEqual(c.get(f"/api/v1/meters/{old['id']}/configuration").json(),old)
