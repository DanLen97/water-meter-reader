"""Optional phase vision through actual scheduler and SQLite. Synthetic only."""
import asyncio
import io
import threading
from contextlib import contextmanager
import unittest
from reader.consensus import Status
from reader.images import verify_jpeg
from reader.scheduler_runtime import AcquisitionRuntime, ClockSample
import test_phase_runtime as fixture

class Clock:
    def __init__(self,prior):self.value=100.0;self.start=prior+1000
    def now(self):return self.value
    async def sleep(self,seconds):self.value+=seconds;await asyncio.sleep(0)
    def sample(self):return ClockSample(self.start+round((self.value-100)*1000),self.value,True)

class PhaseSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture=fixture.PhaseRuntimeTests("test_real_optical_context_and_dial_to_consensus_and_durable_reading")
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.store=self.fixture.store;self.readings=self.fixture.readings
        self.clock=Clock(self.fixture.fence.snapshot.confirmed.observed_at_ms)
        self.calls=0

    def runtime(self,qualified=True):
        vision=self.fixture.vision(qualified)
        images=(self.fixture.reference,fixture.jpeg(fixture.image_for((15,240,15),0)),fixture.jpeg(fixture.image_for((15,15,240),1)))
        async def capture(source):
            self.assertEqual(source["id"],fixture.SOURCE)
            img=images[self.calls];self.calls+=1;return img
        return AcquisitionRuntime(self.store,self.readings,capture=capture,recognize=vision,
                    clock=self.clock,sample=self.clock.sample,grid_wall_ns=None),vision

    async def once(self,runtime):
        try:
            await runtime.refresh();runtime.scheduler.dispatch_due();await runtime.scheduler.wait_idle()
        finally:await runtime.scheduler.close()

    async def test_explicit_qualified_phase_burst_uses_actual_alignment_and_persists_consensus(self):
        runtime,_=self.runtime()
        await self.once(runtime)
        event=self.readings.last_accepted(fixture.METER)
        self.assertIsNotNone(event);self.assertEqual(event.total_ml,1_100_000)
        self.assertEqual(self.calls,3);self.assertEqual(len(self.fixture.engine.calls),3)
        self.assertEqual(self.store.get_configuration(fixture.METER)["operation"]["baseline_m3"],"0.8")
        self.assertEqual(self.readings.attempts(fixture.METER)[0].status,"accepted")

    async def test_unqualified_phase_retains_only_rejected_diagnostic(self):
        runtime,_=self.runtime(False)
        await self.once(runtime)
        self.assertIsNone(self.readings.last_accepted(fixture.METER));self.assertEqual(self.calls,3)
        attempt=self.readings.attempts(fixture.METER)[0]
        self.assertEqual(attempt.status,"rejected");self.assertTrue(attempt.has_diagnostic)
        self.assertIsNotNone(self.readings.diagnostic(fixture.METER,attempt.observation_id))

    async def lost_qualification_before_record(self,aba):
        runtime,vision=self.runtime();qualification=vision.qualification
        original=self.readings.record;seen=[]
        def revoke(fence,decision,**kwargs):
            if decision is not None and decision.status==Status.ACCEPTED:
                seen.append(decision.accepted.total_ml)
                # After the complete phase decision, at the exact durable seam.
                vision.qualification=None
                if aba:vision.qualification=qualification
                self.assertFalse(kwargs["lease_check"]())
            return original(fence,decision,**kwargs)
        self.readings.record=revoke
        await self.once(runtime)
        self.assertEqual(seen,[1_100_000]);self.assertEqual(self.calls,3)
        self.assertIsNone(self.readings.last_accepted(fixture.METER))
        self.assertEqual(self.readings.history(fixture.METER),[])
        self.assertEqual(self.readings.attempts(fixture.METER),[])

    async def test_revocation_after_complete_decision_before_sqlite_blocks_acceptance(self):
        await self.lost_qualification_before_record(False)

    async def test_aba_restore_of_qualification_before_sqlite_does_not_restore_old_lease(self):
        await self.lost_qualification_before_record(True)

    async def test_provisional_long_gap_qualification_revoked_before_durable_record(self):
        previous=self.fixture.config
        config=self.store.patch_configuration(fixture.METER,previous["revision"],"operation",
                    {"operation":{**fixture.OP,"baseline_m3":"0"},"confirm_baseline":True})
        self.fixture.config=config
        self.fixture.fence=self.readings.prepare(fixture.METER,config["revision"],3)
        prior=self.fixture.fence.snapshot.confirmed.observed_at_ms
        self.clock=Clock(prior+25*60*60*1000)
        runtime,vision=self.runtime();qualification=vision.qualification
        original=self.readings.record;seen=[]
        def revoke(fence,decision,**kwargs):
            if decision is not None and decision.status==Status.CORROBORATION_REQUIRED:
                seen.append(decision.provisional is not None)
                vision.qualification=None;vision.qualification=qualification
                self.assertFalse(kwargs["lease_check"]())
            return original(fence,decision,**kwargs)
        self.readings.record=revoke
        await self.once(runtime)
        self.assertEqual(seen,[True])
        self.assertIsNone(self.readings.last_accepted(fixture.METER))
        self.assertEqual(self.readings.attempts(fixture.METER),[])

    async def test_runtime_adapter_aba_before_sqlite_blocks_old_qualified_decision(self):
        runtime,vision=self.runtime();original=self.readings.record;seen=[]
        def replace_adapter(fence,decision,**kwargs):
            if decision is not None and decision.status==Status.ACCEPTED:
                seen.append(decision.accepted.total_ml)
                runtime.recognize=object();runtime.recognize=vision
                seen.append(kwargs["lease_check"]())
            return original(fence,decision,**kwargs)
        self.readings.record=replace_adapter
        await self.once(runtime)
        self.assertEqual(seen,[1_100_000,False]);self.assertIsNone(self.readings.last_accepted(fixture.METER))

    def long_gap(self):
        previous=self.fixture.config
        config=self.store.patch_configuration(fixture.METER,previous["revision"],"operation",
                    {"operation":{**fixture.OP,"baseline_m3":"0"},"confirm_baseline":True})
        self.fixture.config=config;self.fixture.fence=self.readings.prepare(fixture.METER,config["revision"],3)
        self.clock=Clock(self.fixture.fence.snapshot.confirmed.observed_at_ms+25*60*60*1000)
        runtime,vision=self.runtime()
        first=(self.fixture.reference,fixture.jpeg(fixture.image_for((15,240,15),0)),fixture.jpeg(fixture.image_for((15,15,240),1)))
        fresh=[]
        for quality in (91,93,95):
            out=io.BytesIO();fixture.image_for((15,15,240),1).save(out,"JPEG",quality=quality)
            fresh.append(verify_jpeg(out.getvalue()))
        return runtime,vision,first,tuple(fresh)

    async def two_bursts(self,mode):
        runtime,vision,first,fresh=self.long_gap()
        images=first+((first[-1],fresh[0],fresh[1]) if mode=="replay" else fresh)
        async def capture(source):
            image=images[self.calls];self.calls+=1;return image
        runtime.capture_adapter=capture
        try:
            await runtime.refresh();runtime.scheduler.dispatch_due();await runtime.scheduler.wait_idle()
            self.assertEqual(self.readings.attempts(fixture.METER)[0].status,"provisional")
            if mode=="qualification-aba":
                original=vision.qualification;vision.qualification=None;vision.qualification=original
            if mode=="adapter-aba":runtime.recognize=object();runtime.recognize=vision
            self.clock.value+=300
            runtime.scheduler.dispatch_due();await runtime.scheduler.wait_idle()
            self.assertEqual(self.calls,6)
            return self.readings.attempts(fixture.METER)[0]
        finally:await runtime.scheduler.close()

    async def test_same_qualification_fresh_images_can_corroborate_long_gap(self):
        attempt=await self.two_bursts("fresh")
        self.assertEqual(attempt.status,"accepted")
        self.assertEqual(self.readings.last_accepted(fixture.METER).total_ml,1_100_000)

    async def test_qualification_aba_cannot_reuse_prior_provisional(self):
        attempt=await self.two_bursts("qualification-aba")
        self.assertEqual(attempt.status,"provisional")
        self.assertIsNone(self.readings.last_accepted(fixture.METER))

    async def test_runtime_adapter_aba_cannot_reuse_prior_provisional(self):
        attempt=await self.two_bursts("adapter-aba")
        self.assertEqual(attempt.status,"provisional")
        self.assertIsNone(self.readings.last_accepted(fixture.METER))

    async def test_repeated_jpeg_digest_with_new_capture_id_cannot_corroborate(self):
        attempt=await self.two_bursts("replay")
        self.assertEqual((attempt.status,attempt.reason),("rejected","replayed_capture"))
        self.assertIsNone(self.readings.last_accepted(fixture.METER))
    async def commit_gate(self,invalidate_scheduler):
        runtime,vision=self.runtime();loop=asyncio.get_running_loop()
        at_commit=threading.Event();attempted=threading.Event();finished=threading.Event();during=[]
        original_record=self.readings.record;original_connect=self.store.connect
        def invalidate():
            attempted.set()
            if invalidate_scheduler:runtime.scheduler.configure(())
            else:runtime.recognize=object();runtime.recognize=vision
            finished.set()
        def revoker():
            if at_commit.wait(5):
                if invalidate_scheduler:loop.call_soon_threadsafe(invalidate)
                else:invalidate()
        worker=threading.Thread(target=revoker,daemon=True);worker.start()
        @contextmanager
        def traced_connect():
            with original_connect() as db:
                def trace(sql):
                    if sql.strip().upper()=="COMMIT":
                        at_commit.set()
                        during.append((attempted.wait(2),finished.wait(.1)))
                db.set_trace_callback(trace)
                yield db
        def record(fence,decision,**kwargs):
            self.store.connect=traced_connect
            try:return original_record(fence,decision,**kwargs)
            finally:self.store.connect=original_connect
        self.readings.record=record
        await self.once(runtime)
        await asyncio.to_thread(worker.join,5)
        self.assertEqual(during,[(True,False)])
        self.assertTrue(finished.is_set())
        # Invalidation linearizes AFTER the real SQLite commit, not between
        # the final lease check and commit. Earlier revoke tests block writes.
        self.assertEqual(self.readings.last_accepted(fixture.METER).total_ml,1_100_000)

    async def test_actual_sqlite_commit_serializes_runtime_adapter_replacement(self):
        await self.commit_gate(False)

    async def test_actual_sqlite_commit_serializes_scheduler_generation_invalidation(self):
        await self.commit_gate(True)