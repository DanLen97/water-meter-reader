# V3 independent-wheel shadow (experimental, opt-in)

The first frozen independent-wheel experiment is **not a qualified reading model**. It compares optical digit classification on already aligned frames from the existing approved V2 eight-roller configuration. It does not control any measurement, change a clock, relax any V2 rule, feed a baseline, change a total, or publish to Home Assistant. No model is downloaded or bundled. A different V3 candidate is not interchangeable.

## Legacy local package

Use an operator-owned directory containing the exact locally supplied ONNX artifact (`model.onnx`) and a small `manifest.json` with this contract:

```json
{"schema":"wmr-v3-calibrated-wheel-shadow-v1","artifact":"model.onnx","sha256":"91d0b8ecab4b146e778a56d90b1205f001bf1c2ce2c9dc121d26e9d289593308","size":811508,"input":["crop","float32","N",1,96,48],"output":["digit_logits","float32","N",11],"preprocessing":"calibrated-crop-raw-min-v1","temperature":1.2,"threshold":0.9,"operational":false}
```

Compute the SHA-256 of the manifest file as saved (including any whitespace). Set `WMR_V3_SHADOW_PACKAGE_DIR` to the absolute package directory and `WMR_V3_SHADOW_MANIFEST_SHA256` to that digest. The exact artifact hash, manifest content, tensor shapes, finite values and CPU-only native execution are checked. Neither the file path nor model contents are supplied by an HTTP client. Keep the whole package **outside the repository and build context**.

With the normal approved V2 model-package configuration and qualified clock already selected, explicitly add the optional overlay:

```sh
docker compose -f compose.yaml -f compose.window-model.yaml -f compose.v3-shadow.yaml up --build --wait
```

Optionally set `WMR_V3_SHADOW_THRESHOLD_PPM=850000` (85/100) to test lower optical reporting confidence. Unset or set `900000` for the frozen 90/100 default. No other value is accepted; malformed values disable the optional shadow without impacting V2. Keep the manifest itself unchanged at `threshold: 0.9` and use the exact same model artifact.

Without the overlay (and without the V3 manifest environment variable), the feature is inactive. A separately managed Compose service may mount the directory read-only at `/opt/wmr-v3-shadow-package` and set just that manifest digest in the service environment. A V2 qualification failure, missing or mismatched shadow package, unsupported meter geometry, invalid or unavailable alignment, or isolated inference failure must not grant reading authorization. A load or inference failure disables the shadow until application restart. Remove the overlay to disable future runs; previously retained shadow comparisons remain until their parent diagnostics expire.

## Target R3 local package (experimental)

Select `WMR_V3_SHADOW_MODEL=r3` to opt in to R3 instead of the legacy package (the default, or explicit `legacy`). Any other value disables the optional shadow. Keep the same read-only mount path and supply the SHA-256 of the **R3 deployment manifest** in `WMR_V3_SHADOW_MANIFEST_SHA256`. Never point at a training/output directory; the operator-owned deployment package contains only:

- `manifest.json`: schema `wmr-v3-target-r3-shadow-package-v1`, model ID `own-target-wheel-v3-r3-experimental`, `experimental_only: true`, exact `reference_digest`, `geometry_fingerprint`, `source_manifest_sha256`, the frozen recipe `{"model":"reduce-target","view":"mean","temp":1.5,"threshold":0.9,"quality_guard":true}`, `quality_threshold_ppm: 970000`, and an `artifacts` object mapping the two names below to exact `sha256` and `size`.
- `digit_model.onnx`: exactly 812462 bytes, float32 `crop` (`N×1×96×48`) to `digit_logits` (`N×11`).
- `quality_cnn.onnx`: exactly 279221 bytes, float32 `features` (`N×3×96×48`) to `known_logit` (`N`).

