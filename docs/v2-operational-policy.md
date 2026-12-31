# Reviewed V2 roller-only static burst policy (#26)

The first operational policy is `own-window-rollover-v2-static-burst-v1`. It is deliberately narrow: only the exact operator-loaded `own-window-rollover-v2` package whose model and manifest hashes match the immutable registry, and exactly eight confirmed, consecutive descending roller places in physical left-to-right order, with no configured dials. Model integrity alone is not general qualification. No request parameter or generic model can select this policy.

## Optical evidence and limits

Each frame must have accepted static registration against its bound reference and exact confirmed nonoverlapping roller regions. The full-strip model must produce exactly eight distinct high-presence centers (raw presence threshold 0.75), one unambiguous correctly centered match per region, and a unique visible digit class with raw softmax score at least 0.90 in each region. The unknown class is included in that score; no missing region, zero, guessed digit, baseline or expected flow fills a gap. Scores are raw model outputs, **not calibrated probabilities of accuracy**.

The V2 phase head has not been qualified for mechanical position. In this specific policy neither phase logits nor the diagnostic phase head's transition/disagreement labels contribute to acceptance. They may describe purely diagnostic evidence; they cannot confirm, replace or veto a raw digit. The policy does not establish that a wheel is mechanically settled or that a carry actually occurred. A mechanical transition or correlated model error can cause multiple images to show the same wrong raw classification; high raw scores and independent consistent captures mitigate but do not prove accuracy. The conservative policy abstains on any whole-reading disagreement within the full fresh burst, and does not infer a rollover even from a low current raw number following a high prior reading.

The native consensus core independently binds capture identity, revision and monotonic UTC envelope, minimum spacing, age and burst span; identical JPEG bytes cannot count as independent corroboration. Any byte-identical frame overlapping the last durably accepted V2 burst also rejects the entire new burst, including after process restart or local diagnostic retention expiry. This bounded exact-byte gate does not detect all older replays or re-encoded images. It requires exact same raw fixed-point value across the entire configured burst. Static registration is a Boolean gate, not a manufactured alignment confidence; per-region raw score is its own explicitly named quality field, not calibrated confidence. No mechanical carry or wrap-side proof is asserted. Existing watermark, flow, backward, overflow, and long-gap corroboration constraints remain in force.

## Operational boundary

The host clock continuity policy is an explicit assumption of synchronized host UTC, not independent UTC authentication. It must remain ready across preparation, all captures and commit. Model identity, runtime generation, clock readiness and scheduler/configuration transaction leases must remain valid through durable commit. Generic/injected model or clock paths and unsupported layouts remain diagnostic-only. Rejected and provisional observations cannot become accepted values or MQTT output. For an accepted V2 attempt, the exact last frame and its observed raw-digit overlay may be retained under normal bounded local retention, without an unconfirmed optical hint. Stored acceptance provenance identifies the specific reviewed package and policy; it does not assert universal physical model qualification.

Synthetic tests check the gates and failure paths rather than physical accuracy. This is a deliberately bounded first policy, not approval of arbitrary meter hardware or mechanical carry models.


## Context-assisted extension (#35)

A separate policy identity, `own-window-rollover-v2-static-burst-physics-context-v1`,
may qualify a complete static burst only when the ordinary v1 optical gate
abstains and the original evidence supports an invariant-place exception.
All-high-score bursts still use exact v1 provenance and become independent
anchors. No score, missing digit, or model/package identity is substituted.
This is not mechanical carry inference or model fine-tuning.

The previous accepted event must be the current durable confirmed state with
exact meter, calibration, acquisition, source, configuration and manual-event
identity. The independently qualified anchor is the newest retained v1 event
in that scope, and is not renewed by contextual acceptance. Both must carry
the same currently ready process-local host-clock session and epoch marker
and their actual capture monotonic time. Existing v1 rows have no marker;
a restart, readiness loss, replaced clock provider or pruned anchor requires
a new independently qualified v1 reading before context is available.
Current capture clock continuity and revocable commit lease remain mandatory.

