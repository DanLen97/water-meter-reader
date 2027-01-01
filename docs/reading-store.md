# Reading persistence and history (#8/#9)

The SQLite persistence and history boundary is integrated in schema v9, but does not itself run a scheduler or Home Assistant publisher. Migration calls create_reading_tables(db) inside the Store migration transaction without fabricating measurements. Existing and legacy setup configurations default to disabled. Up to 256 persisted enabled meters are permitted; disabled/demo configurations may still exist within the 1,000-meter limit. The enable cap is checked atomically before a new enable, and a conflict never silently disables another meter. Do not initialize a second competing scheduler or enable physical acquisitions based solely on a confirmed setup.

- prepare(meter_id,generation,frame_count,capacity_ml=None) reserves a strictly increasing range of capture sequences and a new UUID observation ID in a BEGIN IMMEDIATE transaction. Returns AttemptFence with immutable consensus Snapshot and Layout. Capture IDs are derived from reservation and sequence; actual capture UTC timestamps and trustworthy elapsed-time continuity must come from the acquisition adapter. Gaps after crash or failure are expected; reserved IDs are never reused. A later reservation supersedes an unfinished one, but the scheduler still must hold its actual lifetime transport/CPU lock.
- record(fence,decision,completed_at_ms,lease_check,diagnostic=None) uses a second transaction to verify persisted source revision, configuration revision, exact reference and geometry, manual baseline event, accepted-state snapshot and active reservation. Recheck live scheduler lease before mutation and serialize its final check with actual SQLite commit under the lease guard. Guard order is scheduler, runtime, phase; no vision, network or ordinary transaction preparation runs under these locks. A stale/duplicate returns false, never triggers publication. Passed Decision must be the real trusted consensus result, not a client-provided object; storage also checks its reservation, candidate/watermark and fixed-point increments against the configured flow. For transport failure without a Decision, supply a safe failed_reason code.
- Accepted state, last accepted event, accepted history, attempt summary, and capture watermark commit atomically. Rejected/provisional/failed attempts cannot become accepted readings; valid consumed acquisition evidence may advance only the watermark. Provisional corroboration stays in the scheduler's bounded RAM, not in accepted history. On restart use persisted baseline + watermark/reserved sequence; never replay missed schedules.
- Initial manual baseline becomes acceptance starting raw and total, not a measurement. It does not create an accepted event or publication. Subsequent accepted reads do not change the manually entered meter baseline. After accepted history, changed manual baseline or physical calibration requires explicit replacement/resume review. confirm_resume binds current revision, reference digest, newly confirmed manual event and last accepted observation ID. It resets the internal acceptance starting point to the explicitly confirmed physical display and preserves all previous accepted events unchanged. The manual event's actual timestamp must follow prior verified observation/watermark. No new accepted event, artificial consumption, publication or historical rewrite is generated; only a fresh confirmed physical meter display may be published. Future UI must disclose and explicitly confirm this action; a fresh manual event is required even if its raw value is unchanged.
- Rollover is off by default. Operation rollover_capacity_m3=null means off; an explicit exact decimal capacity must match the configured full display wrap limit. The store reads the persisted opt-in rather than inferring it; an optional supplied capacity is only a matching assertion. Complete independent burst evidence and witnessed wrap remain consensus requirements.
- last_accepted(meter_id) exposes only the immutable last accepted event with observation UUID, raw and cumulative integer mL, actual observed UTC ms and calibration/acquisition identities. History is accepted-only; attempts provide quality/failure counters and a diagnostic-availability flag. Diagnostics are optional bounded original/overlay JPEGs verified before insertion; no arbitrary paths, URLs or credentials. Default history 1,000 per meter, attempts 200, diagnostics 10 per meter and at most 64 MiB total logical retained JPEG bytes. Retention limits are configurable by the deployment operator through the bounded environment settings documented in [development.md](development.md#bounded-local-retention); existing records are pruned on next startup as well as future attempts. Pruning never deletes the durable last accepted state, and image deletion makes SQLite pages reusable (does not promise immediate file shrink or secure erasure).

The synthetic test suite checks restart recovery, atomic rollback, duplicate and superseded attempts, stale source revision, canceled completion, mismatch/forged measurement rejection, long-gap provisional state, failed acquisition gaps, explicit replacement continuity, true versus unconfigured rollover, accepted-only history and diagnostic retention. No actual camera, live broker or hardware accuracy claim.

## Configuration and HTTP history

- Operation adds enabled (boolean, default false) and rollover_capacity_m3 (exact decimal m³ string or null). Existing six-field clients can omit these fields on operation PATCH; their prior settings are preserved unless invalidated. Geometry/reference/source changes disarm acquisition and clear rollover capacity. Enabling requires current confirmed camera, geometry, manual baseline and positive maximum flow, plus any required replacement review. The application scheduler reads this explicit persisted enable intent, starts only eligible meters, and leaves default physical acceptance unqualified.
- A manual baseline change after accepted history disarms acquisition. An explicit same-value fresh review uses refresh_baseline:true together with confirm_baseline:true on the operation step; ordinary unchanged settings do not manufacture a new manual event. After review, POST /api/v1/meters/{id}/configuration/resume with expected_revision, reference_digest, manual_event_id, previous_observation_id, confirm_replacement:true. The event must be newer than the verified observation/watermark. Resume establishes the expressly confirmed physical starting point and preserves accepted history, and does not enable acquisitions; enable separately.
- GET /api/v1/meters/{id}/reading returns meter_id, last_accepted (nullable accepted event), latest_attempt (nullable), latest_diagnostic (nullable most recent retained image-pair attempt DTO, may be older than latest_attempt), schedule (display-only volatile scheduler state), manual_baseline_m3, manual_baseline_confirmed, manual_event_id and resume_required. The single accepted public value is raw_m3, a canonical exact physical-display decimal string, actual observed_at_ms UTC, observation_id and hashed calibration/acquisition identities. New proven V2 accepted events carry optional operational_policy_id (`own-window-rollover-v2-static-burst-v1`); legacy events remain unchanged and do not retrospectively gain operational provenance. Attempts report outcome/reason, completed_at_ms, candidate_raw_m3 (nullable, never accepted), quality_ppm (nullable), consecutive_failures and has_diagnostic. Attempts also report nullable `duration_ms` (elapsed scheduler-monotonic milliseconds from actual attempt start through capture/evaluation, including capture spacing, but not persistence) and nullable `model_score_ppm` (minimum raw visible-digit model score over the complete accepted reviewed V2 burst, not a calibrated probability or a substitute for `quality_ppm`). Missing/older attempts, incomplete or rejected/provisional/failed bursts and other policies do not acquire a V2 model score; elapsed time may be available for any recorded attempt. Schema v7 to v8 adds both nullable fields without backfilling. Attempts also report nullable `optical_hint_m3`, a diagnostic-only exact fixed-point number from all raw roller digits in the same retained final image/overlay pair for a rejected attempt. Existing diagnostic rows migrate additively without fabricated hints. A pruned, missing, incomplete, unaligned, mixed dial/roller or replayed pair has no hint. This is not a consensus candidate, accepted reading, manual baseline, or publication input. No raw image, credentials or camera URL appears in the DTO.

- Schema v14 to v15 adds three nullable bounded integer millisecond columns to the same attempt row, without backfilling, changing retention, or modifying accepted history. The optional read-only `stage_timings_ms` object is emitted only when at least one valid stage was measured: `camera` (camera adapter calls, including any adapter-local JPEG validation), `preparation` (source/reference revalidation, additional image validation, geometry and registration/alignment), `recognition` (known stock/phase/window recognizer calls, including their input/output preparation), and required `unmeasured` (existing rounded attempt duration minus the measured stage sum). A missing stage is not zero; it remains included in the unmeasured remainder. Frame spans are aggregated before rounding down, retries use a fresh reservation, and the same monotonic timebase as `duration_ms` is used. Inter-frame spacing, semaphore/worker waits outside measured spans, reservation, consensus and other uninstrumented work remain in the remainder. The original duration ends before persistence, and excludes mandatory recording, late failure-overlay work, and optional postcommit diagnostics/training collection. Those are not benchmarked by this breakdown. Invalid optional metadata is discarded without affecting the measurement/publishing outcome; only exact nonnegative safe integers whose sum does not exceed the overall duration are retained. The API exposes no raw profiling timestamps, identities, network or image data. The optional breakdown is displayed only in expanded history details.

- GET /api/v1/meters/{id}/history?limit=100 returns meter_id, bounded readings and attempts arrays (1–100 per array; default 100). Each array is most recent first and names its status explicitly. Only accepted measurements appear under readings.
- GET /api/v1/meters/{id}/attempts/{observation_id}/diagnostic/{original|overlay} returns one retained validated JPEG scoped to the exact meter and attempt. Missing, invalid, pruned or foreign-meter image returns 404. Same trusted-LAN no-login boundary and same-origin/CORP/no-store guards as existing reference images; image response retains a bounded slot until transport completion or cancellation. Keep the service private with trusted-network access only.

- PATCH /api/v1/meters/{id}/acquisition accepts exactly `expected_revision` and boolean `enabled`. It changes only scheduled acquisition eligibility, applies the same confirmed configuration/baseline/camera/flow/resume gates when enabling and never reconfirms the baseline or changes HA inclusion. Meter list/detail/create/update DTOs include `acquisition_enabled` (persisted opt-in, not a live-running status).
- DELETE /api/v1/meters/{id} requires exactly the current `expected_revision` and `confirm_delete:true`. Returns 204 only after transactional deletion of the meter's configuration, reference, manual baseline events, accepted history, reading state, attempts and retained diagnostic images, with no change to shared camera sources or other meters. A stale revision, active global HA output, busy MQTT worker or pending owned topic for this meter returns 409. Complete previously authorized broker cleanup separately; the deletion itself never sends MQTT. The idle worker lock and SQLite writer fence prevent stale local journal/reading commits. Only this meter's event floor is removed after retained ownership is cleared. SQLite pages/backups may retain bytes; this is logical deletion, not a secure-erasure guarantee.

Accepted events written under the reviewed exact local V2 operational policy now retain nullable canonical provenance (policy ID, verified model ID/artifact SHA-256/manifest SHA-256 and clock-continuity policy). Schema v6→v7 adds this metadata to history and durable last accepted without backfilling existing rows. Acceptance still requires the atomic capture/revision fence and runtime qualification lease; first operational policy accepts only a complete static burst of eight confirmed, physically ordered rollers, with no inferred wrap. Optical candidate scores are raw model output, not calibrated confidence (`quality_ppm` remains null for this policy). The retained accepted image/overlay is never represented as an unconfirmed hint.

Normal MQTT output is permitted only with explicit global and per-meter inclusion, current verified operational package/clock readiness, supported current layout, and exact matching accepted-event provenance plus acquisition/calibration identity. The send gate uses a fresh host-clock observation before snapshot selection and another after final snapshot validation (SQLite writer lock, then clock guard); it rechecks the revocable readiness epoch immediately before each nonblocking send start. No clock lock spans connect or PUBACK. Authorized cleanup without qualified measurements remains available. Old or explicitly injected unprovenanced rows remain readable history but cannot be published by the normal app. The MQTT water state is strictly the confirmed physical `raw_ml` display as an exact decimal in m³, never the legacy accumulated `total_ml`. Existing private acceptance proof columns and historical rows remain unchanged. Internal state is reset to the newly reviewed baseline on the explicit replacement/resume path; no manual value is published. The journal permits a lower physical display only after an independently qualified reading beyond a fresh bound owner-confirmed reset (later than the prior published event). HA discovery remains `total_increasing`; HA handles its own statistics. A schema cutover fence bars every pre-upgrade accepted observation and legacy journal event from being resent after the upgrade, even on reconnect. A fresh qualified observation is required; retained broker state and historical HA statistics are not cleared, converted or rewritten by Water Meter Reader. Existing HA statistics may require separate operator review if the previous payload included an offset. A per-meter configuration change requires a fresh accepted event for the new acquisition revision. Global enable alone may publish the latest durably qualified event of the current identity; disabling/exclusion retains existing authorized cleanup behavior. The first operational policy is narrowly scoped early evidence, not a guarantee of accuracy on every physical meter.

## Retained V2 per-digit diagnostic evidence (#34)

Schema v8 to v9 adds bounded child rows under existing retained attempt pair
ownership, with no backfill or new independent storage allowance. Only the exact
selected reviewed static V2 policy and confirmed eight-roller layout produce
this optional evidence. Each stored frame binds the actual capture sequence
and SHA-256, observation and meter ID, policy/model/artifact/manifest identity,
and calibration/acquisition revisions. It records the actual alignment result,
observed strong-center count, unique raw candidate/top score (including a unique
unknown-class score), matched center presence/index where present, and precise
per-region raw gate reason. A low raw score is below 0.90; strong matched centers
require presence at least 0.75. These scores are not calibrated accuracy
probabilities. The unqualified phase head is not a failure reason in this
static raw-only policy. Whole-frame completeness is optical only; accepted
status still depends on the existing independent capture, clock, consensus,
flow, replay and transaction gates.

An optional 640x96 JPEG contact sheet contains eight 80x96 tiles in confirmed
position order. Each tile shows the exact registered reference-space region
scaled to fit with neutral padding; it is **not** an independent model input.
The whole-strip model is run only during acquisition. Unaligned frames have no
crop. If capture/evaluation failed before usable evidence or the optional
rendering/storage budget cannot retain it, details remain unavailable, never
reconstructed. Optional contact-sheet rendering and detail insertion occur only after the
mandatory attempt, reading and any required contextual proof have committed.
One process-wide nonwaiting optional worker reserve (no queue) has a separate
one-second deadline; retained aligned RGB references are capped at 32 MiB per
attempt (at most 96 MiB across two default concurrent attempts and the single
detached worker, conservatively four bytes per pixel). This accommodates two
1600x1200 captures expanded by a 90 degree and -13 degree orientation (~21.35 MiB);
frames beyond the cap retain metadata only. The worker does not use mandatory image slots or the scheduling record
budget. A stalled worker prevents another optional worker from accumulating,
not subsequent measurements. The late append revalidates the retained exact
parent, identity and stored contextual proof, uses a nonwaiting database writer
and skips on expiry, busy storage, pruned/changed data, or full shared budget. Retention includes both metadata bytes and sheets under the
existing diagnostic count and total byte caps, cascading with the parent pair.

`GET /api/v1/meters/{id}/attempts/{observation_id}/digit-evidence` returns the
exact matching retained policy-bound envelope and ordered frame metadata, or
404 if unavailable; `GET .../digit-evidence/{frame_index}/sheet` returns only
the matching bounded JPEG (0–9, at most 64 KiB), or 404. Both are read-only,
noncacheable and meter/attempt-scoped. No raw image paths, credentials,
network or inference are used for readback. Attempt DTO `has_digit_evidence`
is false when no retained child exists.


### Context-assisted V2 events (#35)

Schema v10 adds `reading_context_evidence` (bounded canonical original
capture/anchor/interval inputs, SHA-256 corruption detection, actual raw minimum)
and `reading_context_clock` (opaque process session/epoch and actual accepted
capture monotonic milliseconds). No prior event receives new metadata.
Context proofs are retained while either the corresponding accepted history or
attempt row remains; optional image and per-frame diagnostic retention cannot
erase a current accepted proof. Clock markers follow accepted history, and
pruning the independent anchor prevents further contextual acceptance.

Ordinary v1 event/attempt DTO fields and the >=900000 ppm `model_score_ppm`
constraint remain unchanged. Actual contextual acceptance has
`operational_policy_id="own-window-rollover-v2-static-burst-physics-context-v1"`
and `context_assisted:true` on the accepted event. The matching attempt has
`context_assisted:true`, `context_raw_score_ppm` (actual minimum raw model score,
500001..899999) and `model_score_ppm:null`. It remains an accepted native
coherent burst with no calibrated quality. Optional retained #34 per-frame
evidence uses the new exact policy ID, complete frames and
`context_supported` reason only on actual assisted digits; other raw
digits keep their original scores and `raw_digit` reason. The writer assigns
these labels from independently validated proof and discards inconsistent
optional detail rather than claiming contextual evidence that did not occur.
The restart/clock-session anchor requirement and proof arithmetic are in
[v2 operational policy](v2-operational-policy.md#context-assisted-extension-35).

The History chart reads `GET /api/v1/meters/{id}/reading-series`, a
no-store, meter-scoped snapshot of the currently retained accepted history.
The response contains only `meter_id` and `points` (each with the actual
`observed_at_ms`, canonical exact decimal `raw_m3` and boolean `break_before`). The chart does not join across a confirmed manual reset or any lower physical meter reading; no reset baseline point is invented. It is bounded by the
configured history count (at most 10,000), ordered ascending by observation
time with storage row ID as an internal tie-break. Observation timestamps must
fit the same UTC year-9999 display domain as the existing reading DTO. Manual baseline events,
provisional/rejected/failed attempts, images and diagnostic hints are not part
of this series. The read does not alter retention or acceptance.

The small diagnostic graph is on the History tab only. Its 6 h / 24 h / 7 d /
All ranges select actual retained timestamps (the default 24 h ends at the
browser's current time). Empty and single-point ranges are shown explicitly.
The vertical coordinates use exact integer millilitre differences, and point
inspection shows the actual local timestamp (including stored fractional seconds
and UTC offset) and exact cumulative m³ value in a point-anchored tooltip.
Hover and touch require a nearby retained point; keyboard navigation uses the
same actual points. There is no permanent visible detail row, and an accessible
point description remains available.
Line segments link only adjacent observations no more than one hour apart and
not separated by a long gap relative to the visible lower median positive
spacing. With at least three positive intervals, the gap threshold is the
larger of 1.8 times that median or that median plus 90 seconds, capped at one
hour. With fewer intervals it falls back to one hour. This distinguishes a
10-minute hole in a regular five-minute series without assuming historical
scheduling or interpreting normal capture jitter as an error.
Green bands highlight the same close observations connected by the unchanged trend line; red hatched bands
mark only the actual long intervals between retained confirmed readings. No
historical scheduling or failure cause is inferred, and no band extends beyond
the observed extent. Natural local-time axis ticks are visual labels, not
measurements; clock-offset changes distinguish repeated daylight-saving times.
Connecting lines are a diagnostic visual aid, not interpolated measurements
or a consumption calculation. Chart readback refreshes with visible History,
has an independent 12-second readback deadline, is cancellable on navigation,
and never changes measurement
acceptance, retention, or Home Assistant output.

### Last-center absent corroboration (#42)

Schema v11 adds `reading_last_center_evidence`: bounded canonical proof,
proof digest, actual minimum raw score across **15 observed digits**, actual
complete last roller score and complete capture index (0/1). It is retained
independently of optional diagnostics and pruned only when both the accepted
history and attempt rows are gone. No previous row receives new metadata.
The accepted observation time and capture sequence belong to the actual
complete image; watermark consumes both original captures and digests. The
clock-session metadata uses that complete capture's actual monotonic time.
Only a latest independently qualified v1 anchor can authorize this exception;
neither #35 nor #42 events may become the independent prior for #42.

Accepted event DTO: explicit `partial_corroboration:true` and policy ID
`own-window-rollover-v2-static-burst-last-center-absent-v1`. Its matching
attempt DTO: `partial_corroboration:true`, `partial_raw_score_ppm`
(900000..1000000, true observed minimum), `complete_last_score_ppm`
(950000..1000000), `complete_capture_index` (0/1), `model_score_ppm:null`.
The native accepted candidate is only the complete frame; no partial candidate
or missing raw score is emitted. Optional retained evidence uses the new exact
policy ID, one complete 8-center frame and one incomplete 7-center frame;
the latter's final digit has `center_unmatched` and null raw fields. The
postcommit writer annotates this provenance only after re-reading and validating
the actual durable proof. The latest failed attempt is not relabeled as
accepted or assigned the previous attempt's raw score.
