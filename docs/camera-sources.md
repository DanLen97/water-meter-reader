# Camera sources and demo references

The optional source workflow is implemented for one explicit fresh HTTP JPEG
request at a time per capture action. You can create multiple camera sources,
edit credentials, select a source on a demo meter, and request a test snapshot.
No source is contacted automatically. Use the displayed snapshot only for
connection diagnostics; **it is not a meter reading**. Demo meters do not
publish MQTT or change Home Assistant.

## Supported camera endpoints

Enter a literal private LAN IP address, port if needed, and snapshot path,
for example `http://192.168.1.115/` (replace with your own camera address).
HTTP and HTTPS are supported. HTTPS uses normal certificate verification,
including an IP-address identity match; self-signed or otherwise invalid
certificates are rejected. For authenticated endpoints enter HTTP Basic
credentials in the separate fields; HTTPS is preferable because Basic
credentials over unencrypted HTTP are visible to observers of the LAN.

The initial security policy deliberately allows only private IPv4 addresses
(10/8, 172.16/12, 192.168/16) and IPv6 unique-local addresses (fc00::/7, in
brackets). DNS names, mDNS names, loopback, public and link-local addresses
are not supported in this slice. URL userinfo, query strings, and fragments
are not supported, and the URL must not carry credentials or secrets in its
path. Use camera endpoints that expose a JPEG without URL-token auth. These
restrictions prevent usual public-network and DNS-rebinding targets; they
are not authorization for every private endpoint.

Camera requests are direct from the server with no environment proxy,
redirect following or retry. A successful response must be HTTP 200,
`Content-Type: image/jpeg`, and have no compression beyond the JPEG
itself. The request asks the camera not to cache but cannot guarantee the
camera's own image age. The capture has an eight-second total network
deadline (including slow streams), independent of connect/read timeouts.
Two concurrent image operations per single service process are allowed,
including image response transmission to slow clients; additional image
requests receive a busy response rather than queueing indefinitely. Slots
are released when ASGI transmission completes, is cancelled, or exceeds
a fifteen-second response-send deadline. An interrupted input is not a
valid reference or reading. If a valid reference upload committed before
its response was interrupted, the client must reload the stored reference
before another upload; a missing response does not imply rollback.
JPEGs are limited to 5 MiB, 4096 pixels per dimension, and 4,000,000 pixels
total. Structure and complete decode are validated before serving/storing;
malformed, incomplete, oversized, unexpected MIME or unsuccessful camera
responses never appear as accepted readings.

The browser interacts only with the same-origin reader API; it never
contacts the configured camera directly. Same-origin resource policy prevents
other origins from embedding these JPEG responses. Camera failures produce redacted,
actionable errors; no upstream response body, URL or credential is copied
into the error. A captured test snapshot is transient; this slice's reference workflow
accepts an independent file upload only. Test capture never assigns or
stores a reference. No credentials are forwarded
after an origin change without explicitly replacing or clearing them.

### Trust boundary and credentials

The reader is a private-network, no-login service. Its operator can ask it
to contact an HTTP endpoint on any allowed private address that is reachable
from its own network namespace, including private Docker bridge addresses
or internal LAN services. Literal-IP validation, no redirects and bounded
responses reduce unintended access but do not distinguish a camera from
every other private HTTP service. Only trusted operators should access this
service. Restrict its network access using the host's network/firewall
controls, keep it off untrusted networks and never expose it publicly.

The browser-to-reader HTTP link is also plaintext on the LAN, including
configuration and credential submissions. Same-origin browser checks do
not encrypt that link. Only use direct HTTP on a network you trust and
isolate; this project does not configure TLS or proxy authentication.

The separate Basic credential fields are stored server-side in the SQLite
volume. They are never returned by list/detail APIs, diagnostics or normal
camera logs. The database is restricted to owner read/write on POSIX
filesystems; nevertheless it is **not encrypted at rest**. Restrict access
to the data volume and backups. Removing/replacing credentials removes
their active value, not historical copies in backups or previously used
disk pages. Avoid logging secret-bearing API requests in other proxies or
diagnostics. See [the development and deployment guide](development.md)
for the direct trusted-LAN Host/Origin safeguards.

