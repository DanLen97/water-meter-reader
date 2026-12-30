"""Global opt-in config API tests, no MQTT broker or actual credentials."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reader.mqtt_settings import MqttSettingsStore,mqtt_settings_router

class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.path=Path(self.temp.name)/"reader.sqlite3"
        self.store=MqttSettingsStore(self.path)
        self.store.initialize()
        app=FastAPI();app.include_router(mqtt_settings_router(self.store,explicit_hosts=frozenset({"testserver"})))
        self.client=TestClient(app)
        self.url="/api/v1/home-assistant"
    def tearDown(self):
        self.client.close();self.temp.cleanup()
    def test_default_off_and_private_installation_id_survives_restart(self):
        result=self.client.get(self.url)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json(),{"revision":0,"enabled":False,"url":None,"has_credentials":False,
                                        "cleanup_pending":0,"status":"disabled"})
        self.assertNotIn("installation_id",result.json())
        identity=self.store.private_snapshot().installation_id
        restored=MqttSettingsStore(self.path);restored.initialize()
        self.assertEqual(restored.private_snapshot().installation_id,identity)
        if os.name=="posix":self.assertEqual(self.path.stat().st_mode & 0o777,0o600)

    def patch(self,revision,**changes):
        return self.client.patch(self.url,json={"expected_revision":revision,**changes})

    def test_write_only_save_enable_and_restart_no_outbound(self):
        from unittest.mock import patch
        with patch("socket.create_connection",side_effect=AssertionError("network not allowed")):
            saved=self.patch(0,url="mqtt://192.168.1.20",username="test-user",password="test-password")
            self.assertEqual(saved.status_code,200)
            self.assertEqual(saved.json(),{"revision":1,"enabled":False,"url":"mqtt://192.168.1.20",
                                           "has_credentials":True,"cleanup_pending":0,"status":"disabled"})
            self.assertNotIn("test-user",saved.text);self.assertNotIn("test-password",saved.text)
            enabled=self.patch(1,enabled=True)
            self.assertEqual(enabled.status_code,200)
            self.assertEqual(enabled.json()["status"],"pending")
            self.assertIs(enabled.json()["enabled"],True)
            self.assertEqual(self.patch(2,enabled=True).json()["revision"],2)
            result=self.client.get(self.url)
            self.assertNotIn("test-password",result.text)
            self.assertEqual(result.headers["cache-control"],"no-store")
        restored=MqttSettingsStore(self.path);restored.initialize()
        private=restored.private_snapshot()
        self.assertEqual(private.settings.username,"test-user")
        self.assertEqual(private.settings.password,"test-password")
        self.assertTrue(private.cleanup_authorized)
        self.assertEqual(restored.public()["status"],"pending")
        self.assertNotIn("test-password",repr(private))

    def test_cas_conflict_invalid_fields_no_secret_echo(self):
        self.patch(0,url="mqtt://192.168.1.20")
        stale=self.patch(0,enabled=True)
        self.assertEqual(stale.status_code,409)
        self.assertFalse(self.client.get(self.url).json()["enabled"])
        for bad in (dict(username="secret"),dict(url="mqtt://name:secret@192.168.1.20"),
                    dict(url="mqtt://8.8.8.8"),dict(enabled=1),dict(other="secret")):
            result=self.patch(1,**bad)
            self.assertEqual(result.status_code,422)
            self.assertNotIn("secret",result.text)
        self.assertEqual(self.client.get(self.url).json()["revision"],1)

    def test_enable_requires_endpoint_and_authority_change_explicit(self):
        self.assertEqual(self.patch(0,enabled=True).status_code,422)
        self.patch(0,url="mqtt://192.168.1.20",username="u",password="p",enabled=True)
        self.assertEqual(self.patch(1,url="mqtts://192.168.1.20").status_code,422)
        self.assertEqual(self.patch(1,url="mqtts://192.168.1.20",username=None,password=None).status_code,422)
        result=self.patch(1,url="mqtts://192.168.1.20",username=None,password=None,enabled=False)
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.json()["has_credentials"])
        self.assertFalse(self.store.private_snapshot().cleanup_authorized)

    def test_durable_cleanup_pending_after_disable_and_restart(self):
        from reader.mqtt_output import OutputJournal,MqttReconciler,OutputSnapshot,MeterOutput
        from test_mqtt_output import FakeBroker
        self.patch(0,url="mqtt://192.168.1.20",enabled=True)
        private=self.store.private_snapshot()
        journal=OutputJournal(str(self.path));rec=MqttReconciler(private.installation_id,journal)
        broker=FakeBroker(private.broker_key)
        meter=MeterOutput("alpha","Synthetic",True,True,False,None)
        current=OutputSnapshot(1,True,private.broker_key,True,(meter,))
        rec.reconcile(broker,lambda:current)
        self.assertTrue(broker.retained)
        result=self.patch(1,enabled=False)
        self.assertEqual(result.json()["status"],"cleanup_pending")
        self.assertGreater(result.json()["cleanup_pending"],0)
        restored=MqttSettingsStore(self.path);restored.initialize()
        self.assertTrue(restored.private_snapshot().cleanup_authorized)
        self.assertEqual(restored.public()["status"],"cleanup_pending")
        self.assertEqual(broker.connections,1) # settings API did not publish or clean
        current=OutputSnapshot(2,False,private.broker_key,True,())
        rec.reconcile(broker,lambda:current)
        self.assertEqual(broker.retained,{})
        self.assertEqual(restored.public()["cleanup_pending"],0)
        self.assertEqual(restored.public()["status"],"disabled")
        journal.close()

    def test_status_not_fake_ready_or_stale_after_revision_change(self):
        from reader.mqtt_output import ReconcileResult
        self.patch(0,url="mqtt://192.168.1.20",enabled=True)
        self.assertTrue(self.store.record_worker_result(1,ReconcileResult("ready",0)))
        self.assertEqual(self.store.public()["status"],"pending")
        self.assertTrue(self.store.record_worker_result(1,ReconcileResult("ready",5)))
        self.assertEqual(self.store.public()["status"],"ready")
        self.assertTrue(self.store.record_worker_result(1,ReconcileResult("ready",0)))
        self.assertEqual(self.store.public()["status"],"ready")
        self.store.record_worker_result(1,ReconcileResult("offline"))
        self.assertEqual(self.store.public()["status"],"offline")
        self.patch(1,enabled=False)
        self.assertFalse(self.store.record_worker_result(1,ReconcileResult("ready",5)))
        self.assertEqual(self.store.public()["status"],"disabled")

    def test_csrf_json_content_and_size_guards(self):
        result=self.client.patch(self.url,json={"expected_revision":0,"url":"mqtt://192.168.1.20"},
                                 headers={"Origin":"http://evil.example"})
        self.assertEqual(result.status_code,403)
        self.assertEqual(self.client.patch(self.url,content=b"expected_revision=0",headers={"Content-Type":"text/plain"}).status_code,415)
        self.assertEqual(self.client.patch(self.url,content=b'{"expected_revision":0,"enabled":false,"enabled":true}',headers={"Content-Type":"application/json"}).status_code,422)
        self.assertEqual(self.client.patch(self.url,content=b"x"*4097,headers={"Content-Type":"application/json"}).status_code,413)
        self.assertEqual(self.client.get(self.url,headers={"Host":"evil.example"}).status_code,400)
        self.assertEqual(self.store.public()["revision"],0)

    def test_concurrent_revision_cas_one_writer(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from reader.mqtt_settings import MqttSettingsConflict
        gate=Barrier(2)
        def writer(url):
            s=MqttSettingsStore(self.path)
            gate.wait(timeout=2)
            try:
                return s.patch(0,{"url":url})["revision"]
            except MqttSettingsConflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(writer,("mqtt://192.168.1.10","mqtt://192.168.1.20")))
        self.assertCountEqual(result,[1,"conflict"])
        self.assertEqual(self.store.public()["revision"],1)

    def test_disabled_credentials_change_revokes_old_cleanup(self):
        self.patch(0,url="mqtt://192.168.1.20",username="u",password="p",enabled=True)
        self.patch(1,enabled=False)
        self.assertTrue(self.store.private_snapshot().cleanup_authorized)
        self.patch(2,username="new",password="new-password")
        self.assertFalse(self.store.private_snapshot().cleanup_authorized)
        restored=MqttSettingsStore(self.path);restored.initialize()
        self.assertFalse(restored.private_snapshot().cleanup_authorized)
        self.assertFalse(restored.public()["enabled"])