At each capture, let A be anchor raw display in integer mL, R display
resolution and F configured maximum mL/h. Context takes the conservative
elapsed upper bound E = max(UTC elapsed, monotonic elapsed + 1 ms for flooring).
The reachable interval for **invariance only** is
[A, floor_to_resolution(A + floor(F*E/3600000) + R)].
The added full display resolution guards quantization at a carry boundary.
An enabled rollover, reachable display wrap, or long-gap boundary disables
context. A decimal place of weight W is invariant only when
floor(A/W) equals floor(upper/W): equal digits modulo ten at endpoints are
not enough. The native exact flow inequality from the *latest* accepted
reading and between captures is unchanged, as are all static-burst, watermark,
clock, age, replay, layout, overflow, and exact agreement guards.

A weak digit must be the actually observed unique visible raw argmax with
strictly more than 500000 ppm (floor of the full softmax including unknown),
below 900000 ppm, and match the invariant place. Every changing place must
still score >=900000 ppm. All eight real distinct correctly matched centers
retain presence >=750000 ppm and static registration. Unknown, tied, missing,
unmatched/ambiguous centers, low score on a changing place, confident
disagreement, contradictory classes, and differing full readings all abstain.
Configured frame count is unchanged; no frame is discarded to manufacture
agreement. The least significant place is not invariant under the full
resolution margin. Context cannot resolve a genuinely missing class or a
different raw reading. The native decision retains exact original raw scores.

Within the writer transaction the current durable last event, independent
anchor, clock-session markers, exact configuration, reservation, original
per-frame raw evidence, capture IDs/times/digests and native policy decision
are checked again. The writer recomputes context and native acceptance before
writing. Schema v10 adds bounded canonical context metadata with actual minimum
raw score and a corruption-detection digest, separate from optional image
diagnostics; retained proof is revalidated for MQTT against exact approved
provenance and current identities. Prior history references are checked if
retained; pruning cannot authorize new context. Normal publication is allowed
only for an actual new context event with valid durable proof, current exact
model/clock/layout and existing publication lease. No historical row is
backfilled, republished as contextual or assigned a higher score. An accepted
context event cannot become a new independent anchor.

Synthetic tests exercise exact integer/carry and quantization bounds,
same-session monotonic elapsed, low raw score/unknown/replay/clock and prior
identity rejection, actual synthetic model/registration/scheduler, repeat
assistance without anchor renewal, clock provider restart, durable writer
forgery attempts, schema migration and MQTT proof revalidation. No real
physical-meter accuracy or probability calibration is established. An erroneous
independent anchor, physical reset/backflow, or correlated model error may
still compromise readings; the host clock synchronization and meter
monotonic/maximum-flow assumptions remain explicit.


## Last-center absent corroboration (#42)

A separate policy, `own-window-rollover-v2-static-burst-last-center-absent-v1`,
may qualify **one actually complete capture** only when ordinary v1 and
context-assisted acceptance abstain. It applies only to exactly two fresh
independent registered captures in the existing pinned eight-roller layout:
one has all eight distinct matched normal optical centers/classes, each raw
visible score >=900000 ppm and final roller >=950000 ppm; the other has exactly
seven distinct high-presence centers, all accounted for in the seven leading
configured regions, all raw visible scores >=900000 ppm, and the final region
center genuinely absent. Presence threshold remains 750000 ppm for all
observed centers. The seven raw leading classes must exactly agree with the
complete capture. Any extra/off-center/ambiguous/tied/unknown/low-confidence
center or class, significant missing place, or disagreement abstains. No
score, class, center or complete candidate is created for the missing place.

