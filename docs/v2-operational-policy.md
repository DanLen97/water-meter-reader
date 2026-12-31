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
