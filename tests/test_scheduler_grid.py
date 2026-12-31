"""Synthetic wall/monotonic grid tests; no camera, DB, or host clock changes."""
import asyncio
import unittest
from datetime import datetime, timezone, timedelta

from reader.scheduler import CapturedFrame, Evaluation, PreparedAttempt, ScheduleStatus, Scheduler, SchedulerLimits
from test_scheduler import ManualClock, plan

NS = 1_000_000_000


class GridClock(ManualClock):
    def __init__(self, wall_seconds=13*3600+185):
        super().__init__()
        self.wall_seconds = wall_seconds
        self.valid = True

    def wall_ns(self):
        return round((self.wall_seconds+self.time)*NS) if self.valid else None


class GridTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock=GridClock()
        self.outcomes=[]
        self.schedulers=[]

    async def asyncTearDown(self):
        for scheduler in self.schedulers:
            self.assertTrue(await scheduler.close())

    def scheduler(self, *, capture=None, evaluate=None, concurrency=2):
        async def default_capture(context,index):
            return CapturedFrame(b"frame",5)
        async def prepare(context):
            return PreparedAttempt(context.plan.generation,"synthetic snapshot")
        async def default_evaluate(context,frames,provisional):
            return Evaluation("accepted","accepted",decision="synthetic reading")
        async def record(outcome,lease):
            self.assertTrue(lease());self.outcomes.append(outcome);return True
        scheduler=Scheduler(prepare=prepare,capture=capture or default_capture,evaluate=evaluate or default_evaluate,
                            record=record,clock=self.clock,grid_wall_ns=self.clock.wall_ns,
                            limits=SchedulerLimits(max_concurrency=concurrency))
        self.schedulers.append(scheduler);return scheduler

    def next_grid(self,interval):
        wall=(self.clock.wall_seconds+self.clock.now())
        return self.clock.now()+((int(wall)//interval+1)*interval-wall)

    async def dispatch(self,scheduler,count):
        self.assertEqual(scheduler.dispatch_due(),count)
        await scheduler.wait_idle()

    async def test_initial_grid_five_fifteen_hour_and_arbitrary_intervals(self):
        scheduler=self.scheduler()
        intervals=(300,900,3600,420,37)
        scheduler.configure([plan(str(i),interval_seconds=i) for i in intervals])
        self.assertEqual(scheduler.dispatch_due(),0)
        self.assertEqual({i:scheduler.status()[str(i)].due_at for i in intervals},
                         {i:self.next_grid(i) for i in intervals})
        # Exactly-on-boundary enable deliberately chooses the NEXT grid point.
        self.clock.wall_seconds=13*3600
        scheduler.configure([plan("new",interval_seconds=300)])
        self.assertEqual(scheduler.status()["new"].due_at,300)

    async def test_completion_and_near_boundary_manual_do_not_move_normal_grid(self):
        async def capture(context,index):
            if index==0:self.clock.advance(8)
            return CapturedFrame(b"frame",5)
        scheduler=self.scheduler(capture=capture)
        scheduler.configure([plan("a",interval_seconds=300)])
        self.clock.advance(115)
        await self.dispatch(scheduler,1)
        self.assertEqual(self.clock.now(),123)
        self.assertEqual(scheduler.status()["a"].due_at,415)
        runner=asyncio.create_task(scheduler.run())
        try:
            await asyncio.sleep(0)
            self.clock.advance(287)  # 5 seconds before the 13:10 boundary
            self.assertTrue(scheduler.request_now("a",1))
            self.assertFalse(scheduler.request_now("a",1))
            async with asyncio.timeout(2):
                while len(self.outcomes)<2:await asyncio.sleep(0)
                await scheduler.wait_idle()
            self.assertEqual(self.clock.now(),418)
            self.assertEqual(scheduler.status()["a"].due_at,715)
            snapshot=scheduler.schedule_status("a",1)
            self.assertEqual((snapshot.state,snapshot.next_attempt_in_ms),("scheduled",297000))
            self.assertEqual(snapshot.display(self.clock.wall_ns()//1_000_000)["next_attempt_at_ms"],13*3600000+15*60000)
        finally:
            await scheduler.close();await runner

    async def test_retry_and_corroboration_remain_relative_then_return_to_grid(self):
        evidence=object();seen=[]
        decisions=iter([Evaluation("rejected","blur",retryable=True),Evaluation("provisional","needs_corroboration",provisional=evidence),
                        Evaluation("accepted","accepted",decision="reading")])
        async def evaluate(context,frames,provisional):
            seen.append((context.retry_index,provisional));return next(decisions)
        scheduler=self.scheduler(evaluate=evaluate)
        scheduler.configure([plan("a",interval_seconds=30,retry_count=1)])
        self.clock.advance(25)
        await self.dispatch(scheduler,1)
        self.assertEqual(scheduler.status()["a"].due_at,30)
        self.clock.advance(5);await self.dispatch(scheduler,1)
        self.assertEqual(scheduler.status()["a"].due_at,60)
        self.clock.advance(30);await self.dispatch(scheduler,1)
        self.assertEqual(seen,[(0,None),(1,None),(0,evidence)])
        self.assertEqual(scheduler.status()["a"].due_at,85)

    async def test_manual_finishing_before_boundary_preserves_pending_grid_slot(self):
        async def capture(context,index):
            if index==0:self.clock.advance(2)
            return CapturedFrame(b"frame",5)
        scheduler=self.scheduler(capture=capture)
        scheduler.configure([plan("a",interval_seconds=300)])
        runner=asyncio.create_task(scheduler.run())
        try:
            await asyncio.sleep(0);self.clock.advance(110)
            self.assertTrue(scheduler.request_now("a",1))
            async with asyncio.timeout(2):
                while len(self.outcomes)<1:await asyncio.sleep(0)
                await scheduler.wait_idle()
            self.assertEqual(scheduler.status()["a"].due_at,115)
            self.clock.advance(3)
            async with asyncio.timeout(2):
                while len(self.outcomes)<2:await asyncio.sleep(0)
                await scheduler.wait_idle()
            self.assertEqual(scheduler.status()["a"].due_at,415)
        finally:await scheduler.close();await runner

    async def test_retry_collision_and_wall_jump_do_not_shift_monotonic_retry(self):
        decisions=iter([Evaluation("rejected","blur",retryable=True),Evaluation("accepted","accepted",decision="reading")])
        async def evaluate(context,frames,provisional):return next(decisions)
        scheduler=self.scheduler(evaluate=evaluate)
        scheduler.configure([plan("a",interval_seconds=30,retry_count=1,retry_delay_seconds=30)])
        self.clock.advance(25);await self.dispatch(scheduler,1)
        self.assertEqual(scheduler.status()["a"].due_at,55) # coincides with next normal grid
        self.clock.wall_seconds+=63 # discontinuity must leave retry deadline intact
        await self.dispatch(scheduler,0)
        self.assertEqual(scheduler.status()["a"].due_at,55)
        self.clock.advance(30);await self.dispatch(scheduler,1)
        self.assertEqual([o.context.retry_index for o in self.outcomes],[0,1])
        self.assertEqual(scheduler.status()["a"].due_at,self.next_grid(30))

    async def test_forward_jump_skips_and_backward_jump_cannot_repeat_consumed_boundary(self):
        scheduler=self.scheduler();scheduler.configure([plan("a",interval_seconds=300)])
        self.clock.advance(115);await self.dispatch(scheduler,1)
        consumed=self.clock.wall_ns()
        self.clock.wall_seconds-=120
        await self.dispatch(scheduler,0)
        self.assertEqual(scheduler.status()["a"].due_at,535)  # 13:10, not repeated 13:05
        # Removing a paused meter and restoring it under a new generation
        # cannot erase the bounded process high-water.
        scheduler.configure([]);scheduler.configure([plan("a",interval_seconds=300,generation=2)])
        self.assertEqual(scheduler.status()["a"].due_at,535)
        self.clock.advance(120);await self.dispatch(scheduler,0)
        self.assertEqual(self.clock.wall_ns(),consumed)
        self.clock.wall_seconds+=1000
        await self.dispatch(scheduler,0)
        due=self.next_grid(300)
        self.assertEqual(scheduler.status()["a"].due_at,due)
        self.clock.advance(due-self.clock.now());await self.dispatch(scheduler,1)
        self.assertEqual(len(self.outcomes),2)

    async def test_overshoot_and_busy_skip_no_replay_and_capacity_fairness(self):
        scheduler=self.scheduler(concurrency=2)
        scheduler.configure([plan(i,interval_seconds=30) for i in "abc"])
        self.clock.advance(27)  # initial 25-second slot missed by 2s
        await self.dispatch(scheduler,0)
        self.assertTrue(all(x.due_at==55 for x in scheduler.status().values()))
        self.clock.advance(28);await self.dispatch(scheduler,2)
        first={o.context.plan.meter_id for o in self.outcomes}
        self.assertEqual(first,{"a","b"})
        self.assertEqual(scheduler.status()["c"].due_at,85)
        self.clock.advance(30);await self.dispatch(scheduler,2)
        self.assertIn("c",{o.context.plan.meter_id for o in self.outcomes[2:]})
        self.assertEqual(len(self.outcomes),4)

    async def test_full_capacity_expires_other_periodic_slots_while_capture_is_running(self):
        entered=asyncio.Event();release=asyncio.Event()
        async def capture(context,index):
            if context.plan.meter_id=="a" and index==0:
                entered.set();await release.wait()
            return CapturedFrame(b"frame",5)
        scheduler=self.scheduler(capture=capture,concurrency=1)
        scheduler.configure([plan("a",interval_seconds=30),plan("b",interval_seconds=30)])
        self.clock.advance(25)
        self.assertEqual(scheduler.dispatch_due(),1);await entered.wait()
        self.assertEqual(scheduler.next_due_at(),55)
        self.clock.advance(30)
        self.assertEqual(scheduler.dispatch_due(),0)
        self.assertEqual(scheduler.status()["b"].due_at,85)
        release.set();await scheduler.wait_idle()
        self.assertEqual(scheduler.status()["a"].due_at,85)
        self.assertEqual(scheduler.dispatch_due(),0)
        self.clock.advance(30);await self.dispatch(scheduler,1)
        self.assertEqual([o.context.plan.meter_id for o in self.outcomes],["a","b"])

    async def test_subsecond_lateness_allows_dispatch_but_over_one_second_skips(self):
        scheduler=self.scheduler();scheduler.configure([plan("a",interval_seconds=30)])
        self.clock.advance(25.9);await self.dispatch(scheduler,1)
        self.assertAlmostEqual(scheduler.status()["a"].due_at,55)
        self.clock.advance(30.2);await self.dispatch(scheduler,0)
        self.assertAlmostEqual(scheduler.status()["a"].due_at,85)

    async def test_shared_regular_boundary_is_independent_of_projection_sampling_jitter(self):
        scheduler=self.scheduler(concurrency=2)
        scheduler.configure([plan("a",interval_seconds=30)])
        self.clock.advance(1);self.clock.wall_seconds+=.1 # small slew, not discontinuity
        scheduler.configure([plan("a",interval_seconds=30),plan("b",interval_seconds=30)])
        self.assertAlmostEqual(scheduler.status()["a"].due_at,25)
        self.assertAlmostEqual(scheduler.status()["b"].due_at,24.9)
        self.clock.advance(23.9)
        await self.dispatch(scheduler,2)
        self.assertEqual({o.context.plan.meter_id for o in self.outcomes},{"a","b"})

    async def test_running_meter_crosses_boundaries_pause_interval_change_and_restart(self):
        async def capture(context,index):
            if index==0:self.clock.advance(75)
            return CapturedFrame(b"frame",5)
        scheduler=self.scheduler(capture=capture)
        scheduler.configure([plan("a",interval_seconds=30)])
        self.clock.advance(25);await self.dispatch(scheduler,1)
        self.assertEqual(self.clock.now(),100)
        self.assertEqual(scheduler.status()["a"].due_at,115)
        scheduler.configure([plan("a",interval_seconds=30,enabled=False)])
        self.assertIsNone(scheduler.status()["a"].due_at)
        self.clock.advance(30);await self.dispatch(scheduler,0)
        scheduler.configure([plan("a",interval_seconds=60,generation=2)])
        due=self.next_grid(60)
        self.assertEqual(scheduler.status()["a"].due_at,due)
        await self.dispatch(scheduler,0)
        await scheduler.close()
        self.clock.advance(1000)
        restarted=self.scheduler();restarted.configure([plan("a",interval_seconds=60,generation=2)])
        self.assertEqual(restarted.status()["a"].due_at,self.next_grid(60))
        await self.dispatch(restarted,0)

    async def test_stalled_wall_one_nanosecond_before_boundary_has_bounded_positive_wake(self):
        target=13*3600*NS+300*NS;wall=[target-1]
        self.clock.wall_ns=lambda:wall[0]
        scheduler=self.scheduler();scheduler.configure([plan("a",interval_seconds=300)])
        self.assertEqual(scheduler.status()["a"].due_at,.001)
        runner=asyncio.create_task(scheduler.run())
        try:
            async with asyncio.timeout(2):
                while not self.clock.sleepers:await asyncio.sleep(0)
            self.clock.advance(.001)
            async with asyncio.timeout(2):
                while len(self.clock.sleeps)<2:await asyncio.sleep(0)
            self.assertTrue(all(delay>=.001 for delay in self.clock.sleeps))
            self.assertEqual(self.outcomes,[])
            wall[0]=target;self.clock.advance(.001)
            async with asyncio.timeout(2):
                while len(self.outcomes)<1:await asyncio.sleep(0)
                await scheduler.wait_idle()
            self.assertEqual(len(self.outcomes),1)
        finally:await scheduler.close();await runner

    async def test_display_rejects_projection_outside_existing_dashboard_epoch_range(self):
        status=ScheduleStatus("retry_wait",1)
        self.assertIsNone(status.display(253402300800000)["next_attempt_at_ms"])
        self.assertIsNone(status.display(253402300799999)["next_attempt_at_ms"])
        self.assertEqual(status.display(253402300799998)["next_attempt_at_ms"],253402300799999)
        self.clock.wall_ns=lambda:253402300800000*1_000_000
        scheduler=self.scheduler()
        scheduler.configure([plan("a",interval_seconds=300)])
        self.assertIsNone(scheduler.status()["a"].due_at)
        await self.dispatch(scheduler,0)

    async def test_invalid_wall_unavailable_then_bounded_recovery_and_read_only_status(self):
        scheduler=self.scheduler();self.clock.valid=False
        scheduler.configure([plan("a",interval_seconds=300)])
        self.assertIsNone(scheduler.status()["a"].due_at)
        runner=asyncio.create_task(scheduler.run())
        try:
            async with asyncio.timeout(2):
                while not self.clock.sleepers:await asyncio.sleep(0)
            self.assertEqual(scheduler.schedule_status("a",1).state,"unavailable")
            self.assertGreater(self.clock.sleeps[-1],0);self.assertLessEqual(self.clock.sleeps[-1],5)
            self.clock.valid=True
            before=scheduler.status()["a"].due_at
            self.assertEqual(scheduler.schedule_status("a",1).state,"unavailable")
            self.assertEqual(scheduler.status()["a"].due_at,before)
            self.clock.advance(5)
            async with asyncio.timeout(2):
                while scheduler.status()["a"].due_at is None:await asyncio.sleep(0)
            self.assertEqual(scheduler.status()["a"].due_at,115)
            self.assertEqual(scheduler.schedule_status("a",1).state,"scheduled")
        finally:
            await scheduler.close();await runner

    async def test_full_hour_offsets_align_dst_and_half_hour_offset_is_explicit_utc_grid(self):
        scheduler=self.scheduler()
        # UTC 00:57 before Vienna's spring transition; 01:00 UTC becomes 03:00 CEST.
        self.clock.wall_seconds=datetime(2026,3,29,0,57,tzinfo=timezone.utc).timestamp()
        scheduler.configure([plan("a",interval_seconds=3600)])
        due=self.clock.wall_seconds+scheduler.status()["a"].due_at
        vienna=datetime.fromtimestamp(due,timezone(timedelta(hours=2))) # CEST after transition
        self.assertEqual((vienna.hour,vienna.minute),(3,0))
        half=datetime.fromtimestamp(due,timezone(timedelta(hours=5,minutes=30)))
        self.assertEqual(half.minute,30)
        # At autumn fallback the same local hour occurs twice, but the UTC
        # targets remain distinct by exactly one hour.
        autumn=datetime(2026,10,25,0,0,tzinfo=timezone.utc).timestamp()
        first=datetime.fromtimestamp(autumn,timezone(timedelta(hours=2)))
        second=datetime.fromtimestamp(autumn+3600,timezone(timedelta(hours=1)))
        self.assertEqual((first.hour,first.minute),(second.hour,second.minute))
        self.assertNotEqual(first.timestamp(),second.timestamp())