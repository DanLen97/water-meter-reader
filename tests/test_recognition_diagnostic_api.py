"""Saved-reference diagnostics public HTTP seam, synthetic JPEG only."""
import base64
import hashlib
import io
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from reader.app import create_app
from reader.roller import DigitReading


class CandidateEngine:
    def __init__(self):
        self.calls=0

    def recognize(self,image):
        self.calls+=1
        return DigitReading("7",95)


def setup_body():
    image=Image.new("RGB",(200,120),"white")
    ImageDraw.Draw(image).line([(27,35),(44,35),(33,60)],fill="black",width=5)
    buf=io.BytesIO();image.save(buf,"JPEG",quality=95)
    return {"name":"Synthetic meter","source_id":None,"source_revision":None,
            "reference_jpeg_base64":base64.b64encode(buf.getvalue()).decode(),
            "orientation":{"quarter_turns":0,"fine_millidegrees":0},
            "digits":[{"id":"digit-one","rect":{"x":100000,"y":200000,"width":160000,"height":400000},"exponent":0}],
            "dials":[],"operation":{"interval_seconds":300,"frames_per_attempt":3,
            "retry_count":2,"max_rate_m3_per_hour":"1","baseline_m3":"0","ha_included":True},
            "confirm_calibration":True,"confirm_baseline":True}


