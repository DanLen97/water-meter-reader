# Optional VisionState wheel phase candidate provider

This phase candidate provider is separate from stock OCR and reading acceptance.
The model is bundled at build time for explicit saved-reference diagnostics. It does not publish or accept readings, adjust
calibration, access a camera, download a model, infer a prior reading, or
add any fractional volume contribution. It must remain candidate-only until
representative private physical evidence and independent validation are ready.

## Attribution and pinned artifacts
Model weights by **oleost / VisionState**, not authored by this project.
[Official model card, Apache-2.0](https://huggingface.co/oleost/visionstate-wheel-reader),
[official repository license](https://huggingface.co/oleost/visionstate-wheel-reader/blob/3790010fabe91a100deb6a31b2aa34fb22fa6457/LICENSE).
The author declares training data may be used for any purpose (synthetic
Google Fonts SIL OFL, Word-Wheel data and user exports CC0); this is the
author's published license/provenance statement, not an independent audit of
each training item. No dataset, external source/test image, model weights,
or third-party code copied into this repository. Independent adapter and
synthetic tests only. If distributing models, retain their separate
Apache-2.0 license/attribution, separate from this project's MIT code.

Pinned upstream revision:
3790010fabe91a100deb6a31b2aa34fb22fa6457.

|Model|Official artifact URL|Bytes|SHA256 (verified official LFS pointer + downloaded exact bytes)|
|---|---|---:|---|
|v2 preferred experimental candidate|[wheels-v2.onnx](https://huggingface.co/oleost/visionstate-wheel-reader/resolve/3790010fabe91a100deb6a31b2aa34fb22fa6457/wheels-v2.onnx)|6102872|5644705e1f0e684b30bf3c7a6cb23e7eb1ddda616cd16b5321423f45bf7fd8b6|
|v3 optional comparison|[wheels-v3.onnx](https://huggingface.co/oleost/visionstate-wheel-reader/resolve/3790010fabe91a100deb6a31b2aa34fb22fa6457/wheels-v3.onnx)|6102872|2f992ef69f80b2bc14d268ad24ffc57ab12628af35c09361ce21b76060cfc663|

Optional deployment may provision pinned artifact at build-time from the
exact official URL plus verified SHA, or use explicit trusted local model
file matching same verified bytes. Never download during reading. The
container now pins the optional model runtime separately. OnnxRuntime
CPU and NumPy dependencies are optional, lazy; tested ORT1.23.2, NumPy2.3.5,
Python3.12/Pillow13.0.0. Inference session receives the exact hash-verified
bytes, not unchecked path; fixed CPU provider one thread, one nonblocking
adapter lock. Session reuse, fixed tensor sizes, no model service. The
scheduler must bound global process concurrency and total attempt deadline;
native inference timeout/process isolation and target-device packaging/resource
tests still required before deploying.

## Optical seam
`recognize_wheel_phase(cell,context,engine,PhasePolicy(...),
alignment_valid=...)` returns WheelPhaseEvidence with optical status/reason,
integer candidate or null, two finite adjacent integer alternatives or null,
phase_tenth/raw_phase_tenth (0..99), group mass, missing mass and 100 finite
raw masses. The model inputs are RGB minimum-color-channel grayscale,
bilinear 32×48 cell /64×48 actual context, 1% autocontrast and float0..1,
tensors [N,1,48,32]/[N,1,48,64]; exact exported output logits[N,100] and
embedding[N,512]. No use of private embedding data or automatic learning.

The exponentiated scores from v2/v3 sometimes sum below one; they are not
renormalized, and residual missing mass remains uncertainty. Never treat raw
mass as a calibrated probability of correct consumption. Disjoint groups:
settled window around each integer ±1 tenth, interior transition fractions
2..8 between adjacent digits. A qualified optical settled candidate also
requires top phase exactly integer. Near-boundary bins abstain, interior
transition emits adjacent pair (e.g. 9→0) with no resolved digit. Unknown
geometry, invalid/nonfinite log distribution, missing engine, insufficient
contrast, hard central plateau/occlusion, saturated glare or severe blur
abstain. These hard diagnostic checks catch some invalid images but do not
prove all corruption or occlusion detectable. No raw guess when hard input
quality rejects; low mass retains raw phase evidence separately without a
settled candidate/adjacent pair.

Current reference-only calibrated adapter
`recognize_reference_wheel_phases(oriented_reference, configuration, engine,
policy)`: caller must verify raw-reference digest and exact orientation first;
confirmed geometry/revision required; exact normalized integer crop and
original half-cell context on each side inside actual source footprint.
Missing context yields unknown rather than fabricated neighbors. Cell's
center crop must byte-match actual context. Region order/ID/exponent retained,
no volume arithmetic. A future live-observation adapter MUST verify *extended
context* overlap under #5 alignment, not merely the original cell rectangle;
no fallback to stored reference or previous numeric reading.

### Prior confirmed value and carry
Phase is optical evidence for choosing **one integer digit**, NEVER a
fractional contribution even for the last configured wheel. Lower configured
wheel/dial owns its explicit lower place; preserve exact defined resolution.
A downstream resolver may uniquely choose one of an actually observed finite
adjacent pair using coherent lower-place carry, previous accepted reading,
physical rate bounds and independent fresh frames. It must reject when no
finite observed alternatives or multiple plausible choices remain, never fill
an unreadable wheel from the last reading. Model confidence and repeated same
predictor mistakes can be correlated; phase estimates alone must not publish
a cumulative meter reading.

## Synthetic evidence (no real meter data)
Independent generated coherent roll panels: 128 calibration, 192 fresh
holdout,8 rolls each; phases generated independently of recognizer, 1363 whole
settled crops,101 rolling crops,53 explicit 9→0,72 deliberately unreadable
corrupt crops. Mixed fonts/render scales/seeds/polarities. Official model
pair inputs from actual adjacent synthetic pixels, not inferred neighbors.

- Raw v2: 1363/1363 correct settled classes,90/101 correct adjacent transition
  categories,45/53 correct 9→0; raw v3 1363/1363,92/101,46/53. BOTH force a
  result on all72 unknown corrupt crops, unsafe as acceptance.
- v2 calibration-selected mass≥.8 (finite grid, no holdout tuning):1388
  correct optical groups,4 false,144 reject out of1536;52 correct transitions,
  18 correct 9→0;86 complete evidence sets correct,2 false. This is optical
  candidate evaluation, not resolved numeric total. v3 selected≥.95 gives
  29 correct,0false,1507 reject. Evidence favors v2 for optional experiments,
  not default autonomous use.
- CPU batched eight wheels v2 11.68ms, v3 11.81ms; process peak82.9MiB
  (cloud x86, not target host/full service). Actual optional serial adapter
  smoke with hard quality + stricter settled-center check, fixed default .95,
  40 independently generated panels: v2 9/320 correct optical candidates
  (4 transition pairs),311 reject,0false; v3 6correct,314reject,0false.
  ~30–32ms/frame, peak73.6MiB. Conservative default intentionally low coverage.
  Explicit PhasePolicy(.8) can expose experimental v2 candidate hypotheses
  for further local diagnostics, but does not qualify measurement.
- Actual device recognition and user-specific mechanical carry remain
  unverified. No model weights checked into Git, live photos or external inference.

## Test
Pure tests at public seams: observed 9→0, missing mass must not renormalize,
leading zero, near-boundary unknown, context/geometry mismatch, blank/blur/
occlusion, malformed distributions, missing/modified local model, calibrated
reference actual-context extraction. Optional exact native inference smoke
only if explicit local model fixture directory provided:
```
python -m pytest -q tests/test_wheel_phase.py tests/test_onnx_wheel_phase.py tests/test_wheel_phase_calibration.py
WMR_WHEEL_TEST_MODEL_DIR=/local/pinned-models python -m pytest -q tests/test_onnx_wheel_phase.py
```
No unit test downloads artifacts automatically; container CI provisions verified
model at build time. No model file checked in.

For an optional reference diagnostic UI, fixed experimental threshold .8
exposes `experimental_candidate` (integer) or `experimental_adjacent`
(adjacent integer pair) plus `experimental_phase_tenth` alongside strict
status. They are present only when optical class peak and group mass agree;
strict candidate/adjacent remain null if strict threshold is not met.
Raw phase/group/missing mass remain separately visible on low confidence;
hard geometry, blank, severe blur, occlusion checks still fail closed.
Experimental options are not accepted readings or inputs to automated
publication. The previous synthetic v2 .8 errors explicitly forbid treating
these options as safe final values.

## Bundled diagnostic wiring
The normal container now provisions v2 only at build time from the exact
official pinned URL using Docker ADD checksum; verifies model and license
SHA256 again before switching to non-root. Local trusted build can instead
supply same exact bytes, provided the hash check remains. The read-only model
path is /opt/wmr-models/wheels-v2.onnx. ONNXRuntime1.23.2, NumPy2.3.5 and all
CPU transitive wheels are pinned with official PyPI hashes for CPython3.12
Linux amd64/aarch64 in requirements-phase.txt. No wheels/model downloads
during recognition, no external inference. The upstream Apache-2.0 license
is included separately in licenses/ and copied beside the bundled model;
ATTRIBUTION.md in image identifies source and artifact. Stock Tesseract remains
available as explicit diagnostic alternative.

POST /api/v1/meters/{id}/configuration/test-recognition takes exact
expected_revision/reference_digest and optional engine ("phase" default,
"stock" explicitly). Result includes chosen engine. Per-digit phase rows
have nested phase evidence (strict status, observed candidate or adjacent
pair, raw phase/group/missing mass, 100 masses, experimental .8 options).
Top-level candidate is only strict settled integer; a strict/experimental
transition is unknown as whole digit until downstream resolution. Stock rows
have phase:null. Phase unavailable or any missed quality/low mass does NOT
fall through to stock or use previous values; operator explicitly selects
stock, which is independently evaluated. Configuration CAS, bounded saved
reference crops, no EXIF, one shared vision worker, deadline, and no mutations
unchanged. No real device/publication. CI builds image, runs exact stock
and phase synthetic diagnostics. The phase endpoint test ensures v2 can read
raw phase near 7.0 from a wholly synthetic saved reference, without requiring
a settled candidate (real acceptance remains separately unqualified).

Packaging verification: official PyPI wheel metadata and all nine hashed
dependency wheels downloaded successfully for CPython3.12 linux amd64 and
aarch64. The x86 wheel set installed into an isolated offline target and
actual pinned CPU runtime imported. Compressed wheel sets about40MiB amd64
and36MiB arm64; installed isolated dependency tree207MiB disk (not RSS).
Arm64 dependency resolution/hash integrity checked; runtime not executed
on arm64 here. Container build/actual host performance remains CI/target
validation. License file is exact upstream bytes SHA256
b6f83845b79f9d4ae1b40311f0475a9544115061d25ec9baa69a102b01a16de1,
protected from checkout line-ending conversion.
