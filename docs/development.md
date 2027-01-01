# Development – first runnable demo

This slice stores **demo configuration only**. All records have mode `demo`.
The first database initialization creates one synthetic meter with a sample
baseline of 12.345678 m³. A baseline is an editable demonstration value, not
an automatically recognized reading, confirmed production measurement or
consumption history. Optional camera test snapshots and independent demo
reference uploads are available; see [camera sources and references](camera-sources.md).
Guided calibration and independently editable steps are described in [reference calibration](calibration.md).
Local [region proposals and alignment](local-vision.md) and [saved-reference candidate diagnostics](roller-recognition.md) are available explicitly. [Scheduled acquisition](scheduler-runtime.md) is available only after persisted explicit enable and required calibration/source/baseline checks. Without the exact reviewed V2 model, the default optical evidence and clock remain unqualified for accepted readings. The exact package can use the normal restricted operational path described below; Home Assistant inclusion and global MQTT output remain off by default.

## Start with Docker Compose

From the repository root:

```sh
docker compose up --build --wait
```

Open <http://127.0.0.1:8080/>. The database is in the named volume
`reader-data` (Compose may prefix its project name). `docker compose down`
stops the service without deleting this volume; `docker compose up -d`
starts it again and preserves the meter IDs and configuration. Do not use
`down --volumes` unless you deliberately want to erase the demo database.

## Application version

The bottom of the navigation shows the installed code version. The version is independent of model/recipe IDs and the package.json version of the UI test harness. Every runtime-changing pull request must increment the app version: patch for compatible bug fixes, minor for compatible features, major for incompatible changes. Before committing, use:

```sh
python tools/version.py bump patch --note "Describe the fix"
# or bump minor / bump major
python tools/version.py check
```

The helper synchronizes the UI, HAOS manifest, Docker build version and changelog. CI checks the exact next SemVer step relative to the PR base and rejects missing bumps for runtime changes or inconsistent metadata. Documentation/test-only changes may keep the existing version. A version bump does not publish an image or imply physical qualification.

## Workspace links and browser history

The address bar identifies the selected meter and tab, including the active
configuration step. Copy the current link or reload to return to the same
view. The browser's Back and Forward buttons navigate these views; global
Home Assistant settings have their own link. The fragment works both
standalone and under the existing authenticated HA ingress mount. Missing or
unknown meter links fall back to the first accessible meter, or the empty
workspace when there are none. Navigation does not save or confirm anything.
The new-meter route opens a fresh wizard after reload; unsaved wizard data
is not stored in the URL or restored by browser history. In-flight explicit
writes keep their existing navigation guard.

## Local V2 model package

The selected experimental roller model is **own-window-rollover-v2**. The
runtime supports interchangeable local packages implementing the versioned
`wheel-window-v1` contract. The model weights are not embedded in the
repository or image and there is no remote inference or automatic download.

1. Obtain the two-file trusted V2 package (`manifest.json`, `model.onnx`)
   separately. The [model card](model-card.md) describes the candidate,
   exact artifact checksum, training provenance and limitations.
2. Place the two files in a dedicated local directory that the container's
   non-root user can read. Do not mount training images, datasets, or other
   private files in this directory. The trusted manifest SHA-256 for V2 is
   `54c5160fc161d955096e4ae972bcd32832160bfc3a92ba0708e269f670dda970`.
3. Configure the absolute directory and trusted manifest hash in a local
   `.env` file (adapt the example path to your system):

   ```dotenv
   WMR_WINDOW_MODEL_PACKAGE_DIR=/absolute/path/to/own-window-rollover-v2
   WMR_WINDOW_MODEL_MANIFEST_SHA256=54c5160fc161d955096e4ae972bcd32832160bfc3a92ba0708e269f670dda970
   ```

4. Start the service with the additional read-only model bind mount:

   ```sh
   docker compose -f compose.yaml -f compose.window-model.yaml up --build --wait
   ```

5. Ensure the host clock is correctly synchronized (for example via its normal
   NTP configuration). Open the dashboard and complete calibration of exactly
   eight physically ordered rollers with no dials, confirm the manual baseline
   and enter the actual maximum flow. Verify V2 identity using the explicit phase
   test; that test never accepts a reading. In Operation, explicitly enable
   scheduled measurements if ready. The overview identifies the reviewed V2
   policy and clock-readiness state. Other layouts or packages remain diagnostic.
   Absent, corrupt or incompatible packages are unavailable; stock comparison
   remains explicit and is never an automatic fallback.

