"""Registry capacity counts runnable meters, not total stored records."""
import unittest
from reader.scheduler_runtime import AcquisitionRuntime
from reader.scheduler import SchedulerLimits

class StoreFixture:
    def __init__(self,total,enabled):self.total=total;self.enabled=set(enabled)
    def meters(self):return [{"id":f"meter-{i:04}"} for i in range(self.total)]
    def get_configuration(self,id):
        i=int(id.split('-')[-1]);enabled=i in self.enabled
        return {"id":id,"revision":1,"calibration_status":"confirmed" if enabled else "unconfigured",
                "confirmed_geometry_revision":1 if enabled else None,"geometry_revision":1,"reference":{"digest":"a"*64} if enabled else None,
                "source_id":"source" if enabled else None,"source_revision":0 if enabled else None,
                "operation":{"enabled":enabled,"interval_seconds":300,"frames_per_attempt":3,"retry_count":2,
                             "baseline_confirmed":enabled,"max_rate_m3_per_hour":"1" if enabled else None}}
    def overview(self,id):return {"resume_required":False}

class RegistryCapacityTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_total_over_limit_does_not_block_enabled_meter(self):
        fixture=StoreFixture(1000,[999]);runtime=AcquisitionRuntime(fixture,fixture,capture=None,recognize=None)
        try:
            await runtime.refresh()
            self.assertEqual(set(runtime.scheduler.status()),{"meter-0999"})
        finally:await runtime.scheduler.close()
    async def test_exact_capacity_and_legacy_overcapacity_are_deterministic(self):
        fixture=StoreFixture(1000,range(256));runtime=AcquisitionRuntime(fixture,fixture,capture=None,recognize=None,limits=SchedulerLimits(max_meters=1024))
        try:
            await runtime.refresh();self.assertEqual(len(runtime.scheduler.status()),256)
            fixture.enabled.add(256);await runtime.refresh()
            self.assertEqual(set(runtime.scheduler.status()),{f"meter-{i:04}" for i in range(256)})
            fixture.enabled.remove(0);await runtime.refresh()
            self.assertEqual(set(runtime.scheduler.status()),{f"meter-{i:04}" for i in range(1,257)})
        finally:await runtime.scheduler.close()
