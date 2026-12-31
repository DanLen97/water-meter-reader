import asyncio
import unittest

from reader.scheduler import (
    AttemptFailure, CapturedFrame, Evaluation, MeterPlan, PreparedAttempt, Scheduler, SchedulerLimits,
)


class ManualClock:
    """Only advances when a test explicitly sets the monotonic time."""
    def __init__(self):
        self.time = 0.0
        self.sleepers = []
        self.sleeps = []

    def now(self):
        return self.time

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        future = asyncio.get_running_loop().create_future()
        target = self.time + seconds
        self.sleepers.append((target, future))
        if target <= self.time:
            future.set_result(None)
        try:
            await future
        finally:
            self.sleepers = [(at, item) for at, item in self.sleepers if item is not future]

    def advance(self, seconds):
        self.time += seconds
        for target, future in self.sleepers:
            if target <= self.time and not future.done():
                future.set_result(None)


def plan(identifier, **kwargs):
    eligibility = dict(enabled=True, calibrated=True, baseline_confirmed=True, capture_allowed=True)
    eligibility.update(kwargs)
    return MeterPlan(identifier, eligibility.pop("generation", 1), **eligibility)


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = ManualClock()
        self.captures = []
        self.evaluations = []
        self.outcomes = []
        self.schedulers = []

    async def asyncTearDown(self):
        for scheduler in self.schedulers:
            self.assertTrue(await scheduler.close())

    def scheduler(self, **kwargs):
        async def prepare(context):
            return PreparedAttempt(context.plan.generation, ("persisted", context.plan.meter_id))

        async def capture(context, index):
            self.captures.append((context.plan.meter_id, index))
            return CapturedFrame(b"frame", 5)

        async def evaluate(context, frames, provisional):
            self.evaluations.append((context.plan.meter_id, len(frames), provisional))
            return Evaluation("accepted", "accepted", decision="synthetic decision")

        async def record(outcome, still_current):
            self.assertTrue(still_current())
            self.outcomes.append(outcome)
            return True

        scheduler = Scheduler(clock=self.clock, grid_wall_ns=None, prepare=kwargs.pop("prepare", prepare), capture=kwargs.pop("capture", capture),
                              evaluate=kwargs.pop("evaluate", evaluate),
                              record=kwargs.pop("record", record), **kwargs)
        self.schedulers.append(scheduler)
        return scheduler

    async def test_only_eligible_meters_run_and_missed_intervals_do_not_accumulate(self):
        scheduler = self.scheduler()
        scheduler.configure([
            plan("water-a"), plan("water-b", interval_seconds=60),
            plan("disabled", enabled=False), plan("uncalibrated", calibrated=False),
            plan("no-baseline", baseline_confirmed=False), plan("demo-only", capture_allowed=False),
        ])
        self.assertEqual(scheduler.dispatch_due(), 2)
        await scheduler.wait_idle()
        self.assertEqual(sorted(self.captures), [("water-a", 0), ("water-a", 1), ("water-a", 2),
                                         ("water-b", 0), ("water-b", 1), ("water-b", 2)])
        self.assertEqual([o.status for o in self.outcomes], ["accepted", "accepted"])
        statuses = scheduler.status()
        self.assertEqual(statuses["water-a"].due_at, 300.0)
        self.assertEqual(statuses["water-b"].due_at, 60.0)
        self.assertIsNone(statuses["uncalibrated"].due_at)
        self.clock.advance(1000)
        self.assertEqual(scheduler.dispatch_due(), 2)
        await scheduler.wait_idle()
        self.assertEqual(len(self.outcomes), 4, "no catch-up replay")
        self.assertEqual(scheduler.status()["water-a"].due_at, 1300.0)
        self.assertEqual(scheduler.status()["water-b"].due_at, 1060.0)


    async def test_request_now_advances_one_slot_but_preserves_retry_and_corroboration(self):
        evidence=object()
        decisions=iter([Evaluation("accepted","accepted",decision="initial"),
                        Evaluation("rejected","blur",retryable=True),
                        Evaluation("provisional","needs_corroboration",provisional=evidence),
                        Evaluation("accepted","accepted",decision="confirmed")])
        async def evaluate(context,frames,provisional):
            return next(decisions)
        scheduler=self.scheduler(evaluate=evaluate)
        scheduler.configure([plan("a",interval_seconds=60)])
        self.assertFalse(scheduler.request_now("a",1),"no loop is running")
        runner=asyncio.create_task(scheduler.run())
        async def complete(n):
            async with asyncio.timeout(2):
                while len(self.outcomes)<n:await asyncio.sleep(0)
                await scheduler.wait_idle()
        try:
            await complete(1)
            self.assertEqual(scheduler.status()["a"].due_at,60)
            self.clock.advance(10)
            self.assertFalse(scheduler.request_now("a",2))
            self.assertFalse(scheduler.request_now("missing",1))
            anchors=[]
            def anchor():
                self.assertFalse(scheduler.status()["a"].running)
                self.assertEqual(scheduler.status()["a"].due_at,60)
                anchors.append(self.outcomes[-1])
            def unavailable():raise RuntimeError("anchor busy")
            with self.assertRaises(RuntimeError):scheduler.request_now("a",1,before_schedule=unavailable)
            self.assertEqual(scheduler.status()["a"].due_at,60,"failed anchor never schedules")
            self.assertTrue(scheduler.request_now("a",1,before_schedule=anchor))
            self.assertFalse(scheduler.request_now("a",1,before_schedule=anchor),"one existing due slot only")
            self.assertEqual(len(anchors),1)
            await complete(2)
            self.assertEqual(scheduler.status()["a"].due_at,15)
            self.assertFalse(scheduler.request_now("a",1),"retry backoff retained")
            self.clock.advance(5)
            await complete(3)
            self.assertEqual(scheduler.status()["a"].due_at,75)
            self.assertFalse(scheduler.request_now("a",1),"normal corroboration interval retained")
            self.clock.advance(60)
            await complete(4)
            self.assertEqual(scheduler.status()["a"].due_at,135)
            self.assertEqual(len(self.captures),12)
        finally:
            await scheduler.close();await runner

    async def test_read_only_schedule_reports_actual_due_retry_and_corroboration(self):
        evidence=object();release=asyncio.Event();started=asyncio.Event()
        decisions=iter([Evaluation("rejected","blur",retryable=True),
                        Evaluation("provisional","needs_corroboration",provisional=evidence),
                        Evaluation("accepted","accepted",decision="confirmed")])
        async def capture(context,index):
            if not started.is_set():started.set();await release.wait()
            return CapturedFrame(b"frame",5)
        async def evaluate(context,frames,provisional):return next(decisions)
        scheduler=self.scheduler(capture=capture,evaluate=evaluate)
        scheduler.configure([plan("a",interval_seconds=60)])
        self.assertEqual(scheduler.schedule_status("a",1).state,"unavailable")
        runner=asyncio.create_task(scheduler.run())
        async def complete(n):
            async with asyncio.timeout(2):
                while len(self.outcomes)<n:await asyncio.sleep(0)
                await scheduler.wait_idle()
        async def check(state,remaining=None):
            snapshot=scheduler.schedule_status("a",1)
            self.assertEqual((snapshot.state,snapshot.next_attempt_in_ms),(state,remaining))
            wall=1760000000000
            self.assertEqual(snapshot.display(wall),{"state":state,"next_attempt_in_ms":remaining,
                "next_attempt_at_ms":None if remaining is None else wall+remaining})
            self.assertIsNone(snapshot.display(-1)["next_attempt_at_ms"])
        try:
            await started.wait();await check("running")
            self.assertEqual(scheduler.schedule_status("a",2).state,"unavailable")
            release.set();await complete(1);await check("retry_wait",5000)
            last_scheduler_sample=scheduler._last_now
            self.clock.advance(4.5);await check("retry_wait",500)
            self.assertEqual(scheduler._last_now,last_scheduler_sample,"display is not a scheduling clock sample")
            good_now=self.clock.time
            for invalid in (float("nan"),float("inf"),-1,10**1000):
                self.clock.time=invalid
                self.assertEqual(scheduler.schedule_status("a",1).state,"unavailable")
            self.clock.time=good_now
            await check("retry_wait",500)
            self.clock.advance(.5);await check("due")
            await complete(2);await check("corroboration_wait",60000)
            self.clock.advance(60);await check("due")
            await complete(3);await check("scheduled",60000)
            self.assertEqual(scheduler.status()["a"].due_at,125)
            self.clock.advance(25);await check("scheduled",35000)
            self.assertTrue(scheduler.request_now("a",1));await check("due")
            scheduler.configure([])
            self.assertEqual(scheduler.schedule_status("a",1).state,"unavailable")
        finally:
            await scheduler.close();await runner

    async def test_completion_based_bounded_retries_and_autonomous_recovery(self):
        decisions = iter([
            Evaluation("rejected", "blur", retryable=True),
            Evaluation("rejected", "blur", retryable=True),
            Evaluation("rejected", "blur", retryable=True),
            Evaluation("accepted", "accepted", decision="new accepted reading"),
        ])

        async def evaluate(context, frames, provisional):
            return next(decisions)

        scheduler = self.scheduler(evaluate=evaluate)
        scheduler.configure([plan("a", interval_seconds=60, retry_count=2, retry_delay_seconds=5)])
        for expected_time, expected_retry in [(0, 0), (5, 1), (15, 2), (75, 0)]:
            if self.clock.now() != expected_time:
                self.clock.advance(expected_time - self.clock.now())
            self.assertEqual(scheduler.dispatch_due(), 1)
            await scheduler.wait_idle()
            self.assertEqual(self.outcomes[-1].context.retry_index, expected_retry)
            self.assertEqual(self.outcomes[-1].finished_at, expected_time)
        self.assertEqual([o.status for o in self.outcomes], ["rejected"] * 3 + ["accepted"])
        self.assertEqual(scheduler.status()["a"].due_at, 135)
        self.assertEqual(scheduler.status()["a"].consecutive_failures, 0)

    async def test_slow_meter_occupies_one_slot_without_blocking_others(self):
        release = asyncio.Event()
        a_started = asyncio.Event()
        b_done = asyncio.Event()
        active = set()
        peak = 0

        async def capture(context, index):
            nonlocal peak
            key = context.plan.meter_id
            active.add(key)
            peak = max(peak, len(active))
            try:
                if key == "a" and index == 0:
                    a_started.set()
                    await release.wait()
                return CapturedFrame(b"frame", 5)
            finally:
                active.remove(key)

        async def record(outcome, still_current):
            self.outcomes.append(outcome)
            if outcome.context.plan.meter_id == "b":
                b_done.set()
            return still_current()

        scheduler = self.scheduler(capture=capture, record=record, limits=SchedulerLimits(max_concurrency=2))
        scheduler.configure([plan("a"), plan("b"), plan("c")])
        self.assertEqual(scheduler.dispatch_due(), 2)
        await a_started.wait()
        await b_done.wait()
        # The completion callback releases the slot, not the capture callback.
        for _ in range(10):
            if scheduler.next_due_at() is not None:
                break
            await asyncio.sleep(0)
        self.assertTrue(scheduler.status()["a"].running)
        self.assertLessEqual(peak, 2)
        self.assertEqual(scheduler.next_due_at(), 0)
        self.assertEqual(scheduler.dispatch_due(), 1)
        release.set()
        await scheduler.wait_idle()
        self.assertEqual({o.context.plan.meter_id for o in self.outcomes}, {"a", "b", "c"})
        self.assertEqual(len(self.outcomes), 3)
        self.assertLessEqual(peak, 2)

    async def test_generation_change_and_aba_fence_a_cancellation_suppressing_capture(self):
        started = asyncio.Event()
        canceled = asyncio.Event()
        release = asyncio.Event()

        async def capture(context, index):
            self.captures.append((context.plan.generation, index))
            if len(self.captures) == 1:
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    canceled.set()
                    await release.wait()
            return CapturedFrame(b"frame", 5)

        scheduler = self.scheduler(capture=capture)
        scheduler.configure([plan("a")])
        scheduler.dispatch_due()
        await started.wait()
        # Remove and restore exactly the same persisted generation. The local
        # epoch must still invalidate the old attempt and hold its running slot.
        scheduler.configure([])
        scheduler.configure([plan("a")])
        await canceled.wait()
        self.assertTrue(scheduler.status()["a"].running)
        self.assertEqual(scheduler.dispatch_due(), 0)
        release.set()
        await scheduler.wait_idle()
        self.assertEqual(self.outcomes, [])
        self.assertEqual(self.evaluations, [])
        self.assertEqual(scheduler.dispatch_due(), 1)
        await scheduler.wait_idle()
        self.assertEqual(len(self.outcomes), 1)
        self.assertEqual(self.outcomes[0].context.plan.meter_id, "a")
        self.assertEqual(len(self.captures), 4)

    async def test_late_capture_after_ignored_deadline_is_discarded_not_evaluated(self):
        canceled = asyncio.Event()
        release = asyncio.Event()

        async def capture(context, index):
            if index == 0:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    canceled.set()
                    await release.wait()
            return CapturedFrame(b"frame", 5)

        scheduler = self.scheduler(capture=capture, limits=SchedulerLimits(capture_timeout_seconds=0.01))
        scheduler.configure([plan("a")])
        scheduler.dispatch_due()
        await canceled.wait()
        self.assertTrue(scheduler.status()["a"].running)
        self.assertEqual(scheduler.dispatch_due(), 0)
        release.set()
        await scheduler.wait_idle()
        self.assertEqual(self.evaluations, [])
        self.assertEqual(self.outcomes[0].status, "failed")
        self.assertEqual(self.outcomes[0].reason, "capture_timeout")
        self.assertEqual(scheduler.status()["a"].due_at, 5)

    async def test_volatile_provisional_is_passed_only_within_the_same_generation(self):
        evidence = object()
        results = iter([Evaluation("provisional", "needs_corroboration", provisional=evidence),
                        Evaluation("rejected", "disagreement"),
                        Evaluation("provisional", "needs_corroboration", provisional=evidence),
                        Evaluation("accepted", "accepted", decision="reading")])
        observed = []

        async def evaluate(context, frames, provisional):
            observed.append(provisional)
            return next(results)

        scheduler = self.scheduler(evaluate=evaluate)
        scheduler.configure([plan("a", interval_seconds=30)])
        for _ in range(3):
            scheduler.dispatch_due()
            await scheduler.wait_idle()
            self.clock.advance(30)
        scheduler.configure([plan("a", interval_seconds=30, generation=2)])
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(observed, [None, evidence, None, None])
        self.assertEqual([o.status for o in self.outcomes], ["provisional", "rejected", "provisional", "accepted"])

    async def test_frame_budget_and_nonconfirmed_record_never_strand_meter(self):
        async def capture(context, index):
            return CapturedFrame(b"12345", 5)

        async def record(outcome, still_current):
            self.outcomes.append(outcome)
            return False  # storage CAS failed / no acknowledged outcome

        scheduler = self.scheduler(capture=capture, record=record,
                                   limits=SchedulerLimits(max_frame_bytes=5, max_attempt_bytes=9))
        scheduler.configure([plan("a", interval_seconds=30)])
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(self.evaluations, [])
        self.assertEqual(self.outcomes[0].reason, "frame_budget")
        self.assertEqual(len(self.outcomes[0].frames), 1)
        state = scheduler.status()["a"]
        self.assertEqual(state.last_reason, "record_unconfirmed")
        self.assertEqual(state.due_at, 30)
        self.clock.advance(30)
        self.assertEqual(scheduler.dispatch_due(), 1)
        await scheduler.wait_idle()
        self.assertEqual(len(self.outcomes), 2)

    async def test_configuration_rejects_duplicate_capacity_overflow_without_partial_change(self):
        scheduler = self.scheduler(limits=SchedulerLimits(max_meters=2))
        scheduler.configure([plan("a")])
        for invalid in ([plan("b"), plan("b")], [plan("b"), plan("c"), plan("d")]):
            with self.assertRaises(ValueError):
                scheduler.configure(invalid)
            self.assertEqual(set(scheduler.status()), {"a"})

    async def test_run_uses_fake_clock_and_waits_when_no_eligible_work(self):
        scheduler = self.scheduler()
        runner = asyncio.create_task(scheduler.run())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(self.clock.sleeps, [])
        scheduler.configure([plan("a", interval_seconds=30)])
        for _ in range(100):
            if scheduler.status()["a"].due_at == 30 and not scheduler.status()["a"].running:
                break
            await asyncio.sleep(0)
        self.assertEqual(len(self.outcomes), 1)
        for _ in range(100):
            if self.clock.sleepers:
                break
            await asyncio.sleep(0)
        self.assertEqual(self.clock.sleeps, [30.0])
        self.clock.advance(29)
        await asyncio.sleep(0)
        self.assertEqual(len(self.outcomes), 1)
        self.clock.advance(1)
        for _ in range(100):
            if len(self.outcomes) == 2:
                break
            await asyncio.sleep(0)
        self.assertEqual(len(self.outcomes), 2)
        self.assertTrue(await scheduler.close())
        await runner
        self.assertEqual(self.clock.sleepers, [])

    async def test_close_is_bounded_and_an_uncooperative_callback_cannot_commit(self):
        started = asyncio.Event()
        canceled = asyncio.Event()
        release = asyncio.Event()

        async def capture(context, index):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                canceled.set()
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue
            return CapturedFrame(b"frame", 5)

        scheduler = self.scheduler(capture=capture)
        scheduler.configure([plan("a")])
        scheduler.dispatch_due()
        await started.wait()
        self.assertFalse(await scheduler.close(grace_seconds=0))
        await canceled.wait()
        self.assertEqual(scheduler.dispatch_due(), 0)
        self.assertFalse(await scheduler.close(grace_seconds=0))
        release.set()
        await scheduler.wait_idle()
        self.assertTrue(await scheduler.close())
        self.assertEqual(self.evaluations, [])
        self.assertEqual(self.outcomes, [])

    async def test_recorder_receives_live_lease_and_changed_generation_fences_commit(self):
        recorder_started = asyncio.Event()
        canceled = asyncio.Event()
        release = asyncio.Event()
        committed = []

        async def record(outcome, still_current):
            if outcome.context.plan.generation == 1:
                recorder_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    canceled.set()
                    await release.wait()
                self.assertFalse(still_current())
                return False
            self.assertTrue(still_current())
            committed.append(outcome.context.plan.generation)
            return True

        scheduler = self.scheduler(record=record)
        scheduler.configure([plan("a")])
        scheduler.dispatch_due()
        await recorder_started.wait()
        scheduler.configure([plan("a", generation=2)])
        await canceled.wait()
        self.assertEqual(scheduler.dispatch_due(), 0)
        release.set()
        await scheduler.wait_idle()
        self.assertEqual(committed, [])
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(committed, [2])
        self.assertEqual(scheduler.status()["a"].last_status, "accepted")

    async def test_self_cancellation_and_retry_cap_do_not_strand_future_attempts(self):
        async def capture(context, index):
            raise asyncio.CancelledError

        scheduler = self.scheduler(capture=capture, limits=SchedulerLimits(max_retry_delay_seconds=15))
        scheduler.configure([plan("a", interval_seconds=30, retry_count=1, retry_delay_seconds=60)])
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(self.outcomes[0].reason, "adapter_cancelled")
        self.assertEqual(scheduler.status()["a"].due_at, 15)
        self.clock.advance(15)
        self.assertEqual(scheduler.dispatch_due(), 1)
        await scheduler.wait_idle()
        self.assertEqual(scheduler.status()["a"].due_at, 45)
        self.assertEqual(scheduler.status()["a"].retry_index, 0)
        self.assertEqual(len(self.outcomes), 2)

    async def test_runner_cancellation_invalidates_active_attempt_and_default_plan_fails_closed(self):
        started = asyncio.Event()
        async def capture(context, index):
            started.set()
            await asyncio.Event().wait()
        scheduler = self.scheduler(capture=capture)
        scheduler.configure([MeterPlan("default", 1)])
        self.assertEqual(scheduler.dispatch_due(), 0)
        scheduler.configure([plan("a")])
        runner = asyncio.create_task(scheduler.run())
        await started.wait()
        runner.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await runner
        await scheduler.wait_idle()
        self.assertEqual(scheduler.dispatch_due(), 0)
        self.assertEqual(self.outcomes, [])

    async def test_restart_has_no_provisional_or_missed_attempt_replay(self):
        evidence = object()
        first = self.scheduler(evaluate=lambda context, frames, provisional: self._provisional(evidence))
        first.configure([plan("a")])
        first.dispatch_due()
        await first.wait_idle()
        self.assertEqual(self.outcomes[-1].status, "provisional")
        await first.close()
        self.clock.advance(1000)
        observed = []
        async def evaluate(context, frames, provisional):
            observed.append(provisional)
            return Evaluation("rejected", "no_agreement")
        restarted = self.scheduler(evaluate=evaluate)
        restarted.configure([plan("a")])
        self.assertEqual(restarted.dispatch_due(), 1)
        await restarted.wait_idle()
        self.assertEqual(observed, [None])
        self.assertEqual(restarted.status()["a"].due_at, 1300)

    @staticmethod
    async def _provisional(evidence):
        return Evaluation("provisional", "needs_corroboration", provisional=evidence)

    async def test_prepared_persisted_snapshot_is_shared_and_stale_generation_captures_nothing(self):
        snapshot = ("persisted baseline", 123456, "revision")
        snapshots = []
        calls = 0

        async def prepare(context):
            nonlocal calls
            calls += 1
            if calls == 1:
                return PreparedAttempt(context.plan.generation + 1, snapshot)
            return PreparedAttempt(context.plan.generation, snapshot)

        async def capture(context, index):
            snapshots.append(context.prepared.snapshot)
            return CapturedFrame(b"frame", 5)

        async def evaluate(context, frames, provisional):
            snapshots.append(context.prepared.snapshot)
            return Evaluation("accepted", "accepted", decision="explicit accepted result")

        async def record(outcome, still_current):
            self.outcomes.append(outcome)
            if outcome.context.prepared is not None:
                snapshots.append(outcome.context.prepared.snapshot)
            return still_current()

        scheduler = self.scheduler(prepare=prepare, capture=capture, evaluate=evaluate, record=record)
        scheduler.configure([plan("a", interval_seconds=30)])
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(self.outcomes[0].reason, "snapshot_stale")
        self.assertEqual(snapshots, [])
        self.assertEqual(scheduler.status()["a"].due_at, 30)
        self.clock.advance(30)
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(self.outcomes[1].status, "accepted")
        self.assertEqual(len(snapshots), 5)
        self.assertTrue(all(value is snapshot for value in snapshots))
        self.assertEqual(calls, 2)

    async def test_late_evaluation_cannot_turn_a_timeout_into_an_accept(self):
        canceled = asyncio.Event()
        release = asyncio.Event()

        async def evaluate(context, frames, provisional):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                canceled.set()
                await release.wait()
            return Evaluation("accepted", "accepted", decision="late candidate")

        scheduler = self.scheduler(evaluate=evaluate, limits=SchedulerLimits(evaluation_timeout_seconds=0.01))
        scheduler.configure([plan("a")])
        scheduler.dispatch_due()
        await canceled.wait()
        self.assertEqual(self.outcomes, [])
        self.assertTrue(scheduler.status()["a"].running)
        release.set()
        await scheduler.wait_idle()
        self.assertEqual(self.outcomes[0].status, "failed")
        self.assertEqual(self.outcomes[0].reason, "evaluation_timeout")
        self.assertIsNone(self.outcomes[0].evaluation)
        self.assertEqual(scheduler.status()["a"].due_at, 5)

    async def test_late_recorder_ack_is_uncertain_and_normal_cadence_resumes(self):
        canceled = asyncio.Event()
        release = asyncio.Event()

        async def record(outcome, still_current):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                canceled.set()
                await release.wait()
            # This cannot prove an accepted reading was or was not persisted.
            return True

        scheduler = self.scheduler(record=record, limits=SchedulerLimits(record_timeout_seconds=0.01))
        scheduler.configure([plan("a", interval_seconds=60)])
        scheduler.dispatch_due()
        await canceled.wait()
        self.assertTrue(scheduler.status()["a"].running)
        release.set()
        await scheduler.wait_idle()
        self.assertEqual(scheduler.status()["a"].last_reason, "record_unconfirmed")
        self.assertEqual(scheduler.status()["a"].due_at, 60)
        self.assertEqual(scheduler.status()["a"].retry_index, 0)

    async def test_late_preparation_does_not_read_camera(self):
        canceled = asyncio.Event()
        release = asyncio.Event()

        async def prepare(context):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                canceled.set()
                await release.wait()
            return PreparedAttempt(context.plan.generation, ("late snapshot",))

        scheduler = self.scheduler(prepare=prepare, limits=SchedulerLimits(prepare_timeout_seconds=0.01))
        scheduler.configure([plan("a")])
        scheduler.dispatch_due()
        await canceled.wait()
        release.set()
        await scheduler.wait_idle()
        self.assertEqual(self.captures, [])
        self.assertEqual(self.evaluations, [])
        self.assertEqual(self.outcomes[0].reason, "prepare_timeout")
        self.assertIsNone(self.outcomes[0].context.prepared)

    async def test_adapter_exception_is_redacted_and_regular_later_attempt_remains_possible(self):
        async def capture(context, index):
            raise RuntimeError("private credentials and raw payload")

        scheduler = self.scheduler(capture=capture)
        scheduler.configure([plan("a", interval_seconds=30, retry_count=0)])
        scheduler.dispatch_due()
        await scheduler.wait_idle()
        self.assertEqual(self.outcomes[0].status, "failed")
        self.assertEqual(self.outcomes[0].reason, "capture_error")
        self.assertNotIn("private", repr(self.outcomes[0]))
        self.assertEqual(scheduler.status()["a"].due_at, 30)
        self.clock.advance(30)
        self.assertEqual(scheduler.dispatch_due(), 1)
        await scheduler.wait_idle()
        self.assertEqual(len(self.outcomes), 2)


if __name__ == "__main__":
    unittest.main()
