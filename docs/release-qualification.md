# Release qualification (issue #11)

**Current status: general hardware reliability and release qualification are unverified.** The exact V2 operational policy allows restricted normal local readings and explicitly authorized accepted-value MQTT output; this is not broad hardware qualification.
The test below is a synthetic-only deployment preflight, not a production
acceptance or an accuracy claim. Existing recognition experiments use synthetic
calibration/held-out fixtures and explicitly report rejection; a representative
real target-meter validation set remains a separate evidence requirement.

## Run the isolated container test

Linux with a local Docker Engine/Compose, Python 3.12 and the development
requirements installed, plus the DejaVu Sans Bold font (Debian
`fonts-dejavu-core`). From a clean committed checkout:

```sh
python tests/release/qualify.py --requests 12 --interval 2
```

This builds **only the exact committed public allowlisted context** into an
independent temporary directory, forces a new random Compose project, named
volume and loopback port, refuses a non-local Docker endpoint, and ignores
ambient WMR/Compose settings and `.env` files. The fake camera is an internal
container serving only a newly generated JPEG. Nothing reads private project
captures, credentials, an existing database or a user-selected camera/MQTT
broker. The synthetic resources are removed afterwards. The built image may
remain available in Docker's local build cache.

The host needs outbound access for image/dependency downloads **at build time**;
the only supported optical inference in this preflight is explicitly requested
stock classical OCR. No AI model is selected, bundled or downloaded. Once built, the
reader does not require external OCR or network inference. Application
network/firewall restrictions still apply; the qualification script does not
modify host networking or firewalls.

The preflight tests a private Docker-camera snapshot, generated JPEG upload,
confirmed calibration, default no-model diagnostic (explicit null/unavailable
evidence), clear and blank eight-wheel explicit stock OCR, foreign Host and
Origin rejection, public camera address rejection,
credential redaction, no-store response headers, stale revision refusal and
persistence across a real container restart. Results contain aggregate status
counts and no diagnostic image payloads. Docker/HTTP failures stop the test;
no automatic acceptance or MQTT publishing is exercised by this resource script. The separate end-to-end synthetic integration test covers that lifecycle.

## Resource evidence

The default is a quick diagnostic stress smoke, not a real meter's observation
cadence. For an explicit slower cadence and a trial memory budget, for example:

```sh
python tests/release/qualify.py --requests 12 --interval 30 --memory-mib 250
```

The script measures the actual reader cgroup v2 `memory.current`, kernel
`memory.peak`, `cpu.stat usage_usec`, OOM-kill count and PID1 RSS; it reports
cold explicit stock OCR latency, median/max repeated HTTP timing, request throughput, sampled
steady memory and actual cgroup memory limit. Cgroup memory includes all reader
processes, cache, and small `docker exec` measurement overhead; RSS alone is
not a container total. `memory.peak` includes startup and cold inference.
A missing resource counter, mismatch with the requested cgroup memory cap, unexpected container restart, process failure, timeout or OOM invalidates the run.
A peak above 250 MiB is reported, not silently hidden. A single passing smoke
is not sufficient to claim the 150–250 MB target at production cadence.

The aggregate report includes the exact git revision, Docker image identity, Python and selected dependency versions, installed stock OCR version, architecture and logical CPU count,
limits, cadence, sample count, actual measurements and any failures. The sequence needs repeated idle/steady/cold and recovery measurements on the intended Linux host with the intended qualified recognition path, capture cadence and actual deployment limits.
Do not treat synthetic subset accuracy or model scores as hardware acceptance.

## CI synthetic qualification

The backend workflow has two separately bounded Docker steps. The first runs
the exact built reader image with network mode none, read-only root filesystem,
a 512 MiB/128-process cap and temporary writable memory-backed storage. Only
three exact committed public test files are mounted read-only. The synthetic
application lifespan test injects a controlled clock, generated images,
recognition qualification and a loopback-only fake MQTT broker. It checks
explicit enablement, accepted reading, rejection without a new water value,
broker outage with two durable accepted advances, latest-only recovery,
application-lifespan restart inside the disposable container and subsequent cumulative continuity. The resource harness separately restarts the actual reader container and verifies saved calibration persistence.
This is synthetic test qualification only and cannot enable production output.

The second launches the above isolated resource harness using six explicit
stock diagnostics at two-second spacing and a verified 512 MiB cgroup cap.
The JSON aggregate is printed in hosted CI logs. The 250 MiB peak comparison
is a warning flag, not a passed production resource target. No AI model is
loaded; a future selected model and real scheduled inference may change the
resource profile substantially. Hosted measurements are pending the exact
workflow run; a Windows or remote Docker endpoint does not count as this
Linux cgroup measurement.
## Scheduled synthetic qualification: exact policy and ordinary workload

The integrated `test_scheduled_release_qualification.py` test is deliberately
separate from model accuracy. It starts the demo camera's real HTTP JPEG handler
and the actual MQTT protocol test broker on ephemeral loopback ports. In a
temporary SQLite database the scheduler, registration, native window output
assignment, fixed-point consensus, transactional writer and MQTT worker execute
unchanged. A **test-only scripted tensor session and explicit synthetic host
clock** substitute for the exact external model/host qualification capability;
no weight artifact is loaded, no fixture mode is added to the application, and
none of the test readings authorize production output.

