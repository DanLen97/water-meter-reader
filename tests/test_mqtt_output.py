"""Public MQTT reconciliation tests; sockets and production credentials absent."""
from dataclasses import replace
from datetime import datetime,timezone
from tempfile import TemporaryDirectory
import unittest
from reader.mqtt_output import (
    AcceptedObservation, MeterOutput, OutputSnapshot, OutputJournal, MqttReconciler,
)

T=datetime(2026,1,1,12,tzinfo=timezone.utc)

class FakeBroker:
    def __init__(self,key="broker-a"):
        self.broker_key=key
        self.online=True
        self.retained={}
        self.calls=[]
        self.connections=0
        self.lose_ack=False
        self.after_publish=None
    def connect(self):
        self.connections+=1
        return self.online
    def publish(self,topic,payload,*,qos,retain):
        if not self.online:
            return False
        assert qos==1 and retain
        self.calls.append((topic,payload))
        if payload=="":
            self.retained.pop(topic,None)
        else:
            self.retained[topic]=payload
        if self.after_publish:
            self.after_publish(topic,payload)
        if self.lose_ack:
            self.lose_ack=False
            return False
        return True

def meter(key="alpha",**kw):
    return replace(MeterOutput(key,"Synthetic meter",True,True,False,
                   AcceptedObservation(1,12345678,T),"accepted","good",0),**kw)

