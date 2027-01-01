# Local learning queue and export

Learning is per-meter opt-in, disabled by default (including upgraded databases).
It is a private local review queue, not a model training or measurement control
feature. Enabling it does not start acquisition, change baseline or resolution,
enable Home Assistant, download models or change any recognition gate. Configure
acquisition separately. No training or automatic model upgrade runs on Reader.

## Collection and storage

Only a newly recorded attempt with an existing retained original JPEG is eligible.
All actual original JPEGs already captured in that acquisition are retained
atomically as one group, or none is retained. A failed acquisition can yield an
explicit shorter actual prefix; expected and actual frame counts distinguish it
from a complete group. Identical original bytes within a group remain distinct
capture sequences, never evidence of independent measurements. No additional
camera requests, reconstructed images, or fabricated times are used. Collection
captures the enabled setting revision before acquisition, then independently
checks that the same setting, configuration, acquisition/calibration identity,
and exact last original still exist after the mandatory reading transaction
commits. A paused, re-enabled, replaced or pruned parent is not copied. The
separate process-wide nonwaiting daemon (one reserve, one-second optional
deadline, no queue) can skip if busy; it never gates accepted reading, next
schedule or MQTT. Optional SQLite writes serialize through a deadline-bounded
gate, never waiting on a busy mandatory SQLite writer.

The queue retains difficult/rejected/provisional/failed/context-assisted groups
and up to 40 distinct normal accepted cumulative totals per meter (one normal
representative on the last actual image per group). Exact ordered digest tuples
are deduplicated **between** groups of matching acquisition/configuration and
outcome, never by dropping an individual capture. For verified aligned
eight-roller geometry, a private fixed RGB signature is computed independently
for each actual capture from already-retained bounded aligned images. No
extra aligned frame copies or alignment reruns are performed. Near similarity
can suppress a group only if **every ordered frame** is comparable to the same
position in an existing group with the same actual/expected count, geometry,
acquisition identity and status/reason. Missing signatures, changed earlier
frames or differing counts preserve the group. The comparator checks every
roller and local pixel block: per-roller/channel mean at most 3.25, local 4x4
pixel block/channel mean at most 8 and maximum pixel/channel change at most 35
(all 0–255). No OCR confidence is consulted. Signature sets are stored only
when complete and within the existing 512-signature (6 MiB) global cap;
otherwise the group is retained without near deduplication. No labels are
inferred/transferred, and ordinary diagnostics are not filtered.

Schema v19 transactionally preserves all existing single-image examples and
human labels, without backfilling fake groups. Each new complete or partial group
has distinct per-capture image identity and status. Retention remains capped at
200 images per meter and 64 MiB total original JPEG bytes across meters. A
bounded independent metadata allowance (16 MiB including reserved shadow
metadata) also applies. Insufficient capacity skips the **whole** new group,
with no silent eviction. Learning copies survive ordinary history pruning;
explicit example deletion removes that original and its raw evidence, and
removing the final image of the group removes its parent replay metadata and
pinned shadow. Explicit meter deletion removes associated data. A setting
toggle does not delete prior learning examples.

Each new group stores only the exact existing capture sequence/digest/dimensions,
actual UTC and monotonic sample plus per-sample verification, actual attempt
start/completion, whole-attempt clock qualification when evaluated (otherwise
null), opaque clock session or null, bounded attempt reason/status, actual
pre-attempt confirmed state/watermark/previous accepted digests, policy limits,
and whitelisted acquisition/calibration identities. Missing contextual proofs
are explicit; this is **replay-oriented evidence, not proof of a fully
reproducible native decision**. Geometry contains reference digest/dimensions,
orientation, digit/dial geometry and exact region weights/resolution; no source
URL, credentials, meter name or whole operation configuration is stored. Raw V2
optical metadata for each actual frame is retained when valid, without rendering
or borrowing from a different frame. If an exact independent V3/R3 shadow
result is retained, either transaction order pins it into the learning group;
otherwise it remains null. Ordinary diagnostic expiry cannot remove a pinned
result.

The raw suggestion, when available, comes only from the exact complete native
accepted last-image candidate or an existing exact-pair optical hint; it is not
a label or acceptance claim. Context-supported and absent-last-center evidence
do not become automatic suggestions. On eight supported V2 rollers an additional
editable `suggested_display` mask preserves each exact frame's uniquely assigned
visible majority classes (raw score strictly above 0.5 and center presence at
least 0.75). Missing, tied, unknown, ambiguous, invalid-offset or unassigned
positions remain question marks; no digit is borrowed from another capture or
fused accepted reading. Weak visible classes remain unconfirmed. Every image
begins pending with no label, and no label transfers to another capture.
Legacy nullable optical masks are unchanged; no backfill of burst evidence.

## Review and export

Explicit human confirmation/correction labels the **raw display value**, not the
cumulative accepted total or consumed volume. The value is an exact nonnegative
decimal within the captured display range and on its captured resolution lattice.
Marking uncertain clears the label. Settings and each example have independent
revision/CAS checks. Example deletion requires confirmation and revision;
the **Delete all photos** action explicitly confirms all retained training images
for the selected meter (confirmed, pending, uncertain), regardless of the list
filter. The dialog displays the total and counts by status and explains that pending and uncertain images are excluded from the confirmed-only
ZIP but can be included via the separate explicit burst export. The complete set of IDs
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

