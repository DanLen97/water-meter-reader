# Model card: experimental full-window roller recognition

## Scope and status

This card documents the selected **local** V2 full-window roller model and the narrow reviewed operational policy for exactly eight confirmed physically ordered rollers with no dials. The exact verified package can participate in normal guarded measurement attempts; its output alone is never a confirmed reading. This is not a claim that arbitrary water meters can be read reliably. Alignment, complete static multi-frame agreement, clock continuity, plausibility, consensus and current unchanged configuration are independently required. Analog pointer recognition and other models remain diagnostic. HA publication is optional, separately authorized, and restricted to proven eligible accepted values.

The original PyTorch dense convolutional network and sequence heads were trained from scratch. V2 was fine-tuned only from the project's own V1. No external model weights or predictions were used for training or labeling. The model learns observed digit-window evidence, including partially rotated and transitioning wheels; its outputs are not a confirmed meter reading. This document does not distribute the model, training images, fonts or any other provider's material.

## Candidate identity and interface

| Field | Value |
| --- | --- |
| Candidate | Original full-window V2 |
| SHA-256 | `af8c918e52da30baacab581cbf9ddce33ff08ed02e34c9469879127f5c8cb6ef` |
| File size | 852,044 bytes |
| Parameters | 211,666 |
| Export | ONNX opset 17 |
| Input | `[N, 1, 96, 384]`; darkest color channel, divided by 255 |
| Outputs | `presence`, `digit`, `phase`, `center_offset` |

The outputs describe candidate optical evidence and location, not a decimal fraction or a promise of an accurate total. The provided package manifest SHA-256 is `54c5160fc161d955096e4ae972bcd32832160bfc3a92ba0708e269f670dda970`. A diagnostic confidence/evidence threshold is not a calibrated probability of correctness on physical meters. Missing, ambiguous, conflicting, or out-of-domain evidence must remain unresolved rather than be converted into a guessed reading. The model does not itself establish alignment, carry coherence, elapsed-time plausibility, rollover, or independent multi-frame agreement.

## Training and data provenance

The project produced its own synthetic and composite windows using local rendering and augmentations. Retained counts below describe the recorded datasets, not counts of independent physical meters or camera captures.

| Training stage | Windows | Composition |
| --- | ---: | --- |
| V1 | 10,000 | 6,500 synthetic; 3,500 composite |
| V2 | 25,000 | 15,000 cylindrical carry/half-rolled; 4,000 earlier synthetic; 6,000 composite |

The V2 preparation included **50,716 partially rotated wheel phases**. The recorded split contains 5,545 unique training crop rows: 2,885 from Badger-55 slots and 2,660 from the dataset author's `real_integra` / `real_integra_bad_predictions` subsets. Only these two attributed image sources contributed training crops. GWF 832 was held out as a brand-generalization case and was not used for training. The recorded validation and test splits contain 869 and 1,424 crop rows respectively. Crop rows and augmented/composite windows are different accounting units and must not be added as independent physical observations.

### Image sources and attribution