class TestMqttOutput(unittest.TestCase):
    def setUp(self):
        self.dir=TemporaryDirectory()
        self.filename=self.dir.name+"/journal.sqlite"
        self.journal=OutputJournal(self.filename)
        self.reconciler=MqttReconciler("installation-a",self.journal)
        self.broker=FakeBroker()
        self.current=OutputSnapshot(1,False,None,False,(meter(),))
    def tearDown(self):
        self.journal.close()
        self.dir.cleanup()
    def sync(self,refresh=False):
        return self.reconciler.reconcile(self.broker,lambda:self.current,refresh=refresh)
    def settings(self,*meters,enabled=True,broker="broker-a",cleanup=True):
        self.current=OutputSnapshot(self.current.generation+1,enabled,broker,cleanup,meters)
    def restart(self):
        self.journal.close()
        self.journal=OutputJournal(self.filename)
        self.reconciler=MqttReconciler("installation-a",self.journal)
    def test_default_off_never_connects(self):
        result=self.sync()
        self.assertEqual(self.broker.connections,0)
        self.assertEqual(result.status,"disabled")

    def water(self,key="alpha"):
        return f"water_meter_reader/installation-a/{key}/water"

    def test_only_calibrated_included_production_meters(self):
        self.settings(meter(included=False),meter("demo",demo=True),meter("raw",calibrated=False))
        self.assertEqual(self.sync().status,"ready")
        self.assertEqual(self.broker.connections,0)
        self.assertEqual(self.broker.retained,{})

    def test_manual_baseline_no_accepted_measurement(self):
        self.settings(meter(latest_accepted=None,status="waiting",quality="unknown"))
        self.sync()
        self.assertNotIn(self.water(),self.broker.retained)
        self.assertNotIn("water_meter_reader/installation-a/alpha/last_valid",self.broker.retained)
        self.assertEqual(len([t for t in self.broker.retained if t.endswith("/config")]),5)

    def test_discovery_valid_exact_total_and_diagnostics(self):
        import json
        self.settings(meter());result=self.sync()
        self.assertEqual(result.status,"ready")
        self.assertEqual(self.broker.retained[self.water()],"12.345678")
        conf=json.loads(self.broker.retained["homeassistant/sensor/wmr_installation-a_alpha_water/config"])
        self.assertEqual((conf["device_class"],conf["state_class"],conf["unit_of_measurement"]),("water","total_increasing","m³"))
        self.assertEqual(conf["unique_id"],"wmr_installation-a_alpha_water")
        self.assertEqual(conf["device"]["identifiers"],["wmr_installation-a_alpha"])
        self.assertEqual(self.broker.retained["water_meter_reader/installation-a/alpha/last_valid"],T.isoformat())
        self.settings(meter(status="rejected",quality="uncertain",error_count=1))
        self.broker.calls.clear();self.sync()
        self.assertEqual(self.broker.retained[self.water()],"12.345678")
        self.assertNotIn(self.water(),[t for t,_ in self.broker.calls])
        self.assertEqual(self.broker.retained["water_meter_reader/installation-a/alpha/status"],"rejected")

    def test_rename_restart_no_duplicates(self):
        self.settings(meter());self.sync();names=set(self.broker.retained)
        self.restart();self.settings(meter(name="Renamed"));self.sync()
        self.assertEqual(names,set(self.broker.retained))
        import json
        cfg=json.loads(self.broker.retained["homeassistant/sensor/wmr_installation-a_alpha_water/config"])
        self.assertEqual(cfg["device"]["name"],"Renamed")

    def test_offline_latest_only_with_original_capture_time(self):
        self.broker.online=False
        early=T.replace(hour=13)
        self.settings(meter(latest_accepted=AcceptedObservation(2,12350000,early)))
        self.assertEqual(self.sync().status,"offline")
        later=T.replace(hour=14)
        self.settings(meter(latest_accepted=AcceptedObservation(3,12400000,later)))
        self.broker.online=True;self.broker.calls.clear()
        self.sync(refresh=True)
        self.assertEqual([p for t,p in self.broker.calls if t==self.water()],["12.400000"])
        self.assertEqual(self.broker.retained["water_meter_reader/installation-a/alpha/last_valid"],later.isoformat())

    def test_disable_offline_preserves_cleanup_until_restart_ack(self):
        self.settings(meter());self.sync()
        self.broker.online=False;self.settings(meter(),enabled=False)
        self.assertEqual(self.sync().status,"offline")
        self.assertGreater(self.sync().cleanup_pending,0)
        self.restart();self.broker.online=True;self.broker.calls.clear()
        result=self.sync()
        self.assertEqual(result.cleanup_pending,0)
        self.assertEqual(result.status,"disabled")
        self.assertEqual(self.broker.retained,{})
        self.assertTrue(all(p=="" for _,p in self.broker.calls))
        self.broker.calls.clear();self.sync()
        self.assertEqual(self.broker.calls,[])

    def test_exclusion_only_own_topics(self):
        self.settings(meter(),meter("beta"));self.sync()
        self.broker.retained["unrelated/topic"]="preserve"
        self.settings(meter(included=False),meter("beta"));self.sync()
        self.assertNotIn(self.water(),self.broker.retained)
        self.assertIn(self.water("beta"),self.broker.retained)
        self.assertEqual(self.broker.retained["unrelated/topic"],"preserve")

    def test_cleanup_auth_revoked_or_wrong_broker(self):
        self.settings(meter());self.sync()
        self.settings(meter(),enabled=False,cleanup=False)
        self.broker.calls.clear();result=self.sync()
        self.assertGreater(result.cleanup_pending,0)
        self.assertEqual(self.broker.calls,[])
        self.settings(enabled=False,broker="broker-b",cleanup=True)
        self.assertEqual(self.sync().status,"unauthorized")
        self.assertEqual(self.broker.calls,[])
        self.settings(enabled=False,cleanup=True);self.sync()
        self.assertEqual(self.broker.retained,{})

    def test_lost_publish_ack_owned_before_send(self):
        self.settings(meter());self.broker.lose_ack=True
        self.assertEqual(self.sync().status,"delivery_uncertain")
        self.assertTrue(self.broker.retained)
        self.restart();self.settings(enabled=False);self.sync()
        self.assertEqual(self.broker.retained,{})

    def test_lost_tombstone_ack_retry_exact_topic(self):
        self.settings(meter());self.sync()
        self.settings(enabled=False);self.broker.lose_ack=True
        self.assertEqual(self.sync().status,"delivery_uncertain")
        self.restart();self.sync()
        self.assertEqual(self.broker.retained,{})

    def test_reenable_same_ids(self):
        self.settings(meter());self.sync();names=set(self.broker.retained)
        self.settings(enabled=False);self.sync()
        self.settings(meter());self.sync()
        self.assertEqual(names,set(self.broker.retained))

    def test_stale_and_backward_events_blocked_even_after_restart(self):
        self.settings(meter());self.sync()
        newer=AcceptedObservation(4,12360000,T.replace(hour=14))
        self.settings(meter(latest_accepted=newer));self.sync()
        self.restart();self.broker.calls.clear()
        for bad in (AcceptedObservation(1,12345678,T),AcceptedObservation(4,12360001,T.replace(hour=14)),
                    AcceptedObservation(5,1000,T.replace(hour=15)),AcceptedObservation(5,12360001,T)):
            self.settings(meter(latest_accepted=bad));result=self.sync()
            self.assertEqual(result.status,"blocked")
            self.assertEqual(result.blocked_meters,("alpha",))
        self.assertEqual(self.broker.calls,[])
        self.assertEqual(self.broker.retained[self.water()],"12.360000")

    def test_change_during_inflight_stops_old_generation(self):
        self.settings(meter())
        def disable(topic,payload):
            self.broker.after_publish=None
            self.settings(enabled=False)
        self.broker.after_publish=disable
        result=self.sync()
        self.assertEqual(result.status,"superseded")
        self.assertEqual(len(self.broker.calls),1)
        self.assertTrue(self.broker.retained)
        self.sync()
        self.assertEqual(self.broker.retained,{})

    def test_explicit_physical_replacement_publishes_raw(self):
        self.settings(meter(latest_accepted=AcceptedObservation(1,999990000,T)));self.sync()
        self.settings(meter(latest_accepted=AcceptedObservation(2,3000,T.replace(hour=13),T.replace(hour=12,minute=30))));self.sync()
        self.assertEqual(self.broker.retained[self.water()],"0.003000")

    def test_upgrade_legacy_fence_never_republishes_previous_version_value(self):
        # Legacy value is an incomparable cumulative magnitude, not a
        # physical floor. Same sequence is never sent with a new payload.
        with self.journal.db:
            self.journal.db.execute("INSERT INTO mqtt_event_floor VALUES(?,?,?,?,?)",
                ("installation-a","alpha",2,100000003000,T.isoformat()))
        self.broker.retained[self.water()]="100000.003000"
        self.settings(meter(latest_accepted=AcceptedObservation(2,3000,T)))
        self.assertEqual(self.sync(refresh=True).status,"blocked")
        self.assertEqual(self.broker.calls,[])
        self.settings(meter(latest_accepted=AcceptedObservation(3,4000,T.replace(hour=13))))
        self.assertEqual(self.sync(refresh=True).status,"ready")
        self.assertEqual(self.broker.retained[self.water()],"0.004000")
        self.restart();self.broker.calls.clear()
        self.settings(meter(latest_accepted=AcceptedObservation(2,3000,T)))
        self.assertEqual(self.sync(refresh=True).status,"blocked")
        self.assertEqual(self.broker.calls,[])

    def test_reset_cannot_be_reused_to_authorize_later_backward_value(self):
        self.settings(meter());self.sync()
        reset=T.replace(minute=30)
        self.settings(meter(latest_accepted=AcceptedObservation(2,1000,T.replace(hour=13),reset)))
        self.assertEqual(self.sync().status,"ready")
        self.restart();self.broker.calls.clear()
        self.settings(meter(latest_accepted=AcceptedObservation(3,0,T.replace(hour=14),reset)))
        self.assertEqual(self.sync(refresh=True).status,"blocked")
        self.assertEqual(self.broker.calls,[])
        self.assertEqual(self.broker.retained[self.water()],"0.001000")

    def test_broker_migration_not_cleanup_on_wrong_endpoint(self):
        self.settings(meter());self.sync()
        old=self.broker
        self.broker=FakeBroker("broker-b")
        self.settings(meter(),broker="broker-b")
        result=self.sync()
        self.assertGreater(result.cleanup_pending,0)
        self.assertIn(self.water(),old.retained)
        self.assertIn(self.water(),self.broker.retained)
        self.broker=old;self.settings(enabled=False,broker="broker-a")
        self.sync()
        self.assertEqual(old.retained,{})

    def test_invalid_diagnostic_and_numeric_never_publish(self):
        for bad in (meter(status="secret password"),meter(latest_accepted=AcceptedObservation(1,-1,T)),
                    meter(latest_accepted=AcceptedObservation(1,True,T)),meter(latest_accepted=AcceptedObservation(1,1,T.replace(tzinfo=None)))):
            self.settings(bad)
            with self.assertRaises(ValueError):self.sync()
        self.assertFalse(self.broker.calls)

    def test_latest_value_republish_only_explicit_refresh(self):
        self.settings(meter());self.sync();self.broker.calls.clear()
        self.sync()
        self.assertEqual(self.broker.calls,[])
        self.sync(refresh=True)
        self.assertEqual([p for t,p in self.broker.calls if t==self.water()],["12.345678"])

    def test_missing_accepted_event_after_known_valid_never_clears_total(self):
        self.settings(meter());self.sync()
        self.restart()
        self.settings(meter(latest_accepted=None,status="waiting",quality="unknown"))
        self.broker.calls.clear()
        result=self.sync()
        self.assertEqual(result.status,"blocked")
        self.assertIn(self.water(),self.broker.retained)
        self.assertEqual(self.broker.retained[self.water()],"12.345678")
        self.assertEqual(self.broker.calls,[])

    def test_lost_water_ack_never_replay_older_event(self):
        self.settings(meter());self.sync()
        newer=AcceptedObservation(2,12350000,T.replace(hour=13))
        self.settings(meter(latest_accepted=newer))
        def lose_water_ack(topic,payload):
            if topic==self.water():
                self.broker.lose_ack=True
        self.broker.after_publish=lose_water_ack
        self.assertEqual(self.sync().status,"delivery_uncertain")
        self.broker.after_publish=None
        self.restart();self.broker.calls.clear()
        self.settings(meter())
        self.assertEqual(self.sync(refresh=True).status,"blocked")
        self.assertEqual(self.broker.retained[self.water()],"12.350000")
        self.assertEqual(self.broker.calls,[])
        latest=AcceptedObservation(3,12370000,T.replace(hour=15))
        self.settings(meter(latest_accepted=latest))
        self.sync(refresh=True)
        self.assertEqual([p for t,p in self.broker.calls if t==self.water()],["12.370000"])

    def test_reject_does_not_inhibit_other_meter(self):
        self.settings(meter(),meter("beta"));self.sync()
        self.settings(meter(latest_accepted=AcceptedObservation(1,1,T)),
                      meter("beta",latest_accepted=AcceptedObservation(2,12400000,T.replace(hour=13))))
        self.broker.calls.clear()
        result=self.sync()
        self.assertEqual(result.status,"blocked")
        self.assertEqual(result.blocked_meters,("alpha",))
        self.assertEqual(self.broker.retained[self.water("beta")],"12.400000")
        self.assertEqual(self.broker.retained[self.water()],"12.345678")
