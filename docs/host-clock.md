# Operational host clock continuity

The local host-clock policy ID is `local-clock-continuity-v1`. Its
`HostClockSampler` is an explicitly selected in-process clock provider, not
an independent UTC authority. **The host's UTC must already be correctly
synchronized** by the operator's usual operating-system time service before
starting the reader. The reader does not contact an NTP server, change the
host clock, query external time services, infer elapsed time from photo
metadata, or adjust an observed timestamp. A plausible date alone is
not proof of correct UTC.

The default `system_sample` remains unverified. Only the reviewed operational
model composition should select a single `HostClockSampler(assume_synchronized=True)`
for its process lifetime. The constructor defaults to false. The sampler
returns the existing `ClockSample` interface and does not change the
scheduler, recognition, consensus, persisted enables, or output qualification.
The runtime's independent burst clock-continuity check (250 ms elapsed UTC
versus monotonic discrepancy across the burst) remains required.

## Observations and failure policy

* Each UTC read is bracketed with two monotonic nanosecond reads. The
  reported UTC is the actual OS UTC (truncated to milliseconds); the
  monotonic coordinate is the bracket midpoint. The width must be at most
  20 ms, bounding sampling uncertainty. Checks use integer nanoseconds.
  The date must be in the broad 2020–2100 UTC plausibility envelope; this
  does not establish synchronization.
* Warm-up needs three distinct valid samples spanning at least two seconds.
  Samples before completion return unverified; the first attempt can
  therefore be diagnostic-only. A later normal attempt/retry can qualify.
* The sampler compares each valid pair against the immediately preceding
  valid sample across attempts and meters, and against the original valid
  process anchor. It allows 20 ms of jitter plus both bracket uncertainties
  and at most 500 ppm of gradual UTC slew relative to monotonic elapsed time.
  The adjacent-pair bound is additionally capped at 250 ms, even across a
  long idle gap. The original process anchor prevents accumulating small
  steps beyond the cumulative slew bound. A large correction can therefore
  require operator intervention even when intentional.
* Backward UTC or monotonic observations, implausible time, invalid clock
  reads, or a discontinuity beyond these thresholds latch unverified for
  the lifetime of that sampler. The operator must correct synchronization
  and restart the service. There is no automatic trust reset, fabricated
  timestamp, or silent adjustment. A bracket wider than 20 ms abstains
  without erasing the comparison anchors; a later precise continuous
  observation may restore readiness. Invalid data which cannot honestly
  form a clock sample raises instead of inventing a time.
* `ready` and `reason` expose the last observed local qualification under
  the same lock, without initiating a clock read. A `qualification_lease()`
  can guard a reviewed commit; loss of readiness revokes earlier leases
  irreversibly even if a later precise sample restores readiness. The guard
  shares the observation lock, so revocation and its protected commit
  cannot race. Readiness is not a freshness proof between samples.

This is necessarily a bounded local policy, not proof against an initially
wrong but stable host clock, a discontinuity hidden entirely between
observations, or time changes while the application process is stopped.
On restart the sampler starts unverified and repeats warm-up. It does not
rewrite accepted history or reconstruct elapsed time during downtime.
Correctly synchronized host UTC is the explicit trust prerequisite across
restarts. The existing persisted capture/time watermark, strictly increasing
observed timestamps, flow plausibility, and long-gap corroboration gates
remain independently authoritative; a clock sample never bypasses them.

No network, private photos, or live meter are needed for qualification-policy
tests. The synthetic suite covers the synchronization assumption, warm-up,
ordinary bounded slew, cumulative and pairwise discontinuities, long idle
spacing, invalid/read-uncertain samples, persistent failures, restart
warm-up, concurrent sampling and the revocation lease.
