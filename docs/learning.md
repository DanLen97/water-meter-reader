# Local learning queue and export

Learning is per-meter opt-in, disabled by default (including upgraded databases).
It is a private local review queue, not a model training or measurement control
feature. Enabling it does not start acquisition, change baseline or resolution,
enable Home Assistant, download models or change any recognition gate. Configure
acquisition separately. No training or automatic model upgrade runs on Reader.

## Collection and storage

Only a newly recorded attempt with an existing retained original JPEG is eligible.
One actual original (at most the last captured frame of the attempt) is retained;
there are no additional camera requests or reconstructed images. Collection
captures the enabled setting revision before acquisition, then independently
checks that the same setting, configuration, acquisition/calibration identity,
and exact original still exist after the mandatory reading transaction commits.
A paused, re-enabled, replaced or pruned parent is not copied. The separate
process-wide nonwaiting daemon (one reserve, one-second optional deadline, no
queue) can skip if busy; it never gates accepted reading, next schedule or MQTT.
The learning and digit-detail workers serialize only their optional SQLite
write transactions through a deadline-bounded gate; neither waits for the
mandatory writer, and rendering, recognition and the scheduler stay independent.

The queue retains difficult/rejected/provisional/failed/context-assisted
attempts and up to 40 distinct normal accepted cumulative totals per meter.
Exact original SHA-256 and attempt identities are deduplicated per meter.
For new images with verified aligned eight-roller geometry, a private, fixed
RGB comparison signature is computed from each actual configured roller of the
same last frame, not from the OCR result or full camera image. Only images with
very similar **every** roller and local pixel block, the exact capture geometry
and acquisition identity, and the same attempt status/reason are suppressed.
The absolute RGB comparison uses a per-roller/channel mean of at most 3.25,
local 4x4 pixel block/channel mean of at most 8 and maximum pixel/channel
change of at most 35 (all from 0 to 255); no OCR confidence is consulted.
A changed digit/transition, significant illumination or local reflection remains
a distinct sample. No labels are inferred or transferred to another image, and
ordinary diagnostics are not filtered. Unavailable/mismatched alignment or
unsupported geometry leaves existing collection behavior unchanged. The new
schema v18 metadata is additive, not exported, never backfilled; existing
pending/confirmed photos and labels remain untouched. Fixed signatures use at
most 6 MiB total; at that cap, new images continue without a signature.
The learning queue is capped at 200 examples per meter and 64 MiB total original
JPEG bytes across meters; full or insufficient budget skips a new example, with
no silent eviction, even if the existing examples are pending. Existing ordinary
diagnostic retention remains unchanged. Learning copies survive ordinary history
pruning; explicit example deletion or confirmed meter deletion removes them.
A setting toggle does not delete prior learning examples. Schema v12 is additive
and does not backfill images.

Only the original JPEG, exact digest/dimensions, capture sequence and actual
host timestamp (with clock-verification flag), completed attempt time and
bounded reason, source attempt identity, explicit acquisition/calibration hashes
and the whitelisted captured display geometry are stored. Geometry contains
reference digest/dimensions, orientation, digit/dial geometry and exact region
weights/resolution; no source URL, credentials, meter name or operation state.
The raw suggestion, when available, is from the exact complete native accepted
last-image candidate or an existing exact-pair optical hint; it is not a label
or an acceptance claim. Context-supported and absent-last-center evidence do
not become automatic suggestions. Every example begins pending with no label.

On eight supported V2 rollers an additional editable `suggested_display` mask
preserves the actual last retained frame's uniquely assigned visible majority
classes (raw score strictly above 0.5 and center presence at least 0.75).
Missing, tied, unknown, ambiguous, invalid-offset or unassigned positions are
represented by a question mark; no digit is borrowed from another capture,
a prior reading or a fused/assisted accepted reading. Weak visible classes
remain unconfirmed. This mask is not a validated raw value or human label and
cannot be used as a partial confirmation. Existing exact per-image
`suggested_raw_m3` semantics are unchanged. Only the displayed exact capture
is used to produce the optical mask; the mask is retained with the learning copy after ordinary diagnostic
pruning. Schema v14 adds this nullable field; existing pending examples can
derive it only at upgrade from exact same-meter/observation/capture sequence
and digest plus matching calibration/acquisition identities and captured
place geometry in still-retained last-frame metadata. No label is changed;
without trustworthy metadata the mask stays null. Legacy derivation is also
skipped entirely if more than 500 candidate retained pairs are present.

