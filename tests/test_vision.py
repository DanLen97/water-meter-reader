import base64
import hashlib
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from reader.app import create_app
from reader.images import verify_jpeg
from test_calibration_api import setup_body
from test_alignment import frame, moved, VARIABLE
from test_proposals import synthetic_face

ZERO = {"quarter_turns":0,"fine_millidegrees":0}

def jpeg(im, exif=None):
    f=io.BytesIO()
    if exif:
        tags=Image.Exif(); tags[274]=exif
        im.save(f,"JPEG",quality=96,exif=tags)
    else:
        im.save(f,"JPEG",quality=96)
    return f.getvalue()

class ProposalApiTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"test.sqlite3"

    def test_transient_and_saved_proposals_are_never_persisted(self):
        raw=jpeg(synthetic_face())
        with TestClient(create_app(self.db),base_url="http://localhost") as client:
            before=client.get("/api/v1/meters").json()
            body={"reference_jpeg_base64":base64.b64encode(raw).decode(),"orientation":ZERO}
            response=client.post("/api/v1/proposals",json=body)
            self.assertEqual(response.status_code,200,response.text)
            batch=response.json()
            self.assertEqual(batch["reference"]["raw_digest"],hashlib.sha256(raw).hexdigest())
            self.assertIsNone(batch["reference"]["revision"])
            self.assertIsNone(batch["reference"]["geometry_revision"])
            self.assertEqual(batch["reference"]["orientation"],ZERO)
            self.assertTrue(batch["regions"])
            self.assertTrue(all(r["confirmed"] is False for r in batch["regions"]))
            self.assertEqual(client.get("/api/v1/meters").json(),before)
            config=client.post("/api/v1/meters/setup",json=setup_body(raw)).json()
            path="/api/v1/meters/"+config["id"]
            body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],
                  "orientation":{"quarter_turns":0,"fine_millidegrees":1500}}
            response=client.post(path+"/proposals",json=body)
            self.assertEqual(response.status_code,200,response.text)
            batch=response.json()
            self.assertEqual(batch["reference"]["revision"],config["revision"])
            self.assertEqual(batch["reference"]["geometry_revision"],config["geometry_revision"])
            self.assertEqual(batch["reference"]["orientation"],body["orientation"])
            self.assertEqual(client.get(path+"/configuration").json(),config)
            self.assertEqual(client.get(path+"/reference").content,raw)
            self.assertEqual(client.post(path+"/proposals",json={**body,"expected_revision":999}).status_code,409)
            self.assertEqual(client.post(path+"/proposals",json={**body,"reference_digest":"f"*64}).status_code,409)
            self.assertEqual(client.post("/api/v1/proposals",json={"orientation":ZERO,"reference_jpeg_base64":"broken"}).status_code,422)

    def test_inflight_configuration_change_discards_stale_results(self):
        from reader.vision import build_proposal
        raw=jpeg(synthetic_face())
        entered=threading.Event(); release=threading.Event()
        def paused(*args,**kwargs):
            entered.set(); release.wait(5)
            return build_proposal(*args,**kwargs)
        with TestClient(create_app(self.db),base_url="http://localhost") as client:
            config=client.post("/api/v1/meters/setup",json=setup_body(raw)).json()
            path="/api/v1/meters/"+config["id"]
            body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],"orientation":ZERO}
            results=[]
            with patch("reader.app.build_proposal",side_effect=paused):
                worker=threading.Thread(target=lambda:results.append(client.post(path+"/proposals",json=body)))
                worker.start()
                try:
                    self.assertTrue(entered.wait(2))
                    self.assertEqual(client.get("/healthz").status_code,200)
                    self.assertEqual(client.post(path+"/proposals",json=body).status_code,429)
                    changed=client.patch(path+"/configuration",json={"expected_revision":config["revision"],"step":"source","name":"Edited during computation"})
                    self.assertEqual(changed.status_code,200,changed.text)
                finally:
                    release.set(); worker.join(8)
            self.assertEqual(results[0].status_code,409,results[0].text)

    def test_worker_timeout_keeps_capacity_until_worker_exits(self):
        from reader.vision import build_proposal
        raw=jpeg(synthetic_face())
        entered=threading.Event(); release=threading.Event()
        def paused(*args,**kwargs):
            entered.set(); release.wait(4)
            return build_proposal(*args,**kwargs)
        with TestClient(create_app(self.db,proposal_timeout_seconds=.08),base_url="http://localhost") as client:
            body={"reference_jpeg_base64":base64.b64encode(raw).decode(),"orientation":ZERO}
            with patch("reader.app.build_proposal",side_effect=paused):
                try:
                    response=client.post("/api/v1/proposals",json=body)
                    self.assertTrue(entered.is_set())
                    self.assertEqual(response.status_code,408,response.text)
                    self.assertEqual(client.post("/api/v1/proposals",json=body).status_code,429)
                    self.assertEqual(client.get("/healthz").status_code,200)
                finally:
                    release.set()
                time.sleep(.5)

