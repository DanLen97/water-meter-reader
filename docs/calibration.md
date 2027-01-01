# Reference calibration and guided setup

This ticket extends the local demo workspace with independent, durable meter
configuration steps and an atomic completed setup. It does **not** recognize
readings, run camera schedules, publish MQTT, or create production measurement
history. A configured and explicitly confirmed demo is still a demo.

## Import an exported configuration

Use **New meter → Import configuration** at the first setup step. Paste the
versioned JSON or choose a saved file, validate it, and select **Use in
setup**. The ordinary advanced setup steps are prefilled (camera, image,
rotation, digit and dial geometry, baseline and operation); every value
can be reviewed and edited. The new camera is a separate, local draft,
not an existing camera assignment. Camera credentials are not present
in exports and must be re-entered locally at final confirmation.

The initial preview does not save anything or contact a camera. Cancelling
discards the import draft. The last setup step still requires explicit review
of geometry and the current manual baseline: the exported baseline may be
outdated; it is not an accepted measurement. At creation, the server
validates the edited configuration again, including conflicts with existing
meter names, camera names and URLs. Duplicate matches require an explicit
acknowledgment to create separate records. The new source and meter are
created in one transaction, paused and with Home Assistant inclusion off.
If a creation response cannot be confirmed, check the meter list before
retrying.

The version-1 JSON format and the original portable API remain compatible.
POST /api/v1/meters/import/preview is read-only and returns a review token
bound to the normalized document and the current conflict counts.
POST /api/v1/meters/import still accepts the original confirmation
fields and creates an unconfirmed paused copy for older clients. The
wizard also sends both confirm_calibration: true and
confirm_baseline: true after the ordinary setup review. Only this
explicit pair creates a confirmed calibration and manual baseline; both
paths run the same validation, conflict-token check and atomic commit.
Neither records an accepted observation or enables acquisition/HA.

## Geometry and reference identity

The reference is the original JPEG, identified by SHA-256 of exactly its
unchanged bytes. Its dimensions are the decoded EXIF-upright raster after
Pillow `ImageOps.exif_transpose`, as returned by the existing reference
endpoint. User rotation is an additional per-meter transform:

- `quarter_turns`: integer 0–3, clockwise.
- `fine_millidegrees`: signed integer −45,000 through +45,000, clockwise
  positive (e.g. 17,000 = +17°).
- Orient about the center of the EXIF-upright pixel-edge raster; expand to
  fit the rotated image. For angle θ the canvas width is
  `ceil(|w cos θ| + |h sin θ| − 1e-10)` and height is the corresponding
  swapped expression. Use exact sine/cosine values for 90° turns.
- Every rectangle and point stores **integer millionths** of the full
  expanded canvas (0–1,000,000). Rectangles use `x,y,width,height`, dial
  centers and zero references use full-canvas `x,y`. Edge rounding matches
  JavaScript `Math.round` (ties toward positive infinity), not banker's rounding.

A saved orientation change preserves raw reference bytes and identity;
the server projects each region's four server-owned raw-space anchor
corners into the new canvas and reboxes its tentative upright rectangle.
Dial center/zero points transform independently. Repeated rotations/undo
reuse the stable original anchors, preventing cumulative rebox growth.
Only explicit manual region changes reanchor affected geometry. If the
projection would leave the canvas, saving the rotation fails rather than
silently clipping the region: adjust/remove the region and retry.
Non-right-angle rebox results must be manually reviewed before confirmation.

A different reference digest clears the old digit/dial regions and anchors,
because the old geometry is not known to belong to the replacement. Source selection, URL or credential changes invalidate calibration and
baseline confirmation but preserve the independent image and manual value.
Names, unchanged values and unrelated operation edits do not by themselves
change the geometry revision. Every legacy camera,
reference, and meter mutation route shares these invalidations.

## Precision image editing

The guided setup explains each step before creation; Advanced setup remains
available for direct access to every setting. In Reference and in the digit
or dial editor, zoom in up to 800%, return to the whole image, or activate
**Pan image** and drag the viewport (also using arrow keys). Zoom, pan and
movable alignment-guide lines affect only the temporary view; saving rotation
or regions still uses the full oriented image coordinates, never viewport
coordinates.

**Mark manually** is available during setup and while editing an existing
meter. Draw the first digit rectangle. By default, click the horizontal
centre of each following digit to copy the first rectangle's width, height
and top edge. Uncheck **Match the first digit size and height** to draw a
free-size rectangle; all boxes stay individually editable via their handles
or exact numeric fields. **Move digit grid** translates all digit boxes by a
shared offset without resizing them; arrow keys move roughly one native
pixel, Shift+arrow moves ten. A group move cannot force regions into rotation
padding. Changes remain draft until the ordinary explicit save/review; neither
viewport interaction nor a suggested box confirms calibration.

## Configured regions and exact volume

A digit region is `{id,rect,exponent}`. A dial region is
`{id,rect,exponent,center,zero,direction}` with direction `cw` or `ccw`.
IDs are stable opaque 1–64 character ASCII alphanumeric/underscore/hyphen
identifiers. The rectangle must cover at least one actual upright pixel
per dimension and fit within the canvas. A dial center lies strictly
inside the rectangle; zero lies inside or on an edge, at least one pixel
away from the center.

