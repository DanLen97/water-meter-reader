"""Synthetic camera HTTP and Reader source path; no real device or weights."""
import base64
import io
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image, ImageChops
from fastapi.testclient import TestClient

from demo_camera.server import DemoConfig, DemoMeter, create_server
from reader.app import create_app
from reader.camera import CameraPolicy
from reader.images import verify_jpeg


class DemoCameraTests(unittest.TestCase):
    def serve(self, config, clock):
        server = create_server(config, bind="127.0.0.1", port=0, clock_ns=clock)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_http_snapshot_and_no_mutable_endpoints(self):
        time_ns = [0]
        base = self.serve(DemoConfig(start_m3=Decimal("123.456"), rate_m3_per_hour=Decimal("0")),
                          lambda: time_ns[0])
        with urlopen(base + "/snapshot.jpg", timeout=3) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            raw = response.read()
            self.assertEqual(int(response.headers["Content-Length"]), len(raw))
        self.assertEqual((verify_jpeg(raw).width, verify_jpeg(raw).height), (960, 640))
        for path, method in (("/", "GET"), ("/snapshot.jpg?set=0", "GET"),
                             ("/snapshot.jpg", "POST"), ("/snapshot.jpg", "PUT"),
                             ("/snapshot.jpg", "HEAD")):
            with self.subTest(path=path, method=method), self.assertRaises(HTTPError) as raised:
                urlopen(Request(base + path, method=method), timeout=3)
            self.assertIn(raised.exception.code, (404, 405, 501))
        with urlopen(base + "/snapshot.jpg", timeout=3) as response:
            self.assertEqual(raw, response.read())

    def test_continuous_carry_crosses_zero_and_stationary_meter_is_stable(self):
        # 3.6 m3/h = exactly 1 litre/s; 9.9995 m3 crosses the whole-m3 boundary
        # after half a second. Every carry wheel should be halfway to its successor.
        meter = DemoMeter(DemoConfig(start_m3=Decimal("9.9995"), rate_m3_per_hour=Decimal("3.6")))
        start = meter.position(0)
        self.assertEqual([wheel.digit for wheel in start], [0,0,0,0,9,9,9,9])
        self.assertEqual([wheel.phase for wheel in start], [0,0,0,.5,.5,.5,.5,.5])
        end = meter.position(500_000_000)
        self.assertEqual([wheel.digit for wheel in end], [0,0,0,1,0,0,0,0])
        self.assertEqual([wheel.phase for wheel in end], [0]*8)
        wrap = DemoMeter(DemoConfig(start_m3=Decimal("99999.9995"),rate_m3_per_hour=Decimal("3.6")))
        self.assertEqual([wheel.digit for wheel in wrap.position(0)],[9]*8)
        self.assertEqual([wheel.phase for wheel in wrap.position(0)],[.5]*8)
        self.assertEqual([wheel.digit for wheel in wrap.position(500_000_000)],[0]*8)

        first = meter.snapshot(0)
        second = meter.snapshot(500_000_000)
        self.assertNotEqual(first, second)
        self.assertEqual(first, meter.snapshot(0))
        with Image.open(io.BytesIO(first)) as a, Image.open(io.BytesIO(second)) as b:
            self.assertIsNotNone(ImageChops.difference(a.crop((206,228,754,330)),
                                                      b.crop((206,228,754,330))).getbbox())
        stopped = DemoMeter(DemoConfig(start_m3=Decimal("123.456"), rate_m3_per_hour=Decimal("0")))
        self.assertEqual(stopped.position(0), stopped.position(99_000_000_000))
        # Same simulated instant gives the same bytes across fresh processes/configurations.
        self.assertEqual(stopped.snapshot(0), DemoMeter(stopped.config).snapshot(0))
        # A stopped meter still simulates independent sensor exposures outside the digit strip.
        self.assertNotEqual(stopped.snapshot(0), stopped.snapshot(1_000_000_000))

    def test_optional_pointer_and_artifacts_render_without_changing_counter(self):
        config = DemoConfig(start_m3=Decimal("123.456"), rate_m3_per_hour=Decimal("0"))
        base = DemoMeter(config)
        special = DemoMeter(DemoConfig(start_m3=config.start_m3,rate_m3_per_hour=config.rate_m3_per_hour,
                                      pointers=4,glare=True,blur=True))
        self.assertEqual(special.position(0),base.position(0))
        self.assertNotEqual(special.snapshot(0),base.snapshot(0))
        self.assertEqual(special.snapshot(0),DemoMeter(special.config).snapshot(0))
        self.assertEqual(verify_jpeg(special.snapshot(0)).width,960)
        for kwargs in ({"start_m3":Decimal("-1")},{"rate_m3_per_hour":Decimal("NaN")},
                       {"rate_m3_per_hour":Decimal("1000")},{"pointers":5}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                DemoConfig(**kwargs)

    def test_reader_normal_source_creation_and_acquisition(self):
        base = self.serve(DemoConfig(), lambda: 0)
        with tempfile.TemporaryDirectory() as temp:
            # Only loopback address allowance is a test seam; real fetch_jpeg,
            # source setup, JPEG validation and the normal API are exercised.
            app = create_app(Path(temp)/"reader.sqlite3",
                             camera_policy=CameraPolicy(allow_loopback_for_tests=True))
            with TestClient(app,base_url="http://localhost") as client:
                created=client.post("/api/v1/sources",json={"name":"Synthetic camera",
                                                            "url":base+"/snapshot.jpg"})
                self.assertEqual(created.status_code,201,created.text)
                source=created.json()
                got=client.post(f"/api/v1/sources/{source['id']}/capture",json={})
                self.assertEqual(got.status_code,200,str(got.status_code))
                self.assertEqual(got.headers["Content-Type"],"image/jpeg")
                self.assertEqual(verify_jpeg(got.content).width,960)
                digits=[{"id":f"roller-{i}","exponent":4-i,
                         "rect":{"x":round((206+69*i)*1_000_000/960),"y":362500,
                                 "width":66666,"height":150000}} for i in range(8)]
                meter=client.post("/api/v1/meters/setup",json={
                    "name":"Synthetic meter","source_id":source["id"],
                    "source_revision":source["revision"],
                    "reference_jpeg_base64":base64.b64encode(got.content).decode(),
                    "orientation":{"quarter_turns":0,"fine_millidegrees":0},
                    "digits":digits,"dials":[],
                    "operation":{"interval_seconds":300,"frames_per_attempt":2,"retry_count":0,
                                 "max_rate_m3_per_hour":"10","baseline_m3":"123.456",
                                 "ha_included":False,"enabled":False},
                    "confirm_calibration":True,"confirm_baseline":True})
                self.assertEqual(meter.status_code,201,meter.text)
                config=meter.json()
                self.assertEqual(config["calibration_status"],"confirmed")
                self.assertEqual(client.get(f"/api/v1/meters/{config['id']}/reference").content,got.content)
