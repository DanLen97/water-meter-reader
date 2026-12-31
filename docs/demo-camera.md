# Standalone demo camera

The optional synthetic camera behaves like an ESP32-CAM still-image endpoint;
it is **not** a Reader recognition provider and is not included in the normal
Reader image or standard Compose project. No real device, external model,
private dataset or runtime internet access is required. The camera renders an
original 960 × 640 JPEG meter face, with eight continuously rotating decimal
rollers (five m³ places and three fractional places), coherent carry including
9→0, and up to four optional analog pointer dials. The synthetic displayed total
is not a physical meter reading or evidence of recognition accuracy.

## Start the camera independently

From the repository root:

```sh
docker compose -p wmr-demo-camera -f compose.demo-camera.yaml up --build --wait
```

Open [the JPEG snapshot](http://127.0.0.1:8081/snapshot.jpg) on the host. This
is the only supported HTTP resource: `GET /snapshot.jpg`. It returns
`image/jpeg`, an exact content length and `Cache-Control: no-store`. There
are no control, upload, reading, streaming or mutation endpoints.

To stop it independently:

```sh
docker compose -p wmr-demo-camera -f compose.demo-camera.yaml down
```

It has its own private IPv4 bridge; the published port binds only to
`127.0.0.1` on the host. The container runs non-root with all Linux
capabilities dropped, read-only filesystem, 128 MiB memory, 0.5 CPU and 16 PID
limits. The server handles one request at a time, bounds socket I/O time and
caches at most one 250 ms exposure, limiting rendering work to four frames per
second. This is a local demo, not an internet-hosted server. Do not expose it on
a public interface.

## Use it as a camera source

The Reader intentionally accepts only literal private IP addresses, not
container hostnames or loopback camera URLs. Its camera policy is unchanged.
The default demo camera URL from a Reader container on the demo network is:

```text
http://172.31.246.2:8081/snapshot.jpg
```

For a **fresh separate test Reader** and camera together, stop the earlier standalone demo first (or choose a separate network and subnet):

```sh
WMR_PORT=18080 WMR_DEMO_PORT=18081 docker compose -p wmr-demo-sandbox \
  -f compose.yaml -f compose.demo-camera.yaml up --build --wait
```

On PowerShell, set `$env:WMR_PORT='18080'; $env:WMR_DEMO_PORT='18081'`
before issuing the equivalent single-line Compose command. Open the Reader
at `http://127.0.0.1:18080/`. In camera source setup, enter the private
IPv4 URL above without credentials and capture a reference normally.
The demo camera is then visible on the host at port 18081. Do not apply this
network override to an existing Reader project with an existing default
network: use a disposable new project, or connect an explicitly chosen
existing Reader container to the already running demo network:

```sh
docker network connect wmr-demo-camera-network <your-reader-container>
```

Use the camera URL above in that Reader and disconnect that network from the
Reader when finished (do not stop another Reader). If the default subnet
conflicts with a local Docker or LAN network, choose an unused RFC1918 subnet
and an address inside it through `WMR_DEMO_SUBNET` and `WMR_DEMO_IP`. Also set `WMR_DEMO_DYNAMIC_RANGE` to a smaller range inside the subnet excluding the static demo IP, so automatic Reader addresses cannot collide.
Use a unique `WMR_DEMO_NETWORK` for additional demo projects.

## Startup-only options

These Compose environment variables apply only on creation/recreation of the
demo camera. The value starts at the configured total at container start
and advances from its monotonic clock in the configured rate; re-creating
the container resets it. There is no state file.

| Variable | Default | Meaning |
| --- | --- | --- |
| `WMR_DEMO_START_M3` | `123.456` | Nonnegative starting total below 100000 m³, up to 6 decimals |
| `WMR_DEMO_RATE_M3_PER_HOUR` | `0.12` | 0–10 m³/h; 0 stops the meter |
| `WMR_DEMO_POINTERS` | `0` | 0–4 optional lower-place analog pointers |
| `WMR_DEMO_GLARE` | `false` | true adds deterministic synthetic glare |
| `WMR_DEMO_BLUR` | `false` | true adds deterministic synthetic blur |
| `WMR_DEMO_PORT` | `8081` | Host loopback port |
| `WMR_DEMO_IP` | `172.31.246.2` | Static private camera IP in the demo network |
| `WMR_DEMO_SUBNET` | `172.31.246.0/28` | Private Docker subnet |
| `WMR_DEMO_DYNAMIC_RANGE` | `172.31.246.8/29` | Dynamic container address pool; excludes demo IP |
| `WMR_DEMO_NETWORK` | `wmr-demo-camera-network` | Docker network name |

For a fast, visible carry set the starting total to `9.9995` and rate to
`3.6` m³/h (one litre/second), or rate 0 to freeze the partial turn. The displayed total crosses zero on adjacent
rollers as the mechanical positions interpolate. A zero-rate meter has
unchanged roller positions; tiny seeded sensor noise on the non-meter
background changes across exposure buckets to simulate distinct captures
rather than endlessly serving identical cached JPEG hashes. Rendering at
the same simulated elapsed nanoseconds and settings is deterministic.
The exact visual model is synthetic and simplified, not a physical
calibration or model validation.

You can also run the script directly with a local compatible Python/Pillow
environment:

```sh
python -m demo_camera.server --start-m3 9.9995 --rate-m3-per-hour 3.6 --pointers 2 --glare
```

This defaults to host loopback only. Direct host loopback URLs are not valid
production Reader camera addresses; use the documented Docker private IP
when integrating with the Reader.

## Reusable disposable integration smoke

After starting the fresh linked test project above with default total and
zero rate (set `WMR_DEMO_RATE_M3_PER_HOUR=0` before startup), run:

```sh
docker compose -p wmr-demo-sandbox -f compose.yaml -f compose.demo-camera.yaml \
  exec -T reader python - --disposable < tools/demo_camera_smoke.py
```

In PowerShell use `Get-Content -Raw tools/demo_camera_smoke.py | docker compose -p wmr-demo-sandbox -f compose.yaml -f compose.demo-camera.yaml exec -T reader python - --disposable`.
If using a custom static IP, add that IP as an argument after `--disposable`.

This checks the genuine camera-source API, HTTPS-free private-network fetch,
calibrated eight-roller reference save, normal manual request of a scheduled
acquisition, retained diagnostic and safe rejection without any accepted
reading/model/HA publication. It deliberately refuses to run on a Reader
with existing camera sources, an active recognition model or enabled HA.
It pauses the newly created synthetic meter afterward. Verify restart persistence in the same disposable project:

```sh
docker compose -p wmr-demo-sandbox -f compose.yaml -f compose.demo-camera.yaml restart reader
docker compose -p wmr-demo-sandbox -f compose.yaml -f compose.demo-camera.yaml \
  exec -T reader python - --verify-restart < tools/demo_camera_smoke.py
```

Use the equivalent PowerShell pipeline shown above, with `--verify-restart`
instead of `--disposable`. This read-only check expects a unique previously
completed demo smoke. The camera has a separate lifecycle. Stop only that
disposable project; delete its synthetic volume explicitly if desired.

Automated tests: `python -m unittest discover -s tests -p test_demo_camera.py -v`.
The HTTP integration test uses the existing loopback allowance solely inside
the synthetic test, not production configuration. The disposable Docker
smoke uses the real private-IP camera policy. Neither test establishes V2
or physical-meter accuracy; #11 still owns independently qualified
accept/reject/recovery/restart policy and measured target resources.
