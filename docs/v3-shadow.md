# V3 independent-wheel shadow (experimental, opt-in)

The first frozen independent-wheel experiment is **not a qualified reading model**. It compares optical digit classification on already aligned frames from the existing approved V2 eight-roller configuration. It does not control any measurement, change a clock, relax any V2 rule, feed a baseline, change a total, or publish to Home Assistant. No model is downloaded or bundled. A different V3 candidate is not interchangeable.

## Legacy local package

Use an operator-owned directory containing the exact locally supplied ONNX artifact (`model.onnx`) and a small `manifest.json` with this contract:

```json
{"schema":"wmr-v3-calibrated-wheel-shadow-v1","artifact":"model.onnx","sha256":"91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308","size":811508,"input":["crop","float32","N",1,96,48],"output":["digit_logits","float32","N",11],"preprocessing":"calibrated-crop-raw-min-v1","temperature":1.2,"threshold":0.9,"operational":false}
```

Compute the SHA-256 of the manifest file as saved (including any whitespace). Set `WMR_V3_SHADOW_PACKAGE_DIR` to the absolute package directory and `WMR_V3_SHADOW_MANIFEST_SHA256` to that digest. The exact artifact hash, manifest content, tensor shapes, finite values and CPU-only native execution are checked. Neither the file path nor model contents are supplied by an HTTP client. Keep the whole package **outside the repository and build context**.

With the normal approved V2 model-package configuration and qualified clock already selected, explicitly add the optional overlay:

```sh
docker compose -f compose.yaml -f compose.window-model.yaml -f compose.v3-shadow.yaml up --build --wait
```

Optionally set `WMR_V3_SHADOW_THRESHOLD_PPM=850000` (85/100) to test lower optical reporting confidence. Unset or set `900000` for the frozen 90/100 default. No other value is accepted; malformed values disable the optional shadow without impacting V2. Keep the manifest itself unchanged at `threshold: 0.9` and use the exact same model artifact.

Without the overlay (and without the V3 manifest environment variable), the feature is inactive. A separately managed Compose service may mount the directory read-only at `/opt/wmr-v3-shadow-package` and set just that manifest digest in the service environment. A V2 qualification failure, missing or mismatched shadow package, unsupported meter geometry, invalid or unavailable alignment, or isolated inference failure must not grant reading authorization. A load or inference failure disables the shadow until application restart. Remove the overlay to disable future runs; previously retained shadow comparisons remain until their parent diagnostics expire.

## Target R3 local package (experimental)

Select `WMR_V3_SHADOW_MODEL=r3` to opt in to R3 instead of the legacy package (the default, or explicit `legacy`). Any other value disables the optional shadow. Keep the same read-only mount path and supply the SHA-256 of the **R3 deployment manifest** in `WMR_V3_SHADOW_MANIFEST_SHA256`. Never point at a training/output directory; the operator-owned deployment package contains only:

- `manifest.json`: schema `wmr-v3-target-r3-shadow-package-v1`, model ID `own-target-wheel-v3-r3-experimental`, `experimental_only: true`, exact `reference_digest`, `geometry_fingerprint`, `source_manifest_sha256`, the frozen recipe `{"model":"reduce-target","view":"mean","temp":1.5,"threshold":0.9,"quality_guard":true}`, `quality_threshold_ppm: 970000`, and an `artifacts` object mapping the two names below to exact `sha256` and `size`.
- `digit_model.onnx`: exactly 812462 bytes, float32 `crop` (`N×1×96×48`) to `digit_logits` (`N×11`).
- `quality_cnn.onnx`: exactly 279221 bytes, float32 `features` (`N×3×96×48`) to `known_logit` (`N`).

The manifest digest is explicitly operator-trusted, both fixed data files are checksum/size verified, and the isolated CPU-only child checks native tensor identities and outputs. No Python file from a mounted package is imported or executed; the reviewed application implements the frozen preprocessing. The geometry fingerprint is SHA-256 of UTF-8 JSON with sorted keys and comma/colon separators for `reference`, `orientation`, `digits`, `dials`. The exact reference bytes and confirmed geometry must already pass V2 upstream verification. R3 skips any other target (including changed calibration/reference), and rechecks the fence at the optional SQLite write. No data/model/reference is uploaded or downloaded. Changes to lighting, exposure or camera settings require separate evaluation before relying on the experimental comparison.

R3 uses the same canonical RGB crops, raw-min grayscale and the frozen resized chroma-soft 40×88 view, temperature 1.5, arithmetic mean of the two softmax probabilities, and an independent quality CNN using raw/local-gray/chroma-soft channels. The optical threshold is 90/100 (or explicit 85/100), but the independent quality gate **always remains 97/100**. Ties and unknown classes abstain. A raw class can therefore be rejected even when its optical score clears the selected threshold. Scores are stored as downward-quantized integer ppm and compared conservatively against these exact boundaries. R3 history stores the actual model, recipe, trusted manifest identity, optical threshold, independent quality score and rejection reason. V2 still solely determines measurements and Home Assistant output. To return to the original shadow, select `legacy`, use its own local package and manifest checksum, and keep or remove the optional threshold.

For an explicit target-only optical comparison, set `WMR_V3_SHADOW_PROFILE=target-6-7-70` **only** with `WMR_V3_SHADOW_MODEL=r3` and `WMR_V3_SHADOW_THRESHOLD_PPM=850000`. The fixed profile applies 70/100 to physical rollers 6 and 7, and 85/100 to the other six; the quality CNN still requires 97/100 for each visible candidate. The same exact target/reference geometry binding and worker isolation apply. It is not a measurement acceptance policy. Unset the profile or set `uniform` to retain the selected uniform threshold. Unknown profiles or incompatible model/threshold combinations disable optional shadow only. Each profile comparison records the exact profile identifier and eight applied thresholds; earlier comparisons without these fields retain their original scalar thresholds and are not rewritten.

## What the comparison means

Both variants receive the exact RGB crops from existing verified aligned observations and confirmed geometry, not an extra snapshot. They use independent wheel crops, Pillow BILINEAR resize to 40×76, median edge RGB padding to 48×96. The legacy variant uses min-channel intensity and float32 `/255`, with frozen temperature 1.2. Both use an optical reporting threshold of 0.90 by default (or explicitly 0.85). The 11th output class is unknown. A tied, unknown or below-threshold result is not an optical digit. The score is a calibrated optical estimate, **not** a probability of a correct meter reading or a safety guarantee. Mechanical phase/carry is not part of this model.

A V3 disclosure appears beside V2 digit diagnostics in retained history when a comparison was recorded. Each comparison stores its exact reporting threshold; previous comparisons without a threshold field retain their original 90/100 interpretation, without a historical rewrite. Each frame has the original capture sequence, visible candidate, raw winner, optical score and reason. The threshold-cleared optical sequence and (if different) raw sequence are separately labelled; unknowns remain question marks, and decimal placement is exact when the configured exponent layout includes units. Missing alignment or an image omitted by the existing memory budget is shown separately. No images are duplicated. The worker starts only after the V2 attempt commits, with one process-wide reserve and no queue; competing or expired comparisons are skipped. The native child has a bounded binary protocol, CPU threads limited to one, and a watchdog. The optional SQLite write has a separate one-second budget and abandons a busy mandatory SQLite writer immediately. V3 metadata has an independent 2 MiB global cap and is limited to 16 KiB per attempt, and is deleted with the parent diagnostic. It does not evict V2 data to make room. Comparison availability is best effort, not a measurement validity condition.