- **“badger model 55 water-meter drum digits dataset. Three, 2026.”** [S3CUR/badger-55-watermeter](https://huggingface.co/datasets/S3CUR/badger-55-watermeter), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **“Meter digit images by nliaudat”** — [nliaudat/digit-meter-dataset](https://huggingface.co/datasets/nliaudat/digit-meter-dataset), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The training input is limited to the author's `real_integra` and `real_integra_bad_predictions` crops; directory names do not indicate that external predictions were used as labels or weights.

Source images were cropped, resized, converted to grayscale, augmented and/or composited for training. These changes do not replace the source attribution or source licenses. Source files are not checked into this repository.

Synthetic numeral rendering used [Google Fonts](https://fonts.google.com/) families under the SIL Open Font License (OFL): Roboto, Roboto Mono, IBM Plex Mono, Atkinson Hyperlegible, Barlow and Share Tech Mono. The held-out font families were Oswald, Anton, Oxanium and Space Grotesk. The reproducible training assets may include exact OFL font files and separate license notices; the runtime image does not include them.

See the [independent training recipe](model-training.md) for verified, pinned inputs and reproducible commands. The project's own training implementation is intended to be licensed under MIT; the data and fonts remain separately licensed. This provenance record is not a legal determination about all possible downstream uses or redistribution. Any future distribution must retain applicable attribution and license notices and be reviewed for the material actually included.

## Evaluation and limitations

These are recorded local experiment results, using evidence threshold **0.8** for the composite evaluations. Each entry counts correct accepts, wrong accepts and rejects separately. A wrong accept is not a harmless confidence fluctuation: if promoted to a measurement it could corrupt consumption history.

| Held-out evaluation | Version | Correct accepts | Wrong accepts | Rejects |
| --- | --- | ---: | ---: | ---: |
| Composite | V1 | 6,882 | 354 | 1,159 |
| Composite | V2 | 7,078 | 272 | 1,045 |
| Unseen GWF composite | V1 | 135 | 252 | 681 |
| Unseen GWF composite | V2 | 183 | 280 | 605 |

On the broader composite holdout V2 improved correct acceptance and reduced wrong accepts. On the unseen GWF holdout it accepted more correct cases **and more wrong cases**; 280 wrong accepts exceeded the 183 correct accepts. This is a severe real-world generalization warning. Neither the composite results nor synthetic carry and half-rolled imagery establish physical-meter reliability.

On three owner-confirmed images depicting two different readings, including a frame with a wheel starting to transition, V2 returned 24/24 correct digit decisions at evidence threshold 0.6, and 23/24 correct with one reject at 0.9 in the standalone calibrated window inference experiment. These are related captures of one meter, not independent observation bursts, multiple physical meters, or end-to-end qualification. No meter values or source images are published here. The result is a narrow local diagnostic check, not an accuracy estimate or a release gate. The integrated saved-reference API was also exercised locally on those three images with fixed experimental calibration. Raw optical digit hints were 24 correct, 0 wrong and 0 missing; conservative phase candidates were 1 correct, 0 wrong and 23 unresolved. The API remained diagnostic-only and did not change the stored configuration. This significant rejection rate is intentionally exposed rather than hidden by weakening the phase policy. In a separate local cross-frame registration check, an older reference failed on two observations for insufficient static texture outside the variable digit window. Repeating registration with the newer confirmed reference succeeded on four subsequent, not yet labeled observations without changing the existing registration policy. These checks do not establish end-to-end scheduled reading accuracy or a production qualification.

Recorded standalone local CPU inference time was approximately 1.2–2.4 ms per window. An isolated local Linux Docker run with the actual V2 package, no network and a 512 MiB container limit completed 20 synthetic white-window inferences: median 2.65 ms, maximum 145.09 ms (including first-use overhead), startup 385.16 ms, and enforced worker address-space cap of 768 MiB; container peak 50.2 MiB. A separate complete service smoke with three synthetic saved-reference diagnostics measured 95.7 MiB peak, zero OOM events and no accepted measurement. These are local desktop Docker synthetic checks, not target-host or physical-camera resource qualification.

## Restricted operational use and remaining qualification

The owner requested the exact V2 model for normal local readings under policy `own-window-rollover-v2-static-burst-v1`. The built-in operational adapter is restricted to eight confirmed rollers without dials, eight uniquely assigned roller centers, raw digit evidence of at least 0.9 per roller, exact aligned static digit agreement across independent captures and the existing consensus gate. The unqualified phase head is not an operational acceptance gate; its separate diagnostic results remain available and no carry or phase transition is inferred. Correlated digit mistakes or moving wheels can still produce consistent wrong readings; agreement is not a mechanical proof. See the [operational policy](v2-operational-policy.md) for exact matching and thresholds. This deliberately does not resolve changing wheel transitions as accepted reads. The host clock must be correctly synchronized; `local-clock-continuity-v1` adds warm-up and monotonic/UTC continuity safeguards, not independent proof of NTP or external time. Missing, ambiguous or disagreeing evidence abstains; raw optical scores are not calibrated probabilities. An accepted durable event is separately identified by its operational policy, not by a raw score; legacy accepted events are not retroactively qualified. HA opt-in remains separate and off by default.

The owner-meter observations above are limited and do not establish end-to-end independent hardware reliability. Broader qualification still requires independent representative labeled captures of the actual meter/camera configuration, different readings, genuine rolling/carry transitions, lighting, focus, occlusion and rejected or stale imagery. Evaluate wrong accepts, rejects and false jumps explicitly against the full gates; do not lower the threshold merely to increase predictions. Pointer support, other meters, target-host resource behavior and actual HA integration remain independently unverified.

No raw training data, private user images, model weights, or release artifact are included with this documentation change.
