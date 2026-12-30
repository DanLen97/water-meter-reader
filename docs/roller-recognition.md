# Roller recognition core (candidate-only, proposed #6 integration)

The isolated roller module recognizes **one whole visible roller candidate** from
a bounded, already aligned and oriented RGB/grayscale ROI. It does not
initialize a baseline, reconstruct a prior reading, interpret the configured
capacity, guess a missing digit, or publish a meter reading. Geometry and
alignment must be validated by the #4/image integration, and the known ink
polarity explicitly provided by setup. It takes no previous reading, and
receives no camera URL/API. All unknown or partial roller states return a null
candidate; the downstream validation must never fill a gap across frames.

`recognize_roller(roi, polarity, engine, RollerPolicy(...),
alignment_valid=...)` returns `RollerEvidence(candidate, status, confidence)`.
Statuses distinguish invalid geometry, clipped/partial, image quality,
unreadable, raw low confidence, engine unavailable, and a settled candidate.
Candidate is an integer 0..9 or null; zero is a valid digit, not false. Raw
confidence 0..100 is the OCR engine's score, *not* an accuracy probability.
The fixed threshold and image gate are initial synthetic diagnostics, not
calibrated physical meter evidence. Edge clipping catches an important class of
rolling 9→0 transitions, but partially turned digits hidden by a physical
mask or difficult geometry can still resemble valid complete glyphs. Do not
claim all transitions detected; a partial/ambiguous state is never inferred as
one integer simply from a predicted carry or previous total.

## Local stock engine
Optional `TesseractDigitEngine(executable, tessdata_dir)` is configured only
by trusted application deployment (absolute executable and data path; not
user-provided command lines, API fields, or meter settings). It requires stock
English tessdata_fast matching the tested SHA256 7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2
(4,113,088 bytes). Verify model on first use; deployment must keep engine and
model assets immutable thereafter. There is no model download, subprocess
shell, temporary image file, external OCR, or fallback to a guessed digit.
Missing model/binary, nonmatching model, timeout, malformed response, multiple
words, non-ASCII digit, and invalid confidence fail closed. Invocations use one
local subprocess per admitted crop, bounded grayscale PNG via stdin (176x240,
64KiB), fixed PSM10, English, digit whitelist, DPI300, learning disabled,
OpenMP 1 thread, 2s process deadline, 16KiB maximum captured stdout; stderr
discarded. A single adapter instance refuses concurrent requests instead of
queuing. Scheduler later owns a shared singleton/global job concurrency and
whole-burst deadline; no additional subprocess fan-out. Adapter's callback
returns only a result, never accepted value or source imagery. The process
execution assumes a trusted stock Tesseract binary; a deliberately replaced
binary/host is outside this boundary.

