# Optional local Home Assistant MQTT transport (#10)

This is the mounted backend transport/configuration worker. There is no automatic production
connection, physical qualification, real HA or live-device validation in
this isolated branch. The existing reconciliation journal is shared by the future
worker. Install the exact tested dependency `paho-mqtt==2.2.0` without extras
when wiring the application/build context.

## Settings and authorization

Default global `enabled: false`; default broker URL absent. Accept literal
RFC1918 IPv4 or ULA IPv6 MQTT URLs, e.g.
`mqtt://192.168.1.20` (1883) or `mqtts://192.168.1.20` (8883).
No DNS hostnames, public addresses, loopback in production, URL credentials,
queries, arbitrary paths, fragments, redirects or proxies. The loopback policy
is a test-only injected object, never configurable by HTTP/environment.
Paho 2.2.0 can use environment/default SOCKS/HTTP proxy routing if its optional
PySocks dependency is importable; this transport refuses that configuration
before connecting, even if a proxy appears disabled.

Credentials are an optional pair of write-only server-side fields; omit both to
keep only for the same canonical scheme/IP/port, or explicitly clear both
with null. Address/TLS changes require replacing or clearing credentials.
Never serialize the dataclass itself to the UI; send only `public()` with
`enabled`, `url`, `has_credentials`. The app database must persist privately,
redact credentials from all error/log/API paths, enforce current configuration
revision and CSRF protections, and preserve installation UUID and meter IDs.
No credentials are included in output topics or broker bookkeeping identity.
Plain MQTT is unencrypted on the trusted LAN. TLS uses OS/container default
trusted CAs, hostname/IP verification and TLS 1.2+; certificate must have the
literal IP SAN. No insecure TLS override or unattended trust-on-first-use.
A locally trusted CA may require deliberate deployment configuration.

A broker key hashes canonical scheme, literal IP, port and fixed HA discovery
namespace; this is bookkeeping, not cryptographic proof that a reused IP is
the same physical broker. New settings must not silently retarget cleanup.
Disable/exclude removes only exact persisted owned retained discovery/state
topics after explicit authorization for the same broker; unavailable cleanup
remains pending. Do not retain or use old credentials automatically.

## Connection and state contract

A single independent MQTT worker consumes the latest DURABLY accepted event
sequence/total in millilitres/observation timestamp from #8/#9, not manual
baseline, raw digit display, provisional candidate or rejected attempt. It reads
the current immutable OutputSnapshot generation immediately before any work.
The reconciler decides whether eligible calibrated, included, non-demo meters
or authorized exact tombstones need publication. Off/no eligible/no cleanup
does not connect. Never expose a separate arbitrary network test endpoint.

Transport is created lazily for exactly one reconciliation. MQTT v5 clean-start
true, SessionExpiryInterval=0, random client ID, maximum one queued/inflight QoS1
message, no reconnect_on_failure, no background thread or auto replay. Uses the
public manual loop API; every retained QoS1 operation must receive its own
successful reason-code PUBACK. A negative ACK, timeout, transport/security
failure or authorization change stops this generation. Close raw/TLS socket
without draining pending writes; already delivered packets cannot be recalled.
Paho's TLS handshake can fail before Client.socket() is assigned, so we track
the public SSLContext.wrap_socket result for deterministic closure. Keep
client library pinned and retest these assumptions when upgrading. Default
TCP/TLS establishment and individual loop/ACK wait each bounded at 3 seconds,
15-second aggregate loop/publish budget; establishment has separate stage
timeouts, not an absolute total wall-clock promise. No worker should block
local reading or UI while waiting. Omit transport exception details from
public messages; report safe code and cleanup-pending count.

Worker creates a new generation and re-reads latest event/settings on reconnect,
never replays an offline historical queue. Call `reconcile_local(..., refresh=True)`
on broker recovery or HA discovery restart, or a bounded periodic refresh when
explicitly enabled, to cover lost broker retained state. One-shot transport
does not subscribe to HA birth; retained discovery/state normally handles HA
restart. No automatic discovery or measurement refresh while disabled. The
journal persists ownership before attempted write and ACK content hashes;
diagnostic-only updates don't republish unchanged water; after uncertain
delivery, highest accepted event floor prevents old or lower values even after
process restart. Broker acknowledgement is not proof of HA state/statistics.
If a retained config disappears, re-add the same stable identifiers, not a
second entity. No HA history rewriting/backdating.