The manifest digest is explicitly operator-trusted, both fixed data files are checksum/size verified, and the isolated CPU-only child checks native tensor identities and outputs. No Python file from a mounted package is imported or executed; the reviewed application implements the frozen preprocessing. The geometry fingerprint is SHA-256 of UTF-8 JSON with sorted keys and comma/colon separators for `reference`, `orientation`, `digits`, `dials`. The exact reference bytes and confirmed geometry must already pass V2 upstream verification. R3 skips any other target (including changed calibration/reference), and rechecks the fence at the optional SQLite write. No data/model/reference is uploaded or downloaded. Changes to lighting, exposure or camera settings require separate evaluation before relying on the experimental comparison.

R3 uses the same canonical RGB crops, raw-min grayscale and the frozen resized chroma-soft 40×88 view, temperature 1.5, arithmetic mean of the two softmax probabilities, and an independent quality CNN using raw/local-gray/chroma-soft channels. The optical threshold is 90/100 (or explicit 85/100), but the independent quality gate **always remains 97/100**. Ties and unknown classes abstain. A raw class can therefore be rejected even when its optical score clears the selected threshold. Scores are stored as downward-quantized integer ppm and compared conservatively against these exact boundaries. R3 history stores the actual model, recipe, trusted manifest identity, optical threshold, independent quality score and rejection reason. V2 still solely determines measurements and Home Assistant output. To return to the original shadow, select `legacy`, use its own local package and manifest checksum, and keep or remove the optional threshold.

For an explicit target-only optical comparison, set `WMR_V3_SHADOW_PROFILE=target-6-7-70` **only** with `WMR_V3_SHADOW_MODEL=r3` and `WMR_V3_SHADOW_THRESHOLD_PPM=850000`. The fixed profile applies 70/100 to physical rollers 6 and 7, and 85/100 to the other six; the quality CNN still requires 97/100 for each visible candidate. The same exact target/reference geometry binding and worker isolation apply. It is not a measurement acceptance policy. Unset the profile or set `uniform` to retain the selected uniform threshold. Unknown profiles or incompatible model/threshold combinations disable optional shadow only. Each profile comparison records the exact profile identifier and eight applied thresholds; earlier comparisons without these fields retain their original scalar thresholds and are not rewritten.

## What the comparison means

Both variants receive the exact RGB crops from existing verified aligned observations and confirmed geometry, not an extra snapshot. They use independent wheel crops, Pillow BILINEAR resize to 40×76, median edge RGB padding to 48×96. The legacy variant uses min-channel intensity and float32 `/255`, with frozen temperature 1.2. Both use an optical reporting threshold of 0.90 by default (or explicitly 0.85). The 11th output class is unknown. A tied, unknown or below-threshold result is not an optical digit. The score is a calibrated optical estimate, **not** a probability of a correct meter reading or a safety guarantee. Mechanical phase/carry is not part of this model.

A V3 disclosure appears beside V2 digit diagnostics in retained history when a comparison was recorded. Each comparison stores its exact reporting threshold; previous comparisons without a threshold field retain their original 90/100 interpretation, without a historical rewrite. Each frame has the original capture sequence, visible candidate, raw winner, optical score and reason. The threshold-cleared optical sequence and (if different) raw sequence are separately labelled; unknowns remain question marks, and decimal placement is exact when the configured exponent layout includes units. Missing alignment or an image omitted by the existing memory budget is shown separately. No images are duplicated. The worker starts only after the V2 attempt commits, with one process-wide reserve and no queue; competing or expired comparisons are skipped. The native child has a bounded binary protocol, CPU threads limited to one, and a watchdog. The optional SQLite write has a separate one-second budget and abandons a busy mandatory SQLite writer immediately. V3 metadata has an independent 2 MiB global cap and is limited to 16 KiB per attempt, and is deleted with the parent diagnostic. It does not evict V2 data to make room. Comparison availability is best effort, not a measurement validity condition.

## Optional local two-burst pilot

