"""Bounded, transport-independent asynchronous scheduling for calibrated meters.

The scheduler does not acquire real images itself, infer readings, persist
baselines, or publish. Integration supplies side-effect-free capture/evaluation
and an atomic outcome recorder. The recorder must compare the persisted meter,
calibration/acquisition revision and accepted-state snapshot before commit; its
lease check is necessary but not a replacement for a database CAS.

A process restart creates a new scheduler from current *persisted* configuration
and baseline. Due times and provisional corroboration are volatile: eligible
meters begin once immediately, then wait one normal interval from completion.
No missed work or retry queue is replayed. Each meter has one due timestamp and
at most one running attempt, including a canceled attempt that has not exited.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
import threading
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Iterable, Literal, Protocol


_REASON = re.compile(r"[a-z0-9_]{1,64}\Z")
_FRAME_LIMIT = 5 * 1024 * 1024


def _integer(value: int, low: int, high: int, name: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {name}")


def _seconds(value: float, low: float, high: float, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"invalid {name}")


class Clock(Protocol):
    def now(self) -> float: ...
    async def sleep(self, seconds: float) -> None: ...


class MonotonicClock:
    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


@dataclass(frozen=True)
class MeterPlan:
    """Caller-supplied generation changes with any relevant persisted setting.

    All eligibility gates default to false. Demo and unconfigured meters must
    not enter this scheduler as eligible physical sources.
    """
    meter_id: str
    generation: int
    interval_seconds: int = 300
    frames_per_attempt: int = 3
    retry_count: int = 2
    retry_delay_seconds: int = 5
    enabled: bool = False
    calibrated: bool = False
    baseline_confirmed: bool = False
    capture_allowed: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.meter_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.meter_id):
            raise ValueError("invalid meter id")
        _integer(self.generation, 0, (1 << 63) - 1, "generation")
        _integer(self.interval_seconds, 30, 86400, "interval")
        _integer(self.frames_per_attempt, 2, 10, "frame count")
        _integer(self.retry_count, 0, 5, "retry count")
        _integer(self.retry_delay_seconds, 1, 60, "retry delay")
        if any(type(value) is not bool for value in (self.enabled, self.calibrated, self.baseline_confirmed, self.capture_allowed)):
            raise ValueError("invalid eligibility flag")

    @property
    def eligible(self) -> bool:
        return self.enabled and self.calibrated and self.baseline_confirmed and self.capture_allowed


@dataclass(frozen=True)
class SchedulerLimits:
    max_concurrency: int = 2
    max_meters: int = 256
    max_frame_bytes: int = _FRAME_LIMIT
    max_attempt_bytes: int = 16 * 1024 * 1024
    prepare_timeout_seconds: float = 5.0
    capture_timeout_seconds: float = 10.0
    evaluation_timeout_seconds: float = 15.0
    record_timeout_seconds: float = 10.0
    max_retry_delay_seconds: int = 60

    def __post_init__(self) -> None:
        _integer(self.max_concurrency, 1, 8, "concurrency")
        _integer(self.max_meters, 1, 1024, "meter capacity")
        _integer(self.max_frame_bytes, 1, _FRAME_LIMIT, "frame budget")
        _integer(self.max_attempt_bytes, self.max_frame_bytes, 10 * _FRAME_LIMIT, "attempt budget")
        _seconds(self.prepare_timeout_seconds, 0.001, 60.0, "prepare timeout")
        _seconds(self.capture_timeout_seconds, 0.001, 60.0, "capture timeout")
        _seconds(self.evaluation_timeout_seconds, 0.001, 60.0, "evaluation timeout")
        _seconds(self.record_timeout_seconds, 0.001, 60.0, "record timeout")
        _integer(self.max_retry_delay_seconds, 1, 300, "retry delay cap")


@dataclass(frozen=True)
class CapturedFrame:
    """A bounded frame or structured candidate with its retained byte cost.

    Capture adapters release unneeded image buffers before returning a
    structured candidate, and report a conservative retained byte count.
    The scheduler verifies directly supplied bytes-like payloads too.
    """
    payload: Any
    size_bytes: int

    def __post_init__(self) -> None:
        if type(self.size_bytes) is not int or self.size_bytes < 0:
            raise ValueError("invalid frame size")
        if isinstance(self.payload, (bytes, bytearray, memoryview)):
            actual = self.payload.nbytes if isinstance(self.payload, memoryview) else len(self.payload)
            if actual != self.size_bytes:
                raise ValueError("incorrect frame size")


@dataclass(frozen=True)
class Evaluation:
    """Opaque #8 decision; no state writes are allowed in the evaluator.

    Provisional evidence must be bounded metadata, never retained raw frames.
    The scheduler passes it only to a later attempt of the same generation.
    """
    status: Literal["accepted", "rejected", "provisional"]
    reason: str
    decision: Any = None
    provisional: Any = None
    retryable: bool = False

    def __post_init__(self) -> None:
        if self.status not in ("accepted", "rejected", "provisional"):
            raise ValueError("invalid evaluation status")
        if not isinstance(self.reason, str) or not _REASON.fullmatch(self.reason):
            raise ValueError("invalid evaluation reason")
        if self.status == "accepted" and self.decision is None:
            raise ValueError("accepted evaluation requires an explicit decision")
        if (self.status == "provisional") != (self.provisional is not None):
            raise ValueError("invalid provisional evidence")
        if type(self.retryable) is not bool or (self.retryable and self.status != "rejected"):
            raise ValueError("invalid evaluation retry flag")


class AttemptFailure(Exception):
    """Stable non-secret reason from a capture/evaluation adapter."""
    def __init__(self, reason: str, *, retryable: bool = True):
        if not isinstance(reason, str) or not _REASON.fullmatch(reason) or type(retryable) is not bool:
            raise ValueError("invalid attempt failure")
        super().__init__(reason)
        self.reason, self.retryable = reason, retryable


@dataclass(frozen=True)
class PreparedAttempt:
    """Immutable persisted acceptance snapshot and its verified generation.

    The opaque snapshot is bounded metadata (e.g. #8 Snapshot, Layout, Policy),
    not images. The adapter verifies the current persisted eligibility and
    baseline before returning it, and does not mutate it during this attempt.
    """
    generation: int
    snapshot: Any

    def __post_init__(self) -> None:
        _integer(self.generation, 0, (1 << 63) - 1, "prepared generation")
        if self.snapshot is None:
            raise ValueError("missing persisted snapshot")


@dataclass(frozen=True)
class AttemptContext:
    plan: MeterPlan
    attempt_id: int  # Process-local identifier, never a persistent capture sequence.
    retry_index: int
    started_at: float  # Monotonic time, not an accepted observation timestamp.
    prepared: PreparedAttempt | None = None


@dataclass(frozen=True)
class AttemptOutcome:
    context: AttemptContext
    status: Literal["accepted", "rejected", "provisional", "failed"]
    reason: str
    finished_at: float
    frames: tuple[CapturedFrame, ...]
    evaluation: Evaluation | None
    retryable: bool


@dataclass(frozen=True)
class MeterStatus:
    eligible: bool
    due_at: float | None
    running: bool
    retry_index: int
    last_status: str | None
    last_reason: str | None
    consecutive_failures: int


@dataclass(frozen=True)
class ScheduleStatus:
    """Display-only volatile status, not a capture timestamp or clock evidence."""
    state: Literal["paused","unavailable","running","due","scheduled","retry_wait","corroboration_wait"]
    next_attempt_in_ms: int | None = None

    def display(self,host_utc_ms:int|None) -> dict:
        remaining=self.next_attempt_in_ms
        projected=None
        # A host wall clock can be unverified or invalid. Never use the
        # projection as evidence; preserve the monotonic duration separately.
        if remaining is not None and type(host_utc_ms) is int and 0<=host_utc_ms<=8_640_000_000_000_000-remaining:
            projected=host_utc_ms+remaining
        return {"state":self.state,"next_attempt_at_ms":projected,"next_attempt_in_ms":remaining}


@dataclass
class _Slot:
    plan: MeterPlan
    epoch: int
    due_at: float | None
    retry_index: int = 0
    provisional: Any = None
    last_status: str | None = None
    last_reason: str | None = None
    consecutive_failures: int = 0


@dataclass
class _Active:
    epoch: int
    task: asyncio.Task[None]


Prepare = Callable[[AttemptContext], Awaitable[PreparedAttempt]]
Capture = Callable[[AttemptContext, int], Awaitable[CapturedFrame]]
Evaluate = Callable[[AttemptContext, tuple[CapturedFrame, ...], Any], Awaitable[Evaluation]]
Record = Callable[[AttemptOutcome, Callable[[], bool]], Awaitable[bool]]


async def _cancel_and_drain(task: asyncio.Future[Any]) -> bool:
    """Hold the scheduling slot until even a cancellation-suppressing adapter exits."""
    task.cancel()
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            parent = asyncio.current_task()
            if parent is not None and parent.cancelling():
                interrupted = True
            if not task.done():
                task.cancel()
        except Exception:
            break
    if task.done() and not task.cancelled():
        task.exception()  # consume any late adapter exception, never its result
    return interrupted


async def _bounded(awaitable: Awaitable[Any], seconds: float) -> Any:
    """A late result is unusable, even if an adapter suppresses cancellation.

    Unlike a bare wait_for, don't accept an adapter's result after timeout.
    Retain the permit until its task actually exits; callers cannot escape
    bounds by starting replacement work while underlying I/O is still active.
    """
    deadline = asyncio.get_running_loop().time() + seconds
    child = asyncio.ensure_future(awaitable)
    try:
        done, _ = await asyncio.wait((child,), timeout=seconds)
    except asyncio.CancelledError:
        await _cancel_and_drain(child)
        raise
    if child not in done or asyncio.get_running_loop().time() > deadline:
        if await _cancel_and_drain(child):
            raise asyncio.CancelledError
        raise TimeoutError
    return child.result()


class GuardedLease:
    """Callable freshness check with a short, shared commit/revocation gate."""
    def __init__(self,check,lock):
        self._check,self._lock=check,lock

    def __call__(self):
        with self._lock:return bool(self._check())

    def guard(self):
        return self._lock


class Scheduler:
    """Single-event-loop bounded scheduler.

    Prepare loads the bounded immutable persisted snapshot before any capture.
    Prepare/capture/evaluation callbacks are side-effect-free with respect to readings.
    The recorder returns True only for an acknowledged atomic outcome commit
    under the captured persisted generation/snapshot. It receives a live lease
    check; it must *also* enforce the storage CAS in its own transaction before
    persisting accepted state or handing it to a publication adapter.

    Async callbacks must honor cancellation and avoid blocking the event loop.
    Do not detach work or return on cancellation while a thread/process is
    still acquiring or recognizing an image; any worker pool must itself be
    bounded and its adapter must await worker completion before exiting.
    If a callback suppresses cancellation, its slot is not reused until it
    actually exits. Shutdown reports an unfinished callback instead of silently
    spawning replacement work or exceeding the concurrency bound.
    """
    def __init__(self, *, prepare: Prepare, capture: Capture, evaluate: Evaluate, record: Record,
                 clock: Clock | None = None, limits: SchedulerLimits | None = None) -> None:
        self._prepare, self._capture, self._evaluate, self._record = prepare, capture, evaluate, record
        self._clock = clock if clock is not None else MonotonicClock()
        self._limits = limits if limits is not None else SchedulerLimits()
        self._slots: dict[str, _Slot] = {}
        self._running: dict[str, _Active] = {}
        self._epoch = 0
        self._attempt_id = 0
        self._wake = asyncio.Event()
        self._closed = False
        self._lease_lock = threading.RLock()
        self._runner_active = False
        self._last_now: float | None = None

    def _now(self) -> float:
        value = self._clock.now()
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("invalid monotonic clock")
        if self._last_now is not None and value < self._last_now:
            raise ValueError("monotonic clock moved backwards")
        self._last_now = value
        return float(value)

    def configure(self, plans: Iterable[MeterPlan]) -> None:
        """Atomically replace the bounded configured plan set; no I/O."""
        incoming: dict[str, MeterPlan] = {}
        for plan in plans:
            if not isinstance(plan, MeterPlan) or plan.meter_id in incoming:
                raise ValueError("invalid or duplicate meter plan")
            if len(incoming) >= self._limits.max_meters:
                raise ValueError("meter capacity exceeded")
            incoming[plan.meter_id] = plan
        with self._lease_lock:
            if self._closed:raise RuntimeError("scheduler is closed")
            now = self._now()
            for meter_id in tuple(self._slots):
                if meter_id not in incoming:
                    del self._slots[meter_id]
                    if meter_id in self._running:
                        self._running[meter_id].task.cancel()
            for meter_id, plan in incoming.items():
                current = self._slots.get(meter_id)
                if current is not None and current.plan == plan:
                    continue
                self._epoch += 1
                self._slots[meter_id] = _Slot(plan, self._epoch, now if plan.eligible else None)
                if meter_id in self._running:
                    self._running[meter_id].task.cancel()
            self._wake.set()

    def status(self) -> dict[str, MeterStatus]:
        """Ephemeral scheduler state, not the persisted reading history."""
        return {meter_id: MeterStatus(slot.plan.eligible, slot.due_at, meter_id in self._running,
                   slot.retry_index, slot.last_status, slot.last_reason, slot.consecutive_failures)
                for meter_id, slot in self._slots.items()}

    def schedule_status(self,meter_id:str,generation:int) -> ScheduleStatus:
        """Read the exact current-generation due slot on the scheduler loop.

        No scheduling side effects or qualification checks are introduced. A
        target whose due time has arrived may be waiting for bounded capacity;
        an active attempt cannot predict its completion or subsequent due time.
        All slot mutations run on this event loop, so no worker lock or await
        is needed for this read-only snapshot.
        """
        slot=self._slots.get(meter_id)
        if (self._closed or not self._runner_active or slot is None
                or not slot.plan.eligible or slot.plan.generation!=generation):
            return ScheduleStatus("unavailable")
        active=self._running.get(meter_id)
        if active is not None and active.epoch==slot.epoch and not active.task.done():
            return ScheduleStatus("running")
        if slot.due_at is None:return ScheduleStatus("unavailable")
        try:
            now=self._clock.now()
            if (type(now) not in (int,float) or not math.isfinite(now)
                    or (self._last_now is not None and now<self._last_now)
                    or not math.isfinite(slot.due_at)):
                return ScheduleStatus("unavailable")
        except Exception:return ScheduleStatus("unavailable")
        # Do not call _now(): a display request must not advance the scheduler's
        # internal monotonic check or affect acceptance/clock qualification.
        remaining=slot.due_at-now
        if remaining<=0:return ScheduleStatus("due")
        if not math.isfinite(remaining) or remaining>slot.plan.interval_seconds+.001:
            return ScheduleStatus("unavailable")
        state="retry_wait" if slot.retry_index else "corroboration_wait" if slot.provisional is not None else "scheduled"
        return ScheduleStatus(state,math.ceil(remaining*1000))

    def _current(self, meter_id: str, epoch: int) -> bool:
        with self._lease_lock:
            slot = self._slots.get(meter_id)
            return bool(not self._closed and slot and slot.epoch == epoch and slot.plan.eligible)

    def next_due_at(self) -> float | None:
        """Only report runnable due times; full capacity waits for completion."""
        if self._closed or len(self._running) >= self._limits.max_concurrency:
            return None
        return min((slot.due_at for meter_id, slot in self._slots.items()
                    if slot.due_at is not None and meter_id not in self._running), default=None)

    def request_now(self,meter_id:str,generation:int,*,before_schedule:Callable[[],None]|None=None) -> bool:
        """Advance one existing eligible due slot, never run another attempt.

        Do not bypass an active attempt, scheduled retry backoff or provisional
        corroboration. A request adds no queue entries or concurrency capacity.
        A bounded synchronous metadata callback may capture the last committed
        attempt identity while this slot is idle. No event-loop yield or lease
        lock spans the callback. Failed metadata lookup never advances the slot.
        Normal dispatch, persisted preparation/commit fences and completion
        scheduling remain authoritative.
        """
        def eligible(slot,now):
            return (not self._closed and self._runner_active and slot is not None
                    and slot.plan.eligible and slot.plan.generation==generation
                    and meter_id not in self._running and not slot.retry_index and slot.provisional is None
                    and slot.due_at is not None and slot.due_at>now)
        with self._lease_lock:
            slot=self._slots.get(meter_id)
            if not eligible(slot,self._now()):return False
        # All slot mutation and dispatch runs on this same event loop. There
        # is deliberately no await between checking idle, reading and queuing.
        if before_schedule is not None:before_schedule()
        with self._lease_lock:
            now=self._now()
            if self._slots.get(meter_id) is not slot or not eligible(slot,now):return False
            slot.due_at=now
            self._wake.set()
            return True

    def dispatch_due(self) -> int:
        """Start only currently due work within the available capacity."""
        if self._closed:
            return 0
        now = self._now()
        capacity = self._limits.max_concurrency - len(self._running)
        if capacity <= 0:
            return 0
        due = sorted((slot.due_at, meter_id) for meter_id, slot in self._slots.items()
                     if slot.due_at is not None and slot.due_at <= now and meter_id not in self._running)
        for _, meter_id in due[:capacity]:
            slot = self._slots[meter_id]
            slot.due_at = None
            self._attempt_id += 1
            context = AttemptContext(slot.plan, self._attempt_id, slot.retry_index, now)
            task = asyncio.create_task(self._execute(context, slot.epoch, slot.provisional))
            active = _Active(slot.epoch, task)
            self._running[meter_id] = active
            task.add_done_callback(lambda completed, key=meter_id, owner=active: self._done(key, owner, completed))
        return min(len(due), capacity)

    def _done(self, meter_id: str, owner: _Active, completed: asyncio.Task[None]) -> None:
        if self._running.get(meter_id) is owner:
            del self._running[meter_id]
        error = completed.cancelled() or completed.exception() is not None
        if error and self._current(meter_id, owner.epoch):
            # Unexpected scheduler/adapter exceptions must not strand a slot.
            slot = self._slots[meter_id]
            slot.last_status, slot.last_reason = "failed", "scheduler_error"
            slot.consecutive_failures += 1
            slot.retry_index, slot.provisional = 0, None
            slot.due_at = self._now() + slot.plan.interval_seconds
        self._wake.set()

    async def _execute(self, context: AttemptContext, epoch: int, provisional: Any) -> None:
        meter_id = context.plan.meter_id
        current = GuardedLease(lambda: self._current(meter_id, epoch),self._lease_lock)
        frames: list[CapturedFrame] = []
        total_bytes = 0
        evaluation = None
        status: Literal["accepted", "rejected", "provisional", "failed"] = "failed"
        reason, retryable = "prepare_error", True
        try:
            if not current():
                return
            try:
                prepared = await _bounded(self._prepare(context), self._limits.prepare_timeout_seconds)
            except TimeoutError:
                raise AttemptFailure("prepare_timeout") from None
            if not current():
                return
            if not isinstance(prepared, PreparedAttempt) or prepared.generation != context.plan.generation:
                raise AttemptFailure("snapshot_stale", retryable=False)
            context = replace(context, prepared=prepared)
            reason, retryable = "capture_error", True
            for index in range(context.plan.frames_per_attempt):
                if not current():
                    return
                try:
                    frame = await _bounded(self._capture(context, index), self._limits.capture_timeout_seconds)
                except TimeoutError:
                    raise AttemptFailure("capture_timeout") from None
                if not current():
                    return
                if not isinstance(frame, CapturedFrame):
                    raise AttemptFailure("invalid_frame", retryable=False)
                total_bytes += frame.size_bytes
                if frame.size_bytes > self._limits.max_frame_bytes or total_bytes > self._limits.max_attempt_bytes:
                    raise AttemptFailure("frame_budget", retryable=False)
                frames.append(frame)
            if not current():
                return
            reason, retryable = "evaluation_error", False
            try:
                evaluation = await _bounded(self._evaluate(context, tuple(frames), provisional),
                                                    self._limits.evaluation_timeout_seconds)
            except TimeoutError:
                raise AttemptFailure("evaluation_timeout") from None
            if not current():
                return
            if not isinstance(evaluation, Evaluation):
                raise AttemptFailure("invalid_evaluation", retryable=False)
            status, reason, retryable = evaluation.status, evaluation.reason, evaluation.retryable
        except asyncio.CancelledError:
            if not current():
                raise
            reason, retryable, evaluation = "adapter_cancelled", True, None
        except AttemptFailure as failure:
            reason, retryable = failure.reason, failure.retryable
            evaluation = None
        except Exception:
            # Callback exceptions may contain credentials, paths or image data.
            # Do not expose their untrusted details in scheduler outcomes.
            evaluation = None
        if not current():
            return
        outcome = AttemptOutcome(context, status, reason, self._now(), tuple(frames), evaluation, retryable)
        recorded = False
        try:
            if current():
                recorded = await _bounded(self._record(outcome, current), self._limits.record_timeout_seconds) is True
        except asyncio.CancelledError:
            if not current():
                raise
        except Exception:
            pass
        if not current():
            return
        slot = self._slots[meter_id]
        slot.last_status = status if recorded else "failed"
        slot.last_reason = reason if recorded else "record_unconfirmed"
        if recorded and status == "accepted":
            slot.consecutive_failures = 0
        elif not recorded or status in ("rejected", "failed"):
            slot.consecutive_failures += 1
        slot.provisional = evaluation.provisional if recorded and status == "provisional" and evaluation else None
        now = self._now()
        if recorded and retryable and context.retry_index < slot.plan.retry_count:
            slot.retry_index = context.retry_index + 1
            backoff = min(slot.plan.retry_delay_seconds * (2 ** context.retry_index),
                          self._limits.max_retry_delay_seconds, slot.plan.interval_seconds)
            slot.due_at = now + backoff
        else:
            slot.retry_index = 0
            slot.due_at = now + slot.plan.interval_seconds

    async def wait_idle(self) -> None:
        """Wait for currently dispatched tasks; does not dispatch future work."""
        while self._running:
            tasks = tuple(active.task for active in self._running.values())
            await asyncio.wait(tasks)
            await asyncio.sleep(0)  # let done callbacks release their slots

    async def _wait_until(self, deadline: float | None) -> None:
        if deadline is None:
            await self._wake.wait()
            return
        wake = asyncio.create_task(self._wake.wait())
        async def sleep_until() -> None:
            await self._clock.sleep(max(0.0, deadline - self._now()))
        clock = asyncio.create_task(sleep_until())
        try:
            done, _ = await asyncio.wait((wake, clock), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in (wake, clock):
                if not task.done():
                    task.cancel()
            await asyncio.gather(wake, clock, return_exceptions=True)

    async def run(self) -> None:
        """Run an event-driven loop; no per-meter sleeper or missed-work queue."""
        if self._runner_active:
            raise RuntimeError("scheduler is already running")
        self._runner_active = True
        try:
            while not self._closed:
                self._wake.clear()
                self.dispatch_due()
                if not self._closed:
                    await self._wait_until(self.next_due_at())
        except asyncio.CancelledError:
            await self.close(grace_seconds=0.0)
            raise
        finally:
            self._runner_active = False

    async def close(self, grace_seconds: float = 5.0) -> bool:
        """Stop permanently; return False if a callback did not exit in time."""
        _seconds(grace_seconds, 0.0, 60.0, "shutdown grace")
        with self._lease_lock:
            self._closed = True
            self._wake.set()
            tasks = tuple(active.task for active in self._running.values())
            for task in tasks:
                task.cancel()
        if not tasks:
            return True
        _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
        return not pending
