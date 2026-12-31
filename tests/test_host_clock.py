"""Synthetic host clocks only; no real clock change, network, or meter inputs."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import unittest

from reader.host_clock import HOST_CLOCK_POLICY_ID, HostClockSampler
from reader.scheduler_runtime import ClockSample, _clock_continuous, system_sample

SECOND = 1_000_000_000
MS = 1_000_000
EPOCH = 1_800_000_000 * SECOND


class SyntheticClock:
    def __init__(self):
        self.mono = 10 * SECOND
        self.wall = EPOCH
        self.span = 2 * MS
        self.phase = 0
        self.override_wall = None
        self.auto_advance = 0

    def advance(self, elapsed, wall_elapsed=None):
        self.mono += elapsed
        self.wall += elapsed if wall_elapsed is None else wall_elapsed

    def monotonic_ns(self):
        if self.phase == 0:
            self.phase = 1
            time.sleep(0)  # make unsynchronized concurrent calls observable
            return self.mono
        if self.phase != 2:
            raise AssertionError("interleaved host clock sampling")
        result = self.mono + self.span
        self.phase = 0
        self.advance(self.auto_advance)
        return result

    def wall_ns(self):
        if self.phase != 1:
            raise AssertionError("unbracketed host wall sample")
        self.phase = 2
        time.sleep(0)
        if self.override_wall is not None:
            return self.override_wall
        return self.wall + self.span // 2

    def sampler(self, assume=True):
        return HostClockSampler(assume_synchronized=assume,
                                wall_ns=self.wall_ns, monotonic_ns=self.monotonic_ns)


class HostClockTest(unittest.TestCase):
    def setUp(self):
        self.clock = SyntheticClock()
        self.sampler = self.clock.sampler()

    def warm_up(self):
        samples = [self.sampler()]
        for _ in range(2):
            self.clock.advance(SECOND)
            samples.append(self.sampler())
        self.assertEqual([x.verified for x in samples], [False, False, True])
        self.assertTrue(self.sampler.ready)
        return samples

    def test_explicit_sync_assumption_and_warmup(self):
        self.assertEqual(HOST_CLOCK_POLICY_ID, "local-clock-continuity-v1")
        self.assertFalse(system_sample().verified)
        default = self.clock.sampler(assume=False)
        self.assertFalse(default.ready)
        for _ in range(4):
            self.assertFalse(default().verified)
            self.clock.advance(SECOND)
        self.assertEqual(default.reason, "host_sync_not_assumed")
        self.assertFalse(self.sampler.ready)
        self.assertEqual(self.sampler.reason, "warming_up")
        start = self.clock.wall
        start_mono = self.clock.mono
        first, second, third = self.warm_up()
        self.assertIsInstance(first, ClockSample)
        self.assertEqual(first.utc_ms, (start + MS) // MS)
        self.assertAlmostEqual(first.monotonic, (start_mono + MS) / SECOND)
        self.assertFalse(_clock_continuous((first, second, third)))
        self.clock.advance(SECOND)
        fourth = self.sampler()
        self.assertTrue(_clock_continuous((third, fourth)))

    def test_repeated_or_rapid_samples_do_not_qualify(self):
        for _ in range(10):
            self.assertFalse(self.sampler().verified)
        self.clock.advance(2 * SECOND)
        self.assertFalse(self.sampler().verified)  # only two distinct observations
        self.clock.advance(MS)
        self.assertTrue(self.sampler().verified)
        self.assertTrue(self.sampler.ready)

    def test_bounded_normal_slew_across_attempts(self):
        self.warm_up()
        for direction in (1, -1):
            for _ in range(8):
                self.clock.advance(300 * SECOND, 300 * SECOND + direction * 150 * MS)
                self.assertTrue(self.sampler().verified)
                self.assertEqual(self.sampler.reason, "host_continuity_observed")

    def test_initial_anchor_rejects_accumulated_small_steps(self):
        self.warm_up()
        self.clock.advance(SECOND, SECOND + 15 * MS)
        self.assertTrue(self.sampler().verified)
        self.clock.advance(SECOND, SECOND + 15 * MS)
        self.assertFalse(self.sampler().verified)
        self.assertEqual(self.sampler.reason, "wall_clock_discontinuity")

    def test_forward_jump_latches_failure_even_after_clock_returns(self):
        self.warm_up()
        lease = self.sampler.qualification_lease()
        self.clock.advance(SECOND, SECOND + 600 * MS)
        self.assertFalse(self.sampler().verified)
        self.assertEqual(self.sampler.reason, "wall_clock_discontinuity")
        self.clock.advance(SECOND, SECOND - 600 * MS)
        self.assertFalse(self.sampler().verified)
        self.assertFalse(lease())
        self.assertFalse(self.sampler.ready)
        # A new process starts with no proof of continuity and must warm up.
        fresh = self.clock.sampler()
        self.assertFalse(fresh().verified)
        self.clock.advance(SECOND)
        self.assertFalse(fresh().verified)
        self.clock.advance(SECOND)
        self.assertTrue(fresh().verified)

    def test_wall_backward_and_monotonic_backward_are_latched(self):
        self.warm_up()
        self.clock.advance(SECOND, -MS)
        self.assertFalse(self.sampler().verified)
        self.assertEqual(self.sampler.reason, "wall_clock_reversed")
        clock = SyntheticClock()
        sampler = clock.sampler()
        self.assertFalse(sampler().verified)
        clock.advance(-SECOND, SECOND)
        self.assertFalse(sampler().verified)
        self.assertEqual(sampler.reason, "monotonic_reversed")
        bracket = SyntheticClock()
        bracket.span = -MS
        sampler = bracket.sampler()
        self.assertFalse(sampler().verified)
        self.assertEqual(sampler.reason, "monotonic_reversed")

    def test_long_spacing_does_not_inflate_allowed_step(self):
        self.warm_up()
        self.clock.advance(24 * 3600 * SECOND)
        self.assertTrue(self.sampler().verified)
        self.clock.advance(24 * 3600 * SECOND, 24 * 3600 * SECOND + 200 * MS)
        self.assertTrue(self.sampler().verified)
        self.clock.advance(24 * 3600 * SECOND, 24 * 3600 * SECOND + 251 * MS)
        self.assertFalse(self.sampler().verified)
        self.assertEqual(self.sampler.reason, "wall_clock_discontinuity")

    def test_measured_uncertainty_abstains_without_resetting_anchor(self):
        self.warm_up()
        lease = self.sampler.qualification_lease()
        self.assertTrue(lease())
        self.clock.advance(SECOND)
        self.clock.span = 40 * MS
        self.assertFalse(self.sampler().verified)
        self.assertEqual(self.sampler.reason, "sample_uncertain")
        self.assertFalse(lease())
        self.clock.advance(SECOND)
        self.clock.span = 2 * MS
        self.assertTrue(self.sampler().verified)
        self.assertFalse(lease())  # no ABA resurrection
        self.assertTrue(self.sampler.qualification_lease()())
        # A wide sample still cannot erase a detectable persistent jump.
        self.clock.advance(SECOND, 2 * SECOND)
        self.clock.span = 40 * MS
        self.assertFalse(self.sampler().verified)
        self.clock.advance(SECOND)
        self.clock.span = 2 * MS
        self.assertFalse(self.sampler().verified)
        self.assertEqual(self.sampler.reason, "wall_clock_discontinuity")

    def test_invalid_nonfinite_or_implausible_samples_fail_closed(self):
        for invalid in (float("nan"), float("inf"), True, -1, 1 << 64):
            clock = SyntheticClock()
            sampler = clock.sampler()
            clock.override_wall = invalid
            with self.assertRaises(ValueError):
                sampler()
            self.assertFalse(sampler.ready)
            self.assertEqual(sampler.reason, "invalid_clock_sample")
            clock.override_wall = None
            self.assertFalse(sampler().verified)
        self.clock.wall = 0
        sample = self.sampler()
        self.assertFalse(sample.verified)
        self.assertEqual(self.sampler.reason, "implausible_wall_time")
        self.assertEqual(sample.utc_ms, 1)

        faulty = HostClockSampler(assume_synchronized=True,
                                  wall_ns=lambda: EPOCH,
                                  monotonic_ns=lambda: float("nan"))
        # A nonfinite monotonic source cannot produce a fabricated timestamp.
        with self.assertRaises(ValueError):
            faulty()
        self.assertEqual(faulty.reason, "invalid_clock_sample")
    def test_lease_guard_is_reentrant_and_serializes_revocation(self):
        self.assertFalse(self.sampler.qualification_lease()())
        self.warm_up()
        lease = self.sampler.qualification_lease()
        self.clock.advance(SECOND, SECOND + 500 * MS)
        started = threading.Event()

        def sample():
            started.set()
            return self.sampler()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with lease.guard():
                self.assertTrue(lease())
                self.assertTrue(self.sampler.ready)
                pending = pool.submit(sample)
                self.assertTrue(started.wait(timeout=2))
                self.assertFalse(pending.done())
            self.assertFalse(pending.result(timeout=2).verified)
        self.assertFalse(lease())
        self.assertFalse(self.sampler.qualification_lease()())

    def test_concurrent_samples_are_serialized(self):
        self.warm_up()
        self.clock.auto_advance = 10 * MS
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.sampler(), range(32)))
        self.assertTrue(all(x.verified for x in results))
        self.assertEqual(len(set(x.utc_ms for x in results)), len(results))
        self.assertTrue(self.sampler.ready)


if __name__ == "__main__":
    unittest.main()