This path requires the actual current durable latest accepted event to be the
same independently qualified v1 anchor (same configuration, source,
acquisition, calibration, manual event, and continuously ready process local
clock session/epoch). A contextual or partial-corroboration event cannot
authorize another exception: **a new fully qualified v1 reading is required**
first. No initial sample, old unmarked v1 event, restart/readiness loss,
long-gap, configured rollover, or reachable display wrap qualifies. All
existing verified acquisition identity, reservation, age, spacing, replay,
exact original JPEG digest, static alignment, maximum-flow and cumulative
overflow constraints remain.

The accepted value, capture sequence and UTC observation time are those of
the **actual complete capture**, whether it occurred first or second. The
native decision contains exactly one complete candidate; the native capture
watermark consumes **both** frames and both original digests remain in the
durable accepted replay fence. The missing last place is not inferred as
equal to that of the complete capture. If the incomplete capture occurs first,
the observed prefix must admit at least one resolution-aligned value reachable
from the confirmed prior at its own time and from which the actual complete
value is physically reachable by its own later time. This is existence only;
no such hypothetical value becomes a candidate. The complete capture's exact
flow inequality is never evaluated using the later partial time. The
conservative no-wrap guard uses the larger of elapsed UTC and actual
same-session monotonic elapsed +1 ms, plus a full display resolution.

Schema v11 adds a distinct bounded canonical evidence proof with actual
original frame scores, completed capture index, digest and proof hash. The
writer independently re-derives the complete candidate and exact native
decision under the existing CAS/lease before commit. Clock marker uses actual
complete capture time. The new provenance and proof are revalidated before
normal MQTT output (still requires explicit existing global/per-meter enable,
current exact pinned model/clock/layout and publication lease). No old rows are
backfilled or promoted; ordinary v1 and #35 policy remain unchanged. The
optional postcommit evidence worker can omit sheets/detail without affecting
acceptance. Its partial frame remains **incomplete**, with null last
candidate/score/presence/index, not an accepted full image. The retained
original/overlay pair still depicts the actual final capture, which may be
the partial one; metadata explicitly identifies the complete capture index.

Synthetic evidence validates these constraints, not real meter accuracy.
One actual high-confidence full image and seven matching leading classes
provide less least-place corroboration than ordinary v1, hence the independent
prior and narrow no-chaining policy. Correlated optical errors, incorrect
independent anchors and wrong physical assumptions remain possible.

## Per-roller corroboration (#49)

The independent own-window-rollover-v2-static-burst-roller-corroboration-v1
policy is considered only after ordinary V1, context-assisted and last-center
absent policies abstain. It requires exactly two independent registered fresh
captures of the same pinned eight-roller model and configuration and an actual
latest same-session independent V1 accepted anchor. Old, contextual and any
corroborated events cannot authorize it; another fully qualified V1 reading
must establish a new anchor first.

The optical adapter preserves valid matched regions in the presence of one
slightly invalid center offset, only when there are exactly eight accounted-for
peaks and the invalid peak belongs uniquely to the same calibrated region by
both nominal and actual coordinates in the normal central band. The narrow
limit is 0.5 < absolute offset <= 0.51; no clamping. Other seven peaks must
all be independently valid one-to-one matches. Larger invalid offsets,
extra/duplicate/unassigned or cross-boundary/ambiguous centers reject the whole
frame. The invalid peak is not matched or assigned a digit. Its actual unique
visible raw logits can veto a conflicting peer, never provide the accepted
class. A truly absent center requires exactly seven other accounted-for
matches. Legitimate matched weak visible classes remain their own real
evidence, not a substituted higher score. Unknown, tied or non-majority
classes are unsupported in this initial narrow policy.

At most one unresolved/weak place per capture; at least six shared, normal
qualified matching places. Each sole-source place must be a real matched
unique visible digit scored >=950000 ppm and presence >=750000 ppm. Both
normal matches require >=900000 ppm. Any differing visible class is a veto,
even weak or from the locally invalid peak. No place may be unresolved in
both captures. For any singly qualified higher place, the full reachable
interval from the prior through the later actual capture, including the
same conservative one-resolution margin as #35, must prove that place
invariant with its observed class. This is not guessing a place from the
prior. Long gap, any reachable wrap, configured rollover, replay, reset,
clock/identity changes or physically impossible raw/total values abstain.

