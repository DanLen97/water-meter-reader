# Operation

The app requires Home Assistant Core 2026.12 or newer and a supported 64-bit architecture. Start the app explicitly and select **Open Web UI**. The Home Assistant login and administrator-only ingress protect the interface. Do not expose port 8080, add a reverse proxy directly to the container, turn off protection mode or add API privileges. The app expects the Supervisor's internal ingress connection and same-origin browser requests. Use Home Assistant's usual external URL or reverse proxy only if it preserves the browser Host/protocol correctly.

SQLite configuration, calibration references, existing history and bounded diagnostics are stored in the private persistent `/data` volume. The app's own public configuration directory is mounted read-only at `/opt/wmr-model-package` solely for optional model files. It does not mount Home Assistant's own configuration, credentials or other apps' files. Back up the app using Home Assistant's normal backup tools before upgrading. An uninstall that deletes app data is not a migration or backup.

## Optional model

Leave `model_manifest_sha256` empty for the default no-model state. The explicit stock diagnostic stays available independently. To enable a trusted compatible window model, place only `manifest.json` and `model.onnx` in this app's public configuration directory, readable by UID 10001, then set the exact manifest SHA-256 in the app options (64 lowercase hexadecimal characters) and restart. The reader verifies both bounded files before starting the isolated CPU worker. It never downloads model weights. A missing, invalid, mismatched or failed package remains unavailable; stock is not used as an automatic fallback. Remove the hash and restart to disable it. A model package can be replaced only by deliberately supplying its files and new trusted digest.

The exact reviewed V2 package participates in normal scheduled measurement attempts after the meter is explicitly enabled. It can accept readings only for eight confirmed physically ordered rollers without dials, with a correctly synchronized host clock, warm-up/continuity, complete independent static agreement and existing calibration/consensus/plausibility checks. Unknown packages and unsupported layouts remain diagnostic. Raw candidates are never accepted readings or billing evidence. MQTT remains off by default; separately enable global output and meter inclusion only when intended, and only proven accepted V2 values on eligible current configurations can publish. No general physical accuracy claim.

## Development and release

The repository's `water_meter_reader` app metadata identifies the release image `ghcr.io/danlen97/water-meter-reader-haos` with the tag from `config.yaml`. `VERSION` below is the current checked source version. A production app-store install requires that exact tagged image to have been built, checked and published first. No registry image is presumed available before that release. The image is assembled from the root `Dockerfile`'s `haos` target; the default standalone target is unchanged. For a local image test on a developer machine, from the repository root:

```sh
VERSION=$(python tools/version.py check)
docker build --target haos --build-arg BUILD_ARCH=amd64 \
  --build-arg BUILD_VERSION="$VERSION" -t wmr-haos:local-test .
```

For a local Supervisor development installation without a registry, stage the exact public build context in a new directory named `water_meter_reader`:

```sh
python tools/stage_haos_app.py ./data/local-apps/water_meter_reader
```

Copy that generated directory into the local app directory of a disposable HA OS test system (not the user's production installation), reload the app store, then install the local app. The staging tool reads the committed `HEAD` revision by default (or an explicit `--revision`), never dirty or untracked working-tree files. Commit and review changes before staging. The staged config omits the registry `image`, causing Supervisor to build the shared runtime from that folder; the appended final Dockerfile stage selects `haos`. No source code copy is maintained in Git, and no private data/model is staged. A real isolated HA OS amd64 test of the exact `b864db2` revision verified local installation, authenticated ingress, synthetic configuration and persistence after app restart; see the [HA OS qualification and remaining checks](https://github.com/DanLen97/water-meter-reader/blob/master/docs/haos-qualification.md). Camera/model diagnostics in the actual HA OS environment, arm64, backup/restore and registry publication are separate outstanding checks. A normal direct request to a developer container is denied in HA mode; use a synthetic Supervisor peer fixture for integration testing.

For a future approved release, use the same reviewed commit and target for Linux amd64 and arm64. Build and verify each architecture with the corresponding Home Assistant labels (`BUILD_ARCH=amd64` or `aarch64`, `BUILD_VERSION` equal to `config.yaml` version). Publish platform images under immutable release-specific tags, then assemble a multi-architecture manifest under the exact versioned image tag specified by the app. For example, after version and architecture qualification, a release maintainer can run `docker buildx build --platform linux/amd64 --target haos --build-arg BUILD_ARCH=amd64 --build-arg BUILD_VERSION="$VERSION" --push -t ghcr.io/danlen97/water-meter-reader-haos:$VERSION-amd64 .` and the matching `linux/arm64`/`aarch64` build, then `docker buildx imagetools create -t ghcr.io/danlen97/water-meter-reader-haos:$VERSION ghcr.io/danlen97/water-meter-reader-haos:$VERSION-amd64 ghcr.io/danlen97/water-meter-reader-haos:$VERSION-aarch64`. Verify manifest architectures and registry access before advertising installation. These are release instructions, not a performed publication.

Official references: [Home Assistant ingress](https://contributors.home-assistant.io/apps/guides/ingress/), [app configuration](https://contributors.home-assistant.io/apps/reference/configuration/), [container images](https://contributors.home-assistant.io/apps/guides/dockerfile/), [repositories](https://contributors.home-assistant.io/apps/guides/repository/).