This opt-in experiment (#97) is **not a measurement acceptance policy**. With the verified target R3 package, the explicit target-6-7-70 profile and 850000 ppm optical shadow threshold already configured, set `WMR_R3_FALLBACK_PILOT=1` in the reader service (the compose overlay passes this through). Any other value, absent value, legacy model or incompatible profile leaves the pilot disabled. Remove the variable or set 0 and restart to stop future pilot diagnostics. Existing diagnostics remain until their normal retention expires.

Only a durable native V2 `unresolved_region` rejection is eligible. A confirmed V2 result always takes precedence. Exactly two actual same-burst captures, distinct verified JPEGs, valid registration, eight unique V2 region/centre assignments, unique raw classes in both models and R3 quality >=97/100 are required. Wheels 1–6 require R3 >=85/100. Wheels 1–5 and 7–8 require V2 >=90/100 and agreement with R3 in each capture. Wheel 6 must have V2 >50 and <90 in both captures, with agreement in at least one; wheel 7 requires R3 >50, and wheel 8 requires a unique visible raw class with R3 >50 in at least one capture. Both entire R3 raw sequences must agree. These pilot bounds do not alter the optical profile displayed by the ordinary shadow.

The actual native capture envelope, reserved sequence and consumed watermark, clock continuity and exact calibration/acquisition identities are checked. The independent, current V2 operational reading remains the anchor; a manual start, context-assisted anchor, wrap, backward movement, changed 100-litre prefix, exceeded maximum flow/long gap or invalid timestamp cannot qualify. Both capture times must satisfy those protections. No operational anchor is changed. If that independent V2 anchor belongs to a previous, valid persisted clock session after a restart, the pilot can still compare fresh captures locally against its exact durable native V2 provenance and unchanged snapshot. The former monotonic timestamp is deliberately not reused. UTC ordering, prefix, nonnegative flow and gap checks are **unqualified plausibility filters only** across this boundary. Two matching newly timed bursts can yield only **optical agreement (not qualified)** in this case, never a temporally qualified candidate. Both bursts must nevertheless have verified current-session clocks, and all current-session capture/lease/identity gates still apply. Missing or inconsistent persisted independent provenance cannot seed either mode. The first eligible burst is provisional; the next adjacent eligible burst requires two more unique original JPEGs and identical raw classes across all four captures, between 120 and 300 seconds inclusive on both UTC and monotonic clocks from the first burst's last capture to the second burst's first capture. Short retries never qualify as a second independent burst. Any intervening attempt/reservation, changed identity or anchor, unavailable/late comparison, restart, or revoked clock/model lease prevents pairing. No seed is restored from stored history.

The existing V3 disclosure in history shows a separate local provisional, temporally qualified, optical agreement only (old anchor clock), or rejected pilot candidate, the reason, and actual capture times when applicable. Pilot metadata includes exact model/policy provenance, the live capture identities and time envelopes; no additional images are saved and the learning-burst archive contract remains unchanged. It has its own 16 KiB per-attempt and 4 MiB global cap and cascades with retained shadow diagnostics. A missing, busy, stale or failed optional write simply skips the pilot. At most one existing shadow worker and no queue are used, after the V2 and ordinary V3 commits. The pilot neither calls the camera nor changes the normal scheduler, accepted history, consumption, MQTT/HA output, model or clock behavior.

**Residual risk:** persistent correlated errors, including the same wrong digits on all four captures, can pass these optical/physical gates. Temporal qualification is only diagnostic agreement, not truth, statistical reliability or permission to publish. Before any separate production publication proposal, collect 30–50 newly labelled complete bursts, at least 10 distinct readings and at least 10 qualified candidate events without observed wrong confirmation. A successful pilot does not by itself establish reliability. If a candidate is wrong, keep it diagnostic and investigate the retained evidence rather than relaxing the operational policy.


## Independent R3 burst diagnostic (#99)

The R3 comparison already receives calibrated crops independently of V2's digit/centre assignments. A separate **R3 burst – independent of V2** summary in retained history and the optional `r3_burst_diagnostic` object on the existing V3-shadow diagnostic GET describe agreement within one burst. It is derived on read from the validated frame evidence; no new model, capture, database field, extra image, operational policy, training export field or retention dependency is introduced.

At least two distinct captured JPEG digests, complete unique raw sequences (eight decimal classes per frame) and valid retained alignment are required. The summary distinguishes repeated captures, insufficient evidence, conflicting raw sequences, agreement below existing score or quality gates, and agreement meeting every existing optical threshold. Both agreement variants remain **unconfirmed**; only matching raw digits are shown, with minimum scores and failing roller positions. It does not evaluate physical carry, flow, clock, anchors or independent error probability. No change to the stricter V2/R3 fallback pilot or any accepted value, HA/MQTT publication, manual baseline or qualification is made. R3 still requires the exact trusted reference and geometry manifest; a calibration change requires an explicit separately validated operator-owned deployment package, not an automatic bypass.


## Independent R3 primary (explicit opt-in, v0.8.0)

The default remains the existing V2 operational policy. The reviewed R3 target
digit and quality artifacts can instead run as the sole normal acquisition
model. Set `WMR_R3_PRIMARY=1` for the reader container and supply the existing
R3 package manifest SHA and read-only package mount as described above. Keep
`WMR_V3_SHADOW_MODEL=r3`, `WMR_V3_SHADOW_THRESHOLD_PPM=850000` and
`WMR_V3_SHADOW_PROFILE=target-6-7-70`; incompatible selections fail closed. In
Compose, use `compose.yaml` and `compose.v3-shadow.yaml`; the V2 window-model
overlay is not required in primary mode. No V2 inference contributes to R3
acceptance. To return to V2, unset `WMR_R3_PRIMARY` (or set it to `0`), restore
the reviewed V2 model overlay, and restart in the same version. A missing,
invalid or wrong-geometry R3 package never silently falls back.

The scope is deliberately limited to the exact reviewed artifact pair with
an operator-pinned manifest matching the confirmed reference and geometry,
eight ordered rollers, two captures per attempt, no dials, and no rollover
capacity. The profile remains 85/100 on rollers 1–5 and 8, 70/100 on rollers
6–7, and 97/100 minimum per-roller quality. Every digit of both distinct
captures must qualify and agree. Native clock, freshness, direction and
maximum flow checks are unchanged. A long-gap rejection may require explicit
manual review.

The default primary mode is now one complete two-image burst
(`own-target-r3-single-burst-primary-v1`). When both distinct captures qualify
and agree on every digit, the native reading is accepted directly, at the actual
second capture time. There is no additional 125-second confirmation scheduling;
normal acquisition cadence and rejection retries remain unchanged. A weak,
unknown, unaligned or conflicting wheel in either image still prevents acceptance.
Scores and independent quality thresholds have not been relaxed. Per-wheel fusion,
even if one image is very confident, remains non-operational: frozen held-out
comparison showed a correlated last-wheel error in both captures which a
singleton rescue would have incorrectly promoted. A long-gap rejection is not
converted into an immediate reading.

Each policy uses its own exact identity and bounded durable proof, rederived on
commit and again before publication with the current geometry, capture provenance
and qualified clock marker. Prior accepted capture digests and retained legacy
pending evidence cannot be reused as new observations when changing modes.
The original R3 diagnostics remain available in history without rerunning
recognition.

For explicit rollback to the prior two-complete-burst policy, set
`WMR_R3_PRIMARY_MODE=dual` and restart the reader in the same version; `single`
is the default, with any other value rejected. Dual mode retains the original
125-second confirmation (120–300 second interval), and old dual-burst proof rows
are not reinterpreted as single-burst readings. The previous mode's last accepted
event cannot publish under the new mode until a new qualified reading is accepted.

This is an experimental, target-specific first policy, not a claim of
qualification for arbitrary meters. Use the same version for V2 rollback
(the additive database migration is not backwards-compatible with older
application versions).
