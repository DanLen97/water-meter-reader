"""Synthetic confirmed-only export tests. No real images or camera access."""
import asyncio
import io
import gc
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from PIL import Image
from fastapi import HTTPException
from fastapi.testclient import TestClient

from reader.app import create_app

from reader.images import verify_jpeg
from reader.learning_export import export_learning
import reader.learning_export as exporting
from reader.learning_store import canonical, create_learning_tables
from reader.operational_identity import V2_OPERATIONAL_POLICY,V2_ROLLER_POLICY
from reader.store import SEED_ID, Store


METER = "10000000-0000-4000-8000-000000000001"
OTHER = "10000000-0000-4000-8000-000000000002"
UNKNOWN = "10000000-0000-4000-8000-000000000003"


def jpeg(color):
    out = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(out, "JPEG")
    return verify_jpeg(out.getvalue())


def geometry(ref):
    return {"reference": {"digest": ref.digest, "width": ref.width, "height": ref.height},
            "orientation": {"quarter_turns": 0, "fine_millidegrees": 0},
            "digits": [{"id": "digit", "exponent": 0,
                        "rect": {"x": 100000, "y": 100000, "width": 300000, "height": 600000}}],
            "dials": [{"id": "dial", "exponent": -1,
                       "rect": {"x": 500000, "y": 100000, "width": 400000, "height": 600000},
                       "center": {"x": 700000, "y": 400000}, "zero": {"x": 700000, "y": 150000},
                       "direction": "cw"}], "resolution_m3": "0.1",
            "weights_ml": [{"id": "digit", "weight_ml": "1000000"}, {"id": "dial", "weight_ml": "100000"}]}


class ExportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name)/"synthetic.sqlite3")
        self.ref = jpeg("white")
        self.geometry = geometry(self.ref)
        with self.store.connect() as db:
            db.execute("CREATE TABLE meters(id TEXT PRIMARY KEY, source_url TEXT, password TEXT)")
            db.executemany("INSERT INTO meters VALUES(?,?,?)", [(METER, "http://secret.invalid/a", "secret"), (OTHER, "http://secret.invalid/b", "secret2")])
            create_learning_tables(db)
        self.responses = []

    async def asyncTearDown(self):
        # Test-only explicit release if an assertion fails before ASGI call.
        for response in self.responses:
            response._release()

    def insert(self, status="confirmed", meter=METER, color="red", label=2400000):
        image = jpeg(color)
        example = str(uuid4()); observation = str(uuid4())
        with self.store.connect() as db:
            db.execute("""INSERT INTO learning_examples(id,meter_id,revision,status,label_ml,suggested_ml,resolution_ml,
                observation_id,attempt_status,attempt_reason,attempt_completed_at_ms,capture_sequence,capture_observed_at_ms,
                capture_clock_verified,sha256,width,height,image,image_bytes,calibration_revision,acquisition_revision,
                geometry,provenance,normal_total_ml) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (example,meter,2,status,label if status=="confirmed" else None,9900000,100000,observation,
                 "accepted","coherent_complete_burst",1730350001000,7,1730350000000,1,image.digest,image.width,image.height,
                 image.data,len(image.data),"a"*64,"b"*64,canonical(self.geometry),V2_OPERATIONAL_POLICY.policy_id,9999000000))
        return example, observation, image

    def export(self, meter=METER):
        result = export_learning(self.store, meter)
        self.responses.append(result)
        return result

    async def body(self,response, *, disconnect=False):
        messages=[]
        async def receive():
            await asyncio.Event().wait()
        async def send(message):
            if disconnect and message["type"]=="http.response.body":raise OSError("synthetic disconnect")
            messages.append(message)
        await response({"type":"http","method":"GET","asgi":{"version":"3.0","spec_version":"2.4"},"headers":[]},receive,send)
        return b"".join(m.get("body",b"") for m in messages if m["type"]=="http.response.body")

    async def test_confirmed_roller_provenance_export_is_actual_image_and_explicit_label_only(self):
        chosen,_,image=self.insert()
        with self.store.connect() as db:
            db.execute("UPDATE learning_examples SET provenance=?,attempt_reason=?,suggested_ml=NULL,normal_total_ml=NULL WHERE id=?",
                (V2_ROLLER_POLICY.policy_id,"roller_corroborated_burst",chosen))
        content=await self.body(self.export())
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertEqual(archive.read(f"images/{chosen}.jpg"),image.data)
            entry=json.loads(archive.read("manifest.jsonl"))
            self.assertEqual(entry["operational_policy_id"],V2_ROLLER_POLICY.policy_id)
            self.assertEqual(entry["attempt_reason"],"roller_corroborated_burst")
            self.assertEqual(entry["label_m3"],"2.4")

    async def test_only_confirmed_corrected_exact_original_and_manifest(self):
        chosen, observation, image = self.insert()
        pending, _, _ = self.insert(status="pending",color="green")
        uncertain, _, _ = self.insert(status="uncertain",color="blue")
        foreign, _, _ = self.insert(meter=OTHER,color="black")
        with self.store.connect() as db:
            db.execute("UPDATE learning_examples SET label_ml=2500000,revision=3 WHERE id=?", (chosen,))
        response=self.export()
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.assertEqual(response.headers["content-disposition"],'attachment; filename="water-meter-learning.zip"')
        content=await self.body(response)
        self.assertEqual(int(response.headers["content-length"]),len(content))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertEqual(set(archive.namelist()),{"manifest.jsonl",f"images/{chosen}.jpg"})
            self.assertTrue(all(i.compress_type==zipfile.ZIP_STORED for i in archive.infolist()))
            original=archive.read(f"images/{chosen}.jpg")
            self.assertEqual(original,image.data)
            encoded=archive.read("manifest.jsonl"); lines=encoded.splitlines();self.assertEqual(len(lines),1)
            entry=json.loads(lines[0]);self.assertEqual(entry["schema_version"],1)
            self.assertEqual(entry["example_id"],chosen);self.assertEqual(entry["meter_id"],METER)
            self.assertEqual(entry["sha256"],image.digest);self.assertEqual(entry["label_m3"],"2.5")
            self.assertEqual(entry["resolution_m3"],"0.1");self.assertEqual(entry["revision"],3)
            self.assertEqual(entry["observation_id"],observation);self.assertEqual(entry["geometry"],self.geometry)
            self.assertEqual(entry["capture_sequence"],7);self.assertEqual(entry["capture_observed_at_ms"],1730350000000)
            self.assertEqual(entry["attempt_completed_at_ms"],1730350001000);self.assertIs(entry["capture_clock_verified"],True)
            self.assertEqual(entry["operational_policy_id"],V2_OPERATIONAL_POLICY.policy_id)
            for private in (b"http://",b"secret",b"normal_total",b"suggested",pending.encode(),uncertain.encode(),foreign.encode()):
                self.assertNotIn(private,encoded)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM learning_examples").fetchone()[0],4)

    async def test_empty_unknown_and_busy_release_on_completion(self):
        response=self.export()
        with self.assertRaises(HTTPException) as busy:self.export()
        self.assertEqual(busy.exception.status_code,409)
        with zipfile.ZipFile(io.BytesIO(await self.body(response))) as archive:
            self.assertEqual(archive.namelist(),["manifest.jsonl"]);self.assertEqual(archive.read("manifest.jsonl"),b"")
        with self.assertRaises(HTTPException) as missing:self.export(UNKNOWN)
        self.assertEqual(missing.exception.status_code,404)
        self.assertEqual(len(await self.body(self.export()))>0,True)

    async def test_caps_and_corrupt_metadata_fail_closed_and_release(self):
        chosen,_,image=self.insert()
        self.insert(color="orange")
        for field,value in (("_MAX_ROWS",1),("_MAX_IMAGE_TOTAL",len(image.data)-1),("_MAX_MANIFEST_LINE_BYTES",8)):
            with patch.object(exporting,field,value):
                with self.assertRaises(HTTPException) as failure:self.export()
                self.assertEqual(failure.exception.status_code,503)
        for field,bad,good in (("sha256","f"*64,image.digest),("label_ml",1,2400000),
                               ("geometry",canonical({**self.geometry,"source_url":"http://secret.invalid"}),canonical(self.geometry)),
                               ("attempt_reason","hidden_password_token","coherent_complete_burst"),
                               ("width",39,image.width),("provenance","unknown_policy",V2_OPERATIONAL_POLICY.policy_id)):
            with self.store.connect() as db:db.execute(f"UPDATE learning_examples SET {field}=? WHERE id=?",(bad,chosen))
            with self.assertRaises(HTTPException) as failure:self.export()
            self.assertEqual(failure.exception.status_code,503)
            self.assertNotIn("secret",str(failure.exception.detail))
            with self.store.connect() as db:db.execute(f"UPDATE learning_examples SET {field}=? WHERE id=?",(good,chosen))
        self.assertTrue(await self.body(self.export()))

    async def test_revision_changed_after_snapshot_fails_without_partial_archive(self):
        chosen,_,_=self.insert(); original=exporting._read_example
        def changed(store,meter,identity):
            with store.connect() as db:db.execute("UPDATE learning_examples SET revision=revision+1,label_ml=2500000 WHERE id=?",(chosen,))
            return original(store,meter,identity)
        with patch.object(exporting,"_read_example",side_effect=changed):
            with self.assertRaises(HTTPException) as failure:self.export()
            self.assertEqual(failure.exception.status_code,503)
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export()))) as archive:
            self.assertEqual(json.loads(archive.read("manifest.jsonl"))["label_m3"],"2.5")

    async def test_disconnect_and_invalid_image_close_file_and_release_slot(self):
        chosen,_,image=self.insert(); files=[]; original=tempfile.TemporaryFile
        def track(*args,**kwargs):
            file=original(*args,**kwargs);files.append(file);return file
        with patch.object(exporting.tempfile,"TemporaryFile",side_effect=track):
            response=self.export();self.assertFalse(files[-1].closed)
            with self.assertRaises(Exception):await self.body(response,disconnect=True)
            self.assertTrue(files[-1].closed)
            with self.store.connect() as db:db.execute("UPDATE learning_examples SET image=?,image_bytes=? WHERE id=?",(b"bad",3,chosen))
            with self.assertRaises(HTTPException) as failure:self.export()
            self.assertEqual(failure.exception.status_code,503);self.assertTrue(files[-1].closed)
            with self.store.connect() as db:db.execute("UPDATE learning_examples SET image=?,image_bytes=? WHERE id=?",(image.data,len(image.data),chosen))
            self.assertTrue(await self.body(self.export()));self.assertTrue(files[-1].closed)

    async def test_export_validation_does_not_hold_sqlite_reader_across_image_work(self):
        self.insert(); foreign,_,_=self.insert(meter=OTHER,color="black")
        original=exporting._manifest; writes=[]
        def writer(row,meter):
            with self.store.connect(timeout=0) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE learning_examples SET revision=revision+1 WHERE id=?",(foreign,))
            writes.append(foreign)
            return original(row,meter)
        with patch.object(exporting,"_manifest",side_effect=writer):
            result=self.export()
        self.assertEqual(writes,[foreign]);self.assertTrue(await self.body(result))

    async def test_export_uses_only_private_database_volume_for_temporary_file(self):
        # Container root and /tmp are read-only; only private /data is writable.
        self.insert()
        original=exporting.tempfile.TemporaryFile
        files=[]
        def file(*args,**kwargs):
            if kwargs.get("dir")!=self.store.path.parent:
                raise PermissionError("synthetic read-only root filesystem")
            stream=original(*args,**kwargs);files.append(stream)
            return stream
        with patch.object(exporting.tempfile,"TemporaryFile",side_effect=file):
            response=self.export()
            self.assertTrue(await self.body(response))
        self.assertEqual(len(files),1);self.assertTrue(files[0].closed)
        self.assertEqual([p.name for p in self.store.path.parent.iterdir()],[self.store.path.name])

    async def test_abandoned_response_finalizer_releases_slot(self):
        response=export_learning(self.store,METER)
        with self.assertRaises(HTTPException) as busy:self.export()
        self.assertEqual(busy.exception.status_code,409)
        del response;gc.collect()
        self.assertTrue(await self.body(self.export()))

    async def test_public_scoped_endpoint_file_and_security_headers(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"synthetic-app.sqlite3");self.store.initialize()
        chosen,_,image=self.insert(meter=SEED_ID)
        self.insert(status="pending",meter=SEED_ID,color="green")
        path=f"/api/v1/meters/{SEED_ID}/learning/export"
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(path)
            self.assertEqual(response.status_code,200,response.text[:100] if response.status_code!=200 else "")
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(response.headers["content-disposition"],'attachment; filename="water-meter-learning.zip"')
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                self.assertEqual(archive.read(f"images/{chosen}.jpg"),image.data)
                self.assertEqual(len(archive.read("manifest.jsonl").splitlines()),1)
            self.assertEqual(client.get(path.replace(SEED_ID,UNKNOWN)).status_code,404)
            self.assertEqual(client.get(path,headers={"Host":"evil.invalid"}).status_code,400)
            # A second export is available once the first HTTP body was consumed.
            self.assertEqual(client.get(path).status_code,200)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM learning_examples").fetchone()[0],2)
