# HA OS qualification (#14)

The experimental Home Assistant OS app was qualified for **local Supervisor packaging, administrator ingress, synthetic meter configuration and app-restart persistence** on one isolated amd64 test instance. This is not qualification of physical recognition, accepted readings, MQTT publication or a general Home Assistant release.

## Exact tested revision and platform

- App commit: `b864db2cc2406dd88e8996c619a163212bdde031`, staged using only exact committed public files. The staged fixture SHA-256 was `e0ec7382cd897a7ee9a6450ef4de06c2c433dbbd48656fe9d0b13840d6fb5022`.
- Home Assistant OS 19.0 (amd64 OVA), Supervisor 2026.12.4, Core 2026.12.4 (`qemux86-64`). Official release image integrity and signature were verified. The test ran under QEMU software emulation in an isolated VM, not the user's production Home Assistant or standalone reader.
- Actual Supervisor local build, install and start were successful. The package was built from the staged shared Dockerfile, not fetched from a project registry. No project image was published.

## Verified in the running app

| Check | Observed result |
| --- | --- |
| Supervisor local installation | App discovered, built, installed, and started as version `0.1.0`. |
| Admin ingress | Authenticated browser opened **Open Web UI** inside the actual Home Assistant ingress frame; root, JS/CSS/modules and meter API returned HTTP 200. |
| Anonymous/non-admin access | Anonymous and non-admin ingress API requests returned 401; the non-admin UI denied access and did not open an ingress frame. |
| Cross-origin intent and direct peer | A same-origin mutation missing the required intent header returned 403 with no state change; direct access from the guest host to the app port returned 403. |
| Isolation | No published host ports, no host network, no privileged/full-access mode or Home Assistant API permission; `SUPERVISOR_TOKEN` was absent from the container environment. Application Python ran with effective UID 10001. |
| Synthetic complete setup | Browser POST returned 201, confirmed six digit and four dial regions, a 1 mL resolution and explicitly confirmed manual baseline. The generated synthetic 640×300 JPEG was returned byte-identically with matching SHA-256. No configured camera, broker or model. |
| Actual app restart | **Supervisor app restart** preserved the same meter ID, configuration revision, exact reference JPEG digest, six/four geometry and confirmed baseline. Authenticated configuration/reference/reading GET requests returned 200. |
| Acceptance and publication gate | Acquisition and per-meter HA inclusion remained false; no accepted reading or acquisition attempt appeared. MQTT remained unqualified and inactive. |

## Startup health adjustment

The tested commit used a 3-second health timeout and 10-second start period. On slow software emulation, after Supervisor restarted the app, the first probes took 4.57 seconds (connection refused), 4.08 seconds (timeout), and 3.16 seconds (connection refused); the next succeeded in 1.55 seconds. The app then remained healthy with zero consecutive failures and ingress/persistence passed. This transient startup behavior is not a hardware performance claim. The first VM launch also exceeded its isolated memory cap during official Core extraction; a single bounded recovery completed installation. No production service was affected.

A follow-up changes **only** the HA OS Docker health check to a 90-second start period, 8-second probe timeout and 5-second socket timeout, keeping the 10-second interval and three finite retries. This accommodates slow Supervisor startup while still failing genuinely unavailable services after startup. The standalone Docker health policy is unchanged. The updated staged image is checked by the local synthetic image smoke; the real HA OS results above apply to `b864db2`, not to an unperformed second Supervisor VM qualification of the revised health timing.

## Remaining gates

- No arm64 build or real HA OS ARM hardware test was performed. No public image/app-store release is available yet.
- No real meter, camera, MQTT broker, selected ONNX model, reading accuracy, automatic acceptance or production publication was tested in the HA OS VM.
- Backup/restore, upgrades/migrations, other HA versions, external proxy configurations and target-hardware resource measurements remain unqualified. The restart check is persistence evidence only, not a backup/restore test.
- This historical HA OS VM test predates the restricted V2 operational policy. The newer exact V2 policy requires a correctly synchronized host and existing measurement gates; actual HA OS model inference/accepted reading and MQTT output were not demonstrated by this VM test.

Use the [app's local staging and release instructions](../water_meter_reader/DOCS.md) for controlled development. The synthetic committed-source container smoke (`python tests/release/haos_smoke.py`) verifies staged image construction, isolated ingress behavior, non-root startup and persistence without starting a real Home Assistant installation, publishing ports or accessing private data.
