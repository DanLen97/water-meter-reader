# Generic wheel phase optical evidence contract

No AI model weights are bundled or downloaded. The separately installed exact
V2 package has its own restricted full-window operational policy (see
[model card](model-card.md)); this generic per-wheel phase interface remains
independent and does not qualify physical readings.

The `WheelPhaseEngine` protocol is a testable optical seam, independent of the
user interface, region configuration, reading validation, persistence and MQTT.
It accepts one already aligned RGB wheel crop plus real adjacent context and
returns 100 finite log masses representing visible wheel phases 0.0–9.9.
A model may reserve mass for unknown evidence; the decoder never renormalizes
it into a visible digit. Uncertain observations and finite adjacent digit pairs
(including 9→0) are not accepted cumulative readings. Fractional phase does not
add fractional volume when lower configured places already represent it.

Tests use deterministic fake optical evidence only. Default deployment uses
`UnavailableWheelPhaseEngine`: the explicit phase diagnostic returns an
unavailable result with null evidence and candidate, not an automatic OCR
fallback. Stock classical OCR is available independently as an explicit
saved-reference diagnostic. Other compatible packages remain diagnostic until their specific operational
policy is independently reviewed. This generic interface alone never qualifies
HA publication.
