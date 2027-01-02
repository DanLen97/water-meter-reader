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
from reader.operational_identity import V2_OPERATIONAL_POLICY,V2_ROLLER_POLICY,R3_SINGLE_POLICY_ID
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

    def burst_store(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"burst-app.sqlite3");self.store.initialize()
        self.store.create(METER,"Synthetic meter",None)
        self.store.create(OTHER,"Synthetic unrelated",None)

    def insert_burst(self, *, meter=METER, status="accepted", expected=3, retained=3, shadow=False, raw=False, direct_r3=False):
        from reader.v3_shadow_r3 import EVIDENCE_SCHEMA,MODEL_ID,RECIPE_ID
        from reader.learning_burst import parse_burst
        obs=str(uuid4());image=jpeg("red");ids=[]
        # Eight synthetically calibrated wheels, all within the actual image.
        geom={"reference":self.geometry["reference"],"orientation":self.geometry["orientation"],
            "digits":[{"id":f"w{i}","exponent":4-i,"rect":{"x":10000+i*120000,"y":100000,"width":100000,"height":600000}} for i in range(8)],
            "dials":[],"resolution_m3":"0.001","weights_ml":[{"id":f"w{i}","weight_ml":str(10**(10-i))} for i in range(8)]}
        clock=lambda i:{"utc_ms":1730350000000+1000*i,"monotonic_ms":1000+1000*i,"verified":True}
        reason="coherent_complete_burst" if status=="accepted" else "capture_timeout"
        policy_id=(R3_SINGLE_POLICY_ID if direct_r3 else V2_OPERATIONAL_POLICY.policy_id) if status=="accepted" else None
        parent={"schema_version":2,"meter_id":meter,"observation_id":obs,"expected_count":expected,"actual_count":retained,
            "calibration_revision":"a"*64,"acquisition_revision":"b"*64,"reference_digest":self.ref.digest,
            "geometry_revision":3,"config_revision":4,"source_revision":1,"started":clock(0),"completed":clock(retained+1),
            "clock_qualified":True if status=="accepted" else None,"clock_session":None,"attempt_status":status,"attempt_reason":reason,
            "operational_policy_id":policy_id,"policy":{"max_ml_per_hour":"1000000","frame_count":expected,"min_confidence_ppm":900000,
            "min_alignment_ppm":900000,"min_spacing_ms":500,"max_burst_span_ms":10000,"max_capture_age_ms":10000,"long_gap_ms":60000,
            "substantial_jump_ml":"1000","corroboration_window_ms":1000,"wrap_window_ml":"1000","adapter_policy_id":policy_id},
            "prior":{"confirmed":{"raw_ml":"1000","total_ml":"1000","observed_at_ms":1730349990000},
            "watermark":{"sequence":"6","observed_at_ms":1730349990000},"accepted_digests":[]},"layout_capacity_ml":None,
            "context_proofs_retained":False,"replay_complete":False,"frames":[{"index":i,"capture_sequence":str(7+i),
            "capture_digest":image.digest,"clock":clock(i)} for i in range(retained)]}
        self.assertIsNotNone(parse_burst(canonical(parent)))
        shadow_doc={"schema":EVIDENCE_SCHEMA,"model_id":MODEL_ID,"recipe_id":RECIPE_ID,"model_sha256":"c"*64,
            "quality_model_sha256":"d"*64,"manifest_sha256":"e"*64,"quality_threshold_ppm":970000,"threshold_ppm":850000,
            **{k:parent[k] for k in ("meter_id","observation_id","calibration_revision","acquisition_revision","reference_digest","geometry_revision")},
            "frames":[{"sequence":7+i,"capture_digest":image.digest,"reason":"complete","wheels":[{"candidate":7,"raw_class":7,
            "score_ppm":870000,"quality_known_ppm":990000,"reason":"visible_digit","exponent":4-j} for j in range(8)]} for i in range(retained)]}
        with self.store.connect() as db:
            db.execute("INSERT INTO learning_bursts(meter_id,observation_id,metadata,shadow_metadata) VALUES(?,?,?,?)",
                       (meter,obs,canonical(parent),canonical(shadow_doc) if shadow else None))
            for i in range(retained):
                example=str(uuid4());ids.append(example);state=("confirmed","pending","uncertain")[i];raw_doc=None
                if raw and i==0:
                    raw_doc=canonical({**{k:parent[k] for k in ("meter_id","observation_id","calibration_revision","acquisition_revision")},
                        "policy_id":V2_OPERATIONAL_POLICY.policy_id,"model_id":V2_OPERATIONAL_POLICY.model_id,
                        "model_sha256":V2_OPERATIONAL_POLICY.model_sha256,"manifest_sha256":V2_OPERATIONAL_POLICY.manifest_sha256,
                        "frame":{"frame_index":i,"capture_sequence":str(7+i),"capture_digest":image.digest,"aligned":True,"alignment_reason":"aligned",
                        "center_count":8,"frame_reason":"complete","has_sheet":False,"digits":[{"position":j,"region_id":f"w{j}","exponent":4-j,
                        "candidate":7,"raw_score_ppm":990000,"center_presence_ppm":990000,"center_index":j,"reason":"raw_digit"} for j in range(8)]}})
                db.execute("""INSERT INTO learning_examples(id,meter_id,revision,status,label_ml,resolution_ml,observation_id,
                    attempt_status,attempt_reason,attempt_completed_at_ms,capture_sequence,capture_observed_at_ms,capture_clock_verified,
                    sha256,width,height,image,image_bytes,calibration_revision,acquisition_revision,geometry,provenance,
                    burst_index,burst_expected_count,burst_actual_count,raw_metadata) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (example,meter,2,state,2400000 if state=="confirmed" else None,1000,obs,status,reason,parent['completed']['utc_ms'],
                     7+i,clock(i)['utc_ms'],1,image.digest,image.width,image.height,image.data,len(image.data),"a"*64,"b"*64,
                     canonical(geom),policy_id,i,expected,retained,raw_doc))
        return ids,parent,shadow_doc,image,geom

    def export_bursts(self,meter=METER):
        response=exporting.export_learning_bursts(self.store,meter);self.responses.append(response);return response

    async def test_complete_burst_archive_explicit_status_exact_duplicates_raw_and_shadow(self):
        self.burst_store()
        ids,parent,shadow,image,geom=self.insert_burst(shadow=True,raw=True)
        legacy,_,_=self.insert(color="green")
        foreign,_,_,_,_=self.insert_burst(meter=OTHER)
        response=self.export_bursts()
        self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertEqual(response.headers['content-disposition'],'attachment; filename="water-meter-learning-bursts.zip"')
        with self.assertRaises(HTTPException) as busy:self.export()
        self.assertEqual(busy.exception.status_code,409)
        with zipfile.ZipFile(io.BytesIO(await self.body(response))) as archive:
            self.assertEqual(set(archive.namelist()),{"manifest.jsonl",*(f"images/{i}.jpg" for i in ids)})
            item=json.loads(archive.read("manifest.jsonl"));self.assertEqual(item['schema_version'],2)
            self.assertEqual(item['burst'],parent);self.assertEqual(item['geometry'],geom);self.assertEqual(item['shadow'],shadow)
            self.assertEqual(item['retained_count'],3);self.assertEqual(item['missing_indices'],[])
            self.assertEqual([f['status'] for f in item['frames']],["confirmed","pending","uncertain"])
            self.assertEqual([f['label_m3'] for f in item['frames']],["2.4",None,None])
            self.assertEqual([f['capture_sequence'] for f in item['frames']],["7","8","9"])
            self.assertEqual([f['sha256'] for f in item['frames']],[image.digest]*3)
            self.assertEqual(item['frames'][0]['raw']['frame']['capture_digest'],image.digest)
            self.assertIsNone(item['frames'][1]['raw']);self.assertIsNone(item['frames'][2]['raw'])
            for i in ids:self.assertEqual(archive.read(f"images/{i}.jpg"),image.data)
            for i in [legacy,*foreign]:self.assertNotIn(i.encode(),archive.read('manifest.jsonl'))
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export()))) as archive:
            self.assertEqual(set(archive.namelist()),{"manifest.jsonl",f"images/{ids[0]}.jpg",f"images/{legacy}.jpg"})
            self.assertTrue(all(json.loads(line)['schema_version']==1 for line in archive.read('manifest.jsonl').splitlines()))

    async def test_direct_r3_both_exports_preserve_confirmed_evidence(self):
        self.burst_store()
        ids,parent,_,image,geom=self.insert_burst(direct_r3=True,expected=2,retained=2)
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export_bursts()))) as archive:
            item=json.loads(archive.read("manifest.jsonl"))
            self.assertEqual(item["burst"],parent)
            self.assertEqual(item["geometry"],geom)
            self.assertEqual([frame["sha256"] for frame in item["frames"]],[image.digest]*2)
            self.assertEqual([frame["revision"] for frame in item["frames"]],[2,2])
            for identity in ids:self.assertEqual(archive.read(f"images/{identity}.jpg"),image.data)
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export()))) as archive:
            item=json.loads(archive.read("manifest.jsonl"))
            self.assertEqual(item["operational_policy_id"],R3_SINGLE_POLICY_ID)
            self.assertEqual(item["revision"],2)
            self.assertEqual(item["sha256"],image.digest)
            self.assertEqual(archive.read(f"images/{ids[0]}.jpg"),image.data)
        with self.store.connect() as db:
            db.execute("UPDATE learning_examples SET provenance='unrecognized-policy' WHERE id=?",(ids[0],))
        for export in (self.export,self.export_bursts):
            with self.assertRaises(HTTPException) as failure:export()
            self.assertEqual(failure.exception.status_code,503)

    async def test_failed_partial_capture_and_explicit_deleted_gap(self):
        self.burst_store();ids,parent,_,_,_=self.insert_burst(status="failed",expected=3,retained=2)
        with self.store.connect() as db:db.execute("DELETE FROM learning_examples WHERE id=?",(ids[0],))
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export_bursts()))) as archive:
            item=json.loads(archive.read('manifest.jsonl'))
            self.assertEqual(item['burst']['expected_count'],3);self.assertEqual(item['burst']['actual_count'],2)
            self.assertEqual(item['retained_count'],1);self.assertEqual(item['missing_indices'],[0])
            self.assertEqual([f['frame_index'] for f in item['frames']],[1]);self.assertIsNone(item['shadow'])
            self.assertEqual(set(archive.namelist()),{'manifest.jsonl',f'images/{ids[1]}.jpg'})

    async def test_burst_snapshot_races_and_corruption_fail_without_partial_archive(self):
        self.burst_store();ids,parent,shadow,image,_=self.insert_burst()
        original=exporting._read_burst_example;changed=False
        def update_shadow(store,meter,identity):
            nonlocal changed
            if not changed:
                with store.connect() as db:db.execute('UPDATE learning_bursts SET shadow_metadata=? WHERE meter_id=? AND observation_id=?',
                    (canonical(shadow),METER,parent['observation_id']))
                changed=True
            return original(store,meter,identity)
        with patch.object(exporting,'_read_burst_example',side_effect=update_shadow):
            with self.assertRaises(HTTPException) as failure:self.export_bursts()
            self.assertEqual(failure.exception.status_code,503)
        with self.store.connect() as db:db.execute('UPDATE learning_bursts SET metadata=? WHERE meter_id=? AND observation_id=?',
                    (canonical({**parent,'injected':'http://secret.invalid'}),METER,parent['observation_id']))
        with self.assertRaises(HTTPException) as failure:self.export_bursts()
        self.assertEqual(failure.exception.status_code,503);self.assertNotIn('secret',str(failure.exception.detail))
        with self.store.connect() as db:
            db.execute('UPDATE learning_bursts SET metadata=? WHERE meter_id=? AND observation_id=?',(canonical(parent),METER,parent['observation_id']))
            db.execute('UPDATE learning_examples SET sha256=? WHERE id=?',('f'*64,ids[0]))
        with self.assertRaises(HTTPException) as failure:self.export_bursts()
        self.assertEqual(failure.exception.status_code,503)
        with self.store.connect() as db:db.execute('UPDATE learning_examples SET sha256=? WHERE id=?',(image.digest,ids[0]))
        self.assertTrue(await self.body(self.export_bursts()))

    async def test_burst_public_endpoint_is_scoped_and_explicit(self):
        self.burst_store();ids,_,_,_,_=self.insert_burst()
        path=f"/api/v1/meters/{METER}/learning/export-bursts"
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(path);self.assertEqual(response.status_code,200,response.text[:100] if response.status_code!=200 else '')
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertEqual(response.headers['content-disposition'],'attachment; filename="water-meter-learning-bursts.zip"')
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                self.assertEqual(set(archive.namelist()),{'manifest.jsonl',*(f'images/{i}.jpg' for i in ids)})
            self.assertEqual(client.get(path.replace(METER,UNKNOWN)).status_code,404)
            self.assertEqual(client.get(path,headers={'Host':'evil.invalid'}).status_code,400)
            self.assertEqual(client.get(path).status_code,200)

    async def test_empty_burst_archive_caps_and_mismatched_individual_evidence(self):
        self.burst_store()
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export_bursts()))) as empty:
            self.assertEqual(empty.namelist(),['manifest.jsonl']);self.assertEqual(empty.read('manifest.jsonl'),b'')
        with self.assertRaises(HTTPException) as unknown:self.export_bursts(UNKNOWN)
        self.assertEqual(unknown.exception.status_code,404)
        ids,parent,shadow,image,_=self.insert_burst(raw=True,shadow=True)
        for field,value in (("_MAX_ROWS",2),("_MAX_IMAGE_TOTAL",len(image.data)-1),("_MAX_BURST_LINE_BYTES",32),
                            ("_MAX_BURST_METADATA_BYTES",16),("_MAX_SHADOW_METADATA_BYTES",16),("_MAX_RAW_METADATA_BYTES",16)):
            with patch.object(exporting,field,value):
                with self.assertRaises(HTTPException) as failure:self.export_bursts()
                self.assertEqual(failure.exception.status_code,503)
        with self.store.connect() as db:
            raw=db.execute('SELECT raw_metadata FROM learning_examples WHERE id=?',(ids[0],)).fetchone()[0]
            wrong=json.loads(raw);wrong['frame']['capture_sequence']='8'
            db.execute('UPDATE learning_examples SET raw_metadata=? WHERE id=?',(canonical(wrong),ids[0]))
        with self.assertRaises(HTTPException) as failure:self.export_bursts()
        self.assertEqual(failure.exception.status_code,503)
        with self.store.connect() as db:
            db.execute('UPDATE learning_examples SET raw_metadata=? WHERE id=?',(raw,ids[0]))
            shadow['frames'][0]['wheels'][0]['quality_known_ppm']=960000
            db.execute('UPDATE learning_bursts SET shadow_metadata=? WHERE meter_id=? AND observation_id=?',(canonical(shadow),METER,parent['observation_id']))
        with self.assertRaises(HTTPException) as failure:self.export_bursts()
        self.assertEqual(failure.exception.status_code,503)
        with self.store.connect() as db:db.execute('UPDATE learning_bursts SET shadow_metadata=NULL WHERE meter_id=? AND observation_id=?',(METER,parent['observation_id']))
        response=self.export_bursts()
        with self.assertRaises(Exception):await self.body(response,disconnect=True)
        self.assertTrue(await self.body(self.export_bursts()))

    async def test_burst_label_race_and_no_sqlite_reader_held_during_original_validation(self):
        self.burst_store();ids,_,_,_,_=self.insert_burst()
        original=exporting._burst_frame;changed=False
        def update_label(row,meter,parent):
            nonlocal changed
            if not changed:
                # Must be able to acquire a writer while original verification is underway.
                with self.store.connect(timeout=0) as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute('UPDATE learning_examples SET revision=revision+1,label_ml=2500000 WHERE id=?',(ids[0],))
                changed=True
            return original(row,meter,parent)
        with patch.object(exporting,'_burst_frame',side_effect=update_label):
            with self.assertRaises(HTTPException) as failure:self.export_bursts()
            self.assertEqual(failure.exception.status_code,503)
        self.assertTrue(changed)
        with zipfile.ZipFile(io.BytesIO(await self.body(self.export_bursts()))) as archive:
            item=json.loads(archive.read('manifest.jsonl'))
            self.assertEqual(item['frames'][0]['label_m3'],'2.5');self.assertEqual(item['frames'][0]['revision'],3)
