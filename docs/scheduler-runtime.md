# Scheduled acquisition runtime (#9)

`reader.scheduler_runtime` connects the bounded scheduler, configured camera acquisition, local reference alignment and region recognition, consensus, and transactional reading storage. It is an in-process adapter, not an independently running daemon. It never publishes MQTT, updates configuration, changes the manual baseline, or accepts diagnostic raw OCR output.

## Activation and lifecycle

- A meter is disabled by default; only the persisted operation enable flag, confirmed calibration and baseline, current camera source, explicit flow limit and absence of a pending resume review permit an attempt. A separate explicit rollover capacity is never inferred from the current display. The store independently checks eligibility both when reserving an immutable attempt fence and when recording its result.
- The application must refresh the runtime after configuration/source changes and at startup, run the single scheduler task for its lifetime, then stop and drain it during shutdown. Refresh failure clears the eligible registry; stale capture/source revisions fail closed. Do not retain source credentials in the plan or expose them in diagnostics.
- The existing private-network camera transport validates the URL and image and refuses redirects. The application must share its bounded acquisition and vision resources with manual camera tests and diagnostic requests; a scheduler alone is not a second unbounded worker pool. Do not replace the camera transport with arbitrary client URLs.
- Each meter has one attempt, one due time, and finite retry/backoff; successful or exhausted bursts return to the normal interval. Missed intervals and provisional evidence are not replayed after restart. Persisted accepted readings and watermarks survive restart.

## Evidence and time

Every source GET is independent, separated by the minimum interval. Identical encoded JPEGs inside one burst are conservatively rejected as possible cached evidence. The captured image is verified, source/revision checked, and assigned a reserved persistent sequence and attempt-specific capture ID. The reference/geometry is checked again before vision, and the final record uses the same immutable preparation fence and scheduler lease. Failed or uncertain frames do not move the accepted reading.

Raw OCR scores, alignment correlation and dial angle quality are **not calibrated probabilities**. `LocalVision` uses the actual optical recognizers, but defaults to unqualified evidence and therefore cannot yield an accepted measurement. A future qualified evidence policy must prove actual settled components and carry coherence, never fill any absent component or change its observed contribution, and pass the consensus policy. A wall clock alone is not verified: the default clock sampler explicitly marks its UTC output unverified. A qualified clock provider must supply independent clock trust and the runtime checks monotonic/UTC continuity across the attempt. The bundled phase diagnostics also do not qualify physical readings on their own.

Rejected and partially failed attempts may retain a bounded original/overlay pair under the reading store's retention policy. The overlay displays only actual alignment/ROI evidence; if alignment is unavailable, it depicts no invented boxes or reading. No images leave the local service. Actual hardware, physical-storage continuity, and production accuracy are not established by synthetic tests.

## Synthetic integration checks

`tests/test_scheduler_runtime.py` drives the public scheduler, actual SQLite persistence and consensus with controlled synthetic JPEG transport and a trusted **test-only** clock/evidence adapter. It checks explicit activation, restart, duplicate captures, clock uncertainty, independent meters, bounded retry recovery, stale source revisions and diagnostics. Actual `LocalVision` abstention and an attempted missing-digit fill are separately exercised using synthetic images. No live camera, network broker or HA is contacted.