Default exact topic shapes (single component retained config; scalar retained
state, QoS1):
- `homeassistant/sensor/wmr_<installation>_<meter>_<kind>/config`
- `water_meter_reader/<installation>/<meter>/<kind>`
- kinds water, quality, last_valid, status, errors. Common device identifier
  wmr_<installation>_<meter>; stable unique_id per kind. Water config has
  device_class water, state_class total_increasing, unit m³. Payload is an
  exact decimal string e.g. 12345678 mL -> "12.345678". Quality/status/errors
  separate diagnostic values, quality categorical and not a calibrated
  probability. last_valid UTC ISO8601 timestamp preserving original capture
  time, not HA recorder backdating. No water or last_valid state without an
  accepted observation; rejected attempts only affect diagnostics.
- Empty retained config then empty retained state removes owned entities;
  never remove unrelated topics or recorder history. A lost ACK leaves journal
  intent/pending, retry only on a fresh current-authorized reconciliation.

## Tests and limits

21 existing journal/fake transport tests + 13 transport/config tests passed
on Python 3.12.16 with paho-mqtt 2.2.0. Disposable ephemeral loopback MQTT v5
protocol fixture checks clean session, actual positive/negative PUBACK,
disconnect/timeout/no replay, cleanup/tombstones, default off and demo/excluded
zero connection, explicit authorization revocation. Test-only generated TLS
certificates verify untrusted and wrong IP SAN never emit MQTT CONNECT or
credentials, trusted matching IP succeeds. ResourceWarning-error run clean.
This is a minimal controlled protocol fixture, not a real broker or HA parser.
Real integration tests and #9 scheduler/DB/API/UI wiring still required.
Recognition reliability remains unverified; no automatic device publication
until the owner-authorized workflow and real recognition evidence exist.

Primary references:
- https://pypi.org/project/paho-mqtt/2.2.0/
- https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html
- https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery
- https://www.home-assistant.io/integrations/sensor.mqtt/
- https://contributors.home-assistant.io/core/entities/sensor/#long-term-statistics

## Settings API integration seam

`MqttSettingsStore(path)` creates an additive singleton in the same private
SQLite database, mode 0600 on POSIX. It does not change application
user_version or accepted reading history. The caller initializes it after
the main Store and mounts `mqtt_settings_router(store, explicit_hosts=...)`
under the existing request guards and lifespan. GET/PATCH
`/api/v1/home-assistant` never calls network. Public response:
`{revision, enabled, url, has_credentials, cleanup_pending, status}`.
PATCH requires exact expected_revision plus at least one setting field.
CAS conflicts 409 (reload and review); invalid settings 422 sanitized. Changes
to broker authority or credentials while enabled must include explicit intended
enabled flag. Disabling an enabled unchanged endpoint preserves cleanup-only
authorization, but changing credentials/authority while disabled revokes
that permission rather than reconnecting old broker silently. Pending old
ownership remains recorded. A new enabled setting or separately reviewed
old-broker cleanup procedure may recover it; do not silently discard old
credentials or promise all previous broker entities were removed.

The worker obtains `private_snapshot()` internally; never serialize this
object to HTTP. Status is current-process and revision-bound, so a stale
result and process restart cannot claim current ready. Ready means the last
successful ACK-bearing reconciliation, not continuous connectivity. Pending
means no successful output observed for the current settings yet. Disabled
or cleanup_pending is based on exact owned topics while disabled; while
enabled, cleanup_pending is the current known count of prior broker ownership
and last worker-confirmed cleanup work (same-broker exclusion count is
unknown until worker runs). Settings API responses are no-store, bounded,
strict duplicate-key JSON, same-origin Host/Origin checks. Nine new API and
SQLite tests = 43 total isolated MQTT tests; no real outbound call on save,
even with enabled:true. The isolated application branch mounts the route and separate worker in its lifespan.

