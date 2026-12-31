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

                def workers(host):
                    runtime = AcquisitionRuntime(store, readings, capture=capture, recognize=vision,
                                                 clock=clock, sample=host, grid_wall_ns=None)
                    mqtt = MqttRuntime(settings, qualified=lambda _: model.available and host.ready,
                                       operational_identity=V2_OPERATIONAL_POLICY,
                                       qualification_lease=host.qualification_lease, qualification_sample=host,
                                       timeout=.5, budget=3)
                    return runtime, mqtt

                host = sampler()
                runtime, mqtt = workers(host)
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
                    await worker.scheduler.close()

                try:
                    first = await run([(9,None),(9,None)], 9, provenance=V2_OPERATIONAL_POLICY)
                    # Stable complete readings across a lower wheel's 9->0
                    # with coherent higher carry; not phase-head carry proof.
                    carried = await run([(10,None),(10,None)], 10, provenance=V2_OPERATIONAL_POLICY)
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
                    self.assertEqual(await run([(13,0),(13,7)],12,"rejected"),corroborated)
                    await run([(13,None),(13,None)],13,provenance=V2_OPERATIONAL_POLICY)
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