The adapter verifies the manifest and artifact, then sends only the verified
model bytes to a dedicated CPU-only subprocess. It accepts fixed-size grayscale
windows and returns fixed-size finite tensors through bounded binary pipes.
Startup (including a synthetic contract smoke test) is limited to 12 seconds;
each inference is limited to 3 seconds or the remaining diagnostic deadline,
whichever is shorter. The official Linux runtime enforces a 768 MiB worker
virtual-address-space limit (including native libraries), with one inference
thread. Windows development is time-bounded only; it is not the supported
production deployment. A timeout, malformed response or failed worker closes
the subprocess and marks phase inference unavailable until service restart,
without retrying or falling back. Shutdown terminates the worker. This is
resource isolation for a **trusted** local model, not an arbitrary untrusted
code sandbox; there is no remote inference or model-path access from requests.
The exact manifest and artifact activate the built-in restricted policy
`own-window-rollover-v2-static-burst-v1` for explicitly enabled meters with
exactly eight confirmed rollers and no dials. The host clock must actually be
correctly synchronized; the local clock-continuity policy adds warm-up and
monotonic safeguards, not an external proof of synchronization. New meter settings default to two independent images per attempt and one retry;
existing saved settings remain unchanged. Eight uniquely assigned roller centers,
raw digit evidence of at least 0.9 per roller, exact agreement
between independent complete static reads, current alignment and all existing
consensus, timing, configuration and plausibility gates is required. Failed
checks retain only diagnostic evidence, including raw optical hints where
available; accepted values and their retained image pairs are distinct. Raw
model scores are not calibrated accuracy probabilities. Keep the camera rigidly
mounted and provide sharply visible static details outside the changing
rollers; poor texture, glare or movement can cause rejection. Home Assistant
output is optional and separately enabled globally and per meter; only proven,
current eligible accepted values can publish.
Changing to a new compatible model requires a separate local
package, trusted manifest hash and a service restart. A model with a different
tensor contract requires a new adapter, without changing the UI or domain
logic. Any replacement must be independently qualified; see
[release qualification](release-qualification.md). To remove the candidate,
stop the model-enabled Compose deployment (without deleting its volume), and
restart with just `compose.yaml`.

## Bounded local retention

Set these optional values in the deployment's local `.env` file (or process
environment for a direct, non-Compose launch), then recreate the service.
The defaults are intentionally bounded:

| Setting | Default | Allowed |
| --- | ---: | ---: |
| `WMR_HISTORY_COUNT` | 1000 | 1–10000 per meter |
| `WMR_ATTEMPT_COUNT` | 200 | 1–1000 per meter |
| `WMR_DIAGNOSTIC_COUNT` | 10 | 0–50 image pairs per meter |
| `WMR_DIAGNOSTIC_TOTAL_BYTES` | 67108864 | 0–134217728 total JPEG bytes |

Zero diagnostic count or byte budget disables retained images. Invalid
values prevent startup. Lowering a limit prunes retained history/attempts
or images transactionally on next startup and subsequent attempts; do not
reduce limits if you want to keep those records. The latest accepted state
and manual baseline are never pruned by these limits. SQLite may reuse
deleted pages rather than immediately shrink its file; this is not secure
erasure. See [reading persistence and history](reading-store.md).

The Docker build context uses a default-deny allowlist of exact public runtime
files. Local prototypes, credentials, data/photos and unexpected files inside
source directories are excluded. If a later feature adds a runtime file, add
its exact public path to `.dockerignore` and the context policy test; CI also
checks Docker's real context handling with synthetic private canaries.

