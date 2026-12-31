"""Synthetic camera + actual asynchronous scheduler, consensus and SQLite seam."""
import asyncio
import io
from pathlib import Path
import tempfile
import time
import unittest
from PIL import Image, ImageDraw

from reader.consensus import RegionEvidence
from reader.images import verify_jpeg
from reader.reading_store import ReadingStore
from reader.scheduler_runtime import AcquisitionRuntime, ClockSample, FrameEvidence, LocalVision
from reader.store import Store
from test_calibration_api import DIGITS, DIALS, OPERATION, BASE_ORIENTATION, reference

METER="12345678-1000-4000-8000-000000000001"
SOURCE="12345678-1000-4000-8000-000000000002"
JPEG=verify_jpeg(reference(240,180))

class VirtualUtcClock:
    def __init__(self):
        self.monotonic=100.0
        self.utc0=int(time.time()*1000)+60_000
        self.verified=True
    def now(self): return self.monotonic
    async def sleep(self, seconds): self.advance(seconds); await asyncio.sleep(0)
    def advance(self,seconds): self.monotonic+=seconds
    def sample(self): return ClockSample(self.utc0+round((self.monotonic-100)*1000), self.monotonic, self.verified)

class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic source","http://192.168.10.2/image",None,None)
        self.config=self.store.create_setup(METER,"Synthetic meter",SOURCE,0,JPEG,BASE_ORIENTATION,DIGITS,DIALS,{**OPERATION,"max_rate_m3_per_hour":"360"})
        self.readings=ReadingStore(self.store);self.readings.initialize()
        self.clock=VirtualUtcClock();self.calls=0
        self.reject=False;self.fail=False;self.duplicate=False;self.allowed_sources={SOURCE}
    def runtime(self,limits=None):
        async def capture(source):
            self.assertIn(source["id"],self.allowed_sources);self.calls+=1
            if self.fail: raise RuntimeError("synthetic transport failure; never expose text")
            image=Image.new("RGB",(240,180),"white");ImageDraw.Draw(image).point((3,4),fill=(0,0,0 if self.duplicate else self.calls%255))
            # Different synthetic bytes model distinct independently requested frames.
            ImageDraw.Draw(image).rectangle((20,30,30,40),fill=(0,0,0 if self.duplicate else self.calls*13%255))
            buf=io.BytesIO();image.save(buf,"JPEG",quality=95)
            return verify_jpeg(buf.getvalue())
        def recognize(reference,observation,config):
            self.assertEqual(reference.digest,JPEG.digest)
            # Trusted *synthetic test* observations, not optical claims.
            confidence=990_000
            return FrameEvidence((RegionEvidence("digit-one",2_000_000,confidence,"resolved"),
              RegionEvidence("dial-tenth",400_000,confidence,"unknown" if self.reject else "resolved")),990_000,True)
        return AcquisitionRuntime(self.store,self.readings,capture=capture,recognize=recognize,
            clock=self.clock,sample=self.clock.sample,grid_wall_ns=None,limits=limits)
    def enable(self,meter_id=METER):
        config=self.store.get_configuration(meter_id)
        op={**OPERATION,"max_rate_m3_per_hour":"360","enabled":True}
        return self.store.patch_configuration(meter_id,config["revision"],"operation",{"operation":op,"confirm_baseline":False})

    async def once(self,runtime):
        await runtime.refresh();runtime.scheduler.dispatch_due();await runtime.scheduler.wait_idle()
    async def test_disabled_then_enabled_acceptance_restart_and_no_measurement_on_reject(self):
        runtime=self.runtime();await self.once(runtime);self.assertEqual(self.calls,0);self.assertIsNone(self.readings.last_accepted(METER))
        self.enable();await self.once(runtime)
        event=self.readings.last_accepted(METER);self.assertIsNotNone(event);self.assertEqual(event.total_ml,2_400_000)
        self.assertEqual(self.calls,3);self.assertEqual(len(self.readings.history(METER)),1)
        await runtime.scheduler.close();runtime=self.runtime();self.reject=True;self.clock.advance(300)
        await self.once(runtime);self.assertEqual(self.readings.last_accepted(METER),event)
        self.assertEqual(self.readings.attempts(METER)[0].status,"rejected")
        self.assertEqual(len(self.readings.history(METER)),1)
        await runtime.scheduler.close()

    async def test_persisted_elapsed_attempt_uses_scheduler_monotonic_and_not_utc(self):
        self.enable();runtime=self.runtime();original=runtime.capture_adapter
        async def slower(source):
            self.clock.advance(.25)
            return await original(source)
        runtime.capture_adapter=slower
        await self.once(runtime)
        attempt=self.readings.attempts(METER)[0]
        self.assertEqual(attempt.status,"accepted")
        self.assertEqual(attempt.duration_ms,2790)  # .25 * 3 captures + 1.02 * 2 spacing
        self.assertIsNone(attempt.model_score_ppm) # generic test policy, no V2 raw score
        self.clock.advance(300);self.clock.utc0+=60_000
        self.fail=True
        await self.once(runtime)
        failed=self.readings.attempts(METER)[0]
        self.assertEqual(failed.status,"failed")
        self.assertEqual(failed.duration_ms,250)
        self.assertIsNone(failed.model_score_ppm)
        self.assertEqual(self.readings.history_snapshot(METER)["attempts"][0]["duration_ms"],250)
        await runtime.scheduler.close()


    async def test_stage_timings_aggregate_frames_and_never_changing_duration_on_retry(self):
        self.enable();runtime=self.runtime();original=runtime.capture_adapter
        async def slower(source):
            self.clock.advance(.25)
            return await original(source)
        runtime.capture_adapter=slower
        await self.once(runtime)
        attempt=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(attempt["duration_ms"],2790)
        self.assertEqual(attempt["stage_timings_ms"],{"camera":750,"preparation":0,"unmeasured":2040})
        first=attempt["observation_id"]
        self.clock.advance(300);self.fail=True
        await self.once(runtime)
        failed=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(failed["status"],"failed")
        self.assertEqual(failed["duration_ms"],250)
        self.assertEqual(failed["stage_timings_ms"],{"camera":250,"preparation":0,"unmeasured":0})
        self.assertNotEqual(first,failed["observation_id"])
        self.clock.advance(5)
        await self.once(runtime)
        retry=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(retry["stage_timings_ms"],failed["stage_timings_ms"])
        self.assertNotEqual(retry["observation_id"],failed["observation_id"])
        await runtime.scheduler.close()


    async def test_capture_timeout_retains_partial_stage_and_never_uses_previous_retry(self):
        from reader.scheduler import SchedulerLimits
        self.enable();runtime=self.runtime(limits=SchedulerLimits(capture_timeout_seconds=1))
        elapsed=[.125,.25]
        async def timed_out(source):
            self.clock.advance(elapsed.pop(0))
            await asyncio.Event().wait()
        runtime.capture_adapter=timed_out
        await self.once(runtime)
        first=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(first["reason"],"capture_timeout")
        self.assertEqual(first["stage_timings_ms"],{"camera":125,"preparation":0,"unmeasured":0})
        self.clock.advance(5)
        await self.once(runtime)
        second=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(second["reason"],"capture_timeout")
        self.assertEqual(second["stage_timings_ms"],{"camera":250,"preparation":0,"unmeasured":0})
        self.assertIsNone(self.readings.last_accepted(METER))
        await runtime.scheduler.close()

    async def test_failed_profiling_clock_is_not_a_measurement_failure(self):
        from unittest.mock import patch
        from reader.attempt_timing import AttemptStageTimer
        def unavailable():
            raise ValueError("synthetic sampling failure")
        self.enable();runtime=self.runtime()
        with patch("reader.scheduler_runtime.AttemptStageTimer",side_effect=lambda _:AttemptStageTimer(unavailable)):
            await self.once(runtime)
        event=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(event["status"],"accepted")
        self.assertNotIn("stage_timings_ms",event)
        self.assertEqual(self.readings.last_accepted(METER).total_ml,2_400_000)
        await runtime.scheduler.close()

    async def test_early_timer_wake_does_not_shorten_physical_burst_spacing(self):
        self.enable();runtime=self.runtime();original=self.clock.sleep
        calls=[]
        async def early_once(seconds):
            calls.append(seconds)
            if len(calls)==1:
                self.clock.advance(seconds-.1);await asyncio.sleep(0)
            else:await original(seconds)
        self.clock.sleep=early_once
        await self.once(runtime)
        self.assertEqual(self.readings.last_accepted(METER).total_ml,2_400_000)
        self.assertGreaterEqual(len(calls),3)
        await runtime.scheduler.close()

    async def test_duplicate_jpeg_and_unverified_utc_never_accept_and_recover(self):
        self.enable(); self.duplicate=True; runtime=self.runtime()
        await self.once(runtime)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.attempts(METER)[0].reason,"replayed_capture")
        self.duplicate=False; self.clock.verified=False; self.clock.advance(5)
        await self.once(runtime)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.attempts(METER)[0].reason,"clock_unverified")
        self.clock.verified=True; self.clock.advance(10)
        await self.once(runtime)
        self.assertEqual(self.readings.last_accepted(METER).total_ml,2_400_000)
        self.assertEqual(len(self.readings.history(METER)),1)
        await runtime.scheduler.close()

    async def test_failed_transport_bounded_retry_and_resume_normal_cadence(self):
        self.enable(); self.fail=True; runtime=self.runtime()
        await self.once(runtime)
        self.assertEqual(self.calls,1)
        self.assertEqual(self.readings.attempts(METER)[0].reason,"capture_error")
        self.clock.advance(4); await self.once(runtime); self.assertEqual(self.calls,1)
        self.clock.advance(1); await self.once(runtime); self.assertEqual(self.calls,2)
        self.clock.advance(10); await self.once(runtime); self.assertEqual(self.calls,3)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.fail=False; self.clock.advance(299); await self.once(runtime); self.assertEqual(self.calls,3)
        self.clock.advance(1); await self.once(runtime); self.assertEqual(self.calls,6)
        self.assertEqual(self.readings.last_accepted(METER).total_ml,2_400_000)
        await runtime.scheduler.close()

    async def test_source_revision_changes_midburst_fence_prevents_later_capture_and_acceptance(self):
        self.enable(); runtime=self.runtime(); original=runtime.capture_adapter
        async def change(source):
            value=await original(source)
            if self.calls==1:self.store.update_source(SOURCE,{"name":"Edited synthetic source"})
            return value
        runtime.capture_adapter=change
        await self.once(runtime)
        self.assertEqual(self.calls,1)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.history(METER),[])
        await runtime.scheduler.close()

    async def test_unrelated_meter_accepts_while_first_camera_fails(self):
        other_meter="12345678-1000-4000-8000-000000000003"
        other_source="12345678-1000-4000-8000-000000000004"
        self.store.create_source(other_source,"Other synthetic source","http://192.168.10.3/image",None,None)
        self.store.create_setup(other_meter,"Other synthetic meter",other_source,0,JPEG,BASE_ORIENTATION,DIGITS,DIALS,{**OPERATION,"max_rate_m3_per_hour":"360"})
        self.allowed_sources.add(other_source); self.enable(); self.enable(other_meter); runtime=self.runtime(); original=runtime.capture_adapter
        async def broken_first(source):
            if source["id"]==SOURCE:raise RuntimeError("isolated synthetic camera failure")
            return await original(source)
        runtime.capture_adapter=broken_first
        await self.once(runtime)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.last_accepted(other_meter).total_ml,2_400_000)
        self.assertEqual(self.calls,3)
        await runtime.scheduler.close()

    async def test_actual_local_vision_without_qualified_policy_is_diagnostic_only(self):
        from reader.roller import DigitReading
        class Engine:
            def recognize(self,image):return DigitReading("4",99)
        self.enable();runtime=self.runtime();runtime.recognize=LocalVision(Engine())
        await self.once(runtime)
        self.assertIsNone(self.readings.last_accepted(METER))
        attempts=self.readings.attempts(METER)
        self.assertEqual(attempts[0].status,"rejected")
        self.assertTrue(attempts[0].has_diagnostic)
        pair=self.readings.diagnostic(METER,attempts[0].observation_id)
        self.assertIsNotNone(pair)
        self.assertEqual(verify_jpeg(pair.original.data),pair.original)
        self.assertEqual(verify_jpeg(pair.overlay.data),pair.overlay)
        self.assertNotEqual(pair.original.digest,pair.overlay.digest)
        self.assertEqual(self.store.get_reference(METER),JPEG)
        await runtime.scheduler.close()

    async def test_partial_capture_failure_keeps_bounded_local_diagnostic_pair(self):
        self.enable();runtime=self.runtime();original=runtime.capture_adapter
        async def fail_second(source):
            if self.calls==1:raise RuntimeError("synthetic unavailable second snapshot")
            return await original(source)
        runtime.capture_adapter=fail_second
        await self.once(runtime)
        attempt=self.readings.attempts(METER)[0]
        self.assertEqual((attempt.status,attempt.reason),("failed","capture_error"))
        self.assertTrue(attempt.has_diagnostic)
        self.assertIsNotNone(self.readings.diagnostic(METER,attempt.observation_id))
        self.assertIsNone(self.readings.last_accepted(METER))
        await runtime.scheduler.close()


