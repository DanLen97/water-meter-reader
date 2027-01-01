# Water Meter Reader

A lightweight, self-hosted water meter reader for mechanical water meters. The project is intended to acquire still images from compatible HTTP cameras, recognize configured digits and optional analog dials locally, validate physical meter readings conservatively, and optionally publish confirmed meter displays to Home Assistant via MQTT.

The reader runs as a standalone Docker/Compose service with a local browser setup and diagnostic interface. It does not depend on Home Assistant or an external recognition service for local reading. An experimental Home Assistant OS app uses the same implementation.

## Quick start

1. Install Docker with Compose.
2. From the repository directory, run `docker compose up --build --wait`.
3. Open <http://127.0.0.1:8080/> and configure your camera and meter. Home Assistant is disabled by default (globally and for each new meter). Local diagnostics work without MQTT.

For the local V2 roller model, use the [verified model-package setup](docs/development.md#local-v2-model-package). The exact approved V2 package permits normal guarded local measurement attempts for eight confirmed rollers without dials, subject to the model, clock and consensus policy. Home Assistant output still requires separate explicit opt-in. See the [model card](docs/model-card.md) and [training recipe](docs/model-training.md) for model evidence and provenance. See [compatible local model package contracts](docs/model-packages.md) for alternative diagnostic models.

## Optional V3 shadow comparison

For the exact locally supplied V3 Einzelwalzen experimental model, the [shadow comparison guide](docs/v3-shadow.md) describes optional inspection of the same captured images alongside V2 in history. V3 cannot confirm measurements or publish to Home Assistant. It is disabled by default; no model is bundled.

## Optional demo camera

Start a synthetic standalone JPEG camera for setup and testing without a physical meter. See [the demo camera guide](docs/demo-camera.md) for standalone startup, Reader integration and deterministic settings.

## Home Assistant OS app (experimental)

The [Home Assistant OS app](water_meter_reader/DOCS.md) runs locally through administrator-only authenticated ingress, without a published host port or required Home Assistant API access. Configuration, readings and diagnostics persist in the app's private data. The optional exact V2 model uses the same restricted operational policy. Acquisition and Home Assistant inclusion remain off by default.

The exact local build of revision `b864db2` was installed and tested on an isolated amd64 HA OS 19.0 instance. See the [HA OS qualification and remaining checks](docs/haos-qualification.md). No public registry image has been released, and arm64 and real-meter qualification are still outstanding. Developers can [stage the committed local app](water_meter_reader/DOCS.md#development-and-release) for a disposable HA OS test system.

## Project status

The MVP is in development. The local workspace supports camera sources, snapshot tests, calibrated JPEG references, provisional region suggestions and digit/dial candidate diagnostics. The meter overview keeps confirmed physical readings, unconfirmed optical hints, recent diagnostic images and attempt status distinct; history retains the corresponding local reading and attempt records.

Explicitly enabled meters can run bounded scheduled measurement attempts or request a new attempt from the overview with **Measure now**. This request follows the same acquisition, clock and recognition qualification checks, and is not a confirmed measurement. Meter management supports rename, configuration and pause/resume. Deleting a meter requires explicit confirmation, removes its associated local records and images without deleting shared camera sources, and is blocked while global Home Assistant output is enabled or the meter still owns retained MQTT topics. Complete previously authorized cleanup separately before deletion.

The project’s first replaceable local AI candidate, V2, can be installed from a separately supplied, verified ONNX model package. Explicit stock OCR diagnostic comparison remains available; no model is downloaded or bundled automatically. The reviewed local V2 policy supports guarded reading acceptance for exactly eight confirmed rollers, with independent captures, complete static-reading agreement, confirmed calibration, a correctly synchronized host clock and existing plausibility/consensus checks. Other packages, dials and incomplete or uncertain evidence remain diagnostic-only. Optional MQTT discovery/output requires global enablement and per-meter inclusion and uses only proven accepted V2 values for current eligible configurations, never manual or optical suggestions. Owner-meter evidence remains limited; no general hardware reliability or billing accuracy claim. See the [synthetic release qualification and outstanding physical gates](docs/release-qualification.md). See the [local development and Docker startup guide](docs/development.md). See the [MVP specification](https://github.com/DanLen97/water-meter-reader/issues/1) and the [implementation tracker](https://github.com/DanLen97/water-meter-reader/issues).

Stable changes should be proposed through reviewed pull requests with passing tests. Development work is integrated on `integration/mvp`.
