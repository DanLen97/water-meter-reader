# Release qualification (issue #11)

**Current status: not qualified for hardware reading or automatic publication.**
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
no automatic acceptance or MQTT publishing is exercised by this prep script.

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
A missing resource counter, process failure, timeout or OOM invalidates the run.
A peak above 250 MiB is reported, not silently hidden. A single passing smoke
is not sufficient to claim the 150–250 MB target at production cadence.

Record the exact git revision, Docker build identity and exact installed classical OCR dependency versions, hardware CPU/arch,
limits, cadence, sample count, actual measurements and any failures. The
sequence needs repeated idle/steady/cold and recovery measurements on the
intended Linux host after the scheduler and MQTT integration are present.
Do not treat synthetic subset accuracy or model scores as hardware acceptance.

## Gates before release

1. Full actual Docker end-to-end scheduler flow with synthetic camera, known
   valid and rejected measurements, independent captures, deterministic retry
   and recovery, persistence, offline/reconnect and fake MQTT Discovery. Verify
   no baseline, diagnostic, rejected or stale value is published. Capture,
   scheduler and MQTT paths must be tested separately from this reference-only
   diagnostic preflight; adapt the harness once the final public API is merged.
2. Desktop and mobile real-service UI in DE/EN, light/dark, restart, calibration,
   history and settings; no hidden network/device actions in diagnostics.
3. Independently labeled local real target-meter samples: use an owner-confirmed
   calibration set and separate held-out set, multiple independent captures,
   normal/fault/glare/shift/partial wheel and carry (including 9→0), optional
   dials and count boundaries. Record numerator/denominator for accepted correct,
   rejections, false accepts, maximum false jump and failure categories; no
   threshold/model tuning against the held-out set. If unavailable, keep
   automatic production publication unverified; do not claim a target accuracy.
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