class LocalVisionTests(unittest.TestCase):
    def test_resolver_cannot_fill_unreadable_digit_even_when_alignment_passes(self):
        from test_alignment import frame,moved,VARIABLE
        from test_vision import jpeg
        from reader.roller import DigitReading
        class Engine:
            def recognize(self,image):return DigitReading("9",99)
        raw=frame();ref=verify_jpeg(jpeg(raw));seen=verify_jpeg(jpeg(moved(raw,dx=5,dy=-3)))
        x,y,w,h=VARIABLE
        config={"reference":{"digest":ref.digest,"width":ref.width,"height":ref.height},"orientation":BASE_ORIENTATION,
                "calibration_status":"confirmed","revision":4,"geometry_revision":2,"confirmed_geometry_revision":2,
                "digits":[{"id":"digit","rect":{"x":x,"y":y,"width":w,"height":h},"exponent":0}],"dials":[]}
        calls=[]
        def invalid_resolver(alignment,digits,dials):
            calls.append(alignment.accepted)
            self.assertIsNone(digits.regions[0].contribution_ml)
            return FrameEvidence((RegionEvidence("digit",9_000_000,999_999,"resolved"),),999_999,True)
        evidence=LocalVision(Engine(),invalid_resolver)(ref,seen,config)
        self.assertEqual(calls,[True]);self.assertFalse(evidence.carry_coherent)
        self.assertIsNone(evidence.alignment_ppm);self.assertIsNone(evidence.regions[0].contribution_ml)
        self.assertEqual(evidence.regions[0].status,"unknown")
