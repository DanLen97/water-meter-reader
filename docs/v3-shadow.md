# V3 independent-wheel shadow (experimental, opt-in)

The first frozen independent-wheel experiment is **not a qualified reading model**. It compares optical digit classification on already aligned frames from the existing approved V2 eight-roller configuration. It does not control any measurement, change a clock, relax any V2 rule, feed a baseline, change a total, or publish to Home Assistant. No model is downloaded or bundled. A different V3 candidate is not interchangeable.

## Local package

Use an operator-owned directory containing the exact locally supplied ONNX artifact (`model.onnx`) and a small `manifest.json` with this contract:

```json
{"schema":"wmr-v3-calibrated-wheel-shadow-v1","artifact":"model.onnx","sha256":"91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308","size":811508,"input":["crop","float32","N",1,96,48],"output":["digit_logits","float32","N",11],"preprocessing":"calibrated-crop-raw-min-v1","temperature":1.2,"threshold":0.9,"operational":false}
```

Compute the SHA-256 of the manifest file as saved (including any whitespace). Set `WMR_V3_SHADOW_PACKAGE_DIR` to the absolute package directory and `WMR_V3_SHADOW_MANIFEST_SHA256` to that digest. The exact artifact hash, manifest content, tensor shapes, finite values and CPU-only native execution are checked. Neither the file path nor model contents are supplied by an HTTP client. Keep the whole package **outside the repository and build context**.

With the normal approved V2 model-package configuration and qualified clock already selected, explicitly add the optional overlay:

```sh
docker compose -f compose.yaml -f compose.window-model.yaml -f compose.v3-shadow.yaml up --build --wait
```

Without the overlay (and without the V3 manifest environment variable), the feature is inactive. A separately managed Compose service may mount the directory read-only at `/opt/wmr-v3-shadow-package` and set just that manifest digest in the service environment. A V2 qualification failure, missing or mismatched shadow package, unsupported meter geometry, invalid or unavailable alignment, or isolated inference failure must not grant reading authorization. A load or inference failure disables the shadow until application restart. Remove the overlay to disable future runs; previously retained shadow comparisons remain until their parent diagnostics expire.

## What the comparison means

The worker receives the exact RGB crops from existing verified aligned observations and confirmed geometry, not an extra snapshot. It uses independent wheel crops, Pillow BILINEAR resize to 40×76, median edge RGB padding to 48×96, min-channel intensity and float32 `/255`, with frozen temperature 1.2 and threshold 0.90. The 11th output class is unknown. A tied, unknown or below-threshold result is not an optical digit. The score is a calibrated optical estimate, **not** a probability of a correct meter reading or a safety guarantee. Mechanical phase/carry is not part of this model.

A V3 disclosure appears beside V2 digit diagnostics in retained history when a comparison was recorded. Each frame has the original capture sequence, visible candidate, raw winner, optical score and reason. The threshold-cleared optical sequence and (if different) raw sequence are separately labelled; unknowns remain question marks, and decimal placement is exact when the configured exponent layout includes units. Missing alignment or an image omitted by the existing memory budget is shown separately. No images are duplicated. The worker starts only after the V2 attempt commits, with one process-wide reserve and no queue; competing or expired comparisons are skipped. The native child has a bounded binary protocol, CPU threads limited to one, and a watchdog. The optional SQLite write has a separate one-second budget and abandons a busy mandatory SQLite writer immediately. V3 metadata has an independent 2 MiB global cap and is limited to 16 KiB per attempt, and is deleted with the parent diagnostic. It does not evict V2 data to make room. Comparison availability is best effort, not a measurement validity condition.