There may be up to 19 digit regions and 0–4 dial regions. Each configured
place has a unique integer exponent from −6 to 12 in cubic metres:
exponent 0 means 1 m³ per displayed digit; exponent −1 means 0.1 m³ per
pointer digit. A full pointer revolution spans ten of its place units.
For final confirmation the ordered digit places followed by dial places
must be descending and contiguous, with at least one digit, distinct IDs
and significance, no positive-area ROI overlaps, and maximum displayed volume fitting signed 64-bit integer millilitres.
Final confirmation also requires all region corners and dial points to
inverse-project inside the actual EXIF-upright source footprint (not merely
the expanded canvas); only integer-millionth edge quantization tolerance
is allowed. Drafts in blank padding may be adjusted but cannot be confirmed. A draft can have gaps
or missing regions; it cannot be confirmed until corrected.

Resolution is the least configured place, exact integer millilitres
(`10 ** (exponent + 6)`), returned as a decimal integer string to avoid
loss in JavaScript. No implicit floating-point reading or contribution
is inferred. OCR/template proposals are a later, unconfirmed step.

## Operation and manual baseline

- Interval seconds: integer 30–86400, default 300.
- Frames per attempt: integer 2–10, new meter default 2.
- Retry count: integer 0–5, new meter default 1. Existing configured values are preserved on upgrade.
- Maximum physical rate: exact positive decimal string m³/h, initially
  unset on demo migration; it must be entered to finish a new setup.
- Manual baseline: exact nonnegative decimal m³ string, including zero.
  The operator explicitly confirms it against complete valid geometry;
  it must lie on the configured resolution lattice and not exceed the
  configured raw display maximum. Changing geometry to incompatible places
  preserves that value but invalidates baseline confirmation with a
  specific missing/resolution/range reason. Replacement/incomplete geometry
  and changed camera source/authentication likewise invalidate the previously
  confirmed manual value without erasing it. A compatible change back
  does not silently reconfirm it.
- Per-meter HA inclusion: explicit boolean intent, default false. Demo
  status still forbids MQTT publication.

An unconfigured/demo meter may save operation settings and an unconfirmed
manual baseline independently; confirming the baseline requires compatible
complete geometry. Manual baseline confirmations and subsequent edits or
invalidation are separately auditable in SQLite, not accepted observations.
The most recent 1000 manual baseline actions per meter are retained
independently of the current baseline value. Reading/history presentation
and replacement/rollover continuity are separate later tickets.

## Revisioned configuration API

All JSON mutations use same-origin guards. Existing legacy meter/source and
raw reference endpoints remain supported for demo use; they cannot bypass
geometry invalidation or explicit confirmation. Existing SQLite v1/v2
databases migrate additively to v4 without changing meter/source identity,
existing reference bytes or baseline value (old demo baselines remain
unconfirmed).

`GET /api/v1/meters/{id}/configuration` returns the complete current
configuration: identity/name/source ID and nullable `source_revision`, `revision`, `geometry_revision`,
`confirmed_geometry_revision` (null if not currently confirmed),
`calibration_status` (`unconfigured`, `needs_confirmation`, or
`confirmed`), `reference` (null or digest/width/height), orientation,
digits, dials, operation (including read-only `baseline_confirmed` and
`baseline_confirmation_error`) and `resolution_ml` (decimal integer
string when complete, or null). Internal raw anchors are not API fields.

`PATCH /api/v1/meters/{id}/configuration` accepts
`expected_revision` and one `step` with its exact fields:

| Step | Fields |
|---|---|
| `source` | `name` and/or nullable `source_id` paired with nullable `source_revision` |
| `reference` | `orientation`, optional `reference_jpeg_base64` raw JPEG without data-URL prefix |
| `digits` | `digits` array |
| `dials` | `dials` array (empty allowed) |
| `operation` | `operation` with the six editable fields above and explicit `confirm_baseline` boolean alongside it |

Each valid step commits independently in one transaction, returns the full
current configuration, and does not change UI navigation. Operation changes
do not confirm geometry. A stale revision yields 409 with
`configuration_conflict`; reload rather than overwrite newer changes.
Validation failures use 422 `invalid_calibration` or an applicable
image/source error, without partially changing previous valid settings.

`POST /api/v1/meters/{id}/configuration/confirm` accepts
`expected_revision`, exact current `reference_digest`. It requires
complete valid geometry and explicitly binds confirmed geometry revision
to the raw reference digest and current source identity; no measurement is
created. Confirmation becomes stale on subsequent geometry mutations.

For a new meter, `POST /api/v1/meters/setup` accepts
`name,source_id,source_revision,reference_jpeg_base64,orientation,digits,dials,operation,
confirm_calibration,confirm_baseline`; both confirmation flags must
be true. It validates all required settings, verified raw JPEG, geometry
and exact initial baseline. The selected source revision is required
(`null` iff no source), and checked inside the same transaction before
creating any record. A stale selection yields 409; explicitly review and
reselect the current source, not a silent retry. Then it creates the meter, reference, confirmed
configuration and manual baseline action in a single transaction. Returns
complete configuration with stable meter ID (201). Cancelling client-side
or rejected setup does not create an orphan meter or reference.

The setup and reference-update JSON body is bounded independently of
the base64 image (5 MiB decoded JPEG; encoded limit four times the
rounded-up decoded byte length / three; plus at most 64 KiB JSON overhead).
Oversized bodies return 413. The lexical preflight bounds metadata to
64 KiB, structural depth to 12, token count to 4096, non-image strings to
4096 bytes, and primitive tokens to 64 bytes before materializing JSON.
Only one literal root `reference_jpeg_base64` field may be large.
Two off-loop parser leases have a two-second request deadline; a timed-out
worker retains its lease until it actually finishes. Large bodies also
claim a bounded image slot before accumulation; small non-image settings
updates stay responsive during camera captures. All verification uses generated images and controlled fixtures,
not real cameras or Home Assistant.