The service runs as UID/GID 10001 in a non-root container with a read-only
root filesystem and its named volume writable. The default published port
binds to the loopback interface on current Docker Engine versions. Versions
earlier than 28.0.0 had a [same-L2-network localhost publishing caveat](https://docs.docker.com/engine/network/port-publishing/):
other hosts on the same local link could reach a localhost-published port.
Use Docker Engine 28.0.0 or newer and verify isolation with appropriate
firewall rules; do not assume an older Engine's loopback binding is private.
To access from a trusted private LAN,
explicitly set `WMR_BIND_ADDRESS` to the server's private IP address in a
local `.env` file (example address, replace with your server's actual address):

```dotenv
WMR_BIND_ADDRESS=192.168.1.50
WMR_PORT=8080
# Optional exact DNS hostnames; leave empty when using the private IP.
WMR_ALLOWED_HOSTS=water-reader.local
```

Do not bind to a public address, set up router port forwarding, or expose
the service on the Internet. This is intentionally a **no-login** application;
any client that can directly connect to its trusted address can read and
modify demo configuration. It is not a security boundary against other
clients on that network. Verify the host firewall and private-network
access before enabling LAN access. It does not configure your router or
firewall itself.

The service restricts Host headers to localhost, loopback/private/link-local
literal addresses, or exact DNS names explicitly configured in
`WMR_ALLOWED_HOSTS` to reduce DNS-rebinding risk. Browser mutations require
JSON and reject explicit foreign origins or a cross-site fetch marker; no
CORS permission is returned. CLI clients can omit Origin. These protections
are not authentication. Use direct trusted-LAN access; proxy headers are
disabled in the supplied Uvicorn deployment. A reverse proxy can replace
the original Host header with its upstream hostname (see
[NGINX proxy header behavior](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header))
or terminate HTTPS, which changes the scheme visible to the application.
That can bypass Host-based safeguards or break same-origin mutations.
Proxy deployment is unsupported here: do not expose this service publicly,
and do not enable forwarded headers or loosen the checks to make a proxy
work. If you independently deploy a private proxy, it must validate the
original Host at its ingress, preserve the expected Host, enforce access
controls/authentication itself, and reject untrusted requests before they
reach the reader. These protections are not configured by this project.

## Local development

Python 3.12:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
uvicorn reader.app:app --host 127.0.0.1 --port 8080 --no-proxy-headers --no-access-log
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. The
default local database is `data/reader.sqlite3`; override with the environment
variable `WMR_DATABASE` for an isolated development run. CI runs public API
behavior tests, then builds and starts the Compose service and smoke-checks
the served workspace and demo API.

Browser regression tests use a development-only pinned Playwright dependency. CI runs both mocked API browser cases and an actual loopback service with a temporary SQLite database, including process restart. To run locally with Node.js 20+ and the Python runtime environment above:

```sh
npm ci
npx playwright-core install chromium
npm test
npm run test:service
```

The target full-service resource goal remains approximately 150–250 MB RAM
on a server with about 2 GB total RAM, not a measured guarantee. This demo
does not establish the target-host autonomous recognition, scheduled acquisition or multi-meter
workload. Those must be measured independently before claiming target-host
resource usage or hardware accuracy.

## Current API

All mutation requests have `Content-Type: application/json`.
The service caps JSON request bodies at 8 KiB and the demo collection at
1,000 records. Meter IDs are stable UUIDs; renaming does not change IDs.
The name is normalized using the browser's ECMAScript whitespace trimming
rules (including U+FEFF); raw control characters and lone surrogates are
rejected. The remaining name must contain 1–100 Unicode code points.
The baseline is `null` or an unsigned decimal string using `.` with zero
through six decimal places, e.g. `"12.345678"`. JSON numbers, exponents, signs,
locale commas, and excess precision/range are rejected. Responses return
canonical decimal strings without unnecessary trailing zeroes. The storage
unit is the integer millilitre (1 m³ = 1,000,000 mL) up to the signed
64-bit SQLite maximum, 9223372036854.775807 m³. Neither parsing nor formatting
uses binary floating point.

| Method | Path | Request / result |
|---|---|---|
| GET | `/healthz` | `{"status":"ok"}` once application startup has succeeded |
| GET | `/api/v1/meters` | `{"meters":[record, ...]}` |
| GET | `/api/v1/meters/{id}` | Record or 404 |
| POST | `/api/v1/meters` | `{"name":"Demo","baseline_m3":null}`, returns record with 201 |
| PATCH | `/api/v1/meters/{id}` | Partial settings including nullable camera `source_id`; omitted values preserved, returns record |

Record example:

```json
{"id":"00000000-0000-4000-8000-000000000001","name":"Demo meter","mode":"demo","baseline_m3":"12.345678","source_id":null}
```

Unknown fields (including an attempted mode change) and ambiguous JSON
are refused. A missing row returns 404; an invalid field/body 422;
untrusted host 400; foreign origin 403; unsupported content type 415;
oversized body 413. Controlled validation errors return a JSON
`{"detail":"..."}` message without echoing the submitted values.

## Future public behavior seams (design contract, not implemented)

These are the three approved testing seams. The first demo slice implements
the third seam's configuration persistence only. The names below describe
the behavioral boundary, not a promise of internal classes or persistence
schemas before the next tickets.

1. **Picture plus confirmed calibration → frame candidate/evidence.** An
   acquisition identifies meter/source and capture time; the confirmed
   calibration is versioned independently of suggestions. Candidate volume,
   if all configured components are readable, is integer millilitres at the
   configured resolution. Preserve component uncertainty, carry/ambiguity,
   geometry/alignment quality and diagnostic rejection information. A
   candidate is neither a reading nor permission to publish.
2. **Attempt (bounded burst) plus current confirmed history → decision.**
   The attempt groups actual captured candidates; an attempt ID, timestamps,
   evidence and rejection reason are distinct from the last confirmed
   reading. A successful decision stores raw display and continuous
   cumulative volume (both exact integers) and actual observation time
   atomically; rejected attempts preserve last confirmed state. Manual
   baseline/replacement is a separate auditable action, never an OCR guess.
   Production MQTT can observe only a newly accepted or explicitly eligible
   valid production reading after opt-in; demo state cannot enter it.
3. **UI/configuration commands → persisted settings and observable state.**
   Explicit per-meter configuration has stable identity, independent of
   display name. Future source, calibration, operation and integration
   settings need separate validation; ordinary UI response/diagnostics
   must not expose credentials. The latest candidate/attempt status cannot
   be confused with the last confirmed reading. Demo/API records are
   deliberately not production reading history.

Future implementation must maintain the source, candidate, attempt,
confirmed-reading and manual-baseline distinctions across restart and
retention. No unsupported or missing data is converted into a guessed
reading or published as a confirmed total.
