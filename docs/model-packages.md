# Local recognition model packages

The Reader can consume trusted local, immutable model packages independently of
the UI, calibration, persistence and HA integration. A model only produces optical
evidence. Package integrity and tensor compatibility are **not** physical-meter
qualification. A new compatible model must never publish an accepted reading or
MQTT output until separately qualified on independent held-out physical-meter
data and explicitly approved for a particular operational policy.

## Choose a compatible deployment contract

Install exactly two files, `manifest.json` and `model.onnx`, in an operator-owned
read-only local directory. Verify their provenance, license and resource
requirements before trusting the manifest SHA-256. No download URL, request
upload or external service is supported. The verified model bytes are passed
directly to an isolated CPU-only process with bounded I/O, startup and inference
deadlines, and a Linux process address-space limit. This is not a security sandbox
for untrusted native model binaries.

- The existing full-window contract `wheel-window-v1` is unchanged. Use
  `compose.window-model.yaml` and its existing `WMR_WINDOW_MODEL_PACKAGE_DIR` /
  `WMR_WINDOW_MODEL_MANIFEST_SHA256` options. Only an explicitly approved exact
  manifest, model and operational policy can produce confirmed measurements.
- The alternative paired and single-input contracts below are **diagnostic only**.
  Set `WMR_PHASE_MODEL_PACKAGE_DIR` to an absolute, trusted local directory and
  `WMR_PHASE_MODEL_MANIFEST_SHA256` to the independently verified manifest digest.
  Start with `docker compose -f compose.yaml -f compose.phase-model.yaml up --build`.
  Do not combine model overrides; conflicting opt-ins fail closed. Restart to
  change the selected manifest. The existing saved-reference recognition test
  and recognition-engine status use the package without UI changes.
  The scheduled acquisition remains unqualified and cannot publish from these
  new contracts. Nothing is automatically downloaded or trained.

### Schema 1

Example (illustrative size and hashes only, not an available artifact):

```json
{
  "schema": 1,
  "model_id": "example-wheel-101",
  "engine_contract": "wheel-single-unknown-logits-v1",
  "artifact": "model.onnx",
  "size": 123456,
  "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "input_shapes": {"cells": [1, 1, 48, 32]},
  "output_shapes": {"logits": [1, 101]},
  "dtype": "float32",
  "preprocessing": "min-rgb-bilinear-autocontrast-1pct-unit-float-v1",
  "output_semantics": "phase-0-through-99-plus-unknown-100-class-logits"
}
```

The paired contract `wheel-paired-logmass-v1` has the same preprocessor and
`cells` input plus `context: [1,1,48,64]`. It outputs `logits: [1,100]` and
`embedding: [1,512]`; semantics are `phase-0-through-99-log-mass`. The two
inputs refer to the same aligned real crop; context is not fabricated. Both
profiles use darkest RGB channel, bilinear resize, 1% autocontrast and scaling
to unit float. All nonbatch tensor dimensions and names are fixed; the native
batch may be symbolic but inference always uses exactly one sample. All outputs,
including the unused embedding, are checked for exact float32 shapes and finite
values. Paired log masses preserve unallocated mass; categorical logits are
normalized over all 101 classes including unknown, then the 100 visible phase
bins are passed to the existing optical decoder without renormalizing them.

The model does not resolve a mechanical carry, fill unknown digits from a previous
reading or choose a final meter value. A different architecture needs an adapter
that conforms to this evidence interface; no changes to calibration or UI.

## Pointer optics

`PointerAngleEngine` accepts a confirmed RGB crop and its calibrated image-space
center and returns `AngleEvidence` (angle, ambiguity/uncertainty and optical
diagnostics). The default radial detector remains unchanged. A future adapter can
be injected at `recognize_calibrated_dials(..., angle_engine=...)`; the existing
calibrated zero, direction, exponent, boundary checks and value mapping stay
independent. No pointer model is supplied or qualified here.

## Qualification

Evaluate exact frozen model and manifest independently on labeled held-out meter
images, including partial rolls, glare, occlusion, different capture sessions and
unknowns. Track wrong accepted readings and withheld readings separately.
Keep test images out of training, maintain exact model identity, and examine
the target hardware's processing time and memory. A successful synthetic test
only verifies compatibility and abstention, never physical accuracy or automatic
publication authority. Private photos and model weights are not part of this repo.
