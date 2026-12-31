"""Conservative, process-local continuity for an explicitly trusted host UTC.

This is not independent UTC authentication. The operator must keep the host
clock synchronized; the caller opts into that assumption only for its approved
operational model policy. No clock is changed and no network is contacted.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from uuid import uuid4

HOST_CLOCK_POLICY_ID = "local-clock-continuity-v1"

# A broad plausibility envelope is not a time source. Nanosecond arithmetic
# avoids cumulative floating-point error and makes integer test clocks exact.
_MIN_UTC_NS = 1_577_836_800_000_000_000  # 2020-01-01 UTC
_MAX_UTC_NS = 4_102_444_800_000_000_000  # 2100-01-01 UTC (exclusive)
_MAX_COUNTER_NS = (1 << 63) - 1
_MAX_SAMPLE_SPAN_NS = 20_000_000
_JITTER_NS = 20_000_000
_MAX_PAIR_SKEW_NS = 250_000_000
_MAX_SLEW_PPM = 500
_WARMUP_NS = 2_000_000_000
_WARMUP_COUNT = 3


@dataclass(frozen=True)
class _Observation:
    wall_ns: int
    mono_ns: int
    uncertainty_ns: int


def _counter(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX_COUNTER_NS


def _skew_ns(first: _Observation, last: _Observation) -> int:
    return abs((last.wall_ns - first.wall_ns) - (last.mono_ns - first.mono_ns))


def _allowance_ns(first: _Observation, last: _Observation) -> int:
    return (_JITTER_NS + (last.mono_ns - first.mono_ns) * _MAX_SLEW_PPM // 1_000_000
            + first.uncertainty_ns + last.uncertainty_ns)


class HostClockSampler:
    """One bounded sampler for a process lifetime; callable as ClockSample.

    An invalid/discontinuous clock is latched unsafe. Correct the host's UTC
    before restarting the application; there is deliberately no in-process
    reset or automatic pass after a detected step. A wide sampling bracket
    merely abstains for that sample, preserving both comparison anchors.
    """

    def __init__(self, *, assume_synchronized: bool = False,
                 wall_ns=None, monotonic_ns=None):
        if type(assume_synchronized) is not bool:
            raise ValueError("Host synchronization assumption must be explicit")
        self._assume_synchronized = assume_synchronized
        self._wall_ns = time.time_ns if wall_ns is None else wall_ns
        self._monotonic_ns = time.monotonic_ns if monotonic_ns is None else monotonic_ns
        self._lock = threading.RLock()
        self._first: _Observation | None = None
        self._last: _Observation | None = None
        self._count = 0
        self._failure: str | None = None
        self._ready = False
        self._epoch = 0
        self._session = str(uuid4())
        self._reason = "warming_up" if assume_synchronized else "host_sync_not_assumed"

    @property
    def ready(self) -> bool:
        """Last observed qualification; does not sample or prove current UTC."""
        with self._lock:
            return self._ready

    @property
    def reason(self) -> str:
        """Bounded diagnostic reason, without clock values or external calls."""
        with self._lock:
            return self._reason

    def continuity_token(self):
        """Opaque session/epoch marker; only one continuously ready sampler qualifies.

        Restart, provider replacement, or loss of readiness forces a new
        independent optical anchor before context can use elapsed UTC.
        """
        with self._lock:
            return f"{self._session}:{self._epoch}" if self._ready else None

    def qualification_lease(self):
        """Revoke accepted/provisional commit on later loss of readiness (ABA-safe)."""
        from .scheduler import GuardedLease

        with self._lock:
            epoch = self._epoch
            permitted = self._ready
            return GuardedLease(
                lambda: permitted and self._ready and self._epoch == epoch,
                self._lock,
            )

    def _latch(self, reason: str) -> None:
        if self._failure is None:
            self._failure = reason
        self._abstain(self._failure)

    def _abstain(self, reason: str) -> bool:
        if self._ready:
            self._epoch += 1
        self._ready = False
        self._reason = self._failure or reason
        return False

    def _observe(self, observation: _Observation, span: int) -> bool:
        if self._failure is not None:
            return self._abstain(self._failure)
        if not _MIN_UTC_NS <= observation.wall_ns < _MAX_UTC_NS:
            self._latch("implausible_wall_time")
            return False
        if not self._assume_synchronized:
            return self._abstain("host_sync_not_assumed")
        prior = self._last
        if prior is not None:
            if observation.mono_ns < prior.mono_ns:
                self._latch("monotonic_reversed")
                return False
            if observation.wall_ns < prior.wall_ns:
                self._latch("wall_clock_reversed")
                return False
        if span > _MAX_SAMPLE_SPAN_NS:
            # Do not let a scheduling stall erase a previous good anchor.
            return self._abstain("sample_uncertain")
        if prior is not None:
            assert self._first is not None
            # The cap remains tight even after a long inactive interval.
            # A second, process-age anchor detects accumulating small steps.
            if (_skew_ns(prior, observation) > min(_MAX_PAIR_SKEW_NS,
                                                  _allowance_ns(prior, observation))
                    or _skew_ns(self._first, observation) >
                        _allowance_ns(self._first, observation)):
                self._latch("wall_clock_discontinuity")
                return False
        if self._first is None:
            self._first = observation
        if prior is None or observation.mono_ns > prior.mono_ns:
            self._count = min(_WARMUP_COUNT, self._count + 1)
        self._last = observation
        if (self._count < _WARMUP_COUNT
                or observation.mono_ns - self._first.mono_ns < _WARMUP_NS):
            return self._abstain("warming_up")
        self._ready = True
        self._reason = "host_continuity_observed"
        return True

    def __call__(self):
        # Lazy import keeps scheduler_runtime's existing public type and its
        # default non-operational clock independent of this opt-in module.
        from .scheduler_runtime import ClockSample

        with self._lock:
            try:
                before = self._monotonic_ns()
                wall = self._wall_ns()
                after = self._monotonic_ns()
            except Exception:
                self._latch("invalid_clock_sample")
                raise ValueError("Host clock observation failed") from None
            if not all(_counter(n) for n in (before, wall, after)):
                self._latch("invalid_clock_sample")
                # There is no honest timestamp to return. The scheduler
                # handles this as a failed attempt instead of inventing one.
                raise ValueError("Invalid host clock observation")
            if after < before:
                self._latch("monotonic_reversed")
                return ClockSample(wall // 1_000_000, after / 1_000_000_000, False)
            span = after - before
            middle = before + span // 2
            observation = _Observation(wall, middle, (span + 1) // 2)
            verified = self._observe(observation, span)
            return ClockSample(wall // 1_000_000, middle / 1_000_000_000, verified)