The expected synthetic sequence is 0.009 → 0.010 m³ (complete consecutive
values across a visible 9→0 roller carry; not a claim that the unqualified
phase head proves mechanical carry), conflicting complete captures rejected
with no new MQTT water value, independent recovery 0.011, then the native #49
complementary-roller policy 0.012. A further partial burst cannot chain from
that accepted result, including after worker/storage reconstruction. A new fully
qualified burst recovers at 0.013; while the fake broker is offline, 0.014 and
0.015 persist and only the latest is sent when MQTT returns. Restart may
republish the previously committed retained value, never a rejected candidate.
The test asserts exact durable sequence and provenance, MQTT Discovery's
`total_increasing` water semantics, no new rejected water value, and distinct
real HTTP exposures. Run it with the normal backend test dependencies:

```sh
python -m unittest discover -s tests -p test_scheduled_release_qualification.py -v
```

A second **actual whole-service Docker resource** preflight can measure the
normal unqualified scheduler instead of explicit diagnostic requests:

```sh
python tests/release/qualify_scheduled.py --attempts 3 --interval 30 --frames 2 --memory-mib 512
```

Use a clean committed checkout on a Linux host with local Unix-socket Docker.
It reuses the release harness's exact-commit build context, random project,
loopback API, fresh named volume, explicit memory cap and cgroup-v2
measurement validation. It exports only the committed synthetic demo server
into a bounded sidecar on the new private Docker network, with no camera port
published on the host. The ordinary Reader is HA-off and has no selected
model; the harness verifies independent snapshots, real scheduled rejection
and diagnostic retention, no accepted readings, no skipped measured attempts,
pause, and actual container restart persistence. The cadence is real regular
scheduling, without request-now acceleration; use e.g. `--interval 300`
for a representative five-minute deployment cadence. Reported latencies are
the scheduler's persisted monotonic attempt durations, not HTTP polling times.
Cgroup/CPU/throughput counters cover the whole Reader process and its workers,
including the bounded measurement polling overhead. A peak above 250 MiB
is reported explicitly. This only measures the **no-model scheduled
workload**. It is not representative of actual selected-model inference or an
independent qualification of the user's mini-PC.

### Separate selected-V2 local Docker resource evidence

A separately authorized Windows Docker run used the exact trusted local V2
model, the synthetic demo camera, no Home Assistant output, a 512 MiB Reader
cgroup cap, a real 30-second regular grid cadence, two frames per attempt and
zero retries. It completed three scheduled attempts over 75.4 seconds with 23
cgroup samples. All three attempts rejected with `unresolved_region`, retained
diagnostic images, and produced no accepted reading. Whole-Reader measurements:
122.02 MiB cgroup peak, 105.98 MiB median cgroup current, 8.35% mean of one CPU
core, 1745 ms median and 2225 ms maximum persisted attempt duration, and zero
OOM kills. The disposable project, network and synthetic volume were removed.
This is **selected-V2 local synthetic resource evidence only**, not the
no-model helper's benchmark, the intended mini-PC's measurements, or evidence
that V2 accurately reads a real or a synthetic water-meter face. Rejection here
is an observed workload outcome, never an accuracy pass. Do not select or tune a
model, change acceptance, or claim publication readiness from this result.

The full hardware-qualified test remains a separate operator-authorized run:
a verified explicit local model package (no private paths or weights in
Git/CI), CPU-only inference, owner-approved distinct real target samples with
separate calibration and holdout sets, a fresh isolated database and fake MQTT,
recorded host clock readiness, tested configured limits and actual cadence.
Repeat idle/cold/steady, reject/recover and restart on target hardware. Do not
change qualification or confidence thresholds to obtain a passing benchmark.
The synthetic semantic fixture cannot substitute for measured accepted correct
versus false-accept/rejection rates and physical carry/rollover accuracy.
Desktop/mobile DE/EN theme UI checks and independent security/spec review also
remain separately recorded release gates.

## Gates before release

1. Verify the hosted Docker synthetic acquisition/MQTT lifecycle and camera/upload/calibration/resource checks above against the exact release candidate. Keep synthetic qualification separate from physical evidence; the restricted V2 policy remains distinct from broad production qualification.
2. Desktop and mobile real-service UI in DE/EN, light/dark, restart, calibration,
   history and settings; no hidden network/device actions in diagnostics.
3. Independently labeled local real target-meter samples: use an owner-confirmed
   calibration set and separate held-out set, multiple independent captures,
   normal/fault/glare/shift/partial wheel and carry (including 9→0), optional
   dials and count boundaries. Record numerator/denominator for accepted correct,
   rejections, false accepts, maximum false jump and failure categories; no
   threshold/model tuning against the held-out set. If unavailable, keep
   hardware accuracy and production publication reliability unverified; do not claim a target accuracy.
   Real imagery, crops and labels remain private on the authorized local host,
   are never attached to CI artifacts, committed, or sent to external inference.
4. Actual representative scheduler cadence CPU/whole-service memory/throughput
   with fake MQTT and measured configured limits on target deployment hardware.
5. Independent standards/spec/security reviews of the exact final commit; all
   critical findings closed, including trusted-LAN/Host/origin/CSRF boundaries,
   no redirects or secret leaks, body/worker/storage bounds, MQTT fail-safe and
   restart lifecycle. Verify no runtime network dependency beyond explicitly
   configured camera and optional MQTT broker. A passing build is not signoff.
6. Update Docker setup, safe camera configuration, named-volume persistence,
   optional HA discovery, tested hardware limitations, diagnostics, calibration
   and recovery docs. Keep synthetic and hardware evidence separately labeled.

The separate user-approved local hardware qualification remains outstanding.
