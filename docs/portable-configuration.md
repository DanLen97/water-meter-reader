# Portable meter setup

Use the meter action **Export configuration** for a complete camera-linked
configuration with a verified reference, valid geometry and baseline. Copy the
compact JSON text or explicitly download a file. It contains the private camera
address and reference JPEG, so keep it private. Camera username/password,
instance IDs/revisions, confirmed reading history, learning/model data, global
settings and HA output state are excluded. Region identifiers are created anew
on import. Authentication-required metadata is included, not credentials.

Select **Import** near New meter, paste JSON or select the file, validate the
preview, then explicitly import. Import never contacts the specified camera or
uses the reference as a new reading. It validates the same private literal URL,
image limits, orientation, geometry, exact baseline and operation settings as
normal setup. Schema version 1 only; extra fields and ambiguous JSON rejected.

Every import creates an independent new camera and meter. The preview lists
matching names/URL counts, and the user must explicitly acknowledge duplicate
matches; no automatic reuse, updates or overwrites. Enter required camera
credentials locally during confirmation. Review changes require a fresh preview;
the transaction checks conflicts again and atomically creates the entire setup
or nothing. Acquisition is paused, HA output disabled and both geometry and
baseline require local confirmation in the normal editor before enabling.
If the connection drops during confirmation, reload the meter list and verify
whether creation completed; do not retry blindly.

The export endpoint and preview response are no-store, and use existing local
network/authentication boundary and body/image capacity limits. The preview
token binds normalized configuration and current conflict counts, not a secret
or authorization credential. Clipboard/download are user-initiated. The
import UI keeps the JSON and credential inputs only in the transient dialog;
no local storage or camera fetch occurs during import. Existing setup and meter
operation flows are unchanged.
