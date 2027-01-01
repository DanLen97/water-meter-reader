# Local region proposals and reference alignment

The reader can suggest probable digit windows and pointer-dial rectangles based on local image structure. Suggestions are never recognized digits, dial values, saved regions, confirmed geometry, or accepted readings. The user must review, move, remove, or add regions and explicitly confirm calibration through the existing configuration workflow. Fully manual setup remains available. No external OCR or AI service is involved.

## Proposal API

These same-origin JSON POST requests are transient and do not write SQLite, capture a camera frame, or alter the saved raw image.

- `/api/v1/proposals` accepts `{reference_jpeg_base64, orientation}` for an unsaved JPEG or replacement under review. The JPEG must be original base64 without a data URL prefix.
- `/api/v1/meters/{id}/proposals` accepts `{expected_revision, reference_digest, orientation}` for a stored raw JPEG. The requested orientation may be a new unsaved setting. The server reads the original bytes with the current configuration and geometry revisions in one database snapshot, then rechecks both revisions and digest after computing. A change produces 409 `configuration_conflict`; the caller must discard stale results and request again explicitly. Client-side draft identity must also be checked.

Both return `reference` with raw SHA-256 `raw_digest`, expanded RGB `upright_digest` (includes dimensions), `orientation` and `revision` / `geometry_revision` (null for transient images). Each `regions` entry contains a `kind` of digit or dial, a normalized millionths `rect`, optional dial `center`, structural score in 0–10,000 basis points (not recognition confidence or probability), and `confirmed: false`. There is no inferred exponent, region ID, dial zero or direction. `status` is provisional, partial_or_unknown or manual, with machine-readable reasons. An empty list does not mean there are no digits or dials.

The first pass uses bounded 640-pixel luminance and median filtering. Narrow
wheel separators may disappear at that scale; red-background wheels may also
be dark in luminance. A second bounded 960-pixel brightest-channel pass uses
observed rectangular corners, real contrasting cell boundaries and regular
neighbor spacing to recover additional candidate cells. It must preserve every
cell already detected, and an ambiguous row is never selected arbitrarily.
Recovered rows are reported as partial_or_unknown. The pass never divides a
continuous, unseparated window based on a guessed count, nor recognizes the
digits or their numerical significance. The user must still review every box.

The original 5 MiB JPEG, 4,096-side and 4-million-pixel decode limits still apply. The expanded upright canvas is separately bounded to 5,800 pixels per side and 8 million pixels. Upload parsing uses existing bounded, strict JSON and same-origin guards. Only one proposal worker per service process; CPU work is off the event loop, with an 8-second caller deadline. A busy request gets 429 `proposal_busy`; a timeout gets 408 `proposal_timeout`. The finite worker retains its slot until actual completion, even if the request times out or is cancelled. This does not start a background scheduler or automatically retry.

## Canonical preparation and alignment

Both reference and observation decode raw JPEG, apply EXIF transpose, then the saved user's clockwise quarter turn and fine angle using the exact expanded, centered pixel-edge affine shared by calibration. The raw reference is not rewritten. Alignment only accepts exact confirmed calibration, including the reference digest and dimensions, matching geometry revision and complete valid geometry. The reference and observation must share the same EXIF-upright dimensions. The local adapter returns either a rejection reason and no image, or a temporary observation resampled into reference space using the bounded Euclidean estimate. It does not change the stored reference or calibration. Recognition/measurement must recheck the configuration revision before using this result.

Matching masks all configured digit and dial rectangles, excludes expanded-rotation padding from static evidence, requires spatially distributed texture and rejects weak/ambiguous correlation, sampled glare, excessive motion (>2.5% of the smaller canvas side or >2° rotation), insufficient overlap (<80%), and transformed reading patches outside actual source pixels. No scale, perspective or arbitrary transform recovery is permitted. A successful estimate remains evidence, not proof of camera identity or hardware accuracy. Pattern repetition outside the search range, localized glare outside sampled texture, hidden regions, static-looking impostors and different real-world layouts may still fail or fool the heuristic. A rejection stops that attempt; never silently widen limits or replace the reference.

