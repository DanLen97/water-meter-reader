"""Mounted application MQTT settings and stock fail-closed worker, synthetic only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.images import verify_jpeg
from reader.store import Store
from reader.mqtt_settings import MqttSettingsStore
from test_calibration_api import DIGITS, DIALS, OPERATION, BASE_ORIENTATION, reference
from test_reading_store import METER, SOURCE


class MqttAppTests(unittest.TestCase):
    def test_mounted_router_opt_in_persists_but_stock_worker_never_connects(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/"db.sqlite3"
            store=Store(path);store.initialize()
            store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
            store.create_setup(METER,"Synthetic",SOURCE,0,verify_jpeg(reference(240,180)),BASE_ORIENTATION,
                DIGITS,DIALS,{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True})
            url="/api/v1/home-assistant"
            # Never contact a camera or broker, even if a future regression
            # accidentally tries to start the transport before qualification.
            with patch("reader.mqtt_transport.PahoTransport.connect",side_effect=AssertionError("No live broker")) as connect:
                app=create_app(path,start_scheduler=False)
                with TestClient(app,base_url="http://localhost") as client:
                    initial=client.get(url)
                    self.assertEqual(initial.status_code,200)
                    self.assertEqual(initial.json()["status"],"disabled")
                    result=client.patch(url,json={"expected_revision":0,"url":"mqtt://192.168.10.2",
                        "enabled":True,"username":"synthetic-user","password":"synthetic-password"})
                    self.assertEqual(result.status_code,200)
                    self.assertEqual(result.json()["status"],"pending")
                    self.assertNotIn("synthetic-password",result.text)
                    self.assertEqual(client.patch(url,json={"expected_revision":0,"enabled":False}).status_code,409)
                identity=MqttSettingsStore(path).private_snapshot().installation_id
                # Fresh app lifespan reads committed enable intent, but its
                # independent stock worker remains unqualified and blocked.
                with TestClient(create_app(path,start_scheduler=False),base_url="http://localhost") as client:
                    deadline=time.monotonic()+3
                    while True:
                        value=client.get(url).json()
                        if value["status"]=="blocked" or time.monotonic()>=deadline:
                            break
                        time.sleep(.025)
                    self.assertEqual(value["status"],"blocked")
                    self.assertTrue(value["enabled"])
                    self.assertTrue(value["has_credentials"])
                    self.assertNotIn("username",value)
                    self.assertNotIn("password",value)
                    self.assertEqual(client.patch(url,json={"expected_revision":value["revision"],"enabled":False}).json()["status"],"disabled")
                self.assertEqual(MqttSettingsStore(path).private_snapshot().installation_id,identity)
                connect.assert_not_called()