## Review and export

Explicit human confirmation/correction labels the **raw display value**, not the
cumulative accepted total or consumed volume. The value is an exact nonnegative
decimal within the captured display range and on its captured resolution lattice.
Marking uncertain clears the label. Settings and each example have independent
revision/CAS checks. Example deletion requires confirmation and revision;
the **Delete all photos** action explicitly confirms all retained training images
for the selected meter (confirmed, pending, uncertain), regardless of the list
filter. The dialog displays the total and counts by status and warns that pending
and uncertain images are not included in the ZIP export. The complete set of IDs
and revisions is compared atomically with the database; added, deleted, or
relabeled examples cause a conflict without deleting anything. New examples may
still be collected after deletion if collection is enabled. No measurement
history, settings, or other meter's photos are deleted. The legacy confirmed-only
API stays available for explicitly selected confirmed IDs and revisions.

For review, a transient compact JPEG preview crops the padded digit/dial union
using the captured calibration snapshot on the original's EXIF-upright and
configured rotated canvas (at most 1200x720, 1 MiB). This is a geometry-only
preview, not verified registration. If capture/reference dimensions differ or
preview generation fails, the original is still available. The response carries
its own JPEG digest and the original source SHA-256; original bytes, label
resolution and ZIP are unchanged. No model is run on preview requests.

The scoped read-only ZIP contains only confirmed examples, intact original JPEGs
and versioned manifest JSONL with their exact hashes, confirmed labels and
whitelisted captured metadata. The archive is built in bounded private temporary
storage beside the private database in its writable volume (anonymous/unlinked
file with owner-only permissions on POSIX, removed on close), not one whole ZIP
in RAM; works with a read-only container root. One concurrent export, no
background upload.
Download never deletes, marks exported or edits examples. It contains private
images: handle it locally and share only with explicit owner authorization.
Training, dataset split and model publication are intentionally separate work.

## Training data review

The German UI is named **Trainingsdaten**, the English UI **Training data**.
For examples without a complete optical raw suggestion, the list can provide
a separate, display-only fallback from the most recent *earlier* retained
accepted raw reading for the same meter and capture revisions. This uses the
raw display, not the cumulative total, never future measurements or manual
baselines. The fallback is not persisted as optical evidence or exported as
a label. The editor keeps known optical digits, fills unknown positions from
that prior reading only when the shape and resolution match, and explicitly
identifies the unconfirmed fallback. The user must verify against the exact
stored image and confirm manually. After a successful confirmation and
authoritative refreshed snapshot, the next pending example opens automatically.

## Local API

- GET /api/v1/meters/{id}/learning/status — lightweight enabled/revision, pending count and usage
- GET /api/v1/meters/{id}/learning — same status plus bounded example metadata
- PATCH /api/v1/meters/{id}/learning — expected_revision and enabled
- PATCH /api/v1/meters/{id}/learning/examples/{example_id}/label — expected_revision, confirmed/uncertain status, raw label_m3 or null
- DELETE /api/v1/meters/{id}/learning/examples/{example_id} — expected_revision and confirm_delete true
- POST /api/v1/meters/{id}/learning/delete-all — confirm_delete true and the complete current list examples [{id,expected_revision}], including all statuses; stale or incomplete lists yield 409
- POST /api/v1/meters/{id}/learning/delete-confirmed — legacy confirmed-only exact list examples [{id,expected_revision}], confirm_delete true
- GET /api/v1/meters/{id}/learning/examples/{example_id}/image — same-meter original JPEG
- GET /api/v1/meters/{id}/learning/examples/{example_id}/preview — captured geometry crop, or 404 for original fallback
- GET /api/v1/meters/{id}/learning/export — confirmed originals and manifest ZIP

Existing local/HA ingress access, Host and mutation protections apply; all responses
are no-store. No example is a reading or a Home Assistant measurement.
