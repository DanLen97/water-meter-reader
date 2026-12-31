# Water Meter Reader

Local mechanical water-meter diagnostics in Home Assistant. Configure a private-LAN still-image camera, confirm the digit and dial geometry, inspect saved-reference model candidates or run an explicitly enabled scheduled diagnostic. The same reader and database schema are used by the standalone Docker service.

This is an experimental app. The V2 model is an optional local package, not included. Candidate values are not accepted physical measurements; automatic acceptance and MQTT measurement publication remain unqualified. The web interface is available only through authenticated admin ingress; no host port is exposed.