class DiagnosticApiTests(unittest.TestCase):
    def test_explicit_saved_reference_diagnostic_preserves_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine=CandidateEngine()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=engine),
                            base_url="http://localhost") as client:
                created=client.post("/api/v1/meters/setup",json=setup_body())
                self.assertEqual(created.status_code,201,created.text)
                config=created.json();meter_id=config["id"]
                path=f"/api/v1/meters/{meter_id}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],"engine":"stock"}
                response=client.post(path+"/test-recognition",json=body)
                self.assertEqual(response.status_code,200,response.text)
                result=response.json()
                self.assertEqual(result["meter_id"],meter_id)
                self.assertEqual(result["revision"],config["revision"])
                self.assertEqual(result["reference_digest"],config["reference"]["digest"])
                self.assertEqual(len(result["regions"]),1)
                region=result["regions"][0]
                self.assertEqual((region["id"],region["kind"],region["status"],region["reason"],
                                  region["candidate"],region["confidence"],region["polarity"]),
                                 ("digit-one","digit","candidate","settled_candidate",7,.95,"dark_on_light"))
                preview=base64.b64decode(region["crop_jpeg_base64"],validate=True)
                self.assertLessEqual(len(preview),128*1024)
                with Image.open(io.BytesIO(preview)) as crop:
                    self.assertEqual(crop.format,"JPEG")
                    self.assertLessEqual(max(crop.size),256)
                    self.assertFalse(crop.getexif())
                self.assertEqual(client.get(path).json(),config)
                self.assertEqual(client.get(path.removesuffix("/configuration")).json()["mode"],"demo")
                self.assertEqual(engine.calls,1)

    def test_bad_revision_unconfirmed_and_untrusted_body_no_engine_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine=CandidateEngine()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=engine),
                            base_url="http://localhost") as client:
                config=client.post("/api/v1/meters/setup",json=setup_body()).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],"engine":"stock"}
                for invalid,status in (({**body,"expected_revision":body["expected_revision"]-1},409),
                                       ({**body,"reference_digest":"0"*64},409),
                                       ({**body,"image_url":"http://192.168.10.5/frame"},422),
                                       ({**body,"expected_revision":True},422)):
                    response=client.post(path+"/test-recognition",json=invalid)
                    self.assertEqual(response.status_code,status,response.text)
                self.assertEqual(client.post(path+"/test-recognition",json=body,
                    headers={"Origin":"http://evil.example"}).status_code,403)
                changed=client.patch(path,json={"expected_revision":config["revision"],"step":"reference",
                    "orientation":{"quarter_turns":1,"fine_millidegrees":0}}).json()
                body["expected_revision"]=changed["revision"]
                self.assertEqual(changed["calibration_status"],"needs_confirmation")
                response=client.post(path+"/test-recognition",json=body)
                self.assertEqual(response.status_code,422,response.text)
                self.assertEqual(engine.calls,0)

    def test_revision_changed_while_worker_in_flight_is_rejected(self):
        import threading
        entered=threading.Event()
        release=threading.Event()
        class BlockingEngine(CandidateEngine):
            def recognize(self,image):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test release timeout")
                return super().recognize(image)
        with tempfile.TemporaryDirectory() as tmp:
            engine=BlockingEngine()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=engine),
                            base_url="http://localhost") as client:
                config=client.post("/api/v1/meters/setup",json=setup_body()).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],"engine":"stock"}
                returned=[]
                def run_test():
                    returned.append(client.post(path+"/test-recognition",json=body))
                task=threading.Thread(target=run_test)
                task.start()
                try:
                    self.assertTrue(entered.wait(3))
                    busy=client.post(path+"/test-recognition",json=body)
                    self.assertEqual(busy.status_code,429,busy.text)
                    changed=client.patch(path,json={"expected_revision":config["revision"],
                        "step":"source","name":"Changed while reading"})
                    self.assertEqual(changed.status_code,200,changed.text)
                finally:
                    release.set();task.join(timeout=5)
                self.assertEqual(len(returned),1)
                self.assertEqual(returned[0].status_code,409,returned[0].text)
                self.assertEqual(client.get(path).json(),changed.json())

    def test_quality_rejected_raw_ocr_and_configured_unknown_dial_are_separate(self):
        image=Image.new("RGB",(200,120),"white")
        ImageDraw.Draw(image).line([(32,34),(32,60)],fill="black",width=3)
        buf=io.BytesIO();image.save(buf,"JPEG",quality=95)
        setup=setup_body()
        setup["reference_jpeg_base64"]=base64.b64encode(buf.getvalue()).decode()
        setup["dials"]=[{"id":"dial-tenth","rect":{"x":600000,"y":200000,
                        "width":300000,"height":500000},"exponent":-1,
                        "center":{"x":750000,"y":450000},"zero":{"x":750000,"y":230000},
                        "direction":"cw"}]
        with tempfile.TemporaryDirectory() as tmp:
            engine=CandidateEngine()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=engine),
                            base_url="http://localhost") as client:
                created=client.post("/api/v1/meters/setup",json=setup)
                self.assertEqual(created.status_code,201,created.text)
                config=created.json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                r=client.post(path+"/test-recognition",json={"expected_revision":config["revision"],
                    "reference_digest":config["reference"]["digest"],"engine":"stock"})
                self.assertEqual(r.status_code,200,r.text)
                digit,dial=r.json()["regions"]
                self.assertEqual(digit["id"],"digit-one")
                self.assertIsNone(digit["candidate"])
                self.assertEqual(digit["reason"],"image_quality")
                self.assertEqual(digit["raw_candidate"],7)
                self.assertEqual(dial["id"],"dial-tenth")
                self.assertIsNone(dial["candidate"])
                self.assertIsNone(dial["confidence"])
                self.assertIsNotNone(dial["crop_jpeg_base64"])
                self.assertEqual(client.get(path).json(),config)

    def test_timed_out_diagnostic_retains_worker_slot_until_worker_finishes(self):
        import threading
        import time

        entered=threading.Event()
        release=threading.Event()
        class BlockingEngine(CandidateEngine):
            def recognize(self,image):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test release timeout")
                return super().recognize(image)
        with tempfile.TemporaryDirectory() as tmp:
            engine=BlockingEngine()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=engine,
                                      recognition_timeout_seconds=2.2),
                            base_url="http://localhost") as client:
                config=client.post("/api/v1/meters/setup",json=setup_body()).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],"engine":"stock"}
                try:
                    r=client.post(path+"/test-recognition",json=body)
                    self.assertTrue(entered.is_set())
                    self.assertEqual(r.status_code,408,r.text)
                    self.assertEqual(client.post(path+"/test-recognition",json=body).status_code,429)
                finally:
                    release.set()
                end=time.monotonic()+3
                while True:
                    r=client.post(path+"/test-recognition",json=body)
                    if r.status_code!=429 or time.monotonic()>end:break
                    time.sleep(.02)
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(client.get(path).json(),config)
