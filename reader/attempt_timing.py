"""Optional per-attempt elapsed stage measurements; never acceptance evidence."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import math

MAX_ATTEMPT_DURATION_MS = (1 << 53) - 1
STAGES = ("camera", "preparation", "recognition")
_CURRENT = ContextVar("attempt_stage_timer", default=None)


def valid_ms(value):
    return type(value) is int and 0 <= value <= MAX_ATTEMPT_DURATION_MS


def normalize_stages(value, duration_ms):
    """Fixed vocabulary, integer milliseconds; omit impossible optional data."""
    if (type(value) is not dict or not value or not valid_ms(duration_ms)
            or len(value) > len(STAGES) or not all(type(k) is str and k in STAGES for k in value)
            or not all(valid_ms(v) for v in value.values())
            or sum(value.values()) > duration_ms):
        return {}
    return {stage: value[stage] for stage in STAGES if stage in value}


class AttemptStageTimer:
    """One bounded accumulator for one reservation, including aborted stages.

    Uses exactly the scheduler's monotonic clock. Sampling failures only
    remove that stage from diagnostics. The timed block still runs normally.
    """
    def __init__(self, now):
        self._now = now
        self._seconds = {}
        self._invalid = set()
        self._active = False

    def _sample(self):
        try:
            value = self._now()
            return value if type(value) in (int, float) and math.isfinite(value) else None
        except Exception:
            return None

    @contextmanager
    def measure(self, stage):
        if self._active:
            yield  # nested work already belongs to the outer measured span
            return
        self._active = True
        start = self._sample()
        try:
            yield
        finally:
            # Do not let optional observation mask an adapter exception or
            # cancellation. Missing or discontinuous stage times stay unknown.
            try:
                end = self._sample()
                if start is None or end is None or end < start:
                    self._invalid.add(stage)
                elif stage not in self._invalid:
                    seconds = self._seconds.get(stage, 0) + (end - start)
                    if not math.isfinite(seconds) or not 0 <= seconds*1000 <= MAX_ATTEMPT_DURATION_MS:
                        self._invalid.add(stage)
                    else:
                        self._seconds[stage] = seconds
            except Exception:
                self._invalid.add(stage)
            finally:
                self._active = False

    def measured_ms(self, duration_ms):
        try:
            # Round down only after aggregation so separately displayed
            # stages cannot exceed the existing rounded attempt total.
            return normalize_stages({stage: math.floor(value*1000)
                                     for stage, value in self._seconds.items()
                                     if stage not in self._invalid}, duration_ms)
        except Exception:
            return {}


@contextmanager
def attempt_profile(timer):
    token = _CURRENT.set(timer)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def profile_stage(stage):
    """Used only by real optical stages; callers outside scheduler abstain."""
    timer = _CURRENT.get()
    return timer.measure(stage) if timer is not None else nullcontext()
