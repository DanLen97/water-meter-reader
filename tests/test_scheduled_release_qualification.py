"""Scheduled policy qualification with real local HTTP and MQTT, no model weights.

The model session emits scripted tensors: this verifies policy integration,
never optical accuracy or permission to run a production fixture.
"""
import asyncio
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np
from demo_camera.server import DemoConfig, DemoMeter, create_server
from reader.camera import CameraPolicy, fetch_jpeg
from reader.host_clock import HostClockSampler
from reader.model_package import OUTPUT_SHAPES, WindowModelSpec
from reader.mqtt_runtime import MqttRuntime
from reader.mqtt_settings import MqttSettingsStore
from reader.operational_identity import V2_OPERATIONAL_POLICY, V2_ROLLER_POLICY
from reader.reading_store import ReadingStore
from reader.scheduler_runtime import AcquisitionRuntime, WindowOperationalVision
from reader.store import Store
from reader.window_model import WindowDiagnosticModel
from test_mqtt_transport import fixture, POLICY as LOOPBACK_POLICY
from test_scheduler_runtime import VirtualUtcClock, METER, SOURCE
from test_window_model import SyntheticSession, manifest


REGIONS = [{"id": f"roller-{i}", "exponent": 4-i,
            "rect": {"x": round((206+69*i)*1_000_000/960), "y": 362500,
                     "width": 66666, "height": 150000}} for i in range(8)]
OP = {"interval_seconds": 30, "frames_per_attempt": 2, "retry_count": 0,
      "baseline_m3": "0.008", "max_rate_m3_per_hour": "5",
      "ha_included": True, "enabled": True}


class ScriptedWindow(SyntheticSession):
    """Only logits are substituted; actual window assignment and gates execute."""

    def __init__(self):
        super().__init__()
        self.pending = []
        self.active = False

    def begin(self, steps):
        self.pending = list(steps)
        self.active = True

    def run(self, names, inputs):
        self.calls += 1
        value, absent = self.pending.pop(0) if self.active else (8, None)
        outputs = {name: np.full((1, *shape[1:]), -20, dtype=np.float32)
                   for name, shape in OUTPUT_SHAPES.items()}
        outputs["center_offset"].fill(0)
        for i, center in enumerate((5, 17, 29, 41, 54, 66, 78, 90)):
            if i == absent:
                continue
            outputs["presence"][0, center] = 20
            outputs["digit"][0, int(f"{value:08d}"[i]), center] = 20
        return [outputs[name] for name in names]