## Durable worker and qualification guard

`MqttRuntime(settings_store)` is an independent bounded async lifecycle task,
not part of capture or reading acceptance. It periodically loads settings,
current config and durable last accepted event in one SQLite read transaction.
The stock qualification function always returns false; there is no UI/env
bypass. The exact local V2 operational policy permits publication only when
the durable accepted event has proven V2 policy identity and all current
configuration, model and clock eligibility gates permit output. Legacy or
unqualified accepted rows never gain publishing authority retroactively.
Only explicit global enable plus per-meter HA inclusion, active acquisition,
current confirmed camera/source revision, reference/geometry/baseline,
no resume required, and exact current #8 acquisition identity of a durable
accepted event can qualify. No event or stale event means no new discovery or
measurement; no replay of reference/demo/manual/old configuration. Even a
durable accepted event in a synthetic fixture does not authorize stock output.
Paused/unqualified but still included meters protect previously owned
retained topics without republishing them. Explicit exclusion/deletion or
global disable clears authorized own topics even if readiness is later lost.

The worker compares immutable current private settings (including credential
revision) and current publication-relevant meter/config/event values before
each operation. If revision changes it aborts the old connection, never uses
old credentials for a new generation; ACK of an already delivered packet
cannot be recalled, journal ownership allows subsequent authorized cleanup.
Periodic refresh or recovery marks current owned ACK hashes pending once per
refresh generation so partial-budget reconciliations can finish without
restarting the same work forever. Only current accepted values, never
historical replay. Use one task independent from the acquisition scheduler:
after initializing main Store and `MqttSettingsStore`, call
`mqtt_task=asyncio.create_task(runtime.run())`; on lifespan stop call
`runtime.stop(); await mqtt_task` to drain one bounded in-flight tick.
Mount the settings router under existing same-origin middleware. No network
test from HTTP settings routes.

Ten new worker tests with actual transactional ReadingStore and controlled
Paho loopback fixture plus previous 43 = 53 MQTT tests passed. Verified
qualification false even with a synthetic accepted event, qualified/no event
no discovery, current event only, rejection diagnostics without total change,
config change blocks historical replay until fresh acceptance, loss of
qualification preserves previous retained ownership without traffic, explicit
exclusion/global offline-disable cleanup after restart, in-flight generation
change, periodic broker-retained recovery and shutdown drain. No live broker,
HA, private credentials, camera or physical reliability claim.

### Mounted application checks

The application mounts this route and owns a separate MqttRuntime task next to acquisition. The exact V2 operational policy is the only normal built-in path that can authorize proven accepted output; stock remains unqualified. Startup initializes private settings after Store; shutdown stops and drains MQTT independently. Tests cover actual create_app default off, explicit global opt-in and credentials redaction, restart, blocked stock qualification without connection, and disable. Windows exact package suite: 54 MQTT tests (one TLS certificate test skipped because openssl unavailable; same TLS test passed on Linux). No real broker or HA verification.

### Send-start ordering and publication capacity

The worker reserves its owned-topic journal before attempting a send. Immediately
before Paho sends a retained packet, the current private settings, inclusion,
configuration revision and durable accepted event are re-read inside a short
SQLite `BEGIN IMMEDIATE` transaction against the same database used by settings,
configuration and reading commits. This orders send-start against committed
revocation or newer observations without a separate lock hierarchy. Only the
nonblocking Paho publish invocation is inside that gate; connection establishment,
network/ACK waits and journal ACK recording are outside. An unexpected queued
remainder aborts the connection rather than letting an old packet drain later.
A packet already submitted before a mutation commits cannot be recalled; a lost
ACK remains uncertain until fresh reconciliation. No broker receives a new value
while the stock qualification policy remains unselected/unqualified.

Only currently eligible accepted-output meters consume the 256-meter publish
capacity. Other included records, including unlinked sources and paused or
uncalibrated meters, preserve any owned retained topics without publishing new
state. The cleanup path remains available even when more disabled/demo meters
exist; explicit exclusion, deletion or global disable can authorize cleanup.
