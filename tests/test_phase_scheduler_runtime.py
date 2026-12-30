"""Optional phase vision through actual scheduler and SQLite. Synthetic only."""
import asyncio
import unittest
from reader.consensus import Status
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
                    clock=self.clock,sample=self.clock.sample),vision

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