class ScheduledReleaseQualification(unittest.IsolatedAsyncioTestCase):
    async def test_real_http_exact_policy_writer_mqtt_recovery_and_no_chaining(self):
        # This suite exercises the independent optional storage seam, not cron.
        sampling=patch('reader.learning_store.LearningStore._available_slot',new=staticmethod(lambda cron,zone,watermark,start,**kwargs:max(start,0 if watermark is None else watermark+1)))
        sampling.start();self.addCleanup(sampling.stop)
        with tempfile.TemporaryDirectory() as tmp, fixture() as broker:
            database = Path(tmp)/"synthetic.sqlite3"
            clock = VirtualUtcClock()

            def sampler():
                sample = HostClockSampler(
                    assume_synchronized=True,
                    wall_ns=lambda: clock.sample().utc_ms*1_000_000,
                    monotonic_ns=lambda: round(clock.now()*1_000_000_000))
                sample()
                clock.advance(1)
                sample()
                clock.advance(1)
                self.assertTrue(sample().verified)
                return sample

            # Dynamic images use the demo's actual renderer and HTTP handler.
            # Only the test controls the simulated meter position.
            camera = create_server(DemoConfig(start_m3=Decimal(".008"), rate_m3_per_hour=Decimal(0)),
                                   port=0, clock_ns=lambda: round(clock.now()*1e9))
            thread = threading.Thread(target=camera.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(camera.server_close)
            self.addCleanup(thread.join, 2)
            self.addCleanup(camera.shutdown)
            store = Store(database)
            store.initialize()
            store.create_source(SOURCE, "Synthetic demo", f"http://127.0.0.1:{camera.server_port}/snapshot.jpg", None, None)
            policy = CameraPolicy(allow_loopback_for_tests=True)
            source = store.private_source(SOURCE)
            reference = await fetch_jpeg(source, policy)
            store.create_setup(METER, "Synthetic release", SOURCE, 0, reference,
                               {"quarter_turns": 0, "fine_millidegrees": 0}, REGIONS, [], OP)
            from reader.learning_store import LearningStore
            learning=LearningStore(store);learning.configure(METER,0,True)
            settings = MqttSettingsStore(database, policy=LOOPBACK_POLICY)
            settings.initialize()
            settings.patch(0, {"url": f"mqtt://127.0.0.1:{broker.server_address[1]}", "enabled": True})
            topic = f"water_meter_reader/{settings.private_snapshot().installation_id}/{METER}/water"
            readings = ReadingStore(store, operational_identity=V2_OPERATIONAL_POLICY)
            readings.initialize()

            session = ScriptedWindow()
            blob = b"synthetic test; never a model package"
            model = WindowDiagnosticModel(WindowModelSpec.from_manifest(json.dumps(manifest(blob)).encode()),
                                          blob, session_factory=lambda _: session)
            with self.assertRaises(ValueError):
                WindowOperationalVision(model)
            self.addCleanup(model.close)
            seen = {reference.digest}

            async def capture(config):
                self.assertEqual(config["id"], SOURCE)
                # The renderer and session both follow the current simulated
                # value, but no claim is made that the image caused the logits.
                value, _ = session.pending[0]
                camera.meter = DemoMeter(DemoConfig(start_m3=Decimal(value)/1000, rate_m3_per_hour=Decimal(0)))
                jpeg = await fetch_jpeg(config, policy)
                self.assertNotIn(jpeg.digest, seen)
                seen.add(jpeg.digest)
                return jpeg

            with patch("reader.scheduler_runtime.operational_model_supported",
                       side_effect=lambda candidate: candidate is model and model.available):
                vision = WindowOperationalVision(model)

                def workers(host,threshold_env=None,model_env=None):
                    runtime = AcquisitionRuntime(store, readings, capture=capture, recognize=vision,
                                                 clock=clock, sample=host, grid_wall_ns=None,v3_shadow_threshold_env=threshold_env,v3_shadow_model_env=model_env)
                    mqtt = MqttRuntime(settings, qualified=lambda _: model.available and host.ready,
                                       operational_identity=V2_OPERATIONAL_POLICY,
                                       qualification_lease=host.qualification_lease, qualification_sample=host,
                                       timeout=.5, budget=3)
                    return runtime, mqtt

                host = sampler()
                runtime, mqtt = workers(host,'850000','r3')
                self.assertEqual(broker.connections, 0)
                self.assertIsNone(readings.last_accepted(METER))
                await asyncio.to_thread(mqtt.tick)
                self.assertNotIn(topic, broker.retained)

                async def run(steps, total, status="accepted", reason=None, provenance=None, publish=True):
                    session.begin(steps)
                    clock.advance(31)
                    self.assertTrue(host().verified)
                    await runtime.refresh()
                    self.assertEqual(runtime.scheduler.dispatch_due(), 1)
                    await runtime.scheduler.wait_idle()
                    self.assertEqual(session.pending, [])
                    self.assertTrue(await asyncio.to_thread(runtime._digit_detail_idle.wait, 3))
                    self.assertTrue(await asyncio.to_thread(runtime._learning_idle.wait, 3))
                    attempt = readings.overview(METER)["latest_attempt"]
                    self.assertEqual(attempt["status"], status, attempt)
                    if reason is not None:
                        self.assertEqual(attempt["reason"], reason)
                    event = readings.last_accepted(METER)
                    self.assertIsNotNone(event)
                    self.assertEqual(event.total_ml, total*1000)
                    if provenance is not None:
                        self.assertEqual(event.provenance, provenance.serialized)
                    if publish:
                        result = await asyncio.to_thread(mqtt.tick)
                        self.assertEqual(result.status, "ready", result)
                        self.assertEqual(broker.retained[topic], f"{Decimal(total)/1000:.6f}")
                    return event

                async def close_runtime(worker):
                    worker.stop_digit_evidence()
                    worker.stop_learning()
                    worker.stop_v3_shadow()
                    await worker.scheduler.close()

                try:
                    # V3 receives the very same two aligned images, and is
                    # deliberately blocked while V2 persists and publishes.
                    from reader import v3_shadow_r3 as r3
                    config=store.get_configuration(METER)
                    spec=r3.R3Spec('a'*64,config['reference']['digest'],r3.geometry_fingerprint(config),'b'*64,'c'*64)
                    entered=threading.Event();release=threading.Event();shadow_calls=[]
                    class Shadow:
                        def __init__(self, spec, _, *, threshold_ppm,profile):self.threshold_ppm=threshold_ppm;self.profile=profile
                        def infer(self,pixels,deadline):
                            shadow_calls.append(len(pixels));entered.set()
                            if not release.wait(5):raise TimeoutError()
                            # Wrong optical prediction clearing 85 but not 90;
                            # independent 97 quality check still rejects one wheel.
                            probs=np.full((8,11),.013,np.float32);probs[:,7]=.87
                            probs[5:7,:]=.027;probs[5:7,7]=.73
                            known=np.full(8,.99,np.float32);known[7]=.96
                            return r3.optical_candidates(probs,known,self.threshold_ppm,profile=self.profile)
                        def close(self):release.set()
                    runtime._v3_shadow_digest='a'*64
                    runtime._v3_shadow_profile='target-6-7-70'
                    with patch.object(r3,'load_spec',return_value=spec),patch.object(r3,'load_artifacts',return_value=(b'synthetic',b'synthetic')),patch.object(r3,'R3Worker',Shadow):
                        try:
                            first = await run([(9,None),(9,None)], 9, provenance=V2_OPERATIONAL_POLICY)
                            self.assertTrue(await asyncio.to_thread(entered.wait,3))
                            self.assertIsNone(readings.v3_shadow(METER,first.observation_id))
                            self.assertEqual(len(seen),3) # two captures + original reference
                            # Another V2 burst must still complete during V3 work.
                            carried = await run([(10,None),(10,None)], 10, provenance=V2_OPERATIONAL_POLICY)
                            self.assertEqual(len(seen),5) # no V3 camera calls
                            self.assertIsNone(readings.v3_shadow(METER,carried.observation_id))
                        finally:release.set()
                        self.assertTrue(await asyncio.to_thread(runtime._v3_shadow_idle.wait,5))
                    evidence=readings.v3_shadow(METER,first.observation_id)
                    self.assertIsNotNone(evidence)
                    self.assertEqual(len(evidence['frames']),2)
                    first_examples=[e for e in learning.snapshot(METER)['examples'] if e.get('observation_id')==first.observation_id]
                    self.assertEqual(len(first_examples),2)
                    with store.connect() as db:
                        pinned=db.execute('SELECT shadow_metadata FROM learning_bursts WHERE observation_id=?',(first.observation_id,)).fetchone()
                        self.assertEqual(json.loads(pinned[0]),evidence)
                    self.assertEqual(shadow_calls,[r3.RGB_BYTES,r3.RGB_BYTES])
                    self.assertEqual(evidence['frames'][0]['wheels'][0]['candidate'],7)
                    self.assertEqual(evidence['threshold_ppm'],850000)
                    self.assertEqual(evidence['threshold_profile'],'target-6-7-70')
                    self.assertEqual(evidence['wheel_thresholds_ppm'],[850000]*5+[700000,700000,850000])
                    self.assertEqual(evidence['frames'][0]['wheels'][5]['candidate'],7)
                    self.assertLess(evidence['frames'][0]['wheels'][5]['score_ppm'],850000)
                    self.assertEqual(evidence['schema'],r3.EVIDENCE_SCHEMA)
                    self.assertEqual(evidence['frames'][0]['wheels'][-1]['reason'],'quality_rejected')
                    self.assertEqual(evidence['quality_threshold_ppm'],970000)
                    self.assertLess(evidence['frames'][0]['wheels'][0]['score_ppm'],900000)
                    self.assertEqual(readings.last_accepted(METER),carried)
                    self.assertEqual(broker.retained[topic],'0.010000')
                    runtime.stop_v3_shadow()
                    # Stable complete readings across a lower wheel's 9->0
                    # with coherent higher carry; not phase-head carry proof.
                    self.assertGreater(carried.capture_sequence, first.capture_sequence)
                    rejected = await run([(11,None),(12,None)], 10, "rejected", "burst_reading_disagreement")
                    self.assertEqual(rejected, carried)
                    anchor = await run([(11,None),(11,None)],11,provenance=V2_OPERATIONAL_POLICY)
                    corroborated = await run([(12,0),(12,7)],12,
                                             reason="roller_corroborated_burst",provenance=V2_ROLLER_POLICY)
                    self.assertGreater(corroborated.capture_sequence, anchor.capture_sequence)
                    self.assertEqual(await run([(13,0),(13,7)],12,"rejected"),corroborated)
                    await close_runtime(runtime)
                    # Reconstruct workers from durable storage and a new
                    # monotonic clock readiness session (application restart).
                    readings = ReadingStore(Store(database), operational_identity=V2_OPERATIONAL_POLICY)
                    readings.initialize()
                    host = sampler()
                    runtime, mqtt = workers(host)
                    self.assertEqual(readings.last_accepted(METER),corroborated)
                    runtime._v3_shadow_digest='b'*64
                    with patch('reader.v3_shadow.load_package',side_effect=ValueError('bad identity')) as missing:
                        self.assertEqual(await run([(13,0),(13,7)],12,"rejected"),corroborated)
                        self.assertTrue(await asyncio.to_thread(runtime._v3_shadow_idle.wait,5))
                        self.assertTrue(runtime._v3_shadow_failed)
                        self.assertEqual(missing.call_count,1)
                        await run([(13,None),(13,None)],13,provenance=V2_OPERATIONAL_POLICY)
                        self.assertEqual(missing.call_count,1) # no repeated failing package startup

                    broker.mode = "no_connack"
                    await run([(14,None),(14,None)],14,publish=False)
                    await asyncio.to_thread(mqtt.tick)
                    self.assertEqual(broker.retained[topic],"0.013000")
                    await run([(15,None),(15,None)],15,publish=False)
                    broker.mode = "normal"
                    self.assertEqual((await asyncio.to_thread(mqtt.tick)).status,"ready")
                    self.assertEqual(broker.retained[topic],"0.015000")
                    self.assertEqual([payload for key,payload in broker.messages if key==topic],
                                     ["0.009000","0.010000","0.011000","0.012000","0.012000","0.013000","0.015000"])
                    self.assertEqual([event.total_ml for event in readings.history(METER)],
                                     [15000,14000,13000,12000,11000,10000,9000])
                    discovery = [json.loads(payload) for key,payload in broker.retained.items()
                                 if key.startswith("homeassistant/") and key.endswith("/config")]
                    water = next(item for item in discovery if item.get("device_class")=="water")
                    self.assertEqual(water["state_class"],"total_increasing")
                    self.assertEqual(water["state_topic"],topic)
                    self.assertEqual(len(seen),21)
                    self.assertEqual(broker.errors,[])
                finally:
                    await close_runtime(runtime)