class VisionTests(unittest.TestCase):
    def test_exif_and_configured_rotation_in_canonical_canvas(self):
        from reader.vision import oriented_image
        from reader.calibration import orientation_frame
        image=Image.new("RGB",(80,120),"black")
        ImageDraw.Draw(image).rectangle((0,0,39,59),fill="red")
        raw=verify_jpeg(jpeg(image,6))
        self.assertEqual((raw.width,raw.height),(120,80))
        upright=oriented_image(raw,ZERO)
        self.assertEqual(upright.size,(120,80))
        self.assertGreater(upright.getpixel((90,15))[0],200)
        q1={"quarter_turns":1,"fine_millidegrees":0}
        self.assertEqual(oriented_image(raw,q1).tobytes(),upright.transpose(Image.Transpose.ROTATE_270).tobytes())
        fine={"quarter_turns":0,"fine_millidegrees":17000}
        expected=orientation_frame({"width":120,"height":80},fine)
        self.assertEqual(oriented_image(raw,fine).size,(expected.width,expected.height))

    def test_rotation_padding_is_never_used_as_static_evidence(self):
        from reader.vision import align_observation
        flat=verify_jpeg(jpeg(Image.new("RGB",(640,480),"white")))
        configuration={"reference":{"digest":flat.digest,"width":flat.width,"height":flat.height},
                       "orientation":{"quarter_turns":0,"fine_millidegrees":45000},
                       "calibration_status":"confirmed","revision":4,
                       "geometry_revision":2,"confirmed_geometry_revision":2,
                       "digits":[{"id":"digit","rect":{"x":450000,"y":450000,"width":100000,"height":100000},
                                  "exponent":0}],"dials":[]}
        result,aligned=align_observation(flat,flat,configuration)
        self.assertFalse(result.accepted,result)
        self.assertIsNone(aligned)
        self.assertIn(result.reason,{"insufficient_static_texture","weak_static_match"})

    def test_expanded_canvas_budget_rejected_before_transform(self):
        from reader.vision import oriented_image
        from reader.calibration import CalibrationError
        raw=verify_jpeg(jpeg(Image.new("RGB",(4096,900),"white")))
        with self.assertRaises(CalibrationError):
            oriented_image(raw,{"quarter_turns":0,"fine_millidegrees":45000})

    def test_alignment_only_on_exact_confirmed_reference_and_resamples(self):
        from reader.vision import align_observation
        ref=frame()
        verified=verify_jpeg(jpeg(ref))
        current=moved(ref,dx=5,dy=-3)
        seen=verify_jpeg(jpeg(current))
        x,y,w,h=VARIABLE
        configuration={"reference":{"digest":verified.digest,"width":verified.width,"height":verified.height},
                       "orientation":ZERO,"calibration_status":"confirmed","revision":4,
                       "geometry_revision":2,"confirmed_geometry_revision":2,
                       "digits":[{"id":"digit","rect":{"x":x,"y":y,"width":w,"height":h},"exponent":0}],"dials":[]}
        result,aligned=align_observation(verified,seen,configuration)
        self.assertTrue(result.accepted,result)
        self.assertEqual(aligned.size,ref.size)
        self.assertAlmostEqual(result.dx,5,delta=2)
        for config in ({**configuration,"calibration_status":"needs_confirmation"},
                       {**configuration,"confirmed_geometry_revision":1},
                       {**configuration,"reference":{**configuration["reference"],"digest":"a"*64}}):
            result,aligned=align_observation(verified,seen,config)
            self.assertFalse(result.accepted)
            self.assertIsNone(aligned)
        result,aligned=align_observation(verified,verify_jpeg(jpeg(moved(ref,dx=100))),configuration)
        self.assertFalse(result.accepted)
        self.assertIsNone(aligned)

if __name__=="__main__":
    unittest.main()