Stock Tesseract 5.5.0 and tessdata_fast use Apache-2.0:
[engine license](https://github.com/tesseract-ocr/tesseract/blob/5.5.0/LICENSE),
[training-data license](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE),
[official OCR quality guidance](https://tesseract-ocr.github.io/tessdoc/ImproveQuality.html).
Actual installed executable ~52KiB, shared library3.8MiB, English model4MiB;
transitive runtime libs/packaging still need measuring/review and notices.
The isolated core itself requires no bundled Python-native OCR dependency. Current
Pillow dependency and Python standard library suffice for the code without
new Python packages. No separately downloaded model artifact is checked into the repository.

## Evidence and limits
Independent synthetic comparison of stock Tesseract C API (prep, not core)
on 140 calibration and 210 held-out eight-digit panels: simple calibrated
quality+grayscale threshold90 gives 1072 correct crop candidates, 608 rejects,
0 wrong of 1680; all120 corrupt/partial crops abstained; only3 complete
panels accepted as candidates (207 withheld). Raw gray false-resolved partials,
dual preprocessing agreement misrecognized settled digits; agreement isn't
independent image evidence. These small synthetic sets do not establish an
actual meter error rate or qualification for automatic consumption. Generic
Seeed detector and calibrated template experiments showed worse generalization.

Exact CLI core smoke with 21 fresh synthetic panels (seed531421, same
generator as stock benchmark, not used to select threshold), fixed policy90:
105 correct ROI /63 withheld /0 false, 1 complete candidate /20 rejected.
Cloud CPU 910ms per eight-digit frame including serial subprocess launches,
process parent peak33.1MiB and max child peak33.1MiB (not simultaneous aggregate
or deployment service RSS). Benchmark stock C API reused model was ~46ms per
frame, peak56MiB, but this implementation deliberately uses bounded subprocess
isolation instead of an uninterruptible native library call. Timeout budget
must not multiply unboundedly across meters; scheduler owns whole burst
deadline. Deployment ARM/x86 performance and full service memory envelope
still require actual target benchmark.

Before qualification, use independent privately retained owner-confirmed
samples with the actual calibrated orientation, polarity and ROI revision.
Explicitly include near-transition, glare, occluded, shifted or unknown
digit crops. Calibration changes invalidate qualification. Do not self-label,
auto-correct based on previous accepted reading, lower thresholds until a result
appears, or treat repeated transformations of one image as an independent
capture. #8 complete-reading and burst policy separate; no autonomous
publication from these tests. Real camera/device tests require owner-authorized
local evidence.

## Tests
`python -m unittest discover -s tests -p "test_*roller.py" -v`.
Optional exact local CLI smoke runs only when stock binary, data file and
DejaVu font are available. In absence of optional installed engine the common
core and missing-engine behavior remain testable; never fetch assets in CI at
runtime. Controlled synthetic subprocess fixture checks bounded stdout,
deadline, and malformed duplicate words; no actual images. Tests do not
establish hardware recognition accuracy.

## Saved-reference diagnostic integration

Explicit POST `/api/v1/meters/{id}/configuration/test-recognition`:
`{"expected_revision":<int>,"reference_digest":"<sha256>"}`. Body ≤512 bytes,
same-origin. Only current persisted confirmed geometry and exact saved raw
reference; no camera capture, upload, unconfirmed drafts, or remote call.
Monotone configuration revision and digest checked before snapshot, consistent
reference/geometry snapshot, rechecked before response. A changed revision
returns 409; no state writes or auto retry. Shared bounded vision worker with
proposals, busy429, recognition timeout408; an actual worker retains its
slot until completion even if HTTP timed out. Region crop uses the same
EXIF-expanded geometry contract and shared crop helper as proposals/dials.
Automatic polarity is conservative from uniform border and one strong interior
foreground sign, not trial of both until a digit appears. Unknown polarity
or clipped ink abstains.

Response envelope `{meter_id,revision,reference_digest,regions:[...]}`.
One row per configured region in exact configured order, common
`id,kind,status,reason,candidate,confidence,crop_jpeg_base64`. Digit only:
`raw_candidate,polarity`; dial only: `angle_deg,zero_angle_deg,uncertainty_deg`.
Status candidate/uncertain/unreadable; confidence is raw OCR score divided by
100, not calibrated probability (dial null). Candidates only one ASCII
numeral; null is unknown. A separate raw_candidate can be present even
when interior quality or confidence rejects candidate; never assemble it
into complete reading. No raw guess for hard-clipped/geometry-invalid,
ambiguous polarity or missing engine. Diagnostic only uses P5/P95 contrast
instead of default P10/P90 to avoid thin-glyph percentile artifact, keeps
existing contrast threshold/size/area/edge limits and never changes the
non-diagnostic gate. Raw evidence in this endpoint is for inspection only,
including candidates; not a reading or accepted observation. Crop image
re-encoded to JPEG ≤256px per side, ≤128KiB, no EXIF, transient local HTTP
with no-store. No preview in persistent database beyond already-saved original.

Separate fresh synthetic gate comparison (105 cal/147 held-out panels) found
P5/P95 eliminates known-crop quality rejections (143/780 cal and33/1092 heldout
before, zero after) but increased deliberately uncertain crops passing quality
9/84→25/84. Stock OCR fixed90 had a false unknown crop after robust correction,
and threshold95 selected with zero calibration false had zero complete
held-out frames. This is diagnostic improvement, not safety qualification.
Alternative official Apache-2.0 PaddlePaddle English PP-OCRv5 mobile ONNX,
pinned revision3fafbc3b5dcf93dd72add9f48368be8a3a2cd33b, SHA256
b5f833dfc5d0eb71da397b4efa06ebeee9b431b690a47d6af40d77d8eabc557f, 7.85MB,
showed better synthetic candidate coverage, 1326/1680 correct crops/zero wrong
at calibrated99.9 vs stock1048/1wrong on same heldout, 20/210 complete vs5/210;
both low complete coverage. Not bundled or deployed. Further evidence held
in ignored local synthetic prep. No automatic publication enabled.

Explicit stock diagnostic uses fixed trusted installation paths for Tesseract
(/usr/bin/tesseract, /usr/share/tesseract-ocr/5/tessdata); when absent, diagnostic
returns engine_unavailable. The Docker image pins the official Python slim-trixie base manifest,
Debian tesseract-ocr 5.5.0-1+b1 and tesseract-ocr-eng 1:4.1.0-2 without
recommended packages; build checks exact ENG_SHA256 and engine version.
See the [Debian engine package](https://packages.debian.org/trixie/tesseract-ocr)
and [English language package](https://packages.debian.org/trixie/tesseract-ocr-eng).
CI verifies the installed local adapter on a synthetic seven, with the
test font outside the runtime image. No runtime model download or external
OCR service. Target-device performance and accuracy remain unverified.

The bundled phase provider is now the default explicit saved-reference
diagnostic engine; stock Tesseract remains independently selected with
request engine:"stock". Read the [separate pinned wheel phase model
attribution, phase evidence and deployment contract](wheel-phase-model.md).
No automatic stock fallback for a rejected or unavailable phase estimate:
choose the stock diagnostic explicitly. The existing text OCR candidate
thresholds and publication restrictions have not changed.
