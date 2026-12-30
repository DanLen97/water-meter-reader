# Water Meter Reader

A lightweight, self-hosted water meter reader for mechanical water meters. The project is intended to acquire still images from compatible HTTP cameras, recognize configured digits and optional analog dials locally, validate cumulative readings conservatively, and optionally publish confirmed totals to Home Assistant via MQTT.

The reader is planned as a standalone Docker/Compose service with a local browser setup and diagnostic interface. It does not depend on Home Assistant or an external recognition service for local reading.

## Project status

The MVP is in development. The current demo supports local camera sources, explicit snapshot tests, independently calibrated JPEG references, provisional region suggestions and local digit/dial candidate diagnostics. Explicitly enabled meters can run bounded scheduled diagnostics, and local history distinguishes accepted readings from rejected attempts and manual baselines. No AI model is selected or bundled; explicit stock OCR diagnostic comparison remains available. Physical acceptance and production MQTT publication remain blocked until independent model, clock and real-meter qualification. Optional MQTT discovery/output is implemented behind the unqualified production gate. No hardware reliability claims yet. See the [synthetic release qualification and outstanding physical gates](docs/release-qualification.md). See the [local development and Docker startup guide](docs/development.md). See the [MVP specification](https://github.com/DanLen97/water-meter-reader/issues/1) and the [implementation tracker](https://github.com/DanLen97/water-meter-reader/issues).

Stable changes should be proposed through reviewed pull requests with passing tests. Development work is integrated on `integration/mvp`.
