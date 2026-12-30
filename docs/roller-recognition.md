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
No Docker, package, model, UI, or API changes in this isolated core. Current
Pillow dependency and Python standard library suffice for the code without
new Python packages. No artifact included.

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
`python -m pytest -q tests/test_roller.py tests/test_tesseract_roller.py`.
Optional exact local CLI smoke runs only when stock binary, data file and
DejaVu font are available. In absence of optional installed engine the common
core and missing-engine behavior remain testable; never fetch assets in CI at
runtime. Controlled synthetic subprocess fixture checks bounded stdout,
deadline, and malformed duplicate words; no actual images. Tests do not
establish hardware recognition accuracy.