### Complete acquisition-burst archive (explicit, schema 2)

The existing **confirmed-only** ZIP remains available without changes to its
schema-1 manifest or confirmation rules. A separate **burst ZIP** contains every
retained original image of newly collected acquisition bursts, **including
unreviewed and uncertain images**. Those images have explicit `status` and
`label_m3: null`; no label is taken from a neighboring image or accepted reading.
Legacy single-image records without complete-burst metadata do not appear in the
burst ZIP, but still appear in the confirmed-only archive if explicitly labeled.

The private download `water-meter-learning-bursts.zip` contains original JPEGs
under `images/<example_id>.jpg` and `manifest.jsonl`, with one schema-version-2
record per acquisition attempt. Each record has `burst` (immutable replay
metadata with exact captured frames and timestamps), `geometry`, `shadow` (the
validated independent shadow result, or `null`), and `frames` (retained images,
their individual review state and labels, image checksums, exact sequence as a
decimal string, and validated per-image raw recognition metadata or `null`).
`burst.expected_count`, `burst.actual_count`, `retained_count` and `missing_indices`
distinguish a failed/incomplete acquisition from photos removed later. No new
images, timestamps or labels are fabricated. The historical capture metadata
identifies actual original frames even when an image was subsequently deleted;
no JPEG or separate raw frame evidence is returned for a deleted example.
Duplicate original bytes within one burst may represent distinct actual capture
sequences, **not evidence of independent measurements**. Replay metadata is not
proof of a fully reproducible native decision; missing context is explicit.

This explicit archive has the same local authorization and one concurrent-export
reserve as the confirmed-only ZIP. It is built in a private temporary file and
validated before a response begins: bounded to 64 MiB image bytes, 12 MiB
manifest, and 128 KiB ZIP overhead. A changed label, removed/added example, or
late shadow result during assembly causes a retryable export failure instead of
mixing snapshots. Download never changes the queue or measurement history.

## Scheduled sampling (training only)

Collection is opt-in per meter. **Settings → Training data** provides a five-field
numeric cron expression (`minute hour day-of-month month day-of-week`), a timezone,
and the next scheduled local occurrence. Default: `*/30 4-21 * * *` (every 30 minutes,
04:00 inclusive to before 22:00). The default timezone `local` uses the actual
host/container timezone, not the browser; set an explicit IANA timezone (e.g.
`Europe/Berlin`) or `UTC` if the server runs in a different timezone. Day-of-week
0 or 7 means Sunday; lists, ranges, wildcards, steps and normal cron day-of-month/
weekday semantics are supported. No shell is called. A missing timezone database
rejects unavailable IANA names instead of silently shifting the schedule.

This never initiates a camera request or changes the normal acquisition interval.
The first eligible regular attempt in each scheduled window can retain its original
capture group (or actually captured partial group after a failure). The window
expires 30 minutes after its cron occurrence, or earlier at the next occurrence;
all captured frames must also be within the permitted local hours/calendar dates.
A duplicate, expired, failed storage write or capacity refusal does not consume the
window. The slot is marked only in the same durable transaction as the images;
restarts, manual photo deletion and settings toggles cannot reopen it. Clock
rollbacks do not reopen earlier slots. DST gaps do not run; repeated scheduled local
minutes are distinct UTC occurrences. The preview shows the next cron occurrence,
not a promise that a measurement will happen or pass retention/deduplication.
Existing images/labels and exports are retained during upgrade and schedule changes.

## Training data review

The German UI is named **Trainingsdaten**, the English UI **Training data**.
For examples without a complete optical raw suggestion, the list can provide
a separate, display-only fallback from the most recent *earlier* retained
accepted raw reading for the same meter and capture revisions from a strictly earlier attempt. This uses the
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
- PATCH /api/v1/meters/{id}/learning — expected_revision and enabled; optional explicit schedule_cron and schedule_timezone together; stale revision returns 409 and invalid schedule 422
- PATCH /api/v1/meters/{id}/learning/examples/{example_id}/label — expected_revision, confirmed/uncertain status, raw label_m3 or null
- DELETE /api/v1/meters/{id}/learning/examples/{example_id} — expected_revision and confirm_delete true
- POST /api/v1/meters/{id}/learning/delete-all — confirm_delete true and the complete current list examples [{id,expected_revision}], including all statuses; stale or incomplete lists yield 409
- POST /api/v1/meters/{id}/learning/delete-confirmed — legacy confirmed-only exact list examples [{id,expected_revision}], confirm_delete true
- GET /api/v1/meters/{id}/learning/examples/{example_id}/image — same-meter original JPEG
- GET /api/v1/meters/{id}/learning/examples/{example_id}/preview — captured geometry crop, or 404 for original fallback
- GET /api/v1/meters/{id}/learning/export — confirmed originals and schema-1 manifest ZIP
- GET /api/v1/meters/{id}/learning/export-bursts — explicit schema-2 grouped acquisition ZIP, including pending and uncertain images

Existing local/HA ingress access, Host and mutation protections apply; all responses
are no-store. No example is a reading or a Home Assistant measurement.