## API behavior

All JSON mutations require a same-origin request and `application/json`.
Source list records return:

```json
{"id":"00000000-0000-4000-8000-000000000001","name":"Demo camera","url":"http://192.168.1.115/","has_credentials":false,"revision":0}
```

The URL is shown only in configuration, not the capture response/error.
The read-only source revision increments whenever its actual configuration
changes. Selecting a source during calibration requires its current revision;
the server checks that revision atomically at save. URL or authentication
changes invalidate linked calibration and baseline readiness; a name-only
change preserves existing physical calibration.
The name follows the existing canonical Unicode name rules. The URL is
at most 1024 ASCII characters and normalized to a literal IP, effective
port and syntactically valid path.

- `GET /api/v1/sources` returns `{"sources":[record,...]}`.
- `GET /api/v1/sources/{source_id}` returns a record or 404.
- `POST /api/v1/sources` accepts required `name`, `url`, optional
  `username`, `password`; returns a record (201).
- `PATCH /api/v1/sources/{source_id}` accepts partial settings; returns a
  record. Omit both credentials to preserve them, submit both nonempty
  strings to replace them, or both `null` to clear. A credentialed source
  with a changed scheme, host or effective port must explicitly replace or
  clear credentials. Username is 1–128 characters (no colon), password
  1–256; no controls or unpaired surrogates.
- `POST /api/v1/sources/{source_id}/capture` accepts the empty JSON object
  `{}` and returns a raw JPEG (200) or a redacted error. Captures have no
  side effect on the meter baseline, reference or reading history.
- All meter records now have nullable `source_id`. Create may omit it;
  PATCH accepts a known ID or `null`. Existing database records are upgraded
  in place with their identity and baseline preserved and an initially
  unassigned camera.

Camera and image errors return a stable `code` and human-readable
`detail`, such as `camera_timeout` (504), `camera_busy` (429),
`camera_connection`, `camera_auth`, `camera_http`, `camera_redirect`,
`image_type`, `image_size`, `image_dimensions`, or `image_invalid`
(502 for camera responses). Invalid source configuration is 422
(`invalid_source`). Missing identities use ordinary 404 responses.

## Demo reference contract for the next calibration ticket

A reference belongs to one demo meter, independently of its assigned camera.
Upload original JPEG bytes using:

```http
POST /api/v1/meters/{id}/reference
Content-Type: image/jpeg
X-WMR-Upload: 1
```

This custom header is mandatory for browser CSRF protection; the global
same-origin checks still apply and no cross-origin preflight is allowed.
The upload is validated under the same byte/dimension/decode limits with
a ten-second body deadline. A successful upload returns 204. Invalid JPEG
returns 422, unsupported type 415, oversized body 413. Failure leaves the
previous reference intact. `GET /api/v1/meters/{id}/reference` returns the
verified original raw JPEG or 404. Uploading replaces the meter's single
reference atomically after validation; the raw JPEG is never re-encoded.

Capture and reference responses expose `ETag` (quoted SHA-256 digest of the
unchanged raw bytes) and `X-WMR-Image-Width` / `X-WMR-Image-Height` (upright
decoded pixel dimensions using Pillow's `ImageOps.exif_transpose` convention).
EXIF orientations 5–8 swap width/height; 2–4 mirror or rotate without
swapping dimensions. The original JPEG and its digest remain unchanged.
Future calibration must EXIF-normalize decoded pixels before applying
user rotation or normalized overlay coordinates so server processing
matches the browser's upright preview. Reference digest and upright
dimensions persist along with the image; individual reference content
identity is immutable, even
when the meter's selected reference changes. This is the intended future
calibration seam: store confirmed geometry against exact reference identity
and orientation; a different reference invalidates its confirmed geometry.
This ticket does not add calibration/rotation, inference, retained history,
camera scheduling, or production acceptance. The reference is not
automatically interpreted as a water reading.

The controlled integration tests use only process-local synthetic HTTP
fixtures and generated JPEGs. No real camera, production MQTT or Home
Assistant call is made.
