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
tie-breaking; no new model input transformation or cache is introduced.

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