## Synthetic evidence

The checked-in generators use synthetic shapes and noise only. Run locally from repository root:

```sh
PYTHONPATH=. python3 tests/proposal_benchmark.py
PYTHONPATH=. python3 tests/alignment_benchmark.py
```

On an isolated Linux Python 3.12 test machine, 30 proposal scenes per condition yielded complete structural matches on 30 clear, 29 rotated and 29 clutter scenes; 0 glare and 0 impostor scenes. One blank scene produced an incorrect dial candidate, and glare/impostor layouts produced false or missing dial candidates. Median core time ranged from about 8–36 ms. These highly simplified synthetic layouts are not hardware accuracy evidence; owner review remains mandatory.

For 12 scenes per alignment condition, both small and moderate perturbations matched 12/12, while excessive motion, flat, repeated, different and glare scenes each rejected 12/12. Median core times were about 8–281 ms. These finite fixtures do not establish exhaustive failure detection or real-meter performance.

### Alignment performance (#75)

The registration search uses the same bounded candidate grid, refinement,
masks, ambiguity/glare/overlap thresholds and scalar correlation reductions.
Only the bilinear interpolation is performed over a bounded array of at most
448 samples using NumPy float64 in the original operation order. It retains
Python-float values and the original reductions, candidate ordering and
tie-breaking; this interpolation optimization itself does not change model inputs.

Run the paired scalar-oracle benchmark:

```sh
PYTHONPATH=. python3 tests/alignment_performance.py
```

A local Windows run using Python 3.12, NumPy 2.2.6 and Pillow 13.0.0 on
44 synthetic pairs (small and larger transforms, blur, glare, repeated
texture, wrong camera and flat texture) gave exact equality of every
alignment result, with 11 accepted. Wall p50/p95 fell from 372.95/400.81 ms
to 133.42/145.15 ms; process CPU p50/p95 fell from 375.00/406.25 ms to
140.62/156.25 ms. A separate local experiment with 12 owner-confirmed
1600×1200 training photographs and a training-only reference proxy produced
identical accepted transforms, crop plans and aligned RGB image bytes on
all 12; median end-to-end orientation and registration decreased from
806.16 to 602.32 ms (p95 854.57 to 641.22 ms, nearest-rank).
The latter uses a private training reference proxy, not the live installed
reference or an independent recognition evaluation.

These are CPU-only local measurements, not Home Assistant host results.
Target-host p50/p95, CPU and peak RSS and hardware qualification remain
to be measured; the camera, scheduler and trained model are unchanged.

### Repeated-reference preparation (#75)

A later paired profile found two additional costs in the phase/window paths:
repeated reference decode and orientation, and a full-canvas bicubic warp
even when the verified transform is the literal identity. Keep a single
process-local entry containing at most 448 immutable static sample tuples
and their scalar statistics; neither the original JPEG, oriented image,
observation pixels nor scored transform candidates are retained by the cache.
The key contains exact reference digest and dimensions, orientation and
source footprint, complete normalized confirmed geometry, context masks,
window-vs-phase plan, meter identity and configuration/source/geometry
revisions. Confirmed geometry and context bounds are recomputed and the
incoming JPEG length and SHA-256 are checked **on every hit**. A different
key evicts the entry, and concurrent misses may independently compute the same
bounded preparation without sharing mutable pixels. The reference cache
never replaces alignment checks or the scheduler's existing revision/commit
fences. A successful registration still checks all transformed context corners.

For a verified transform with exactly zero rotation and zero displacement,
the aligned RGB output is the already-oriented observation itself. The
literal identity bicubic warp is pixel-identical (including image edges);
every nonidentity transform still executes the original full-canvas Pillow
bicubic affine. No threshold, sampling positions, candidate order,
correlation reductions, model preprocessing or model input is changed.

Run the paired benchmark with synthetic 1600×1200 JPEGs (rotated and upright,
stationary, shifted, glare and over-limit motion):

```sh
PYTHONPATH=. python3 tests/preparation_performance.py
# Separate fresh processes for illustrative peak working-set measurements:
PYTHONPATH=. python3 tests/preparation_performance.py --method uncached
PYTHONPATH=. python3 tests/preparation_performance.py --method cached
```