If both captures securely see the last place, they must agree and the later
actual capture determines observation time; exact flow must also allow the
same value at the earlier time. If only one securely sees it, that actual
capture determines the accepted time and capture sequence. The other actual
observed leading prefix must admit a reachable resolution-aligned volume
compatible with the selected reading and inter-capture rate; existence only,
never selecting its missing last digit. The native decision has no complete
candidate, explicitly uses reason roller_corroborated_burst, and consumes
both capture sequences and both original digests. Neither incomplete frame
is relabeled complete; no synthetic image, candidate, or raw score enters
history. The actual minimum raw score is over actual valid matched evidence
only (including visible weak matches); invalid peak logits are only conflict
vetoes. Last-wheel score reports the actual selected observation. A separate
per-place source mask identifies first/second/both qualified observations.

A distinct bounded canonical evidence table stores original per-frame raw
evidence, exact matched center index and offset, invalid peak locality,
calibrated strip bounds, source masks, independent prior, capture metadata and
proof hash. The transactional writer rereads current geometry and anchor,
recomputes native proof and checks CAS/qualification/clock lease; MQTT
independently revalidates the retained proof, actual event time/sequence and
exact current identity. Optional diagnostic detail remains independent of
mandatory acceptance: missing/invalid matched digit fields are null, while
the observed sole source is explicitly marked, including the raw score.
No historical event is requalified. Ordinary acceptance, flow, clock,
registration and separate diagnostic retention remain unchanged.

Synthetic tests prove the chosen narrow conditions and adversarial abstention,
not real-world meter accuracy. A wrong independent anchor, correlated model
errors, unmodeled meter transition or violated monotonic/flow assumptions
remain limitations.

## Manual first-reading bootstrap (#71)

Separate local-only policy own-window-rollover-v2-static-burst-manual-bootstrap-v1.
A confirmed manual baseline is not optical evidence or a published reading.
The writer requires absolutely no retained accepted history or last event, a
current confirmed manual baseline and exactly matching meter/geometry/source/
configuration/manual-event identity under the same reservation and lease.
The first actual optical burst still requires two fresh independent registered
captures of the pinned eight-roller model, all eight valid distinct matched
centers at >=75%, seven leading visible raw classes >=90% in both frames,
and identical actual classes. Only the last wheel may have one raw score
85% to below 90%, with the other >=95%. Any missing/unknown/tied/invalid or
conflicting evidence is rejected. Ordinary fully qualified V1 takes priority.

The manually recorded UTC timestamp must predate both captures and lie within
the existing acceptable elapsed window. No historical monotonic-clock
continuity is asserted: increases are restricted further by the elapsed time
actually witnessed from the ready-clock reservation to the first capture.
A larger increase cannot borrow unseen elapsed time, so if the existing
manual baseline differs materially, review and explicitly reconfirm a current
manual baseline, or wait for an ordinary fully qualified burst. No rollover,
reachable wrap, backward movement, or overflow. Both original digests and
watermark are consumed; accepted timestamp is the actual strong-tail capture.
No fictitious complete candidate or score is produced.

A bounded one-per-meter canonical proof persists independently of optional
diagnostics with actual observed classes, scores, geometry, clock and source
binding. It is rederived under the writer reservation and CAS. This initial
policy deliberately does NOT authorize MQTT publication, even with HA opted
in. A new fully qualified ordinary V1 reading is required before publication
or other context/partial corroboration. Optional diagnostics retain the actual
weak frame as below ordinary threshold, and the history explicitly labels
local-only optical bootstrap. No existing measurement is requalified.
