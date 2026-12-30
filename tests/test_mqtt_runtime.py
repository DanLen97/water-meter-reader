"""Actual durable accepted-state + local MQTT protocol fixture, synthetic only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from reader.store import Store
from reader.reading_store import ReadingStore
from reader.consensus import Attempt,Frame,RegionEvidence,Status,evaluate_burst
from reader.images import verify_jpeg
from reader.mqtt_settings import MqttSettingsStore
from reader.mqtt_runtime import MqttRuntime,publication_snapshot
from test_calibration_api import DIGITS,DIALS,OPERATION,BASE_ORIENTATION,reference
from test_reading_store import METER,SOURCE,POLICY
from test_mqtt_transport import fixture,POLICY as BROKER_POLICY

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
        self.config=self.store.create_setup(METER,"Synthetic",SOURCE,0,verify_jpeg(reference(240,180)),BASE_ORIENTATION,
            DIGITS,DIALS,{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True})
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",
                       ("2025-01-01T00:00:00+00:00",METER))
        self.readings=ReadingStore(self.store);self.readings.initialize()
        self.settings=MqttSettingsStore(self.store.path,policy=BROKER_POLICY);self.settings.initialize()

    def accepted(self,raw=2_400_000,reject=False):
        config=self.store.get_configuration(METER)
        fence=self.readings.prepare(METER,config["revision"],3)
        prior=fence.snapshot.confirmed
        start=max(prior.observed_at_ms,fence.snapshot.watermark.observed_at_ms)+1000
        frames=[]
        for i in range(3):
            seq=fence.first_sequence+i
            frames.append(Frame(METER,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                fence.capture_id(seq),seq,start+i*1000,
                (RegionEvidence("digit-one",raw//1_000_000*1_000_000,990_000,"resolved"),
                 RegionEvidence("dial-tenth",raw%1_000_000,990_000,"unknown" if reject else "resolved")),
                 990_000,True,None))
        attempt=Attempt(tuple(frames),start,start+2500,True)
        decision=evaluate_burst(fence.snapshot,fence.layout,attempt,POLICY)
        self.assertEqual(decision.status,Status.REJECTED if reject else Status.ACCEPTED)
        self.assertTrue(self.readings.record(fence,decision,completed_at_ms=attempt.completed_at_ms,lease_check=lambda:True))

    def enable(self,server):
        self.settings.patch(self.settings.private_snapshot().revision,
            {"url":f"mqtt://127.0.0.1:{server.server_address[1]}","enabled":True})

    def test_default_policy_never_publishes_even_with_synthetic_durable_event(self):
        self.accepted()
        with fixture() as server:
            self.enable(server)
            runtime=MqttRuntime(self.settings)
            self.assertEqual(runtime.tick().status,"blocked")
            self.assertEqual(server.connections,0)
            self.assertEqual(server.retained,{})

    def test_qualified_without_accepted_event_is_not_discovery_or_measurement(self):
        with fixture() as server:
            self.enable(server)
            runtime=MqttRuntime(self.settings,qualified=lambda config:True)
            result=runtime.tick()
            self.assertEqual(result.status,"blocked")
            self.assertEqual(server.connections,0)
            self.assertEqual(server.retained,{})

    def test_qualified_durable_accepted_only_then_rejection_and_new_event(self):
        with fixture() as server:
            self.enable(server)
            self.accepted()
            runtime=MqttRuntime(self.settings,qualified=lambda config:True)
            result=runtime.tick()
            self.assertEqual(result.status,"ready",result)
            root=f"water_meter_reader/{self.settings.private_snapshot().installation_id}/{METER}"
            self.assertEqual(server.retained[root+"/water"],"2.400000")
            event=self.readings.last_accepted(METER)
            self.assertEqual(server.retained[root+"/last_valid"],"2025-01-01T00:00:03+00:00")
            prior=len(server.messages)
            self.accepted(reject=True)
            result=runtime.tick()
            self.assertEqual(result.status,"ready")
            self.assertNotIn(root+"/water",[t for t,_ in server.messages[prior:]])
            self.assertEqual(server.retained[root+"/status"],"rejected")
            self.assertEqual(server.retained[root+"/water"],"2.400000")
            self.assertEqual(self.readings.last_accepted(METER),event)
            self.accepted(2_500_000)
            self.assertEqual(runtime.tick().status,"ready")
            self.assertEqual(server.retained[root+"/water"],"2.500000")

    def test_new_config_requires_fresh_accepted_event_no_old_replay(self):
        with fixture() as server:
            self.enable(server);self.accepted()
            runtime=MqttRuntime(self.settings,qualified=lambda config:True)
            runtime.tick()
            before=dict(server.retained);count=len(server.messages)
            config=self.store.get_configuration(METER)
            self.store.patch_configuration(METER,config["revision"],"source",
                  {"name":"Changed name","source_id":SOURCE,"source_revision":config["source_revision"]},None)
            result=runtime.tick()
            self.assertEqual(result.status,"blocked")
            self.assertEqual(server.messages[count:],[])
            self.assertEqual(server.retained,before)
            # Same physical meter with fresh accepted current identity is safe.
            self.accepted(2_500_000)
            self.assertEqual(runtime.tick().status,"ready")
            self.assertEqual(len(server.retained),len(before))

    def test_explicit_exclusion_cleanup_even_when_qualification_lost(self):
        with fixture() as server:
            self.enable(server);self.accepted()
            runtime=MqttRuntime(self.settings,qualified=lambda config:True)
            self.assertEqual(runtime.tick().status,"ready")
            self.assertTrue(server.retained)
            cfg=self.store.get_configuration(METER)
            self.store.patch_configuration(METER,cfg["revision"],"operation",
              {"operation":{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True,"ha_included":False},
               "confirm_baseline":False},None)
            # The stock (unqualified) worker still performs only explicitly
            # authorized cleanup of previously owned retained entities.
            stock=MqttRuntime(self.settings)
            before=len(server.messages)
            stock.tick()
            self.assertEqual(server.retained,{})
            self.assertTrue(all(payload=="" for _,payload in server.messages[before:]))

    def test_global_disable_offline_pending_cleanup_after_restart(self):
        with fixture() as server:
            self.enable(server);self.accepted()
            runtime=MqttRuntime(self.settings,qualified=lambda config:True,timeout=.15,budget=2)
            runtime.tick();self.assertTrue(server.retained)
            self.settings.patch(self.settings.private_snapshot().revision,{"enabled":False})
            server.mode="no_connack"
            restored=MqttRuntime(self.settings,timeout=.15,budget=2)
            result=restored.tick()
            self.assertGreater(result.cleanup_pending,0)
            self.assertTrue(server.retained)
            server.mode="normal"
            self.assertEqual(restored.tick().cleanup_pending,0)
            self.assertEqual(server.retained,{})

    def test_inflight_setting_change_stops_old_generation_and_cleanup(self):
        with fixture() as server:
            self.enable(server);self.accepted()
            runtime=MqttRuntime(self.settings,qualified=lambda config:True)
            def disable(_topic,_payload):
                server.after_publish=None
                self.settings.patch(self.settings.private_snapshot().revision,{"enabled":False})
            server.after_publish=disable
            result=runtime.tick()
            self.assertEqual(result.status,"superseded")
            self.assertEqual(len(server.messages),1)
            self.assertTrue(server.retained)
            self.assertTrue(server.messages[0][0].endswith("/config"))
            runtime.tick()
            self.assertEqual(server.retained,{})
            self.assertEqual(server.messages[1][1],"")

    def test_periodic_refresh_recovers_broker_lost_retained_state_latest_only(self):
        import time
        with fixture() as server:
            self.enable(server);self.accepted()
            runtime=MqttRuntime(self.settings,qualified=lambda config:True,interval=.05,refresh_interval=.05)
            runtime.tick()
            root=f"water_meter_reader/{self.settings.private_snapshot().installation_id}/{METER}"
            self.assertEqual(server.retained[root+"/water"],"2.400000")
            self.accepted(2_500_000);runtime.tick()
            server.retained.clear();server.messages.clear()
            time.sleep(.07)
            runtime.tick()
            self.assertEqual([payload for topic,payload in server.messages if topic==root+"/water"],["2.500000"])

    def test_stop_drains_inflight_without_new_mqtt_state(self):
        import asyncio
        with fixture("no_connack") as server:
            self.enable(server);self.accepted()
            async def run():
                runtime=MqttRuntime(self.settings,qualified=lambda config:True,interval=.05,timeout=.3,budget=2)
                task=asyncio.create_task(runtime.run())
                for _ in range(50):
                    if server.connections:break
                    await asyncio.sleep(.01)
                self.assertEqual(server.connections,1)
                runtime.stop()
                await asyncio.wait_for(task,2)
                self.assertEqual(runtime.tick().status,"superseded")
            asyncio.run(run())
            self.assertEqual(server.messages,[])
            self.assertEqual(server.connections,1)

    def test_loss_of_qualification_alone_preserves_last_topics_without_network(self):
        with fixture() as server:
            self.enable(server);self.accepted()
            qualified=MqttRuntime(self.settings,qualified=lambda config:True)
            qualified.tick()
            previous=dict(server.retained)
            count=len(server.messages);connections=server.connections
            stock=MqttRuntime(self.settings)
            self.assertEqual(stock.tick().status,"blocked")
            self.assertEqual(server.messages[count:],[])
            self.assertEqual(server.connections,connections)
            self.assertEqual(server.retained,previous)