Local Windows CPU-only results (Python 3.12, NumPy 2.2.6, Pillow 13.0.0),
48 paired observations; 32 accepted in both paths and every
alignment result, plan and full aligned RGB image exactly equal. The
uncached oracle uses the full reference decode/orientation and original
resample. Nearest-rank p95, milliseconds:

| Subphase | Uncached p50 / p95 | Optimized p50 / p95 |
| --- | ---: | ---: |
| Reference + observation orientation | 159.67 / 339.01 | 85.30 / 327.60 |
| Static reference sampling | 17.73 / 27.12 | 0.00 / 20.97 |
| Observation registration | 150.60 / 198.24 | 151.11 / 177.61 |
| Final full warp | 131.56 / 215.15 | 0.00 / 199.61 |
| Total wall | 420.90 / 714.25 | 291.91 / 560.76 |
| Process CPU | 414.06 / 718.75 | 296.88 / 546.88 |

Subphases exclude acquisition and inference; per-column medians need not
sum to the aggregate. A warm static reference and stationary camera benefit
most; cold references or nonidentity observations still perform necessary
preparation. Separate process peak working sets were approximately
120.0 MiB uncached and 108.8 MiB cached, including imports and synthetic
fixtures, **not** whole-service resource usage.

A separate local experiment on 12 owner-confirmed private **training**
photographs, using the exact retained reference JPEG (SHA verified against
the confirmed configuration, not a proxy), gave 12/12 accepted and identical
alignment results, context plans and full RGB bytes. Six had a literal
identity transform. Orientation and alignment wall p50/p95
956.68/1317.86 → 523.53/953.33 ms, CPU p50/p95
906.25/1234.38 → 523.44/937.50 ms. No private images, labels, reference
bytes or test paths are bundled with this report. These are local preparation
measurements, not model accuracy, hardware qualification, live-camera or
Home Assistant target-host measurements. Keep #75 open until the target is
measured with representative real workload and resource limits.

## Optional digit-strip assistance and static anchors (#112)

In Roller digits, open **Suggest digit strip only**, draw an upright rectangle around all roller windows and gaps, and confirm the wheel count. This explicitly user-supplied count is not guessed by the recognizer. The bounded proposal endpoint accepts the optional pair `digit_roi` (normalized rectangle) and `wheel_count` (1–19), and echoes both in the revision-bound response. The ordinary structural detector runs only inside that rectangle. When it cannot find precisely that many separate cells, an equally spaced editable grid is offered with `assisted_equal_grid`, zero structural score and `confirmed:false`; local periodic image structure may refine its initial pitch. The operator must review each box and the numerical significance. The full-image suggestion behavior is unchanged.

In Operation → Review calibration, **Static alignment anchors (optional)** allows up to four explicit static reference inclusion rectangles. Use widely separated, permanent textured areas, not changing digits, smooth backgrounds or moving glare. The default continues to use all eligible static texture. The matcher intersects the chosen regions with its existing confirmed source footprint, excludes every variable region/context plus margins, and requires distributed 2-D texture; an insufficient or ambiguous anchor selection is rejected, not silently replaced by the full image. Existing glare, ambiguity, overlap and physical motion limits are unchanged. The local preflight tests reference texture and a small known synthetic displacement; this is not live camera qualification. A narrow or badly chosen anchor can reduce real capture acceptance, so only enable it after review and compare actual measurements.

Anchor preview uses the same transient proposal endpoints with `anchor_preview: {digits,dials,static_anchors}` rather than ROI options. A valid preview returns static sample count, result/reason, and exact reference/geometry revision; it is never a measured alignment. Saving `static_anchors` through the revisioned calibration step invalidates confirmation, pauses acquisition, and binds subsequent evidence to the new calibration identity. Reference, orientation or camera-source replacement clears anchors. Model crop fingerprints remain unchanged by a registration-only mask: it does not change window coordinates or trained preprocessing. Existing R3 proof/publication fences still bind the exact new calibration revision. Removing anchors restores automatic registration and again requires confirmation.
